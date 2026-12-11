from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from planwake.errors import PlanwakeError
from planwake.lab import FIXTURE_A, FIXTURE_B, LabConfig, query_session, setup_case
from planwake.results import (
    Column,
    Result,
    canonical_value,
    compare_results,
    read_result,
)
from planwake.workload import Workload


def test_schema_and_typed_values() -> None:
    assert canonical_value(1700, Decimal("3.100")) == canonical_value(1700, Decimal("3.1"))
    assert canonical_value(1700, Decimal("1.1234567890123456789012345678901")) != (
        canonical_value(1700, Decimal("1.1234567890123456789012345678902"))
    )
    assert canonical_value(16, True) != canonical_value(23, 1)
    assert canonical_value(25, None) != canonical_value(25, "")
    offset = timezone(timedelta(hours=-6))
    assert canonical_value(1184, datetime(2024, 1, 1, tzinfo=offset))[1].endswith("06:00:00+00:00")
    for oid, value in [(701, 0.5), (1700, Decimal("NaN")), (25, 1)]:
        with pytest.raises(PlanwakeError):
            canonical_value(oid, value)
    left = Result((Column("a", 23, "integer"),), Counter(), 0)
    right = Result((Column("a", 20, "bigint"),), Counter(), 0)
    assert compare_results(left, right).status == "schema-mismatch"


@pytest.mark.postgres
def test_oracle_accepts_reorder_and_finds_duplicate(
    campus: Workload, lab_config: LabConfig
) -> None:
    case = campus.case("duplicate-return")
    setup_case(lab_config, campus.seed, case)
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        baseline = read_result(connection, case.baseline_sql + " ORDER BY l.id ASC", case.params)
        reverse = read_result(connection, case.baseline_sql + " ORDER BY l.id DESC", case.params)
    with query_session(lab_config, FIXTURE_B, campus.seed, "standard") as connection:
        candidate = read_result(connection, case.candidate_sql, case.params)
    assert compare_results(baseline, reverse).status == "equal"
    assert baseline.rows.keys() == candidate.rows.keys()
    check = compare_results(baseline, candidate)
    assert check.status == "row-mismatch"
    assert check.different_rows > 0
    assert all(x.baseline_count == 1 and x.candidate_count == 2 for x in check.differences)


@pytest.mark.postgres
def test_oracle_bounds_and_rejects_unsupported_types(
    campus: Workload, lab_config: LabConfig
) -> None:
    setup_case(lab_config, campus.seed, campus.case("target-loans"))
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        with pytest.raises(PlanwakeError, match="row comparison limit"):
            read_result(connection, "SELECT id FROM loans", ())
        with pytest.raises(PlanwakeError, match="unsupported PostgreSQL result type"):
            read_result(connection, "SELECT 1::double precision AS x", ())


@pytest.mark.postgres
def test_wide_null_projections_are_bounded(campus: Workload, lab_config: LabConfig) -> None:
    setup_case(lab_config, campus.seed, campus.case("target-loans"))
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        nulls = ["NULL::text"] * 129
        with pytest.raises(PlanwakeError, match="column limit"):
            read_result(connection, "SELECT " + ", ".join(nulls), ())
        with pytest.raises(PlanwakeError, match="cell limit"):
            read_result(
                connection,
                "SELECT " + ", ".join(nulls[:100]) + " FROM generate_series(1, 1601)",
                (),
            )
