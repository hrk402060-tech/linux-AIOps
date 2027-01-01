"""Guard the point of promotion; opt into a real, local Docker rehearsal with a pinned image."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import management_pg_drill as drill
    import management_pg_lab as lab
finally:
    sys.path.pop(0)


@pytest.mark.parametrize("image", ["postgres:16-alpine", "sha256:" + "f" * 63, "--network=host"])
def test_refuse_mutable_image_before_docker(image: str, monkeypatch: pytest.MonkeyPatch) -> None:
    command = Mock()
    monkeypatch.setattr(lab.subprocess, "run", command)
    with pytest.raises(ValueError):
        lab.Lab(image)
    command.assert_not_called()


@pytest.mark.parametrize("host", ["tcp://127.0.0.1:2375", "ssh://elsewhere", "unix://remote/socket"])
def test_reject_nonlocal_engine(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_HOST", host)
    with pytest.raises(ValueError):
        lab.Lab("sha256:" + "a" * 64)


def test_only_bounded_local_empty_archive(tmp_path: Path) -> None:
    archive = tmp_path / "empty.dump"
    archive.write_bytes(b"PGDMP" + bytes(100))
    assert drill.read_schema(archive) == archive.read_bytes()
    alias = tmp_path / "manager.dump"
    alias.hardlink_to(archive)
    for path in (archive, alias, Path("empty.dump")):
        with pytest.raises(ValueError):
            drill.read_schema(path)
    alias.unlink()
    archive.write_bytes(b"not an archive")
    with pytest.raises(ValueError):
        drill.read_schema(archive)


def test_docker_failure_cannot_expose_sql_or_transient_password(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(return_value=lab.subprocess.CompletedProcess([], 1, b"lab-password", b"private-sql"))
    monkeypatch.setattr(lab.subprocess, "run", run)
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    with pytest.raises(RuntimeError) as failure:
        lab.Lab("sha256:" + "a" * 64)
    assert "lab-password" not in str(failure.value) and "private-sql" not in str(failure.value)


def test_network_loss_cannot_trigger_promotion() -> None:
    rig = Mock()
    rig.require_fenced.side_effect = RuntimeError("old primary not fenced")
    with pytest.raises(RuntimeError):
        drill.promote(rig, drill.Proof("1234", "0/100", "a" * 32))
    rig.query.assert_not_called()


@pytest.mark.parametrize("status", ["", "f", "t|f", "unknown"])
def test_lag_missing_marker_or_wrong_cluster_never_promote(status: str) -> None:
    rig = Mock()
    rig.query.return_value = status
    with pytest.raises(RuntimeError):
        drill.promote(rig, drill.Proof("1234", "0/100", "a" * 32))
    assert not any("pg_promote" in call.args[1] for call in rig.query.call_args_list)


def test_recheck_fence_immediately_before_promotion() -> None:
    rig = Mock()
    rig.require_fenced.side_effect = [None, RuntimeError("old volume reused")]
    rig.query.return_value = "t"
    with pytest.raises(RuntimeError):
        drill.promote(rig, drill.Proof("1234", "0/100", "a" * 32))
    assert not any("pg_promote" in call.args[1] for call in rig.query.call_args_list)


def test_cleanup_refuses_foreign_container() -> None:
    rig = object.__new__(lab.Lab)
    rig.run_id = "e" * 32
    rig.docker = Mock(return_value="foreign")
    with pytest.raises(RuntimeError):
        rig.remove("container", "primary", "a" * 64)
    assert not any("rm" in call.args for call in rig.docker.call_args_list)


def test_foreign_network_member_blocks_the_experiment() -> None:
    rig = object.__new__(lab.Lab)
    rig.containers = {"primary": "a" * 64, "candidate": "b" * 64}
    rig.network = "c" * 64
    rig.verify = Mock()
    rig.docker = Mock(return_value=" ".join([*rig.containers.values(), "d" * 64]))
    with pytest.raises(RuntimeError):
        rig.require_network({"primary", "candidate"})


def test_restore_filters_out_business_rows() -> None:
    rig = Mock()
    rig.query.return_value = "t"
    drill.restore_schema(rig, "b" * 64, b"synthetic")
    calls = [call.args for call in rig.docker.call_args_list if "pg_restore" in call.args]
    assert len(calls) == 2
    assert "--schema-only" in calls[0]
    assert {"--data-only", "--schema=public", "--table=alembic_version"} <= set(calls[1])


def test_real_synchronous_failover_and_cleanup(capsys: pytest.CaptureFixture) -> None:
    image = os.environ.get("MANAGEMENT_PG_DRILL_TEST_IMAGE", "")
    if not image:
        pytest.skip("requires a disposable local Linux Docker engine and a pinned PG16 image")
    args = ["--image", image]
    archive = os.environ.get("MANAGEMENT_PG_DRILL_TEST_SCHEMA", "")
    if archive:
        args.extend(["--schema", archive])
    code = drill.main(args)
    output = capsys.readouterr()
    assert code == 0, output
    result = json.loads(output.out)
    assert result["status"] == "passed" and result["cleanup_verified"]
    assert result["sync_commit"] == "remote_apply"
    assert result["acknowledged"] == result["recovered"] == 3
    assert result["old_primary_fenced"] and result["single_writer"]
    assert result["reconnect_write_verified"] and result["failover_ms"] > 0
    assert result["management_tables"] == (84 if archive else 0)
    assert not output.err and image not in output.out
