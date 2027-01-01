from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_database as db  # noqa: E402
import platform_migration as migration  # noqa: E402


def test_only_forward_reviewed_migration_paths() -> None:
    assert migration.path("20261231_61", "20261231_61") == ()
    assert migration.path("20261231_60", "20261231_61") == ("20261231_61",)
    assert len(migration.path("20261120_57", "20261231_61")) == 4
    for source, target in [("20261231_61", "20261231_60"), ("20261231_60", "20270123_62"),
                           ("20261120_57", "20261230_59"), ("bad", "20261231_61")]:
        with pytest.raises(ValueError):
            migration.path(source, target)


def test_source_shape_checked_before_adding_tables() -> None:
    tables = {"alembic_version": 1, "users": 3, **{f"t{i}": i for i in range(78)}}
    before = {"revision": "20261120_57", "counts": tables}
    after = {"revision": "20261231_61", "counts": {**tables, **dict.fromkeys(migration.TABLES.values(), 0)}}
    migration.check_upgrade(before, after)
    for changes in ({"users": 2}, {"kubernetes_operations": 1}, {"other": 0}):
        with pytest.raises(ValueError):
            migration.check_upgrade(before, {**after, "counts": {**after["counts"], **changes}})


def test_restore_requires_independent_target_and_unchanged_source() -> None:
    source = {"host": "one.internal", "port": 5432, "database": "app", "user": "ops"}
    other = dict(source, database="recovered", user="other")
    db.separate(source, other)
    for invalid in [source, dict(other, database="app"), dict(other, user="ops")]:
        with pytest.raises(ValueError):
            db.separate(source, invalid)


def test_external_restore_never_publishes_secret_in_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run = Mock(return_value="ok")
    monkeypatch.setattr(db.runtime, "docker", run)
    home = tmp_path / "install"
    home.mkdir()
    ca = home / "site-ca.pem"
    ca.write_text("test certificate")
    secret = "private-value" * 2
    cfg = {"host": "db.example.org", "port": 5432, "user": "owner", "database": "business",
           "password": secret}
    with db.client(home, cfg, ca, "sha256:" + "b" * 64) as query:
        assert query("SELECT 1") == "ok"
        assert secret not in str(run.call_args)
        args = run.call_args.args
        env = Path(args[args.index("--env-file") + 1])
        assert "PGSSLMODE=verify-full" in env.read_text()
        assert "CREDENTIAL_MASTER_KEY" not in env.read_text()
    assert not env.exists()


def test_older_migration_needs_explicit_source_and_no_open_recovery() -> None:
    for state in [{"mode":"multi"}, {"mode":"single", "previous":{"id":"a"}},
                  {"mode":"single","candidate":{"id":"b"}}]:
        with pytest.raises(ValueError):
            migration.permit(state, "20261231_60", "20261231_60")
    with pytest.raises(ValueError):
        migration.permit({"mode":"single"}, "20261231_60", None)
    migration.permit({"mode":"single"}, "20261231_60", "20261231_60")


@pytest.mark.parametrize("diff", [{"digest": "other"}, {"seq": [["seq", "next", 3]]}])
def test_copy_cannot_replace_rows_or_change_sequences_with_same_counts(diff: dict) -> None:
    before = {"digest": "original", "seq": [["seq", "next", 2]]}
    migration.preserved(before, before.copy())
    with pytest.raises(ValueError, match="existing data"):
        migration.preserved(before, {**before, **diff})


def test_external_restore_refuses_replaced_database_before_contacting_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = {"host": "pg.internal", "port": 5432, "database": "original", "user": "dbowner", "database_oid": 21234}
    manifest = {"source": db.fingerprint(source), "database_oid": 20234}
    monkeypatch.setattr(db.snapshot, "read_archive", Mock(return_value=manifest))
    contact = Mock(side_effect=AssertionError("opened a connection before checking the backup"))
    with pytest.raises(ValueError, match="source"):
        db.restore(tmp_path, {}, source, contact, dict(source, database="copy_db", user="other"),
                   {"id": "a" * 32, "manifest_sha256": "b" * 64})
    contact.assert_not_called()
