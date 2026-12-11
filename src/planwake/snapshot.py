"""Bounded offline capture and comparison of PostgreSQL plans."""

import hashlib
import json
import math
import os
import re
import stat
from collections import Counter
from pathlib import Path

from pglast import parser

from planwake.errors import PlanwakeError
from planwake.plans import MAX_DEPTH, MAX_NODES
from planwake.workload import MAX_INPUT_BYTES

MAX_PLAN_BYTES = 2 * 1024 * 1024
DIGEST = re.compile(r"[a-f0-9]{64}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
VERSION = re.compile(r"[1-9][0-9]{0,2}(?:\.(?:0|[1-9][0-9]{0,2})){1,2}")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}")
ENCODED_ID = re.compile(r"sha256:[a-f0-9]{64}")
PATH = re.compile(r"root(?:\.[1-9][0-9]{0,2})*")
OPERATORS = frozenset(
    """
Result|ProjectSet|ModifyTable|Append|Merge Append|Recursive Union|BitmapAnd|BitmapOr|
Seq Scan|Sample Scan|Index Scan|Index Only Scan|Bitmap Index Scan|Bitmap Heap Scan|
Tid Scan|Tid Range Scan|Subquery Scan|Function Scan|Table Function Scan|Values Scan|
CTE Scan|Named Tuplestore Scan|WorkTable Scan|Foreign Scan|Custom Scan|Nested Loop|
Merge Join|Hash Join|Materialize|Memoize|Sort|Incremental Sort|Group|Aggregate|WindowAgg|
Unique|Gather|Gather Merge|Hash|SetOp|LockRows|Limit
""".strip()
    .replace("\n", "")
    .split("|")
)
INDEX_ACCESS = {"Index Scan", "Index Only Scan", "Bitmap Heap Scan"}
IDENTIFIERS = {
    "Schema": "schema",
    "Relation Name": "relation",
    "Alias": "alias",
    "Index Name": "index",
}
ENUMS = {
    "Join Type": (
        "join_type",
        {"Inner", "Left", "Right", "Full", "Semi", "Anti", "Right Anti", "Right Semi"},
    ),
    "Strategy": ("strategy", {"Plain", "Sorted", "Hashed", "Mixed"}),
    "Scan Direction": ("scan_direction", {"Forward", "Backward", "NoMovement"}),
    "Partial Mode": ("partial_mode", {"Simple", "Partial", "Finalize"}),
    "Parent Relationship": (
        "parent_relationship",
        {"Outer", "Inner", "SubPlan", "InitPlan", "Member", "Subquery"},
    ),
}
METRICS = {
    "Plan Rows": "estimated_rows",
    "Actual Rows": "actual_rows_per_loop",
    "Actual Loops": "loops",
    "Startup Cost": "startup_cost",
    "Total Cost": "total_cost",
    "Shared Hit Blocks": "shared_hit_blocks",
    "Shared Read Blocks": "shared_read_blocks",
    "Temp Read Blocks": "temp_read_blocks",
    "Temp Written Blocks": "temp_written_blocks",
}
COUNTS = {
    "loops",
    "sort_disk_kb",
    "shared_hit_blocks",
    "shared_read_blocks",
    "temp_read_blocks",
    "temp_written_blocks",
}
METRIC_NAMES = frozenset(METRICS.values()) | {"sort_disk_kb"}


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _bounded_text(path: Path, limit: int) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise PlanwakeError("snapshot input must be a bounded regular file")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise PlanwakeError("snapshot input exceeds its size limit")
            return data.decode("utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        raise PlanwakeError("cannot read snapshot input as UTF-8") from exc


def _unique(pairs: list) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise PlanwakeError("duplicate JSON key in plan")
        out[key] = value
    return out


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise PlanwakeError("non-finite number in plan")
    return value


def _query_digest(source: str) -> str:
    # Preserve statement meaning except the selected literal values and source
    # positions. Column numbers, parameter positions and type casts are semantic.
    def normalize(obj, structural_constants=False):
        if isinstance(obj, list):
            return [normalize(item, structural_constants) for item in obj]
        if isinstance(obj, dict):
            if {
                "InsertStmt",
                "UpdateStmt",
                "DeleteStmt",
                "MergeStmt",
                "intoClause",
                "lockingClause",
            } & obj.keys():
                raise PlanwakeError("data-modifying or locking SELECT is outside snapshot capture")
            if set(obj) == {"A_Const"}:
                kinds = set(obj["A_Const"]) - {"location"}
                if len(kinds) != 1:
                    raise PlanwakeError("unsupported SQL literal")
                kind = kinds.pop()
                if structural_constants:
                    return {"A_Const": {kind: obj["A_Const"][kind]}}
                return {"A_Const": kind}
            return {
                key: normalize(
                    v,
                    structural_constants
                    or key
                    in {
                        "sortClause",
                        "groupClause",
                        "distinctClause",
                        "typmods",
                        "limitCount",
                        "limitOffset",
                        "startOffset",
                        "endOffset",
                    },
                )
                for key, v in obj.items()
                if key != "location"
            }
        return obj

    try:
        if "\x00" in source:
            raise PlanwakeError("invalid SQL input")
        statements = json.loads(parser.parse_sql_json(source))["stmts"]
        if len(statements) != 1 or set(statements[0]["stmt"]) != {"SelectStmt"}:
            raise PlanwakeError("snapshot requires one SELECT statement")
        return _hash(["planwake-query-v1", normalize(statements[0]["stmt"])])
    except (parser.ParseError, RecursionError, ValueError, KeyError) as exc:
        raise PlanwakeError("cannot normalize SQL input") from exc


def _text(value, pattern) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _context(context):
    if type(context) is not dict or context.keys() != {
        "server",
        "cohort",
        "settings",
        "schema",
        "statistics",
    }:
        raise PlanwakeError("invalid snapshot context fields")
    if not _text(context["server"], VERSION) or any(
        not _text(context[key], SLUG) for key in ("settings", "cohort", "schema", "statistics")
    ):
        raise PlanwakeError("invalid snapshot context value")


def _identifier(value) -> str:
    if not isinstance(value, str) or not 1 <= len(value.encode("utf-8")) <= 63 or "\x00" in value:
        raise PlanwakeError("invalid PostgreSQL identifier")
    if _text(value, IDENTIFIER):
        return value
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _metrics(metrics):
    if type(metrics) is not dict or metrics.keys() - METRIC_NAMES:
        raise PlanwakeError("invalid snapshot metrics")
    for key, value in metrics.items():
        if type(value) not in {int, float} or not 0 <= value <= 1e100:
            raise PlanwakeError("invalid snapshot numeric metric")
        if key in COUNTS and (type(value) is not int or value > 2**63 - 1):
            raise PlanwakeError("invalid snapshot count")
    if ("actual_rows_per_loop" in metrics) != ("loops" in metrics):
        raise PlanwakeError("actual row and loop evidence must be paired")
    if metrics.get("loops") == 0 and metrics["actual_rows_per_loop"] != 0:
        raise PlanwakeError("a never-executed node cannot report actual rows")
    if "sort_disk_kb" in metrics and not metrics.get("loops"):
        raise PlanwakeError("disk sort evidence requires an executed node")
    if "total_cost" in metrics and metrics.get("startup_cost", 0) > metrics["total_cost"]:
        raise PlanwakeError("startup cost exceeds total cost")


def _shape(nodes: list) -> str:
    return _hash(
        ["planwake-shape-v1", [{k: v for k, v in n.items() if k != "metrics"} for n in nodes]]
    )


def capture(
    plan: Path, sql: Path, *, server: str, cohort: str, settings: str, schema: str, statistics: str
) -> dict:
    """Read one EXPLAIN JSON document and one SELECT offline."""
    context = {
        "server": server,
        "cohort": cohort,
        "settings": settings,
        "schema": schema,
        "statistics": statistics,
    }
    _context(context)
    query = _query_digest(_bounded_text(sql, MAX_INPUT_BYTES))
    try:
        raw = json.loads(
            _bounded_text(plan, MAX_PLAN_BYTES),
            object_pairs_hook=_unique,
            parse_float=_finite,
            parse_constant=_finite,
        )
    except (ValueError, RecursionError) as exc:
        raise PlanwakeError("invalid PostgreSQL plan JSON") from exc
    if (
        not isinstance(raw, list)
        or len(raw) != 1
        or not isinstance(raw[0], dict)
        or "Plan" not in raw[0]
    ):
        raise PlanwakeError("expected one PostgreSQL JSON plan")
    nodes = []

    def visit(obj, path: str, depth: int):
        if not isinstance(obj, dict) or len(nodes) >= MAX_NODES or depth > MAX_DEPTH:
            raise PlanwakeError("invalid plan node or plan complexity limit exceeded")
        op = obj.get("Node Type")
        if not isinstance(op, str) or op not in OPERATORS:
            raise PlanwakeError("unsupported PostgreSQL operator")
        metrics = {name: obj[key] for key, name in METRICS.items() if key in obj}
        # PostgreSQL versions may print integer-valued actual loops as a decimal.
        loops = metrics.get("loops")
        if type(loops) is float and loops.is_integer():
            metrics["loops"] = int(loops)
        if "Sort Space Type" in obj or "Sort Space Used" in obj:
            if (
                obj.get("Sort Space Type") not in ("Disk", "Memory")
                or type(obj.get("Sort Space Used")) is not int
                or not 0 <= obj["Sort Space Used"] <= 2**63 - 1
            ):
                raise PlanwakeError("invalid sort space evidence")
            if obj["Sort Space Type"] == "Disk":
                metrics["sort_disk_kb"] = obj["Sort Space Used"]
        node = {"path": path, "operator": op, "metrics": metrics}
        if "Parallel Aware" in obj:
            node["parallel_aware"] = obj["Parallel Aware"]
        for source, target in IDENTIFIERS.items():
            if source in obj:
                node[target] = _identifier(obj[source])
        for source, (name, kinds) in ENUMS.items():
            if source in obj:
                if not isinstance(obj[source], str) or obj[source] not in kinds:
                    raise PlanwakeError("invalid structural field")
                node[name] = obj[source]
        nodes.append(node)
        children = obj.get("Plans", [])
        if not isinstance(children, list):
            raise PlanwakeError("plan children must be an array")
        for i, child in enumerate(children, 1):
            visit(child, f"{path}.{i}", depth + 1)

    try:
        visit(raw[0]["Plan"], "root", 0)
    except UnicodeError as exc:
        raise PlanwakeError("invalid PostgreSQL identifier encoding") from exc
    return validate_snapshot(
        {"version": 1, "query": query, "context": context, "shape": _shape(nodes), "nodes": nodes}
    )


def validate_snapshot(obj) -> dict:
    """Check the complete, bounded schema and recompute its structural digest."""
    if type(obj) is not dict or obj.keys() != {"version", "query", "context", "shape", "nodes"}:
        raise PlanwakeError("invalid snapshot fields")
    if (
        type(obj["version"]) is not int
        or obj["version"] != 1
        or not _text(obj["query"], DIGEST)
        or not _text(obj["shape"], DIGEST)
    ):
        raise PlanwakeError("invalid snapshot version or digest")
    _context(obj["context"])
    nodes = obj["nodes"]
    if type(nodes) is not list or not 1 <= len(nodes) <= MAX_NODES:
        raise PlanwakeError("invalid snapshot node count")
    required = {"operator", "path", "metrics"}
    allowed = (
        required
        | {"parallel_aware"}
        | set(IDENTIFIERS.values())
        | {name for name, _ in ENUMS.values()}
    )
    previous = []
    children = Counter()
    for i, node in enumerate(nodes):
        if type(node) is not dict or not required <= node.keys() <= allowed:
            raise PlanwakeError("invalid snapshot node fields")
        if not isinstance(node["operator"], str) or node["operator"] not in OPERATORS:
            raise PlanwakeError("unsupported snapshot operator")
        path = node["path"]
        if not isinstance(path, str) or len(path) > 4 + MAX_DEPTH * 4 or not _text(path, PATH):
            raise PlanwakeError("invalid snapshot node path")
        pieces = path.split(".")
        parent = tuple(pieces[:-1])
        if i == 0:
            if path != "root":
                raise PlanwakeError("invalid snapshot root")
        else:
            if (
                len(pieces) < 2
                or len(pieces) > MAX_DEPTH + 1
                or list(parent) != previous[: len(parent)]
            ):
                raise PlanwakeError("invalid snapshot tree order")
            children[parent] += 1
            if int(pieces[-1]) != children[parent]:
                raise PlanwakeError("nonconsecutive snapshot child path")
        previous = pieces
        if "parallel_aware" in node and type(node["parallel_aware"]) is not bool:
            raise PlanwakeError("invalid snapshot parallel mode")
        for field in IDENTIFIERS.values():
            if field in node and not (
                _text(node[field], IDENTIFIER) or _text(node[field], ENCODED_ID)
            ):
                raise PlanwakeError("invalid snapshot identifier")
        for name, kinds in ENUMS.values():
            if name in node and (not isinstance(node[name], str) or node[name] not in kinds):
                raise PlanwakeError("invalid snapshot structural field")
        _metrics(node["metrics"])
    if obj["shape"] != _shape(nodes):
        raise PlanwakeError("snapshot shape digest does not match")
    return obj


def _scan_transitions(baseline, candidate):
    transitions, ambiguous = [], []
    if baseline["shape"] == candidate["shape"]:
        return transitions, ambiguous
    access = INDEX_ACCESS | {
        "Seq Scan",
        "Tid Scan",
        "Tid Range Scan",
        "Sample Scan",
        "Foreign Scan",
        "Custom Scan",
    }
    left = [n for n in baseline["nodes"] if n["operator"] in access]
    right = [n for n in candidate["nodes"] if n["operator"] in access]
    fields = ("schema", "relation", "alias")

    def compatible(a, b):
        return all(k not in a or k not in b or a[k] == b[k] for k in fields)

    for node in right:
        if node["operator"] != "Seq Scan":
            continue
        prior = [n for n in left if compatible(n, node)]
        indexed = [n for n in prior if n["operator"] in INDEX_ACCESS]
        if not indexed:
            continue
        match = indexed[0]
        if (
            len(prior) != 1
            or not all(k in node and k in match for k in fields)
            or sum(compatible(match, n) for n in right) != 1
        ):
            ambiguous.append(
                {"candidate_path": node["path"], "possible_indexed_nodes": len(indexed)}
            )
            continue
        transitions.append(
            {
                "relation": node["relation"],
                "alias": node["alias"],
                "schema": node["schema"],
                "baseline_path": match["path"],
                "candidate_path": node["path"],
                "baseline_operator": match["operator"],
                "candidate_operator": node["operator"],
            }
        )
    return transitions, ambiguous


def compare_snapshots(baseline: dict, candidate: dict) -> dict:
    """Compare evidence with compatible query, server, parameter and settings context."""
    validate_snapshot(baseline)
    validate_snapshot(candidate)
    a, b = baseline["context"], candidate["context"]
    reasons = (["query"] if baseline["query"] != candidate["query"] else []) + [
        k for k in ("server", "cohort", "settings") if a[k] != b[k]
    ]
    changes = [k for k in ("schema", "statistics") if a[k] != b[k]]
    transitions, ambiguous = ([], []) if reasons else _scan_transitions(baseline, candidate)
    diagnostics = []
    result = {
        "status": "incomparable" if reasons else "comparable",
        "reasons": reasons,
        "new_sequential_scans": transitions,
        "ambiguous_scan_transitions": ambiguous,
        "context_changes": changes,
        "baseline_shape": baseline["shape"],
        "candidate_shape": candidate["shape"],
        "diagnostics": diagnostics,
    }
    if reasons:
        return result
    before = baseline["nodes"][0]["metrics"].get("total_cost")
    after = candidate["nodes"][0]["metrics"].get("total_cost")
    if before is not None and after is not None and before != after:
        diagnostics.append(
            {
                "kind": "estimated_cost_change",
                "path": "root",
                "baseline_total_cost": before,
                "candidate_total_cost": after,
            }
        )
    for node in candidate["nodes"]:
        m = node["metrics"]
        path = node["path"]
        if not m.get("loops"):
            continue
        if m.get("sort_disk_kb", 0) > 0:
            diagnostics.append({"kind": "sort_spill", "path": path, "disk_kb": m["sort_disk_kb"]})
        if "estimated_rows" in m:
            estimated, actual = m["estimated_rows"], m["actual_rows_per_loop"]
            high, low = max(estimated, actual), min(estimated, actual)
            if high - low >= 16 and high >= 10 * low:
                diagnostics.append(
                    {
                        "kind": "row_estimate_error",
                        "path": path,
                        "estimated_rows": estimated,
                        "actual_rows_per_loop": actual,
                        "loops": m["loops"],
                    }
                )
        if node["operator"] in INDEX_ACCESS | {"Seq Scan"} and m["loops"] >= 100:
            diagnostics.append({"kind": "repeated_scan", "path": path, "loops": m["loops"]})
    return result
