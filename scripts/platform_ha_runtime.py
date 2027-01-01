"""Run exactly one full platform process under independent storage and PG session locks."""
from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
from typing import Any
from urllib.request import ProxyHandler, build_opener

LOCK = Path("/var/lib/linux-ops/.platform-owner")
INTERVAL = 2.0
TIMEOUT = 6.0
KEYS = (184120163, 726705)
SQL = """
SELECT current_setting('server_version_num')::int BETWEEN 160000 AND 169999
   AND current_setting('transaction_read_only')='off' AND NOT pg_is_in_recovery()
   AND current_database()=%s AND current_user=%s
   AND EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND oid=%s
               AND datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user AND NOT rolsuper))
   AND EXISTS (SELECT FROM pg_stat_ssl WHERE pid=pg_backend_pid() AND ssl)
   AND (SELECT version_num FROM public.alembic_version)=%s
   AND EXISTS (SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
               AND classid=%s AND objid=%s AND objsubid=2 AND mode='ExclusiveLock' AND granted)
"""


@contextmanager
def storage_lock(path: Path) -> Iterator[int | None]:
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise RuntimeError("untrusted ownership file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        # Never unlock explicitly: the application inherits the descriptor until it exits.
        os.close(fd)


def heartbeat(db: Any) -> bool:
    env = os.environ
    params = (env["PGDATABASE"], env["PGUSER"], int(env["PLATFORM_DB_OID"]), env["PLATFORM_REVISION"], *KEYS)
    return db.execute(SQL, params).fetchone() == (True,)


def healthy() -> bool:
    try:
        with build_opener(ProxyHandler({})).open("http://127.0.0.1:8000/api/health", timeout=1) as reply:
            return reply.status == 200 and json.load(reply) == {"status": "ok"}
    except (OSError, ValueError, EOFError):
        return False


def launch(fd: int) -> subprocess.Popen:
    # Container PID 1 owns the lease. The kernel terminates its namespace if the supervisor dies.
    return subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "src.main:app", "--host", "0.0.0.0",
                             "--port", "8000", "--workers", "1", "--no-access-log"],
                            start_new_session=True, pass_fds=(fd,))


def fence(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            if proc.poll() is None:
                raise
    proc.wait(timeout=5)


def check_lease(db: Any) -> None:
    done = Event()
    valid = False

    def probe() -> None:
        nonlocal valid
        try:
            valid = heartbeat(db)
        except Exception as exc:
            print("Lease check failed:", type(exc).__name__, file=sys.stderr, flush=True)
        finally:
            done.set()

    # A socket black hole must not leave a disconnected writer running indefinitely.
    Thread(target=probe, daemon=True).start()
    if not done.wait(TIMEOUT) or not valid:
        raise RuntimeError("lost database ownership")


def serve(db: Any, fd: int, stop: Event) -> None:
    check_lease(db)
    if stop.is_set():
        return
    proc = launch(fd)
    try:
        print("Full platform owner started.", flush=True)
        deadline = monotonic() + 120
        while not stop.wait(INTERVAL):
            if proc.poll() is not None:
                raise RuntimeError("platform process exited")
            check_lease(db)
            if healthy():
                deadline = monotonic() + 15
            elif monotonic() > deadline:
                raise RuntimeError("unhealthy platform process")
    finally:
        fence(proc)


def attempt(db: Any, stop: Event) -> bool:
    with storage_lock(LOCK) as fd:
        if fd is None or db.execute("SELECT pg_try_advisory_lock(%s, %s)", KEYS).fetchone() != (True,):
            return False
        serve(db, fd, stop)
        return True


def main() -> int:
    if sys.argv[1:] == ["ready"]:
        return 0 if healthy() else 1
    if sys.argv[1:] or os.getpid() != 1 or os.environ.get("PGSSLMODE") != "verify-full":
        return 2
    import psycopg

    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    print("Waiting for exclusive platform ownership.", flush=True)
    while not stop.is_set():
        try:
            with psycopg.connect(autocommit=True, connect_timeout=5,
                                 options="-c statement_timeout=4000 -c idle_session_timeout=15000") as db:
                if attempt(db, stop):
                    return 0
        except (psycopg.Error, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print("Full platform ownership failed:", type(exc).__name__, file=sys.stderr, flush=True)
            return 1
        stop.wait(INTERVAL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
