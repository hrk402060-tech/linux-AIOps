from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.services.knowledge import KnowledgeImportError
from src.services.redhat_sync import PAGE_SIZE, build_package, fetch_package


def detail() -> dict[str, object]:
    return {
        "name": "CVE-2026-12345", "threat_severity": "Important",
        "public_date": "2026-11-01T00:00:00Z",
        "bugzilla": {"description": "kernel security update"},
        "affected_release": [{
            "product_name": "Red Hat Enterprise Linux 9",
            "release_date": "2026-11-03T00:00:00Z",
            "advisory": "RHSA-2026:12345",
            "cpe": "cpe:/o:redhat:enterprise_linux:9",
            "package": "kernel-0:5.14.0-570.50.1.el9_6",
        }],
    }


def test_redhat_uses_official_fixed_evr_and_release_branch() -> None:
    package = build_package([detail()])
    advisory = package.advisories[0]
    assert advisory.os_family == "rhel"
    assert advisory.advisory_id == "RHSA-2026:12345"
    assert advisory.severity == "high"
    assert advisory.published_at == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert advisory.updated_at == datetime(2026, 11, 3, tzinfo=timezone.utc)
    assert advisory.affected_packages[0].name == "kernel"
    assert advisory.affected_packages[0].fixed_version == "0:5.14.0-570.50.1.el9_6"
    assert advisory.affected_packages[0].os_versions == ["9.6"]


def test_redhat_skips_eus_and_non_rhel_products_and_deduplicates() -> None:
    value = detail()
    records = value["affected_release"]
    assert isinstance(records, list)
    records.extend([
        dict(records[0]),
        {**records[0], "product_name": "Red Hat Enterprise Linux 9.2 Extended Update Support",
         "cpe": "cpe:/o:redhat:rhel_eus:9.2"},
        {**records[0], "product_name": "Red Hat OpenShift Container Platform"},
    ])
    package = build_package([value])
    assert len(package.advisories) == 1
    assert len(package.advisories[0].affected_packages) == 1


@pytest.mark.parametrize("field,value", [
    ("affected_release", []), ("public_date", "not-a-date"), ("name", "invalid"),
])
def test_redhat_rejects_unverifiable_data(field: str, value: object) -> None:
    record = detail()
    record[field] = value
    with pytest.raises(KnowledgeImportError):
        build_package([record])


def test_redhat_checks_next_batch_only_if_first_lacks_verified_updates() -> None:
    first = {"CVE": "CVE-2026-10000", "advisories": ["RHSA-2026:1000"]}
    second = {"CVE": detail()["name"], "advisories": ["RHSA-2026:12345"]}
    with patch("src.services.redhat_sync.read_json") as read:
        read.side_effect = [
            [first, first, second], {**detail(), "name": first["CVE"], "affected_release": []}, detail(),
        ]
        assert fetch_package(1) == build_package([detail()])
        assert read.call_count == 3


def test_redhat_listing_without_updates_stops_and_rejects_unverified_result() -> None:
    with patch("src.services.redhat_sync.read_json", return_value=[]) as read:
        with pytest.raises(KnowledgeImportError, match="可验证"):
            fetch_package()
        read.assert_called_once()


def test_redhat_pages_are_bounded_and_repeated_results_are_not_reprocessed() -> None:
    no_updates = [{"CVE": f"CVE-2026-{10000 + i}", "advisories": []} for i in range(PAGE_SIZE)]
    with patch("src.services.redhat_sync.read_json", return_value=no_updates) as read:
        with pytest.raises(KnowledgeImportError, match="可验证"):
            fetch_package()
        assert read.call_count == 2
        assert "page=2" in read.call_args.args[0]
        read.side_effect = [no_updates, [{"CVE": detail()["name"], "advisories": ["RHSA-2026:12345"]}], detail()]
        assert fetch_package() == build_package([detail()])


def test_redhat_reads_past_a_long_run_of_rows_without_advisories() -> None:
    rows = [{"CVE": f"CVE-2026-{10000 + i}", "advisories": []} for i in range(350)]
    rows.append({"CVE": detail()["name"], "advisories": ["RHSA-2026:12345"]})
    with patch("src.services.redhat_sync.read_json", side_effect=[rows, detail()]) as read:
        assert fetch_package() == build_package([detail()])
    assert "per_page=1000" in read.call_args_list[0].args[0]
    assert read.call_count == 2


def test_redhat_limits_detail_requests_when_no_batch_can_be_validated() -> None:
    ids = [f"CVE-2026-{10000 + i}" for i in range(10)]
    listing = [{"CVE": key, "advisories": ["RHSA-2026:1000"]} for key in ids]
    with patch("src.services.redhat_sync.read_json", return_value=listing), \
            patch("src.services.redhat_sync._fetch_detail") as fetch:
        fetch.side_effect = lambda key: {**detail(), "name": key, "affected_release": []}
        with pytest.raises(KnowledgeImportError, match="可验证"):
            fetch_package(2)
        assert fetch.call_count == 6
