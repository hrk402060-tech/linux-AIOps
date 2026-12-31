"""Fixed bootstrap steps for the separate management database initialization Job."""
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.database import create_session_factory
from src.management_app import REVISION, _bootstrap, app
from src.services import platform_data_backup as store


def check_primary(db: Session) -> None:
    writable = db.scalar(text("""
        SELECT current_database() = 'management' AND current_user = 'manager'
          AND current_setting('server_version_num')::int BETWEEN 160000 AND 169999
          AND current_setting('transaction_read_only') = 'off' AND NOT pg_is_in_recovery()
          AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
          AND has_schema_privilege(current_user, 'public', 'CREATE')
    """))
    if writable is not True:
        raise RuntimeError("a writable dedicated management database is required")


def preflight(db: Session) -> None:
    existing = db.scalar(text("""
        SELECT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'public')
           OR EXISTS (SELECT FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%'
                      AND nspname NOT IN ('public', 'information_schema'))
           OR EXISTS (SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
           OR EXISTS (SELECT FROM pg_type WHERE typnamespace = 'public'::regnamespace)
    """))
    if existing is not False:
        raise RuntimeError("initialization requires an empty database")
    store.backup_directory(str(store.STORAGE_ROOT / "backups"))


def bootstrap(db: Session) -> None:
    db.execute(text("LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE"))
    matches = db.scalar(text("""
        SELECT (SELECT count(*) FROM pg_tables WHERE schemaname = 'public') = 84
           AND (SELECT version_num FROM public.alembic_version) = :revision
           AND NOT EXISTS (SELECT FROM public.users)
    """), {"revision": REVISION})
    if matches is not True:
        raise RuntimeError("the restored schema does not match this release")
    _bootstrap(db, app.state.runtime_settings)


def main() -> int:
    if sys.argv[1:] not in (["preflight"], ["bootstrap"]):
        return 2
    try:
        factory = create_session_factory(app.state.runtime_settings.database_url)
        with factory() as db:
            check_primary(db)
            if sys.argv[1] == "preflight":
                preflight(db)
            else:
                bootstrap(db)
    except (RuntimeError, SQLAlchemyError, ValueError, OSError) as error:
        print(f"Management initialization stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
    print("Management initialization step completed:", sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
