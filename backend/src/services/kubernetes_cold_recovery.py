"""Read the operator-published, redacted result only; never mount images here."""
from pathlib import Path

from src.services import kubernetes_continuity
from src.services.kubernetes_cold_inventory import Receipt
from src.services.kubernetes_cold_media import read_small


def status(root: str, cluster_id: str, revision: int) -> dict[str, object]:
    return {**_media_status(root, cluster_id, revision),
            "continuity": kubernetes_continuity.status(root, cluster_id, revision)}


def _media_status(root: str, cluster_id: str, revision: int) -> dict[str, object]:
    directory = Path(root) / cluster_id / ".cold-recovery"
    try:
        if not Path(root).is_absolute():
            raise ValueError("invalid root")
        if not directory.exists() and not directory.is_symlink():
            return {"status": "unconfigured", "report": None, "reason": "尚未登记整集群冷备回执"}
        approval = directory / "inventory.sha256"
        pin = read_small(approval, 68).decode("ascii").strip()
        receipt = Receipt.parse(read_small(directory / "report.json", 4096))
        if (receipt.cluster_id != cluster_id or receipt.cluster_revision != revision
                or receipt.inventory_sha256 != pin or pin != read_small(approval, 68).decode("ascii").strip()):
            raise ValueError("approval mismatch")
    except (OSError, ValueError, RuntimeError, RecursionError):
        return {"status": "invalid", "report": None, "reason": "请核对冷备回执、独立清册摘要和集群修订"}
    return {
        "status": "restored" if receipt.restored_at else "archived",
        "reason": "", "report": receipt.model_dump(exclude={"cluster_id"}),
    }
