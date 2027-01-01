"""Verify that the offline menu only calls the requested installer and action."""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Iterator
from unittest.mock import Mock
import sys

import pytest

ENTRY = Path(__file__).resolve().parents[2] / "deploy/unified/setup.py"
spec = importlib.util.spec_from_file_location("unified_setup", ENTRY)
assert spec and spec.loader


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    media = ModuleType("install_media")

    @contextmanager
    def select(edition: str) -> Iterator[Path]:
        yield tmp_path / edition

    media.selected = Mock(side_effect=select)
    media.export_payload = Mock(return_value=13)
    monkeypatch.setitem(sys.modules, "install_media", media)
    app = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(app)
    monkeypatch.setattr(app.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    return app


def commands(cli: ModuleType) -> list[list[str]]:
    return [call.args[0] for call in cli.subprocess.run.call_args_list]


def feed(monkeypatch: pytest.MonkeyPatch, values: list[str]) -> None:
    monkeypatch.setattr("builtins.input", Mock(side_effect=values))


@pytest.mark.parametrize("responses,edition,expected", [
    (["", "", "", ""], "platform",
     ["single", "--home", "/opt/ops-new", "--bind", "127.0.0.1", "--port", "18163"]),
    (["2", "/opt/one", "10.2.3.4", "18165", "/db/site.json", "/db/ca.pem"], "platform",
     ["multi", "--home", "/opt/one", "--bind", "10.2.3.4", "--port", "18165",
      "--db-config", "/db/site.json", "--db-ca", "/db/ca.pem"]),
    (["3", "1", "", "", "", ""], "management",
     ["single", "--home", "/opt/management-local", "--bind", "127.0.0.1", "--port", "18088", "--api-replicas", "2"]),
    (["3", "2", "", ""], "management",
     ["multi", "--config", "/opt/management-config/site.json", "--output", "/opt/management-manifests"]),
])
def test_confirmed_menu_runs_preflight_then_one_action(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, responses: list[str], edition: str, expected: list[str],
) -> None:
    feed(monkeypatch, [*responses, "yes"])
    assert cli.main([]) == 0
    preflight, run = commands(cli)
    assert preflight == [*run, "--check"]
    assert run[:2] == [sys.executable, "-B"]
    assert Path(run[2]).parts[-3:] == (edition, "scripts", f"{edition}_setup.py")
    assert run[3:] == expected


@pytest.mark.parametrize("choice", ["", "no", "y", "1"])
def test_cancel_does_not_run_setup(cli: ModuleType, monkeypatch: pytest.MonkeyPatch, choice: str) -> None:
    feed(monkeypatch, ["1", "", "", "", choice])
    assert cli.main([]) == 0
    assert len(commands(cli)) == 1 and "--check" in commands(cli)[0]


def test_check_failure_never_prompts_to_execute(cli: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    cli.subprocess.run.return_value.returncode = 11
    feed(monkeypatch, ["1", "", "", ""])
    assert cli.main([]) == 11
    assert len(commands(cli)) == 1 and "--check" in commands(cli)[0]


@pytest.mark.parametrize("edition,script", [("platform", "platform_setup.py"), ("management", "management_install.py")])
def test_status_uses_selected_runtime(cli: ModuleType, edition: str, script: str) -> None:
    assert cli.main(["status", "--edition", edition, "--home", "/opt/current"]) == 0
    (cmd,) = commands(cli)
    assert Path(cmd[2]).parts[-3:] == (edition, "scripts", script)
    assert cmd[3:] == ["status", "--home", "/opt/current"]


@pytest.mark.parametrize("argv", [
    ["single", "--home", "/opt/new", "--api-replicas", "1"],
    ["multi", "--home", "/opt/new"],
    ["single", "--edition", "management", "--home", "/opt/new", "--db-ca", "/ca"],
    ["multi", "--edition", "management", "--home", "/opt/new", "--output", "/out", "--config", "/cfg"],
    ["single", "--home", "/opt/new", "--edition", "platform", "--edition=management"],
    ["single", "--home", "/opt/new", "--port=18165", "--port", "18088"],
    ["status", "--check", "--home", "/opt/new"],
    ["single", "--home", "/opt/new", "--password", "private-example"],
    ["single", "--home", "/opt/new", "--por", "18165"],
    ["single", "--home", "/opt/new", "--bind", "0.0.0.0"],
    ["multi", "--edition", "management", "--config", "/opt/file", "--output", "/opt/file"],
])
def test_invalid_cli_stops_before_media(
    cli: ModuleType, argv: list[str], capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(argv) == 2
    cli.selected.assert_not_called()
    assert not commands(cli)
    capture = capsys.readouterr()
    assert "private-example" not in capture.out + capture.err


def test_no_terminal_means_no_interactive_install(cli: ModuleType) -> None:
    cli.sys.stdin.isatty = lambda: False
    assert cli.main([]) == 2
    cli.selected.assert_not_called()


def test_media_rejection_redacts_exception(cli: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    cli.selected.side_effect = ValueError("private-example")
    assert cli.main(["single", "--home", "/opt/new", "--check"]) == 1
    assert not commands(cli)
    capture = capsys.readouterr()
    assert "private-example" not in capture.out + capture.err


def test_explicit_check_never_becomes_install(cli: ModuleType) -> None:
    assert cli.main(["single", "--home", "/opt/a", "--check"]) == 0
    (cmd,) = commands(cli)
    assert Path(cmd[2]).name == "platform_setup.py"
    assert cmd[3] == "single" and "--check" in cmd


def test_explicit_failure_does_not_repeat(cli: ModuleType) -> None:
    cli.subprocess.run.return_value.returncode = 4
    assert cli.main(["single", "--home", "/opt/new"]) == 4
    assert len(commands(cli)) == 1 and "--check" not in commands(cli)[0]


def test_help_shows_single_file_entry(cli: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    text = capsys.readouterr().out
    assert "sh install.sh" in text and "--extract" in text and "--verify" in text and "linux-ops.zip" not in text


def test_export_never_invokes_docker_or_install(
    cli: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    dest = tmp_path / "all"
    assert cli.main(["--extract", str(dest)]) == 0
    cli.export_payload.assert_called_once_with(dest)
    assert json.loads(capsys.readouterr().out) == {"status": "extracted", "directory": str(dest), "files": 13}
    cli.selected.assert_not_called()
    assert not commands(cli)


@pytest.mark.parametrize("arguments", [[], ["relative"], ["--check"], ["/opt/site", "--check"]])
def test_extract_is_exclusive(cli: ModuleType, arguments: list[str]) -> None:
    assert cli.main(["--extract", *arguments]) == 2
    cli.export_payload.assert_not_called()
    cli.selected.assert_not_called()
    assert not commands(cli)
