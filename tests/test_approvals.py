import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from planwake import approvals
from planwake.approvals import approve, history, packed, persist, read_json
from planwake.cli import main
from planwake.errors import PlanwakeError
from planwake.snapshot import capture

CONTEXT = dict(server="18.7", cohort="one-key", settings="ci", schema="v1", statistics="analyzed")


def fixture(tmp: Path, operator="Index Scan", **context):
    src = tmp / "plan.raw"
    src.write_text(
        json.dumps(
            [
                {
                    "Plan": {
                        "Node Type": operator,
                        "Relation Name": "orders",
                        "Schema": "sales",
                        "Alias": "o",
                        "Plan Rows": 1,
                        "Total Cost": 8,
                    }
                }
            ]
        )
    )
    sql = tmp / "case.sql"
    sql.write_text("select id from sales.orders where id = $1")
    return capture(src, sql, **(CONTEXT | context))


def test_compare_approve_revert_and_non_destructive_outputs(tmp_path, capsys):
    before = fixture(tmp_path)
    after = fixture(tmp_path, "Seq Scan", schema="v2")
    store = tmp_path / "store.json"
    a = approve(store, before, "none", "review-a")
    cap = tmp_path / "after.snap"
    persist(cap, after)
    report = tmp_path / "decision"
    args = [
        "gate",
        "--store",
        str(store),
        "--snapshot",
        str(cap),
        "--expect",
        a,
        "--policy",
        "new-sequential-scan",
        "--output",
        str(report),
        "--summary",
    ]
    assert main(args) == 1
    assert "policy-failed" in capsys.readouterr().out
    event = json.loads(report.read_bytes())
    assert event["approval"] == a and len(event["comparison"]["new_sequential_scans"]) == 1
    saved = report.read_bytes()
    assert main(args) == 2 and report.read_bytes() == saved
    b = approve(store, after, a, "review-b")
    assert main([*args[:-3], "--output", str(tmp_path / "no-report")]) == 2
    assert not (tmp_path / "no-report").exists()
    assert approve(store, before, b, "revert") not in (a, b)
    assert len(history(store)) == 3
    obj = json.loads(store.read_bytes())
    obj["revisions"][0]["reason"] = "changed"
    store.write_text(json.dumps(obj))
    assert main(["history", "--store", str(store)]) == 2


def test_two_reviewers_only_one_can_advance(tmp_path):
    a = fixture(tmp_path)
    b = fixture(tmp_path, "Seq Scan")
    store = tmp_path / "baseline.json"
    pin = approve(store, a, "none", "first")

    def reviewer(i):
        try:
            return approve(store, b, pin, f"change-{i}")
        except PlanwakeError:
            return None

    with ThreadPoolExecutor(8) as pool:
        assert len(list(filter(None, pool.map(reviewer, range(16))))) == 1
    assert len(history(store)) == 2


def test_atomic_failure_preserves_approved_head(tmp_path, monkeypatch):
    a = fixture(tmp_path)
    b = fixture(tmp_path, "Seq Scan")
    store = tmp_path / "baseline.json"
    pin = approve(store, a, "none", "initial")

    def fail(*_args):
        raise OSError("injected write interruption")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PlanwakeError):
        approve(store, b, pin, "change")
    assert history(store)[-1]["id"] == pin


@pytest.mark.parametrize(
    "bad", [b"null", b'{"version":1,"version":1}', b"[]", b'{"version":false,"revisions":[]}']
)
def test_damaged_store_is_never_reinitialized(tmp_path, bad):
    store = tmp_path / "baseline.json"
    store.write_bytes(bad)
    with pytest.raises(PlanwakeError):
        approve(store, fixture(tmp_path), "none", "initial")
    assert store.read_bytes() == bad


def test_bounds_and_invalid_scope(tmp_path, monkeypatch):
    store = tmp_path / "baseline.json"
    pin = approve(store, fixture(tmp_path), "none", "first")
    with pytest.raises(PlanwakeError, match="separate history"):
        approve(store, fixture(tmp_path, cohort="other"), pin, "second")
    monkeypatch.setattr(approvals, "MAX_REVISIONS", 1)
    with pytest.raises(PlanwakeError, match="revision limit"):
        approve(store, fixture(tmp_path, "Seq Scan"), pin, "second")
    with pytest.raises(PlanwakeError):
        read_json(store, 2)
    link = tmp_path / "link"
    link.symlink_to(store)
    with pytest.raises(PlanwakeError):
        history(link)
    with pytest.raises(PlanwakeError):
        persist(store, {"test": "a"}, limit=2)
    assert read_json(store, 100000)["revisions"][-1]["id"] == pin


def test_process_termination_before_replace_keeps_old_history(tmp_path):
    store = tmp_path / "baseline.json"
    pin = approve(store, fixture(tmp_path), "none", "first")
    snap = tmp_path / "next.json"
    snap.write_bytes(packed(fixture(tmp_path, "Seq Scan")))
    script = """import os,signal,sys
from pathlib import Path
from planwake.approvals import approve,read_json
os.replace=lambda *_: os.kill(os.getpid(),signal.SIGKILL)
approve(Path(sys.argv[1]),read_json(Path(sys.argv[2]),100000),sys.argv[3],'next')"""
    result = subprocess.run([sys.executable, "-c", script, str(store), str(snap), pin], check=False)
    assert result.returncode == -9
    assert history(store)[-1]["id"] == pin
    assert approve(store, read_json(snap, 100000), pin, "retry") != pin


@pytest.mark.parametrize("kind", ["ModifyTable", "LockRows"])
def test_incompatible_plan_families_refused_in_capture_and_store(tmp_path, kind):
    with pytest.raises(PlanwakeError, match="operator"):
        fixture(tmp_path, kind)
    snap = fixture(tmp_path)
    snap["nodes"][0]["operator"] = kind
    with pytest.raises(PlanwakeError, match="operator"):
        approve(tmp_path / "store", snap, "none", "initial")


def test_action_paths_stay_in_workspace(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "a").write_text("input")
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws / "external").symlink_to(outside, target_is_directory=True)
    script = Path(__file__).resolve().parents[1] / "scripts/check-action-paths.py"
    env = os.environ | {
        "GITHUB_WORKSPACE": str(ws),
        "PW_SNAPSHOT": "a",
        "PW_STORE": "a",
        "PW_OUT": "out.json",
    }
    for path, expected in [
        ("out.json", 0),
        ("external/out", 2),
        ("../outside/out", 2),
        (str(outside / "out"), 2),
    ]:
        result = subprocess.run(
            [sys.executable, str(script)], env=env | {"PW_OUT": path}, check=False
        )
        assert result.returncode == expected
