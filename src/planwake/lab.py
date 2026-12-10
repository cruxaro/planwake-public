import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg import IsolationLevel, sql
from psycopg.rows import dict_row

from planwake.errors import PlanwakeError
from planwake.workload import Case

SERVER_VERSION = 180007
LAB_DB = "planwake_lab"
SETUP_ROLE = "planwake_setup"
READER_ROLE = "planwake_reader"
FIXTURE_A = "planwake_a"
FIXTURE_B = "planwake_b"
LAB_MARKER = "planwake-disposable-lab-v1"
FIXTURE_MARKER = "planwake-campus-fixture-v1"
SETUP_LOCK = 637500
FIXTURE_LOCK = 637501
LOAN_COUNT = 480_000
SESSION_SETTINGS = (
    "search_path",
    "TimeZone",
    "jit",
    "max_parallel_workers_per_gather",
    "work_mem",
    "random_page_cost",
    "effective_cache_size",
    "statement_timeout",
    "default_statistics_target",
    "enable_seqscan",
    "enable_indexscan",
    "enable_bitmapscan",
    "enable_hashjoin",
    "enable_nestloop",
    "enable_mergejoin",
    "seq_page_cost",
    "plan_cache_mode",
)


@dataclass(frozen=True)
class LabConfig:
    port: int
    reader_password: str = field(repr=False)
    setup_password: str = field(default="", repr=False)


def write_env(path: Path) -> None:
    setup = secrets.token_urlsafe(32)
    reader = secrets.token_urlsafe(32)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(
                f"PLANWAKE_PORT=55432\nPLANWAKE_SETUP_PASSWORD={setup}\n"
                f"PLANWAKE_READER_PASSWORD={reader}\n"
            )
    except OSError as exc:
        raise PlanwakeError(
            f"cannot create {path.name} without replacing an existing file"
        ) from exc


def config_from_env(path: Path, *, setup: bool = False) -> LabConfig:
    values: dict[str, str] = {}
    if path.exists():
        try:
            with path.open(encoding="utf-8") as stream:
                contents = stream.read(4097)
        except (OSError, UnicodeError) as exc:
            raise PlanwakeError("cannot read the fixture environment file") from exc
        if len(contents) > 4096:
            raise PlanwakeError("fixture environment file exceeds 4096 characters")
        for line in contents.splitlines():
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if (
                not separator
                or key
                not in {"PLANWAKE_PORT", "PLANWAKE_READER_PASSWORD", "PLANWAKE_SETUP_PASSWORD"}
                or key in values
            ):
                raise PlanwakeError("invalid fixture environment file entry")
            values[key] = value

    def get(key: str, default: str = "") -> str:
        return os.environ.get(key, values.get(key, default))

    port_text = get("PLANWAKE_PORT", "55432")
    if not re.fullmatch(r"[0-9]{1,5}", port_text) or not 1024 <= int(port_text) <= 65535:
        raise PlanwakeError("PLANWAKE_PORT must be a non-privileged TCP port")
    reader = get("PLANWAKE_READER_PASSWORD")
    setup_password = get("PLANWAKE_SETUP_PASSWORD") if setup else ""
    tokens = (reader, setup_password) if setup else (reader,)
    if not all(re.fullmatch(r"[A-Za-z0-9_-]{22,128}", token) for token in tokens):
        raise PlanwakeError("fixture credentials are missing or invalid. Run planwake init-env")
    return LabConfig(int(port_text), reader, setup_password)


def connect_lab(config: LabConfig, database: str, *, admin: bool = False) -> psycopg.Connection:
    if database not in (LAB_DB, FIXTURE_A, FIXTURE_B) or (database == LAB_DB and not admin):
        raise PlanwakeError("database is outside the Planwake lab")
    if admin and not config.setup_password:
        raise PlanwakeError("fixture setup credentials were not loaded")
    role = SETUP_ROLE if admin else READER_ROLE
    password = config.setup_password if admin else config.reader_password
    try:
        connection = psycopg.connect(
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=config.port,
            dbname=database,
            user=role,
            password=password,
            connect_timeout=4,
            sslmode="disable",
            gssencmode="disable",
            prepare_threshold=None,
            application_name="planwake",
        )
    except psycopg.Error as exc:
        raise PlanwakeError(f"cannot connect to the local fixture {database}") from exc
    if connection.info.server_version != SERVER_VERSION:
        connection.close()
        raise PlanwakeError("expected PostgreSQL 18.7 for both fixtures")
    return connection


def fixture_identity(seed: int, variant: str) -> str:
    return f"campus-v1/{seed}/{variant}/{LOAN_COUNT}"


def metadata(connection: psycopg.Connection) -> tuple | None:
    if connection.execute("SELECT to_regclass('planwake_meta.fixture')").fetchone()[0] is None:
        return None
    rows = connection.execute(
        "SELECT marker, seed, variant, loan_count, identity FROM planwake_meta.fixture"
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != FIXTURE_MARKER:
        raise PlanwakeError("fixture metadata is missing or invalid")
    return rows[0]


def expected_metadata(seed: int, variant: str) -> tuple:
    return (FIXTURE_MARKER, seed, variant, LOAN_COUNT, fixture_identity(seed, variant))


def provision_role(control: psycopg.Connection, password: str) -> None:
    existing = control.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = %s",
        (READER_ROLE,),
    ).fetchone()
    if existing is None:
        control.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(READER_ROLE),
                sql.Literal(password),
            )
        )
        return
    if existing != (False, False, False, False, False, True):
        raise PlanwakeError("the existing fixture reader has unexpected permissions")
    if control.execute(
        "SELECT 1 FROM pg_auth_members WHERE member = %s::regrole",
        (READER_ROLE,),
    ).fetchone():
        raise PlanwakeError("the fixture reader has unexpected role memberships")
    control.execute(
        sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(READER_ROLE),
            sql.Literal(password),
        )
    )


def setup_case(config: LabConfig, seed: int, case: Case, *, reset: bool = False) -> None:
    with connect_lab(config, LAB_DB, admin=True) as control:
        control.autocommit = True
        control.execute("SET statement_timeout = '30000ms'")
        marker = control.execute("SELECT identity FROM planwake_control.lab").fetchall()
        if marker != [(LAB_MARKER,)]:
            raise PlanwakeError("fixture setup requires the disposable Planwake lab")
        control.execute("SELECT pg_advisory_lock(%s)", (SETUP_LOCK,))
        provision_role(control, config.reader_password)
        for name, variant in (
            (FIXTURE_A, case.baseline_variant),
            (FIXTURE_B, case.candidate_variant),
        ):
            if not control.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (name,),
            ).fetchone():
                control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            seed_fixture(config, name, seed, variant, reset=reset)


def seed_fixture(config: LabConfig, database: str, seed: int, variant: str, *, reset: bool) -> None:
    target = expected_metadata(seed, variant)
    with connect_lab(config, database, admin=True) as connection:
        connection.execute("SET LOCAL statement_timeout = '30000ms'")
        connection.execute("SET LOCAL lock_timeout = '5000ms'")
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (FIXTURE_LOCK,))
        current = metadata(connection)
        if current == target and not reset:
            return
        if (
            current is None
            and connection.execute(
                "SELECT 1 FROM pg_namespace "
                "WHERE left(nspname, 3) <> 'pg_' "
                "AND nspname NOT IN ('public', 'information_schema')"
            ).fetchone()
        ):
            raise PlanwakeError("the unmarked database contains a non-default schema")
        if current is not None:
            connection.execute("DROP SCHEMA campus CASCADE")
            connection.execute("DROP SCHEMA planwake_meta CASCADE")
        connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        seed_tables(connection, seed, variant)
        connection.execute(
            "CREATE SCHEMA planwake_meta;"
            "CREATE TABLE planwake_meta.fixture (marker text, seed integer, variant text,"
            " loan_count integer, identity text)"
        )
        connection.execute(
            "INSERT INTO planwake_meta.fixture VALUES (%s, %s, %s, %s, %s)",
            target,
        )
        connection.execute(
            "GRANT USAGE ON SCHEMA campus, planwake_meta TO planwake_reader;"
            "GRANT SELECT ON ALL TABLES IN SCHEMA campus, planwake_meta TO planwake_reader"
        )


def seed_tables(connection: psycopg.Connection, seed: int, variant: str) -> None:
    connection.execute("""
        CREATE SCHEMA campus;
        CREATE TABLE campus.equipment (id integer PRIMARY KEY, category text NOT NULL);
        CREATE TABLE campus.loans (
            id bigint PRIMARY KEY, equipment_id integer NOT NULL, account_id integer NOT NULL,
            checkout_date date NOT NULL, due_date date NOT NULL, deposit numeric(10, 2),
            is_open boolean NOT NULL, checked_at timestamptz NOT NULL
        );
        CREATE TABLE campus.return_events (
            id bigint PRIMARY KEY, loan_id bigint NOT NULL, event_name text NOT NULL
        );
        INSERT INTO campus.equipment
        SELECT id, (ARRAY['audio','camera','computer','lighting'])[1 + id % 4]
        FROM generate_series(1, 1200) AS id
    """)
    connection.execute(
        """
        INSERT INTO campus.loans
        SELECT id, 1 + (id * 73 + %s) %% 1200,
            CASE WHEN %s AND account_id <> 17 AND id %% 3 = 0 THEN 205 ELSE account_id END,
            DATE '2024-09-01' + (id %% 365), DATE '2024-09-15' + (id %% 365),
            CASE WHEN id %% 11 = 0 THEN NULL ELSE ((id %% 700) * 0.25)::numeric END,
            id %% 5 = 0,
            TIMESTAMPTZ '2024-09-01 10:00:00+00' + (id %% 21000) * INTERVAL '1 minute'
        FROM (
            SELECT id, 1 + (id - 1 + %s) %% 5000 AS account_id
            FROM generate_series(1, %s) AS id
        ) AS source
    """,
        (seed, variant == "skewed", seed, LOAN_COUNT),
    )
    connection.execute("""
        INSERT INTO campus.return_events
        SELECT id * 3, id, 'received' FROM campus.loans WHERE id % 7 = 0
        UNION ALL
        SELECT id * 3 + 1, id, 'inspected' FROM campus.loans WHERE id % 21 = 0;
        CREATE INDEX return_events_loan_id ON campus.return_events (loan_id)
    """)
    if variant != "unindexed":
        connection.execute("CREATE INDEX loans_account_id ON campus.loans (account_id)")
    connection.execute(
        "ANALYZE campus.equipment; ANALYZE campus.loans; ANALYZE campus.return_events"
    )


@contextmanager
def query_session(
    config: LabConfig, database: str, seed: int, variant: str, *, timeout_ms: int = 5000
):
    with connect_lab(config, database) as connection:
        # Take the session lock before PostgreSQL fixes the repeatable-read snapshot.
        connection.autocommit = True
        connection.execute("SET lock_timeout = '2000ms'")
        connection.execute("SELECT pg_advisory_lock_shared(%s)", (FIXTURE_LOCK,))
        connection.autocommit = False
        connection.read_only = True
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        connection.execute("SELECT set_config('statement_timeout', %s, true)", (str(timeout_ms),))
        connection.execute(
            "SET LOCAL lock_timeout = '2000ms'; SET LOCAL search_path = pg_catalog, campus;"
            " SET LOCAL TimeZone = 'UTC'; SET LOCAL jit = off;"
            " SET LOCAL max_parallel_workers_per_gather = 0;"
            " SET LOCAL work_mem = '4MB'; SET LOCAL random_page_cost = 4;"
            " SET LOCAL effective_cache_size = '256MB'"
        )
        credentials = connection.execute("""
            SELECT current_database(), session_user, current_setting('transaction_read_only'),
                   rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,
                   EXISTS (SELECT 1 FROM pg_auth_members WHERE member = reader.oid)
            FROM pg_roles AS reader WHERE reader.rolname = session_user
        """).fetchone()
        if credentials != (database, READER_ROLE, "on", False, False, False, False, False, False):
            raise PlanwakeError("unexpected fixture database, query role or access")
        if metadata(connection) != expected_metadata(seed, variant):
            raise PlanwakeError(f"{database} has the wrong seed or variant. Run planwake setup")
        yield connection


def read_settings(connection: psycopg.Connection) -> dict[str, str]:
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT name, setting, unit FROM pg_settings WHERE name = ANY(%s) ORDER BY name",
            (list(SESSION_SETTINGS),),
        )
        return {row["name"]: f"{row['setting']}{row['unit'] or ''}" for row in cursor}
