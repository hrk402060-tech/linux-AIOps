"""Exercise the generated POSIX shell with a closed executable directory and synthetic packages."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(sys.platform == "linux", "Requires Linux flock")
class PatchCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.lock = self.root / "patch.lock"
        self.calls = self.root / "dispatch"
        for command in ("sh", "flock"):
            (self.root / command).symlink_to(shutil.which(command) or self.fail(command))
        self._fake("id", 'echo "$UID_TEST"')
        self._fake("sudo", '[ "$1 $2" = "-n --" ] && [ "$DENIED" != yes ] || exit 1\nshift 2\nexec "$@"')
        self._fake("rpm", 'printf "%s\\t0:%s\\tnoarch\\n" "$5" "$INSTALLED"')
        self._fake("dpkg-query", 'printf "%s\\t%s\\tamd64\\tinstall ok installed\\n" "${4%:*}" "$INSTALLED"')
        for manager in ("apt-get", "dnf", "yum"):
            self._fake(manager, 'echo "$*" >> "$CALLS"')

    def _fake(self, command: str, body: str) -> None:
        path = self.root / command
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o700)

    def _run(self, manager: str, rollback: bool = False, **options: str) -> int:
        from src.services.patch_transaction import _command, PackageChange

        before, after = ("1.0-2", "1.0-1") if rollback else ("1.0-1", "1.0-2")
        arch = "amd64" if manager == "apt" else "noarch"
        prefix = "" if manager == "apt" else "0:"
        changes = [PackageChange(name, prefix + before, prefix + after, arch, manager) for name in ("qa-one", "qa-two")]
        command = _command(changes, rollback, False).replace("/run/lock/linux-aiops-patch.lock", str(self.lock))
        env = {"PATH": str(self.root), "CALLS": str(self.calls), "INSTALLED": before, "UID_TEST": "999", **options}
        return subprocess.run(["/bin/sh", "-c", command], env=env, check=False, timeout=5).returncode

    def test_one_invocation_per_direction(self) -> None:
        for manager in ("apt", "dnf", "yum"):
            self.assertEqual(self._run(manager), 0)
            self.assertEqual(self._run(manager, True, UID_TEST="0"), 0)
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 6)
        for i, line in enumerate(lines):
            self.assertIn("qa-one", line)
            self.assertIn("qa-two", line)
            self.assertEqual(line.count("1.0-1" if i % 2 else "1.0-2"), 2)

    def test_locked_denied_and_drifted_transactions_do_not_write(self) -> None:
        import fcntl

        for manager in ("apt", "dnf", "yum"):
            with self.lock.open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertNotEqual(self._run(manager), 0)
            self.assertEqual(self._run(manager, INSTALLED="1.0-3"), 91)
            self.assertNotEqual(self._run(manager, DENIED="yes"), 0)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
