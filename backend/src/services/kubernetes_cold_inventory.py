"""Strict, offline inventory and redacted receipt contracts."""
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing_extensions import Self

Identifier = Annotated[str, Field(max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Size = Annotated[int, Field(gt=0, le=2**53 - 1)]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate field")
    return data


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    @classmethod
    def parse(cls, raw: bytes) -> Self:
        return cls.model_validate(json.loads(raw.decode("utf8"), object_pairs_hook=_unique))


class Media(Contract):
    id: Identifier
    size: Size
    sha256: Digest


class Node(Contract):
    id: Identifier
    control_plane: bool
    etcd: bool
    disks: list[Identifier] = Field(min_length=1, max_length=128)


class Binding(Contract):
    cluster_id: str
    cluster_revision: int = Field(ge=1)
    bundle_id: str

    @field_validator("cluster_id", "bundle_id")
    @classmethod
    def canonical(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("canonical id required")
        return value


class Receipt(Binding):
    node_count: int = Field(ge=1, le=1024)
    control_plane_count: int = Field(ge=1)
    etcd_count: int = Field(ge=1)
    disk_count: int = Field(ge=1)
    volume_count: int = Field(ge=0)
    byte_size: Size
    archived_at: str
    restored_at: str | None
    inventory_sha256: Digest

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if not max(self.etcd_count, self.control_plane_count) <= self.node_count <= self.disk_count:
            raise ValueError("node count mismatch")
        if self.disk_count + self.volume_count > min(self.byte_size, 4096):
            raise ValueError("media count mismatch")
        previous = None
        for stamp in (self.archived_at, self.restored_at):
            if stamp is None:
                continue
            if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z", stamp):
                raise ValueError("UTC timestamp required")
            value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if value > datetime.now(timezone.utc) or previous and previous > value:
                raise ValueError("invalid receipt timeline")
            previous = value
        return self


class Inventory(Binding):
    version: int = Field(alias="schema", ge=1, le=1)
    state: Literal["offline"]
    nodes: list[Node] = Field(min_length=1, max_length=1024)
    volumes: list[Identifier] = Field(max_length=4096)
    media: list[Media] = Field(min_length=1, max_length=4096)

    @classmethod
    def approved(cls, raw: bytes, pin: str) -> Self:
        if hashlib.sha256(raw).hexdigest() != pin:
            raise ValueError("unapproved inventory")
        return cls.parse(raw)

    @model_validator(mode="after")
    def complete(self) -> Self:
        if len({node.id for node in self.nodes}) != len(self.nodes):
            raise ValueError("duplicate node")
        if not any(n.control_plane for n in self.nodes) or not any(n.etcd for n in self.nodes):
            raise ValueError("incomplete control plane")
        expected = [disk for node in self.nodes for disk in node.disks] + self.volumes
        if len(set(expected)) != len(expected) or sorted(expected) != sorted(m.id for m in self.media):
            raise ValueError("unmatched disk or volume")
        if sum(m.size for m in self.media) > 2**53 - 1:
            raise ValueError("inventory exceeds reporting limit")
        return self

    def receipt(self, pin: str, archived: str, restored: str | None) -> Receipt:
        return Receipt(
            cluster_id=self.cluster_id, cluster_revision=self.cluster_revision, bundle_id=self.bundle_id,
            node_count=len(self.nodes), control_plane_count=sum(n.control_plane for n in self.nodes),
            etcd_count=sum(n.etcd for n in self.nodes), disk_count=sum(len(n.disks) for n in self.nodes),
            volume_count=len(self.volumes), byte_size=sum(m.size for m in self.media),
            inventory_sha256=pin, archived_at=archived, restored_at=restored,
        )
