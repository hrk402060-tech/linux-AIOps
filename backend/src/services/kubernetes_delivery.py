"""Resolve operator-owned plans, binding each approval to one exact configuration."""
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Annotated

from pydantic import Field, TypeAdapter

from src.config import Settings
from src.models.kubernetes_cluster import KubernetesCluster
from src.services import kubernetes_delivery_capi as capi
from src.services import kubernetes_delivery_flux as flux
from src.services import kubernetes_delivery_velero as velero
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_delivery_client import DeliveryClient, Uncertain, read_local
from src.services.kubernetes_delivery_flux_plan import HelmAdoptionPlan, HelmTarget
from src.services.kubernetes_delivery_types import Blocked, HelmOrigin, Outcome, Profile
from src.services.kubernetes_kubeconfig import normalize_endpoint

Plan = capi.ScalePlan | capi.UpgradePlan | flux.HelmPlan | velero.BackupPlan | velero.RestorePlan
_PLANS = TypeAdapter(Annotated[list[Annotated[Plan, Field(discriminator="action")]], Field(max_length=64)])
_ADOPTIONS = TypeAdapter(Annotated[list[HelmAdoptionPlan], Field(max_length=64)])
logger = logging.getLogger(__name__)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    if len(pairs) != len(dict(pairs)):
        raise ValueError("重复的方案字段")
    return dict(pairs)


def _plans(settings: Settings, cluster: KubernetesCluster) -> list[Plan | HelmAdoptionPlan]:
    if not settings.kubernetes_delivery_root:
        return []
    root = Path(settings.kubernetes_delivery_root)
    if not root.is_absolute():
        raise ValueError("执行方案路径无效")
    plans: list[Plan | HelmAdoptionPlan] = []
    if (root / "plans.json").exists() or not (root / "helm-adoptions.json").exists():
        raw = read_local(root, "plans.json", 262144)
        plans.extend(_PLANS.validate_python(json.loads(raw, object_pairs_hook=_unique)))
    if (root / "helm-adoptions.json").exists():
        try:
            raw = read_local(root, "helm-adoptions.json", 262144)
            adoptions = _ADOPTIONS.validate_python(json.loads(raw, object_pairs_hook=_unique))
            plans.extend(adoptions)
        except (OSError, ValueError, RecursionError, RuntimeError) as exc:
            logger.warning("Helm adoption catalog unavailable (%s)", type(exc).__name__)
            if not plans:
                raise Blocked("纳管方案配置无效") from None
    plans = [p for p in plans if p.cluster_id == cluster.id]
    if len({p.id for p in plans}) != len(plans):
        raise ValueError("变更方案编号重复")
    return plans


def _resolve(plan: Plan | HelmAdoptionPlan, settings: Settings, cluster: KubernetesCluster) -> tuple[Profile, bytes]:
    root = Path(settings.kubernetes_delivery_root)
    policy = KubernetesTargetPolicy.from_settings(settings)
    if normalize_endpoint(cluster.endpoint) != plan.cluster_endpoint:
        raise ValueError("平台集群地址与计划不符")
    policy.require_configured()
    ca = read_local(root, f"{plan.identity}/ca.crt", 65536)
    directory = (root / plan.identity).resolve(strict=True)
    token = (directory / "token").resolve(strict=True)
    if not token.is_relative_to(directory) or not token.is_file() or not 1 <= token.stat().st_size <= 16384:
        raise ValueError("执行身份不可用")
    # Preserve the original digest of existing installation approvals.
    helm = plan if isinstance(plan, HelmTarget) else None
    install = isinstance(plan, flux.HelmPlan) and not plan.current
    data = plan.model_dump(exclude={"mode", "current"}) if install else plan.model_dump()
    payload = json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    digest = hashlib.sha256(payload + b"\0" + ca + b"\0" + policy.digest.encode()).hexdigest()
    trust = ""
    if helm:
        identity = plan.management_identity if isinstance(plan, HelmAdoptionPlan) else plan.identity
        scope = json.dumps([cluster.id, plan.cluster_endpoint, cluster.revision, cluster.credential_revision,
                            identity, policy.digest, plan.namespace, helm.release]).encode()
        trust = hashlib.sha256(scope + b"\0" + ca).hexdigest()
    return Profile(plan.id, plan.label, plan.action, plan.summary(), True, "", digest, helm, trust), ca


def profiles(settings: Settings, cluster: KubernetesCluster) -> list[Profile]:
    try:
        plans = _plans(settings, cluster)
    except (OSError, ValueError, RecursionError, RuntimeError):
        raise Blocked("变更方案配置无法读取或格式无效") from None
    result = []
    for plan in plans:
        try:
            profile, _ = _resolve(plan, settings, cluster)
        except (ValueError, OSError, RuntimeError):
            profile = Profile(plan.id, plan.label, plan.action, plan.summary(), False,
                              "请核对集群绑定、目标范围和独立执行身份", "")
        result.append(profile)
    return result


def _dispatch(settings: Settings, cluster: KubernetesCluster, profile_id: str,
              digest: str, operation_id: str, *, check: bool, verified_spec: str = "",
              origin: HelmOrigin | None = None) -> Outcome:
    client = None
    try:
        plan = next((p for p in _plans(settings, cluster) if p.id == profile_id), None)
        if plan is None or not re.fullmatch(r"[0-9a-f-]{36}", operation_id):
            raise Blocked("变更方案或工单不可用")
        bound, ca = _resolve(plan, settings, cluster)
        if not digest or bound.digest != digest:
            raise Blocked("变更方案、证书或目标策略已变化，请重新申请")
        if isinstance(plan, HelmAdoptionPlan):
            client = DeliveryClient(plan, settings, ca, check=True, operation_id=operation_id)
            return flux.adopt(plan, client, operation_id)
        if isinstance(plan, flux.HelmPlan):
            if plan.current and not verified_spec:
                raise Blocked("缺少本平台已核验的原发布记录")
            client = DeliveryClient(plan, settings, ca, check=check, operation_id=operation_id,
                                    **({"origin": origin} if origin else {}))
            return flux.run(plan, client, operation_id, check=check, verified_spec=verified_spec, origin=origin)
        client = DeliveryClient(plan, settings, ca, check=check)
        if isinstance(plan, (capi.ScalePlan, capi.UpgradePlan)):
            return capi.run(plan, client, operation_id, check=check)
        return velero.run(plan, client, operation_id, check=check)
    except Blocked as exc:
        return Outcome("unknown" if check else "failed", str(exc))
    except (ValueError, OSError, RuntimeError, Uncertain, RecursionError):
        if check or (client is not None and client.wrote):
            return Outcome("unknown", "管理端结果无法确认，请核对原工单，勿重复提交")
        return Outcome("failed", "执行前配置或连接校验失败，未提交变更")


def execute(settings: Settings, cluster: KubernetesCluster, profile_id: str,
            digest: str, operation_id: str, *, verified_spec: str = "", origin: HelmOrigin | None = None) -> Outcome:
    return _dispatch(settings, cluster, profile_id, digest, operation_id, check=False,
                     verified_spec=verified_spec, origin=origin)


def reconcile(settings: Settings, cluster: KubernetesCluster, profile_id: str,
              digest: str, operation_id: str, *, verified_spec: str = "", origin: HelmOrigin | None = None) -> Outcome:
    return _dispatch(settings, cluster, profile_id, digest, operation_id, check=True,
                     verified_spec=verified_spec, origin=origin)
