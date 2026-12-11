import hashlib
import json
import os
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from jinja2 import Environment, PackageLoader, StrictUndefined

from planwake.errors import PlanwakeError
from planwake.experiment import Comparison
from planwake.plans import SHAPE_VERSION

TEMPLATES = Environment(
    loader=PackageLoader("planwake", "templates"), autoescape=True, undefined=StrictUndefined
)
LABELS = {
    "equal": "Results match",
    "schema-mismatch": "Result schema changed",
    "row-mismatch": "Result rows changed",
    "regression": "Regression detected",
    "below-threshold": "Below regression threshold",
    "inconclusive": "Inconclusive timing",
    "invalid-fixture": "Invalid fixture",
    "operational-failure": "Execution failed",
}


def report_data(run: Comparison, *, enforce_performance: bool) -> dict:
    plans = None
    if run.plans is not None:
        diff = run.plans
        plans = {
            "shape_version": SHAPE_VERSION,
            "changed": diff.changed,
            "baseline_fingerprint": diff.baseline_fingerprint,
            "candidate_fingerprint": diff.candidate_fingerprint,
            "baseline_nodes": [node.evidence() for node in diff.baseline_nodes],
            "candidate_nodes": [node.evidence() for node in diff.candidate_nodes],
            "matches": [asdict(match) for match in diff.matches],
            "baseline_unmatched": diff.baseline_unmatched,
            "candidate_unmatched": diff.candidate_unmatched,
        }

    return {
        "version": 1,
        "workload": run.workload.name,
        "workload_fingerprint": run.workload.fingerprint,
        "case": asdict(run.case),
        "provenance": {
            "machine": run.machine,
            "server": run.version,
            "settings": run.settings,
            "seed": run.workload.seed,
            "fixtures": run.fixture_identities(),
            "measurement_regime": (
                "Warmed on a shared host"
                if run.options.warmups
                else "No explicit warmup on a shared host"
            ),
            "baseline_database": "planwake_a",
            "candidate_database": "planwake_b",
        },
        "policy": {**asdict(run.options), "enforce_performance": enforce_performance},
        "exit_code": run.exit_code(enforce_performance=enforce_performance),
        "correctness": asdict(run.correctness) if run.correctness else None,
        "timing": asdict(run.timing) if run.timing else None,
        "samples": [asdict(sample) for sample in run.samples],
        "plans": plans,
        "error": run.error,
        "error_status": run.error_status,
    }


def estimate_review(nodes: list[dict]) -> list[dict]:
    """Largest observed cardinality differences, in rows per execution."""
    ranked = []
    for node in nodes:
        if not node["loops"] or node["actual_rows_per_loop"] is None:
            continue
        estimate = node["estimated_rows"]
        if estimate is None:
            continue
        actual = node["actual_rows_per_loop"]
        gap = Decimal(str(actual)) - Decimal(str(estimate))
        if gap:
            ranked.append((abs(gap), {**node, "direction": "Low" if gap > 0 else "High"}))
    ranked.sort(key=lambda entry: entry[0], reverse=True)
    return [item for _, item in ranked[:3]]


def atomic_text(path: Path, content: str) -> None:
    pending = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=".planwake-",
            delete=False,
        ) as stream:
            pending = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    except OSError as exc:
        raise PlanwakeError(f"could not write {path.name}") from exc
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def write_report(run: Comparison, directory: Path, *, enforce_performance: bool) -> None:
    context = report_data(run, enforce_performance=enforce_performance)
    content = json.dumps(context, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    evidence = f"evidence/{digest}.json"
    plans = context["plans"]
    matches = plans["matches"] if plans else []
    html = TEMPLATES.get_template("comparison.html.j2").render(
        report=context,
        labels=LABELS,
        evidence=evidence,
        digest=digest,
        reviews=(
            {side: estimate_review(plans[f"{side}_nodes"]) for side in ("baseline", "candidate")}
            if plans
            else {}
        ),
        matches_a={match["baseline"]: match for match in matches},
        matches_b={match["candidate"]: match for match in matches},
    )
    # Published HTML keeps its own evidence even if another writer updates the legacy alias.
    atomic_text(directory / evidence, content)
    atomic_text(directory / "comparison.json", content)
    atomic_text(directory / "report.html", html)


def write_demo_index(directory: Path, rows: list[dict]) -> None:
    atomic_text(directory / "index.html", TEMPLATES.get_template("demo.html.j2").render(rows=rows))
