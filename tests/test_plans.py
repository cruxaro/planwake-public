import pytest

from planwake.errors import PlanwakeError
from planwake.lab import FIXTURE_A, FIXTURE_B, LabConfig, query_session, setup_case
from planwake.plans import align, explain, fingerprint, normalize_plan
from planwake.workload import Workload


def scan(alias: str, operator: str = "Seq Scan", **fields) -> dict:
    return {"Node Type": operator, "Relation Name": "loans", "Alias": alias, **fields}


def plan(node: dict):
    return normalize_plan([{"Plan": node}])


def test_hash_ignores_rows_timing_and_buffers() -> None:
    a = plan(scan("l", **{"Plan Rows": 5, "Actual Rows": 9.5, "Actual Loops": 2}))
    b = plan(scan("l", **{"Plan Rows": 80, "Shared Read Blocks": 20, "Total Cost": 50.0}))
    assert fingerprint(a) == fingerprint(b)
    assert a.evidence()["actual_rows_per_loop"] == 9.5
    assert a.evidence()["loops"] == 2


def test_self_join_aliases_survive_child_reorder() -> None:
    a = plan({"Node Type": "Nested Loop", "Plans": [scan("a"), scan("b")]})
    b = plan({"Node Type": "Nested Loop", "Plans": [scan("b"), scan("a", "Index Scan")]})
    diff = align(a, b)
    assert diff.changed
    matches = {match.baseline: match for match in diff.matches}
    assert matches["root.1"].candidate == "root.2"
    assert matches["root.1"].changes == ("Node Type", "Position")
    assert matches["root.2"].candidate == "root.1"


def test_ambiguous_repeats_and_unmatched_branch_are_explicit() -> None:
    a = plan({"Node Type": "Append", "Plans": [scan("l"), scan("l"), scan("lost")]})
    b = plan({"Node Type": "Append", "Plans": [scan("l"), scan("l")]})
    diff = align(a, b)
    assert diff.baseline_unmatched == {
        "root": "unmatched",
        "root.1": "ambiguous",
        "root.2": "ambiguous",
        "root.3": "unmatched",
    }
    assert not diff.matches


def test_malformed_plan_rejected() -> None:
    for value in [[], [{"Plan": {"Node Type": "Result", "Actual Rows": -1}}]]:
        with pytest.raises(PlanwakeError):
            normalize_plan(value)


@pytest.mark.postgres
def test_live_parameterized_plan_changes_operator(campus: Workload, lab_config: LabConfig) -> None:
    case = campus.case("index-removal")
    setup_case(lab_config, campus.seed, case)
    with query_session(lab_config, FIXTURE_A, campus.seed, "standard") as connection:
        baseline = explain(connection, case.baseline_sql, case.params)
    with query_session(lab_config, FIXTURE_B, campus.seed, "unindexed") as connection:
        candidate = explain(connection, case.candidate_sql, case.params)
    diff = align(baseline, candidate)
    assert baseline.operator in {"Index Scan", "Bitmap Heap Scan"}
    assert candidate.operator == "Seq Scan"
    assert diff.changed and diff.matches[0].changes[0] == "Node Type"
    assert baseline.actual_rows == candidate.actual_rows
    assert candidate.buffers["Shared Hit Blocks"] > 0
