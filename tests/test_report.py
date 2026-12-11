import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

import pytest

from planwake.benchmark import BenchmarkOptions, Sample
from planwake.cli import main
from planwake.experiment import Comparison
from planwake.lab import LabConfig, setup_case
from planwake.plans import align, normalize_plan
from planwake.report import atomic_text, write_report
from planwake.results import ResultCheck
from planwake.workload import Workload


class ReportLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "id" in attributes:
            self.ids.add(attributes["id"])
        if tag == "a":
            self.links.append(attributes["href"])


def evidence_for(html: str, directory: Path) -> dict:
    links = ReportLinks()
    links.feed(html)
    assert all(href[1:] in links.ids for href in links.links if href.startswith("#"))
    [href] = [link for link in links.links if link.startswith("evidence/")]
    body = (directory / href).read_bytes()
    digest = hashlib.sha256(body).hexdigest()
    assert href == f"evidence/{digest}.json" and digest in html
    return json.loads(body)


def test_lab_evidence_survives_replaced_and_concurrent_reports(campus, tmp_path):
    def publish(name):
        run = Comparison(campus, campus.case("target-loans"), BenchmarkOptions(), name)
        write_report(run, tmp_path, enforce_performance=False)

    publish("original")
    old_html = (tmp_path / "report.html").read_text()
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(publish, ["second", "third", "fourth"]))
    assert evidence_for(old_html, tmp_path)["provenance"]["machine"] == "original"
    current = evidence_for((tmp_path / "report.html").read_text(), tmp_path)
    assert current["provenance"]["machine"] in {"second", "third", "fourth"}
    assert json.loads((tmp_path / "comparison.json").read_text())["version"] == 1


def test_interrupted_publish_keeps_previous_html_and_evidence(campus, tmp_path, monkeypatch):
    run = Comparison(campus, campus.case("target-loans"), BenchmarkOptions(), "before")
    write_report(run, tmp_path, enforce_performance=False)

    def interrupt(path, content):
        if path.name == "report.html":
            raise OSError("interrupted publication")
        atomic_text(path, content)

    monkeypatch.setattr("planwake.report.atomic_text", interrupt)
    run.machine = "after"
    with pytest.raises(OSError, match="interrupted"):
        write_report(run, tmp_path, enforce_performance=False)
    assert (
        json.loads((tmp_path / "comparison.json").read_text())["provenance"]["machine"] == "after"
    )
    assert (
        evidence_for((tmp_path / "report.html").read_text(), tmp_path)["provenance"]["machine"]
        == "before"
    )


def test_estimate_review_distinguishes_rounded_zero_and_unused_nodes(campus, tmp_path):
    root = normalize_plan(
        [
            {
                "Plan": {
                    "Node Type": "Nested Loop",
                    "Plan Rows": 2,
                    "Actual Rows": 2,
                    "Actual Loops": 1,
                    "Temp Written Blocks": 12,
                    "Plans": [
                        {
                            "Node Type": "Index Scan",
                            "Plan Rows": 20,
                            "Actual Rows": 0,
                            "Actual Loops": 8,
                            "Temp Written Blocks": 12,
                        },
                        {
                            "Node Type": "Materialize",
                            "Plan Rows": 1000,
                            "Actual Rows": 0,
                            "Actual Loops": 0,
                        },
                        {"Node Type": "Result", "Plan Rows": 5},
                    ],
                }
            }
        ]
    )
    run = Comparison(campus, campus.case("target-loans"), BenchmarkOptions(), "synthetic")
    run.plans = align(root, root)
    write_report(run, tmp_path, enforce_performance=False)
    html = (tmp_path / "report.html").read_text()
    assert "High estimate · 20 estimated, 0 observed per loop · 8 loops" in html
    assert "Unexecuted" in html
    assert "Read unavailable · Written 12" in html
    assert "High estimate · 1000" not in html and "High estimate · 5" not in html
    evidence = evidence_for(html, tmp_path)
    assert evidence["plans"]["baseline_nodes"][2]["loops"] == 0


def test_static_render_is_stable_and_escapes_labels(campus: Workload, tmp_path: Path) -> None:
    run = Comparison(
        campus, campus.case("target-loans"), BenchmarkOptions(), "<script>ignored</script>"
    )
    run.error = "<img src=x onerror=ignored>"
    run.error_status = "operational-failure"
    write_report(run, tmp_path, enforce_performance=False)
    before = (tmp_path / "report.html").read_bytes()
    assert b"&lt;script&gt;ignored&lt;/script&gt;" in before
    assert b"&lt;img" in before and b"<script>" not in before
    assert not (tmp_path / ".planwake-").exists()
    write_report(run, tmp_path, enforce_performance=False)
    assert (tmp_path / "report.html").read_bytes() == before
    assert json.loads((tmp_path / "comparison.json").read_text())["exit_code"] == 2


def test_failed_timing_preserves_result_mismatch_and_partial_sample(
    campus: Workload, tmp_path: Path
) -> None:
    run = Comparison(campus, campus.case("duplicate-return"), BenchmarkOptions(), "test")
    run.correctness = ResultCheck("row-mismatch", (), (), 14, 19, 5, ())
    run.samples = [Sample(1, "baseline", 1_234_567)]
    run.error = "collecting timings: PostgreSQL operation failed (57014)"
    run.error_status = "operational-failure"

    write_report(run, tmp_path, enforce_performance=False)

    report = json.loads((tmp_path / "comparison.json").read_text())
    assert report["exit_code"] == 2
    assert report["correctness"]["status"] == "row-mismatch"
    assert report["samples"] == [{"pair": 1, "side": "baseline", "elapsed_ns": 1_234_567}]
    html = (tmp_path / "report.html").read_text()
    assert "Execution failed" in html and "1234567" in html


@pytest.mark.postgres
def test_demo_writes_reports_with_expected_result_decisions(
    campus: Workload, lab_config: LabConfig, tmp_path: Path
) -> None:
    assert main(["demo", "--pairs", "3", "--warmups", "1", "--output", str(tmp_path)]) == 0
    assert (tmp_path / "index.html").is_file()
    for name, status, changed, exit_code in [
        ("target-loans", "equal", False, 0),
        ("index-removal", "equal", True, 0),
        ("duplicate-return", "row-mismatch", True, 1),
    ]:
        folder = tmp_path / name
        result = json.loads((folder / "comparison.json").read_text())
        assert result["version"] == 1
        assert result["correctness"]["status"] == status
        assert result["plans"]["changed"] is changed
        assert result["exit_code"] == exit_code
        assert len(result["samples"]) == 6
        assert lab_config.reader_password not in (folder / "report.html").read_text()
        assert lab_config.setup_password not in (folder / "comparison.json").read_text()
    assert len(campus.cases) >= 3


@pytest.mark.postgres
def test_compare_gate_and_invalid_fixture_have_distinct_codes(
    campus: Workload, lab_config: LabConfig, tmp_path: Path
) -> None:
    setup_case(lab_config, campus.seed, campus.case("target-loans"))
    arguments = ["compare", "--pairs", "2", "--warmups", "0", "--output", str(tmp_path)]
    assert main([*arguments, "--enforce-performance"]) == 2
    first = json.loads((tmp_path / "comparison.json").read_text())
    assert first["timing"]["status"] == "inconclusive" and first["error"] is None
    assert main([*arguments, "--case", "index-removal"]) == 2
    second = json.loads((tmp_path / "comparison.json").read_text())
    assert second["error_status"] == "invalid-fixture" and second["samples"] == []
