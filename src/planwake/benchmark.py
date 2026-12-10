import math
from dataclasses import dataclass
from statistics import median
from time import perf_counter_ns

import psycopg

from planwake.errors import PlanwakeError

POLICY_PAIRS = 20


@dataclass(frozen=True)
class BenchmarkOptions:
    warmups: int = 5
    pairs: int = 20
    ratio: float = 1.20
    delta_ms: float = 2.0
    slower_fraction: float = 0.75
    timeout_ms: int = 5000

    def __post_init__(self) -> None:
        if not 0 <= self.warmups <= 30 or not 1 <= self.pairs <= 100:
            raise PlanwakeError("warmups must be 0 to 30 and measured pairs must be 1 to 100")
        if not math.isfinite(self.ratio) or not 1 < self.ratio <= 100:
            raise PlanwakeError("ratio threshold must be above 1 and at most 100")
        if not math.isfinite(self.delta_ms) or not 0 < self.delta_ms <= 60_000:
            raise PlanwakeError("delta threshold must be above 0 and at most 60000 ms")
        if not 0.5 < self.slower_fraction <= 1:
            raise PlanwakeError("slower fraction must be above 0.5 and at most 1")
        if not 1 <= self.timeout_ms <= 60_000:
            raise PlanwakeError("query timeout must be 1 to 60000 ms")


@dataclass(frozen=True)
class Sample:
    pair: int
    side: str
    elapsed_ns: int


@dataclass(frozen=True)
class Timing:
    status: str
    complete_pairs: int
    slower_pairs: int
    baseline_median_ms: float | None
    candidate_median_ms: float | None
    paired_median_ratio: float | None
    paired_median_delta_ms: float | None


@dataclass(frozen=True)
class Query:
    connection: psycopg.Connection
    sql: str
    params: tuple
    expected_rows: int

    def measure(self) -> int:
        with psycopg.RawCursor(self.connection) as cursor:
            start = perf_counter_ns()
            cursor.execute(self.sql, self.params or None)
            count = sum(1 for _ in cursor)
            elapsed_ns = perf_counter_ns() - start
        if count != self.expected_rows:
            raise PlanwakeError("row count changed inside the measured snapshot")
        return elapsed_ns


def schedule(pairs: int):
    for number in range(1, pairs + 1):
        yield number, ("baseline", "candidate") if number % 2 else ("candidate", "baseline")


def measure_pairs(
    baseline: Query, candidate: Query, options: BenchmarkOptions, samples: list[Sample]
) -> None:
    queries = {"baseline": baseline, "candidate": candidate}
    for _, order in schedule(options.warmups):
        for side in order:
            queries[side].measure()
    for number, order in schedule(options.pairs):
        for side in order:
            samples.append(Sample(number, side, queries[side].measure()))


def classify(samples: list[Sample], options: BenchmarkOptions) -> Timing:
    pairs: dict[int, dict[str, int]] = {}
    for sample in samples:
        by_side = pairs.setdefault(sample.pair, {})
        if sample.side in by_side or sample.side not in {"baseline", "candidate"}:
            raise PlanwakeError("invalid measured sample order")
        if sample.elapsed_ns <= 0:
            raise PlanwakeError("monotonic clock did not yield a positive duration")
        by_side[sample.side] = sample.elapsed_ns
    complete = [(pair["baseline"], pair["candidate"]) for pair in pairs.values() if len(pair) == 2]
    if not complete:
        return Timing("inconclusive", 0, 0, None, None, None, None)

    a, b = zip(*complete, strict=True)
    ratios = [right / left for left, right in complete]
    deltas = [(right - left) / 1_000_000 for left, right in complete]
    ratio, delta = median(ratios), median(deltas)
    slower = sum(value > 0 for value in deltas)

    if len(complete) < POLICY_PAIRS:
        status = "inconclusive"
    elif ratio >= options.ratio and delta >= options.delta_ms:
        status = (
            "regression" if slower / len(complete) >= options.slower_fraction else "inconclusive"
        )
    else:
        status = "below-threshold"

    return Timing(
        status, len(complete), slower, median(a) / 1_000_000, median(b) / 1_000_000, ratio, delta
    )
