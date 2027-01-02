from dataclasses import dataclass
from uuid import uuid4

from src.models.asset import Asset, OsFamily
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.services import rpm_patch

Event = dict[str, str | None]
APT_SYSTEMS = {OsFamily.DEBIAN, OsFamily.UBUNTU}


@dataclass(frozen=True)
class Receipt:
    identifier: str
    peer: str
    change: rpm_patch.PackageChange


def _identity(asset: Asset, finding: VulnerabilityFinding) -> Event:
    return {
        "asset_id": asset.id, "os_family": asset.os_family.value,
        "finding_id": finding.id, "package": finding.package_name,
        "advisory_id": finding.advisory_id, "knowledge_version": finding.knowledge_version,
        "original_version": finding.installed_version, "target_version": finding.fixed_version,
    }


def verified_event(
    asset: Asset, finding: VulnerabilityFinding, change: rpm_patch.PackageChange, peer: str,
) -> Event:
    return {
        **_identity(asset, finding), "change_id": uuid4().hex, "peer": peer, "manager": change.manager,
        "arch": change.arch, "before": change.before, "verified_version": change.after,
    }


def latest_change(case: VulnerabilityCase, finding: VulnerabilityFinding) -> Event | None:
    return next((
        row for row in reversed(case.audit_history)
        if row.get("finding_id") == finding.id and row.get("status") in {
            "patch_applied", "patch_uncertain", "patch_rolled_back", "patch_rollback_uncertain",
        }
    ), None)


def rollback_receipt(asset: Asset, finding: VulnerabilityFinding, case: VulnerabilityCase) -> Receipt | None:
    if case.status != "pending_verification":
        return None
    # A failed preflight changes no package. Any other subsequent disposition consumes the receipt.
    rows = (row for row in reversed(case.audit_history) if row.get("status") != "patch_rollback_blocked")
    if next(rows, {}).get("status") != "pending_verification":
        return None
    event = next(rows, {})
    if event.get("batch_id") or event.get("status") != "patch_applied" or any(
        event.get(key) != value for key, value in _identity(asset, finding).items()
    ):
        return None
    identifier, peer = event.get("change_id"), event.get("peer")
    manager, arch = event.get("manager"), event.get("arch")
    if not identifier or not peer or not manager or not arch:
        return None
    before, after = finding.installed_version, finding.fixed_version
    if asset.os_family in APT_SYSTEMS:
        if manager != "apt":
            return None
    else:
        if manager not in {"dnf", "yum"}:
            return None
        before, after = rpm_patch.normalize(before), rpm_patch.normalize(after)
    if (event.get("before"), event.get("verified_version")) != (before, after):
        return None
    return Receipt(identifier, peer, rpm_patch.PackageChange(finding.package_name, before, after, arch, manager))
