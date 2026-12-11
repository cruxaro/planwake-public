import copy
import json
import os

import pytest

from planwake.errors import PlanwakeError
from planwake.snapshot import MAX_PLAN_BYTES, capture, compare_snapshots, validate_snapshot

CONTEXT = {
    "server": "18.7",
    "cohort": "cohort-a",
    "settings": "lab",
    "schema": "v1",
    "statistics": "fresh",
}


def fixture(tmp_path, node=None, sql="SELECT n FROM campus.loans WHERE n = 11", **context):
    plan_path, sql_path = tmp_path / "plan.json", tmp_path / "query.sql"
    plan_path.write_text(
        json.dumps([{"Plan": node if node is not None else {"Node Type": "Result"}}])
    )
    sql_path.write_text(sql)
    return capture(plan_path, sql_path, **(CONTEXT | context))


def scan(operator, **changes):
    return {
        "Node Type": operator,
        "Relation Name": "loans",
        "Schema": "campus",
        "Alias": "l",
    } | changes


def test_capture_redacts_query_and_plan_expressions(tmp_path):
    node = scan(
        "Index Scan",
        **{
            "Plan Rows": 21,
            "Startup Cost": 0.42,
            "Total Cost": 12.8,
            "Index Cond": "token = 'marker_private'",
            "Sort Key": ["token || 'marker_private'"],
            "Index Name": "index 'marker_private'",
            "Output": ["'marker_private'"],
            "Unknown Field": "marker_private",
        },
    )
    shot = fixture(tmp_path, node, sql="SELECT n FROM campus.loans WHERE secret = 'marker_private'")
    payload = json.dumps(shot)
    assert "marker_private" not in payload
    assert not any(
        k in payload for k in ("SELECT", "Index Cond", "Output", "Sort Key", "Unknown Field")
    )
    n = shot["nodes"][0]
    assert n["index"].startswith("sha256:")
    assert n["metrics"] == {"estimated_rows": 21, "startup_cost": 0.42, "total_cost": 12.8}
    assert validate_snapshot(json.loads(payload)) == shot
    assert len(shot["shape"]) == len(shot["query"]) == 64


def test_query_identity_literals_and_semantics(tmp_path):
    def fingerprint(sql):
        return fixture(tmp_path, sql=sql)["query"]

    a = "SELECT a, b FROM s.t WHERE a = 1 AND b = 'red'"
    assert fingerprint(a) == fingerprint(
        "-- different format\n SeLeCt a,b from s.t where a=55 AND b='blue';"
    )
    assert fingerprint(a) != fingerprint(a.replace("s.t", "other.t"))
    assert fingerprint(a) != fingerprint(a.replace("b =", "a ="))
    assert fingerprint("SELECT $1,$1") != fingerprint("SELECT $1,$2")
    assert fingerprint("SELECT a,b FROM t ORDER BY 1") != fingerprint(
        "SELECT a,b FROM t ORDER BY 2"
    )
    assert fingerprint("SELECT '1'::int") != fingerprint("SELECT '1'::text")
    for source in ("", "SELECT 1; SELECT 2", "UPDATE t SET a = 3", "SELECT 1\x00;bad"):
        with pytest.raises(PlanwakeError):
            fingerprint(source)


def test_match_scan_with_different_schema_versions(tmp_path):
    a = fixture(
        tmp_path,
        scan(
            "Bitmap Heap Scan",
            Plans=[{"Node Type": "Bitmap Index Scan", "Index Name": "by_account"}],
        ),
    )
    b = fixture(tmp_path, scan("Seq Scan"), schema="migration-1", statistics="analyzed")
    result = compare_snapshots(a, b)
    assert result["status"] == "comparable" and result["context_changes"] == [
        "schema",
        "statistics",
    ]
    assert not result["ambiguous_scan_transitions"]
    assert result["new_sequential_scans"] == [
        {
            "alias": "l",
            "relation": "loans",
            "schema": "campus",
            "baseline_path": "root",
            "candidate_path": "root",
            "baseline_operator": "Bitmap Heap Scan",
            "candidate_operator": "Seq Scan",
        }
    ]
    assert not compare_snapshots(b, a)["new_sequential_scans"]


def test_incompatible_context_suppresses_verdicts(tmp_path):
    a = fixture(tmp_path, scan("Index Only Scan"))
    b = fixture(
        tmp_path,
        scan("Seq Scan"),
        sql="SELECT max(amt) FROM sales",
        server="18.8",
        cohort="other",
        settings="other",
    )
    r = compare_snapshots(a, b)
    assert r["status"] == "incomparable"
    assert r["reasons"] == ["query", "server", "cohort", "settings"]
    assert not r["new_sequential_scans"] and not r["ambiguous_scan_transitions"]


@pytest.mark.parametrize("field", ["Schema", "Alias", "Relation Name"])
def test_partial_identity_is_inconclusive(tmp_path, field):
    old, new = scan("Index Scan"), scan("Seq Scan")
    old.pop(field)
    a, b = fixture(tmp_path, old), fixture(tmp_path, new)
    assert compare_snapshots(a, b)["ambiguous_scan_transitions"] == [
        {"candidate_path": "root", "possible_indexed_nodes": 1}
    ]
    new.pop(field)
    r = compare_snapshots(a, fixture(tmp_path, new))
    assert not r["new_sequential_scans"] and r["ambiguous_scan_transitions"]


def test_ambiguous_aliases_and_new_relations(tmp_path):
    old = fixture(
        tmp_path, {"Node Type": "Append", "Plans": [scan("Index Scan"), scan("Index Scan")]}
    )
    ambiguous = fixture(tmp_path, scan("Seq Scan"))
    r = compare_snapshots(old, ambiguous)
    assert (
        not r["new_sequential_scans"]
        and r["ambiguous_scan_transitions"][0]["possible_indexed_nodes"] == 2
    )
    for key in ["Relation Name", "Schema"]:
        new = fixture(tmp_path, scan("Seq Scan", **{key: "unrelated"}))
        r = compare_snapshots(old, new)
        assert not r["new_sequential_scans"] and not r["ambiguous_scan_transitions"]
    # A simple self-join with distinct aliases can still align each scan.
    tree = {
        "Node Type": "Nested Loop",
        "Plans": [scan("Index Scan"), scan("Index Scan", Alias="r")],
    }
    baseline = fixture(tmp_path, tree)
    tree["Plans"] = [scan("Index Scan", Alias="r"), scan("Seq Scan")]
    r = compare_snapshots(baseline, fixture(tmp_path, tree))
    assert r["new_sequential_scans"][0]["baseline_path"] == "root.1"
    assert r["new_sequential_scans"][0]["candidate_path"] == "root.2"


def test_metrics_and_zero_loops(tmp_path):
    bare = {"Node Type": "Sort", "Plans": [scan("Seq Scan")]}
    baseline = fixture(tmp_path, bare)
    measured = {
        "Node Type": "Sort",
        "Actual Loops": 1,
        "Actual Rows": 100,
        "Sort Space Used": 240,
        "Sort Space Type": "Disk",
        "Temp Written Blocks": 8,
        "Plans": [scan("Seq Scan", **{"Plan Rows": 1, "Actual Loops": 100.0, "Actual Rows": 100})],
    }
    actual = fixture(tmp_path, measured)
    assert actual["shape"] == baseline["shape"]
    assert {d["kind"] for d in compare_snapshots(baseline, actual)["diagnostics"]} == {
        "row_estimate_error",
        "repeated_scan",
        "sort_spill",
    }
    measured["Plans"][0].update({"Actual Loops": 0, "Actual Rows": 0, "Plan Rows": 200})
    assert [
        d["kind"] for d in compare_snapshots(baseline, fixture(tmp_path, measured))["diagnostics"]
    ] == ["sort_spill"]
    assert not compare_snapshots(actual, baseline)["diagnostics"]


@pytest.mark.parametrize(
    "bad",
    [
        {"Node Type": ["Seq Scan"]},
        {"Node Type": "Unexpected plaintext"},
        {"Node Type": "Result", "Plans": {}},
        scan("Seq Scan", **{"Total Cost": True}),
        scan("Seq Scan", **{"Actual Rows": 0}),
        scan("Seq Scan", **{"Actual Rows": 1, "Actual Loops": 0}),
        scan("Seq Scan", **{"Actual Rows": 1, "Actual Loops": 2.2}),
        scan("Seq Scan", **{"Plan Rows": -1}),
        scan("Seq Scan", **{"Startup Cost": 5, "Total Cost": 1}),
        scan("Seq Scan", **{"Join Type": []}),
        {"Node Type": "Sort", "Sort Space Type": "Disk", "Sort Space Used": -2},
        scan("Seq Scan", Alias="a" * 64),
    ],
)
def test_capture_rejects_invalid_nodes(tmp_path, bad):
    with pytest.raises(PlanwakeError):
        fixture(tmp_path, bad)


def test_bounds_duplicate_keys_and_regular_files(tmp_path):
    one = tmp_path / "query.sql"
    one.write_text("SELECT 1")
    src = tmp_path / "plan.json"
    for text in [
        '[{"Plan":{"Node Type":"Result","Node Type":"Sort"}}]',
        '[{"Plan":{"Node Type":"Result","other":NaN}}]',
        '[{"Plan":{"Node Type":"Result","other":1e9999}}]',
        " " * (MAX_PLAN_BYTES + 1),
        "[" * 1800 + "]" * 1800,
    ]:
        src.write_text(text)
        with pytest.raises(PlanwakeError):
            capture(src, one, **CONTEXT)
    src.unlink()
    os.mkfifo(src)
    with pytest.raises(PlanwakeError):
        capture(src, one, **CONTEXT)
    src.unlink()
    src.symlink_to(one)
    with pytest.raises(PlanwakeError):
        capture(src, one, **CONTEXT)
    src.unlink()
    with pytest.raises(PlanwakeError):
        fixture(tmp_path, {"Node Type": "Append", "Plans": [{"Node Type": "Result"}] * 512})
    n = {"Node Type": "Result"}
    for _ in range(41):
        n = {"Node Type": "Result", "Plans": [n]}
    with pytest.raises(PlanwakeError):
        fixture(tmp_path, n)
    with pytest.raises(PlanwakeError):
        fixture(tmp_path, sql="SELECT 1" + " " * 65536)


def test_invalid_stored_snapshot(tmp_path):
    original = fixture(
        tmp_path,
        {"Node Type": "Append", "Plans": [{"Node Type": "Result"}, {"Node Type": "Result"}]},
    )
    for path, key, value in [
        ([], "version", True),
        ([], "query", "xyz"),
        ([], "shape", "1" * 64),
        ([], "unchecked", "SELECT secret"),
        (["context"], "server", "18.7 local"),
        (["context"], "cohort", "canary\nSQL"),
        (["nodes", 1], "path", "root.3"),
        (["nodes", 1], "path", "root.1.1"),
        (["nodes", 2], "path", "root"),
        (["nodes", 0], "operator", []),
        (["nodes", 0], "raw", "a"),
        (["nodes", 1], "relation", "bad column name"),
        (["nodes", 0, "metrics"], "total_cost", float("inf")),
        (["nodes", 0, "metrics"], "unsupported", "xyz"),
    ]:
        forgery = copy.deepcopy(original)
        part = forgery
        for k in path:
            part = part[k]
        part[key] = value
        with pytest.raises(PlanwakeError):
            validate_snapshot(forgery)


def test_estimated_cost_is_separate_from_execution_and_shape(tmp_path):
    original = fixture(tmp_path, scan("Seq Scan", **{"Total Cost": 300.0, "Parallel Aware": False}))
    candidate = fixture(
        tmp_path, scan("Seq Scan", **{"Total Cost": 700.0, "Parallel Aware": False})
    )
    r = compare_snapshots(original, candidate)
    assert original["shape"] == candidate["shape"]
    assert r["diagnostics"] == [
        {
            "kind": "estimated_cost_change",
            "path": "root",
            "baseline_total_cost": 300.0,
            "candidate_total_cost": 700.0,
        }
    ]
    parallel = fixture(tmp_path, scan("Seq Scan", **{"Total Cost": 700.0, "Parallel Aware": True}))
    assert parallel["shape"] != candidate["shape"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("SELECT a FROM t LIMIT 1", "SELECT a FROM t LIMIT 2"),
        ("SELECT a FROM t OFFSET '12'", "SELECT a FROM t OFFSET '13'"),
        ("SELECT a::varchar(12) FROM t", "SELECT a::varchar(50) FROM t"),
        ("SELECT DISTINCT ON (1) a,b FROM t", "SELECT DISTINCT ON (2) a,b FROM t"),
        (
            "SELECT count(*) OVER (ROWS 1 PRECEDING) FROM t",
            "SELECT count(*) OVER (ROWS 2 PRECEDING) FROM t",
        ),
    ],
)
def test_query_structural_constants_are_significant(tmp_path, before, after):
    assert fixture(tmp_path, sql=before)["query"] != fixture(tmp_path, sql=after)["query"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * INTO new_table FROM source",
        "WITH moved AS (DELETE FROM source RETURNING id) SELECT * FROM moved",
        "SELECT id FROM source FOR UPDATE",
    ],
)
def test_mutating_or_locking_select_is_rejected(tmp_path, sql):
    with pytest.raises(PlanwakeError):
        fixture(tmp_path, sql=sql)
