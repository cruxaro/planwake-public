import argparse
import sys
from pathlib import Path

import psycopg

from planwake.benchmark import BenchmarkOptions
from planwake.errors import PlanwakeError
from planwake.experiment import Comparison, run_comparison
from planwake.lab import LabConfig, config_from_env, setup_case, write_env
from planwake.report import LABELS, write_demo_index, write_report
from planwake.workload import DEFAULT_WORKLOAD, Workload, load_workload

DEMO_CASES = ("target-loans", "index-removal", "duplicate-return")


def workload_option(command: argparse.ArgumentParser) -> None:
    command.add_argument("--workload", type=Path, default=DEFAULT_WORKLOAD)


def environment_option(command: argparse.ArgumentParser) -> None:
    command.add_argument("--env-file", type=Path, default=Path(".env"))


def benchmark_options(command: argparse.ArgumentParser) -> None:
    command.add_argument("--warmups", type=int, default=5)
    command.add_argument("--pairs", type=int, default=20)
    command.add_argument("--timeout-ms", type=int, default=5000)
    command.add_argument("--ratio", type=float, default=1.20)
    command.add_argument("--delta-ms", type=float, default=2.0)
    command.add_argument("--slower-fraction", type=float, default=0.75)
    command.add_argument("--machine", help="short label for the measurement machine")


def options_from_args(args: argparse.Namespace) -> BenchmarkOptions:
    if args.machine is not None and (not args.machine.strip() or len(args.machine) > 80):
        raise PlanwakeError("machine label must be between 1 and 80 characters")
    return BenchmarkOptions(
        args.warmups,
        args.pairs,
        args.ratio,
        args.delta_ms,
        args.slower_fraction,
        args.timeout_ms,
    )


def describe(run: Comparison, output: Path) -> None:
    correctness = LABELS[run.correctness.status] if run.correctness else "Results unavailable"
    timing = LABELS[run.timing.status] if run.timing else "Timing unavailable"
    print(f"{run.case.name} | {correctness} | {timing} | {output / 'report.html'}")
    if run.error:
        print(f"planwake: {run.error}", file=sys.stderr)


def demo(args: argparse.Namespace, workload: Workload, options: BenchmarkOptions) -> int:
    config = config_from_env(args.env_file, setup=True)
    reader = LabConfig(config.port, config.reader_password)
    rows = []
    exit_code = 0
    cases = tuple(workload.case(name) for name in DEMO_CASES)
    for case in cases:
        setup_case(config, workload.seed, case)
        run = run_comparison(workload, case, reader, options, machine=args.machine)
        output = args.output / case.name
        write_report(run, output, enforce_performance=False)
        describe(run, output)
        expected_result = "row-mismatch" if case.negative else "equal"
        correct_outcome = run.correctness and run.correctness.status == expected_result
        index_change_missing = case.name == "index-removal" and (
            not run.plans or not run.plans.changed
        )
        if run.error:
            exit_code = 2
        elif not correct_outcome or index_change_missing:
            exit_code = max(exit_code, 1)
        rows.append(
            {
                "case": case.name,
                "description": case.description,
                "correctness": (
                    LABELS[run.correctness.status] if run.correctness else "Unavailable"
                ),
                "timing": LABELS[run.timing.status] if run.timing else "Unavailable",
                "error": LABELS[run.error_status] if run.error_status else None,
                "plan": (
                    "Unavailable"
                    if run.plans is None
                    else "Plan changed"
                    if run.plans.changed
                    else "Same plan shape"
                ),
            }
        )
    write_demo_index(args.output, rows)
    print(f"Demo index | {args.output / 'index.html'}")
    return exit_code


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="planwake", description="Compare PostgreSQL lab runs")
    commands = parser.add_subparsers(dest="command", required=True)
    from planwake.offline import register

    register(commands)
    check = commands.add_parser("check", help="validate a reviewed workload without PostgreSQL")
    workload_option(check)
    env = commands.add_parser("init-env", help="create private local fixture credentials")
    environment_option(env)
    setup = commands.add_parser("setup", help="seed the two disposable fixture databases")
    workload_option(setup)
    environment_option(setup)
    setup.add_argument("--case", default="target-loans")
    setup.add_argument("--reset", action="store_true", help="rebuild the Planwake fixtures")

    compare = commands.add_parser("compare", help="compare results, plans and query timings")
    workload_option(compare)
    environment_option(compare)
    benchmark_options(compare)
    compare.add_argument("--case", default="target-loans")
    compare.add_argument("--output", type=Path)
    compare.add_argument("--enforce-performance", action="store_true")
    showcase = commands.add_parser("demo", help="run three fixture comparisons and write an index")
    workload_option(showcase)
    environment_option(showcase)
    benchmark_options(showcase)
    showcase.add_argument("--output", type=Path, default=Path(".planwake/demo"))
    return parser


def dispatch(args: argparse.Namespace) -> int:
    from planwake.offline import COMMANDS, execute

    if args.command in COMMANDS:
        return execute(args)
    if args.command == "init-env":
        write_env(args.env_file)
        print(f"Created {args.env_file}")
        return 0

    workload = load_workload(args.workload)
    if args.command == "check":
        print(f"{workload.name} | {len(workload.cases)} cases | {workload.fingerprint[:12]}")
        return 0

    if args.command == "demo":
        return demo(args, workload, options_from_args(args))

    case = workload.case(args.case)
    if args.command == "setup":
        config = config_from_env(args.env_file, setup=True)
        setup_case(config, workload.seed, case, reset=args.reset)
        variants = f"{case.baseline_variant} / {case.candidate_variant}"
        print(f"{case.name} | {variants} | seed {workload.seed}")
        return 0

    config = config_from_env(args.env_file)
    trial = run_comparison(workload, case, config, options_from_args(args), machine=args.machine)
    output = args.output or Path(".planwake/runs") / case.name
    write_report(trial, output, enforce_performance=args.enforce_performance)
    describe(trial, output)
    return trial.exit_code(enforce_performance=args.enforce_performance)


def main(argv: list[str] | None = None) -> int:
    args = create_parser().parse_args(argv)
    try:
        return dispatch(args)
    except PlanwakeError as exc:
        print(f"planwake: {exc}", file=sys.stderr)
    except psycopg.Error as exc:
        print(
            f"planwake: PostgreSQL operation failed ({exc.sqlstate or 'no SQLSTATE'})",
            file=sys.stderr,
        )
    return 2
