import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from pglast import ast, parse_sql
from pglast.parser import ParseError
from pglast.stream import RawStream
from pglast.visitors import Visitor

from planwake.errors import PlanwakeError

DEFAULT_WORKLOAD = Path(__file__).parent / "workloads" / "campus.toml"
VARIANTS = frozenset({"standard", "unindexed", "skewed"})
NAME = re.compile(r"[a-z][a-z0-9-]{0,47}")
MAX_INPUT_BYTES = 65_536
FUNCTIONS = frozenset({"avg", "count", "max", "min", "sum"})


@dataclass(frozen=True)
class Case:
    name: str
    description: str
    baseline_variant: str
    candidate_variant: str
    baseline_sql: str
    candidate_sql: str
    params: tuple[bool | int | str, ...]
    negative: bool


@dataclass(frozen=True)
class Workload:
    name: str
    seed: int
    fingerprint: str
    cases: tuple[Case, ...]

    def case(self, name: str) -> Case:
        for case in self.cases:
            if case.name == name:
                return case
        raise PlanwakeError(f"unknown case {name!r}")


class ReadQuery(Visitor):
    def __init__(self) -> None:
        self.params: set[int] = set()

    def visit_SelectStmt(self, _ancestors, node: ast.SelectStmt) -> None:
        if node.intoClause or node.lockingClause:
            raise PlanwakeError("SELECT INTO and row locks are outside the fixture workload")
        if node.limitCount is not None or node.limitOffset is not None:
            raise PlanwakeError("LIMIT, FETCH and OFFSET are outside the unordered result contract")

    def visit_CommonTableExpr(self, _ancestors, node: ast.CommonTableExpr) -> None:
        if not isinstance(node.ctequery, ast.SelectStmt):
            raise PlanwakeError("data-modifying CTEs are outside the fixture workload")

    def visit_FuncCall(self, _ancestors, node: ast.FuncCall) -> None:
        names = tuple(part.sval for part in node.funcname)
        if not (len(names) == 1 and names[0] in FUNCTIONS):
            raise PlanwakeError(f"function {'.'.join(names)!r} is outside the reviewed SQL subset")

    def visit_ParamRef(self, _ancestors, node: ast.ParamRef) -> None:
        self.params.add(node.number)


def validated_sql(source: str, parameter_count: int) -> str:
    try:
        statements = parse_sql(source)
    except ParseError as exc:
        raise PlanwakeError("invalid PostgreSQL syntax") from exc
    if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
        raise PlanwakeError("expected one SELECT statement")
    query = statements[0].stmt
    inspector = ReadQuery()
    inspector(query)
    if inspector.params != set(range(1, parameter_count + 1)):
        raise PlanwakeError("SQL parameter positions must match the manifest")
    return RawStream()(query)


def read_bounded(path: Path) -> str:
    try:
        if not path.is_file():
            raise PlanwakeError(f"{path.name} must be a regular file")
        with path.open("rb") as source:
            payload = source.read(MAX_INPUT_BYTES + 1)
        if len(payload) > MAX_INPUT_BYTES:
            raise PlanwakeError(f"{path.name} exceeds the fixture input limit")
        return payload.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise PlanwakeError(f"cannot read {path.name} as UTF-8") from exc


def sql_from_file(root: Path, name: str, parameter_count: int) -> tuple[str, str]:
    relative = Path(name)
    if relative.is_absolute() or relative.suffix != ".sql":
        raise PlanwakeError("SQL paths must be relative .sql files")
    try:
        source = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise PlanwakeError(f"cannot resolve SQL path {name!r}") from exc
    if not source.is_relative_to(root) or not source.is_file():
        raise PlanwakeError("SQL path must stay in the workload directory")
    raw = read_bounded(source)
    return validated_sql(raw, parameter_count), raw


def required_text(record: dict, key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PlanwakeError(f"{key} must be non-empty text")
    return value


def parse_case(root: Path, record: dict) -> tuple[Case, list[str]]:
    keys = {
        "name",
        "description",
        "baseline_variant",
        "candidate_variant",
        "baseline_sql",
        "candidate_sql",
        "params",
        "negative",
    }
    if not isinstance(record, dict) or record.keys() - keys:
        raise PlanwakeError("invalid workload case fields")
    name = required_text(record, "name")
    if not NAME.fullmatch(name):
        raise PlanwakeError("case names must use lowercase ASCII letters, numbers and hyphens")

    baseline = required_text(record, "baseline_variant")
    candidate = required_text(record, "candidate_variant")
    if baseline not in VARIANTS or candidate not in VARIANTS:
        raise PlanwakeError("unknown fixture variant")
    params = record.get("params", [])
    if not isinstance(params, list) or len(params) > 16:
        raise PlanwakeError("case params must be an array with at most 16 entries")
    for value in params:
        if type(value) not in (bool, str, int):
            raise PlanwakeError("fixture parameters support booleans, strings and integers")
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise PlanwakeError("integer parameter is outside the PostgreSQL bigint range")

    negative = record.get("negative", False)
    if type(negative) is not bool:
        raise PlanwakeError("negative must be boolean")
    sql_a, raw_a = sql_from_file(root, required_text(record, "baseline_sql"), len(params))
    sql_b, raw_b = sql_from_file(root, required_text(record, "candidate_sql"), len(params))
    if baseline != candidate and sql_a != sql_b:
        raise PlanwakeError("a case may change either the fixture variant or SQL")
    case = Case(
        name,
        required_text(record, "description"),
        baseline,
        candidate,
        sql_a,
        sql_b,
        tuple(params),
        negative,
    )
    return case, [raw_a, raw_b]


def load_workload(path: Path) -> Workload:
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise PlanwakeError("cannot resolve workload manifest") from exc
    raw = read_bounded(path)
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise PlanwakeError(f"invalid workload TOML: {exc}") from exc
    if data.keys() != {"version", "name", "seed", "cases"}:
        raise PlanwakeError("manifest must declare version, name, seed and cases")
    if type(data["version"]) is not int or data["version"] != 1:
        raise PlanwakeError("unsupported workload version")
    seed = data["seed"]
    if type(seed) is not int or not 0 <= seed <= 1_000_000:
        raise PlanwakeError("seed must be an integer between 0 and 1000000")
    records = data["cases"]
    if not isinstance(records, list) or not 1 <= len(records) <= 32:
        raise PlanwakeError("manifest must contain between 1 and 32 cases")

    parts = [raw]
    cases = []
    names = set()
    for record in records:
        case, sources = parse_case(path.parent, record)
        if case.name in names:
            raise PlanwakeError(f"duplicate case {case.name!r}")
        names.add(case.name)
        cases.append(case)
        parts.extend(sources)
    digest = hashlib.sha256()
    for part in parts:
        payload = part.encode()
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return Workload(required_text(data, "name"), seed, digest.hexdigest(), tuple(cases))
