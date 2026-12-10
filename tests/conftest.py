import os
from pathlib import Path

import pytest

from planwake.lab import LabConfig, config_from_env
from planwake.workload import DEFAULT_WORKLOAD, Workload, load_workload


@pytest.fixture(scope="session")
def lab_config() -> LabConfig:
    if os.environ.get("PLANWAKE_TEST_DB") != "1":
        pytest.skip("set PLANWAKE_TEST_DB=1 for disposable PostgreSQL tests")
    return config_from_env(Path(".env"), setup=True)


@pytest.fixture(scope="session")
def campus() -> Workload:
    return load_workload(DEFAULT_WORKLOAD)
