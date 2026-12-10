import pytest

from planwake.benchmark import BenchmarkOptions
from planwake.experiment import run_comparison
from planwake.lab import LabConfig, setup_case
from planwake.workload import Workload


@pytest.mark.postgres
def test_all_release_cases_against_postgresql(campus: Workload, lab_config: LabConfig) -> None:
    assert len(campus.cases) == 10
    options = BenchmarkOptions(warmups=0, pairs=1)
    for case in campus.cases:
        setup_case(lab_config, campus.seed, case)
        run = run_comparison(campus, case, lab_config, options)
        assert not run.error, (case.name, run.error)
        assert run.plans is not None, case.name
        assert run.correctness is not None
        assert run.correctness.baseline_rows > 0, case.name
        assert run.correctness.status == ("row-mismatch" if case.negative else "equal"), case.name
