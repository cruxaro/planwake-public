import os
import subprocess
import sys
from pathlib import Path

import pytest

from planwake.cli import main
from planwake.errors import PlanwakeError
from planwake.workload import DEFAULT_WORKLOAD, load_workload, sql_from_file, validated_sql


@pytest.mark.parametrize(
    "source",
    [
        "SELECT 1; SELECT 2",
        "UPDATE loans SET id = 1",
        "WITH changed AS (DELETE FROM loans RETURNING id) SELECT id FROM changed",
        "SELECT id INTO temporary FROM loans",
        "SELECT id FROM loans FOR UPDATE",
        "SELECT random()",
        "SELECT id FROM loans LIMIT 1",
        "SELECT FROM",
    ],
)
def test_rejects_queries_outside_contract(source: str) -> None:
    with pytest.raises(PlanwakeError):
        validated_sql(source, 0)


def test_validates_nested_select_and_parameter_positions() -> None:
    query = "WITH a AS (SELECT $1::integer AS n) SELECT count(*) FROM a; -- comment"
    assert validated_sql(query, 1).startswith("WITH a AS")
    with pytest.raises(PlanwakeError, match="parameter positions"):
        validated_sql("SELECT $2::integer", 1)


def test_check_uses_real_fixture(capsys: pytest.CaptureFixture[str]) -> None:
    workload = load_workload(DEFAULT_WORKLOAD)
    assert workload.case("target-loans").params == (17,)
    assert main(["check"]) == 0
    assert workload.fingerprint[:12] in capsys.readouterr().out


def test_check_rejects_invalid_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("version=\n")
    assert main(["check", "--workload", str(path)]) == 2
    assert "invalid workload TOML" in capsys.readouterr().err


def test_check_rejects_named_pipe_manifest_without_waiting(tmp_path: Path) -> None:
    path = tmp_path / "workload.toml"
    os.mkfifo(path)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from planwake.cli import main; raise SystemExit(main())",
            "check",
            "--workload",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 2
    assert "must be a regular file" in result.stderr


def test_sql_path_escape_and_symlink(tmp_path: Path) -> None:
    root = tmp_path / "fixtures"
    root.mkdir()
    outside = tmp_path / "query.sql"
    outside.write_text("SELECT 1")
    (root / "link.sql").symlink_to(outside)
    for name in ("../query.sql", str(outside), "link.sql"):
        with pytest.raises(PlanwakeError, match="SQL path"):
            sql_from_file(root, name, 0)
