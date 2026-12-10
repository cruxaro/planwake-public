import stat
from pathlib import Path

import psycopg
import pytest

from planwake.errors import PlanwakeError
from planwake.lab import (
    FIXTURE_A,
    FIXTURE_B,
    LOAN_COUNT,
    LabConfig,
    config_from_env,
    query_session,
    read_settings,
    setup_case,
    write_env,
)
from planwake.workload import Workload


def test_generated_environment_is_private(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    write_env(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    config = config_from_env(path, setup=True)
    assert config.setup_password
    assert config.setup_password != config.reader_password
    assert config.setup_password not in repr(config)
    with pytest.raises(PlanwakeError, match="without replacing"):
        write_env(path)


@pytest.mark.postgres
def test_fixture_queries_and_repeatable_reset(campus: Workload, lab_config: LabConfig) -> None:
    case = campus.case("target-loans")
    setup_case(lab_config, campus.seed, case)
    signatures = []
    for database in (FIXTURE_A, FIXTURE_B):
        with query_session(lab_config, database, campus.seed, "standard") as connection:
            assert read_settings(connection)["search_path"] == "pg_catalog, campus"
            with psycopg.RawCursor(connection) as cursor:
                cursor.execute(case.baseline_sql, case.params)
                signatures.append(sorted(cursor.fetchall()))
    assert signatures[0] and signatures[0] == signatures[1]
    setup_case(lab_config, campus.seed, case, reset=True)
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        with psycopg.RawCursor(connection) as cursor:
            cursor.execute(case.baseline_sql, case.params)
            assert sorted(cursor.fetchall()) == signatures[0]
        assert connection.execute("SELECT count(*) FROM loans").fetchone() == (LOAN_COUNT,)


@pytest.mark.postgres
def test_timeout_rollback_and_fixture_role(campus: Workload, lab_config: LabConfig) -> None:
    setup_case(lab_config, campus.seed, campus.case("target-loans"))
    with (
        pytest.raises(psycopg.errors.QueryCanceled),
        query_session(lab_config, FIXTURE_A, campus.seed, "standard", timeout_ms=30) as connection,
    ):
        connection.execute("SELECT pg_sleep(0.2)")
    with (
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
        query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection,
    ):
        connection.execute("DELETE FROM loans WHERE false")
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        assert connection.execute("SELECT current_setting('transaction_read_only')").fetchone() == (
            "on",
        )
        assert connection.execute(
            "SELECT has_table_privilege(session_user, 'loans', 'DELETE')"
        ).fetchone() == (False,)
        assert connection.execute("SELECT 1").fetchone() == (1,)
    with (
        pytest.raises(PlanwakeError, match="wrong seed or variant"),
        query_session(lab_config, FIXTURE_A, campus.seed + 1, "standard"),
    ):
        pytest.fail("unexpected fixture accepted")


@pytest.mark.postgres
def test_query_session_rejects_new_role_membership(campus: Workload, lab_config: LabConfig) -> None:
    from planwake.lab import LAB_DB, connect_lab

    setup_case(lab_config, campus.seed, campus.case("target-loans"))
    with connect_lab(lab_config, LAB_DB, admin=True) as connection:
        connection.autocommit = True
        connection.execute("GRANT pg_read_all_data TO planwake_reader")
        try:
            with (
                pytest.raises(PlanwakeError, match="unexpected fixture database"),
                query_session(lab_config, FIXTURE_A, campus.seed, "standard"),
            ):
                pytest.fail("a reader with extra privileges was accepted")
        finally:
            connection.execute("REVOKE pg_read_all_data FROM planwake_reader")
