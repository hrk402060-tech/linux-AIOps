"""Read-only check in the release image before the first migration of an external DB."""
import os
import sys

import psycopg

CHECK = """
SELECT current_setting('server_version_num')::int BETWEEN 160000 AND 169999,
       current_setting('transaction_read_only')='off' AND NOT pg_is_in_recovery(),
       current_database() = %s AND current_user = %s,
       d.oid = %s AND d.datdba = u.oid AND NOT d.datistemplate,
       NOT (u.rolsuper OR u.rolcreatedb OR u.rolcreaterole OR u.rolreplication OR u.rolbypassrls),
       NOT EXISTS (SELECT FROM pg_auth_members WHERE member=u.oid),
       EXISTS (SELECT FROM pg_stat_ssl WHERE pid=pg_backend_pid() AND ssl),
       current_schema()='public' AND has_schema_privilege('public','CREATE'),
       NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                   AND nspname !~ '^pg_'),
       NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace),
       NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace),
       NOT EXISTS (SELECT FROM pg_type WHERE typnamespace='public'::regnamespace),
       NOT EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql'),
       NOT EXISTS (SELECT FROM pg_stat_activity WHERE datid=d.oid AND pid<>pg_backend_pid())
FROM pg_database d, pg_roles u WHERE d.datname=current_database() AND u.rolname=current_user
"""


def main() -> int:
    try:
        if os.environ["PGSSLMODE"] != "verify-full":
            return 1
        with psycopg.connect(autocommit=True, options="-c statement_timeout=5000") as conn:
            row = conn.execute(CHECK, (os.environ["PGDATABASE"], os.environ["PGUSER"], int(sys.argv[1]))).fetchone()
            if not row or not all(v is True for v in row):
                print("External database is not a dedicated empty writable PG16 site.", file=sys.stderr)
                return 1
    except (psycopg.Error, KeyError, ValueError, IndexError) as exc:
        print("External database check failed:", type(exc).__name__, file=sys.stderr)
        return 1
    print("checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
