import json
import os
from dataclasses import asdict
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


def atomic_text(path: Path, content: str) -> None:
    pending = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".planwake-", delete=False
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
    atomic_text(
        directory / "comparison.json",
        json.dumps(context, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
    )
    matches = context["plans"]["matches"] if context["plans"] else []
    atomic_text(
        directory / "report.html",
        TEMPLATES.get_template("comparison.html.j2").render(
            report=context,
            labels=LABELS,
            matches_a={match["baseline"]: match for match in matches},
            matches_b={match["candidate"]: match for match in matches},
        ),
    )


def write_demo_index(directory: Path, rows: list[dict]) -> None:
    atomic_text(directory / "index.html", TEMPLATES.get_template("demo.html.j2").render(rows=rows))
