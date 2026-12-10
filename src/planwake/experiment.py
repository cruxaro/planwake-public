import platform
from contextlib import ExitStack
from dataclasses import dataclass, field

import psycopg

from planwake.benchmark import (
    BenchmarkOptions,
    Query,
    Sample,
    Timing,
    classify,
    measure_pairs,
)
from planwake.errors import PlanwakeError
from planwake.lab import (
    FIXTURE_A,
    FIXTURE_B,
    LabConfig,
    fixture_identity,
    query_session,
    read_settings,
)
from planwake.plans import PlanDiff, align, explain
from planwake.results import ResultCheck, compare_results, read_result
from planwake.workload import Case, Workload


@dataclass
class Comparison:
    workload: Workload
    case: Case
    options: BenchmarkOptions
    machine: str
    settings: dict[str, str] = field(default_factory=dict)
    version: str | None = None
    correctness: ResultCheck | None = None
    samples: list[Sample] = field(default_factory=list)
    timing: Timing | None = None
    plans: PlanDiff | None = None
    error: str | None = None
    error_status: str | None = None

    def exit_code(self, *, enforce_performance: bool) -> int:
        if self.error:
            return 2
        if self.correctness and self.correctness.status != "equal":
            return 1
        if self.correctness is None or self.timing is None:
            return 2
        if enforce_performance:
            if self.timing.status == "regression":
                return 1
            if self.timing.status == "inconclusive":
                return 2
        return 0

    def fixture_identities(self) -> dict[str, str]:
        return {
            "baseline": fixture_identity(self.workload.seed, self.case.baseline_variant),
            "candidate": fixture_identity(self.workload.seed, self.case.candidate_variant),
        }


def run_comparison(
    workload: Workload,
    case: Case,
    config: LabConfig,
    options: BenchmarkOptions,
    *,
    machine: str | None = None,
) -> Comparison:
    trial = Comparison(
        workload, case, options, machine or f"{platform.system()} {platform.machine()}"
    )
    stage = "opening fixtures"
    try:
        with ExitStack() as stack:
            a, b = [
                stack.enter_context(
                    query_session(
                        config, database, workload.seed, variant, timeout_ms=options.timeout_ms
                    )
                )
                for database, variant in (
                    (FIXTURE_A, case.baseline_variant),
                    (FIXTURE_B, case.candidate_variant),
                )
            ]
            trial.settings = read_settings(a)
            if trial.settings != read_settings(b):
                raise PlanwakeError("baseline and candidate have different session settings")
            trial.version = a.execute("SHOW server_version").fetchone()[0]

            stage = "comparing results"
            result_a = read_result(a, case.baseline_sql, case.params)
            result_b = read_result(b, case.candidate_sql, case.params)
            trial.correctness = compare_results(result_a, result_b)

            stage = "collecting timings"
            measure_pairs(
                Query(a, case.baseline_sql, case.params, result_a.total),
                Query(b, case.candidate_sql, case.params, result_b.total),
                options,
                trial.samples,
            )
            trial.timing = classify(trial.samples, options)

            stage = "collecting plan diagnostics"
            trial.plans = align(
                explain(a, case.baseline_sql, case.params),
                explain(b, case.candidate_sql, case.params),
            )
    except PlanwakeError as exc:
        trial.error = f"{stage}: {exc}"
        trial.error_status = (
            "invalid-fixture" if stage == "opening fixtures" else "operational-failure"
        )
    except psycopg.Error as exc:
        trial.error = f"{stage}: PostgreSQL operation failed ({exc.sqlstate or 'no SQLSTATE'})"
        trial.error_status = "operational-failure"
    return trial
