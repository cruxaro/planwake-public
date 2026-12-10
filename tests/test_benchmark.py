import pytest

from planwake.benchmark import BenchmarkOptions, Sample, classify, schedule
from planwake.experiment import run_comparison
from planwake.lab import LabConfig, setup_case
from planwake.workload import Workload


def samples(baseline: int, candidates: list[int]) -> list[Sample]:
    return [
        Sample(pair, side, baseline if side == "baseline" else candidates[pair - 1])
        for pair, order in schedule(len(candidates))
        for side in order
    ]


def test_paired_order_and_policy() -> None:
    assert list(schedule(3)) == [
        (1, ("baseline", "candidate")),
        (2, ("candidate", "baseline")),
        (3, ("baseline", "candidate")),
    ]
    options = BenchmarkOptions()
    assert classify(samples(1_000_000, [3_000_000] * 20), options).status == "regression"
    assert classify(samples(1_000_000, [1_200_000] * 20), options).status == "below-threshold"
    assert classify(samples(1_000_000, [3_000_000] * 13 + [500_000] * 7), options).status == (
        "inconclusive"
    )
    measured = classify(samples(1_000_000, [3_000_000] * 20)[:-1], options)
    assert measured.status == "inconclusive"
    assert measured.complete_pairs == 19


@pytest.mark.postgres
@pytest.mark.parametrize("name", ["target-loans", "index-removal"])
def test_live_experiment_records_raw_pairs(
    campus: Workload, lab_config: LabConfig, name: str
) -> None:
    case = campus.case(name)
    setup_case(lab_config, campus.seed, case)
    result = run_comparison(campus, case, lab_config, BenchmarkOptions(warmups=1, pairs=3))
    assert result.error is None
    assert result.correctness is not None and result.correctness.status == "equal"
    assert result.timing is not None and result.timing.complete_pairs == 3
    assert result.plans is not None and result.plans.changed == (name == "index-removal")
    assert [sample.side for sample in result.samples] == [
        "baseline",
        "candidate",
        "candidate",
        "baseline",
        "baseline",
        "candidate",
    ]
    assert result.exit_code(enforce_performance=False) == 0
    assert result.exit_code(enforce_performance=True) == 2
