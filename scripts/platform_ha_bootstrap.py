"""Initialize a dedicated empty PostgreSQL site exactly once, before any workers start."""
import os
import sys

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import psycopg
from sqlalchemy import text

import platform_preflight
from platform_ha_runtime import LOCK


def initialize() -> None:
    from src.main import app
    from src.services.auth import ensure_bootstrap_admin
    from src.services.platform_data_backup import STORAGE_ROOT, backup_directory

    config = Config("/app/alembic.ini")
    if (os.environ.get("PGSSLMODE") != "verify-full" or os.path.lexists(LOCK)
            or ScriptDirectory.from_config(config).get_current_head() != os.environ["PLATFORM_REVISION"]):
        raise RuntimeError("unexpected site or schema")
    params = (os.environ["PGDATABASE"], os.environ["PGUSER"], int(os.environ["PLATFORM_DB_OID"]))
    with psycopg.connect(autocommit=True, options="-c statement_timeout=5000") as db:
        row = db.execute(platform_preflight.CHECK, params).fetchone()
        if not row or not all(value is True for value in row):
            raise RuntimeError("preflight requires a private empty PG16 site")
        backup_directory(str(STORAGE_ROOT / "backups"))
        command.upgrade(config, "head")
        settings = app.state.runtime_settings
        with app.state.session_factory() as session:
            session.execute(text("LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE"))
            ok = session.scalar(text("""
                SELECT NOT EXISTS (SELECT FROM public.users)
                   AND (SELECT version_num FROM public.alembic_version)=:revision
                   AND (SELECT oid FROM pg_database WHERE datname=current_database())=:oid
            """), {"revision": os.environ["PLATFORM_REVISION"], "oid": params[-1]})
            if ok is not True or settings.auth_bootstrap_username != "admin":
                raise RuntimeError("unexpected initial account state")
            ensure_bootstrap_admin(session, "admin", settings.auth_bootstrap_password.get_secret_value())
            if not session.scalar(text("SELECT count(*)=1 FROM public.users WHERE enabled AND role='admin'")):
                raise RuntimeError("administrator creation failed")
        with LOCK.open("xb") as marker:
            os.fchmod(marker.fileno(), 0o600)
            os.fsync(marker.fileno())


if __name__ == "__main__":
    try:
        initialize()
    except Exception as exc:
        print("Platform initialization failed:", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
    print("Platform initialization completed.")
