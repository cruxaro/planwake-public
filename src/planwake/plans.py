from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass

import psycopg

from planwake.errors import PlanwakeError

SHAPE_VERSION = 1
MAX_NODES = 512
MAX_DEPTH = 40
SHAPE_FIELDS = (
    "Schema",
    "Relation Name",
    "Alias",
    "Index Name",
    "Parent Relationship",
    "Join Type",
    "Strategy",
    "Scan Direction",
    "Operation",
    "Partial Mode",
    "Parallel Aware",
    "Subplan Name",
    "CTE Name",
    "Sort Key",
    "Group Key",
    "Presorted Key",
)
BUFFER_FIELDS = (
    "Shared Hit Blocks",
    "Shared Read Blocks",
    "Local Hit Blocks",
    "Local Read Blocks",
    "Temp Read Blocks",
    "Temp Written Blocks",
)
type Anchor = tuple[str, str, str]


@dataclass(frozen=True)
class PlanNode:
    path: tuple[int, ...]
    operator: str
    shape: dict
    estimated_rows: int | float | None
    actual_rows: int | float | None
    actual_loops: int | float | None
    buffers: dict[str, int | float]
    children: tuple[PlanNode, ...]

    @property
    def id(self) -> str:
        return ".".join(("root", *(str(index + 1) for index in self.path)))

    def anchor(self) -> Anchor | None:
        relation = self.shape.get("Relation Name")
        alias = self.shape.get("Alias")
        if isinstance(relation, str) and isinstance(alias, str):
            return (self.shape.get("Schema", ""), relation, alias)
        return None

    def structural(self) -> dict:
        return {
            "operator": self.operator,
            **self.shape,
            "children": [child.structural() for child in self.children],
        }

    def evidence(self) -> dict:
        return {
            "id": self.id,
            "depth": len(self.path),
            "operator": self.operator,
            "shape": self.shape,
            "estimated_rows": self.estimated_rows,
            "actual_rows_per_loop": self.actual_rows,
            "loops": self.actual_loops,
            "inclusive_buffers": self.buffers,
        }


@dataclass(frozen=True)
class Match:
    baseline: str
    candidate: str
    basis: str
    changes: tuple[str, ...]


@dataclass(frozen=True)
class PlanDiff:
    baseline_fingerprint: str
    candidate_fingerprint: str
    baseline_nodes: tuple[PlanNode, ...]
    candidate_nodes: tuple[PlanNode, ...]
    matches: tuple[Match, ...]
    baseline_unmatched: dict[str, str]
    candidate_unmatched: dict[str, str]

    @property
    def changed(self) -> bool:
        return self.baseline_fingerprint != self.candidate_fingerprint


def nonnegative(record: dict, key: str) -> int | float | None:
    if key not in record:
        return None
    value = record[key]
    if type(value) not in (int, float) or value < 0:
        raise PlanwakeError(f"invalid PostgreSQL plan metric {key!r}")
    if type(value) is float and not math.isfinite(value):
        raise PlanwakeError(f"invalid PostgreSQL plan metric {key!r}")
    return value


def normalize_plan(document: object) -> PlanNode:
    if (
        not isinstance(document, list)
        or len(document) != 1
        or not isinstance(document[0], dict)
        or "Plan" not in document[0]
    ):
        raise PlanwakeError("expected a PostgreSQL JSON plan document")

    count = 0

    def visit(node: object, path: tuple[int, ...]) -> PlanNode:
        nonlocal count
        count += 1
        if count > MAX_NODES or len(path) > MAX_DEPTH:
            raise PlanwakeError("query plan exceeds the node or depth limit")
        if not isinstance(node, dict) or not isinstance(node.get("Node Type"), str):
            raise PlanwakeError("plan node is missing its operator")
        children = node.get("Plans", [])
        if not isinstance(children, list):
            raise PlanwakeError("plan children must be an array")
        shape = {}
        for key in SHAPE_FIELDS:
            if key not in node:
                continue
            value = node[key]
            if key.endswith(" Key"):
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise PlanwakeError(f"invalid plan shape field {key!r}")
            elif key == "Parallel Aware":
                if type(value) is not bool:
                    raise PlanwakeError(f"invalid plan shape field {key!r}")
            elif not isinstance(value, str):
                raise PlanwakeError(f"invalid plan shape field {key!r}")
            shape[key] = value
        buffers = {}
        for key in BUFFER_FIELDS:
            value = nonnegative(node, key)
            if value is not None:
                buffers[key] = value
        return PlanNode(
            path,
            node["Node Type"],
            shape,
            nonnegative(node, "Plan Rows"),
            nonnegative(node, "Actual Rows"),
            nonnegative(node, "Actual Loops"),
            buffers,
            tuple(visit(child, (*path, index)) for index, child in enumerate(children)),
        )

    return visit(document[0]["Plan"], ())


def explain(connection: psycopg.Connection, statement: str, params: tuple) -> PlanNode:
    with psycopg.RawCursor(connection) as cursor:
        cursor.execute(
            "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + statement,
            params or None,
        )
        row = cursor.fetchone()
    if row is None:
        raise PlanwakeError("PostgreSQL did not return a plan")
    return normalize_plan(row[0])


def flatten(root: PlanNode) -> tuple[PlanNode, ...]:
    return (root, *(node for child in root.children for node in flatten(child)))


def fingerprint(root: PlanNode) -> str:
    payload = json.dumps(
        {"version": SHAPE_VERSION, "plan": root.structural()},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def anchors(nodes: tuple[PlanNode, ...]) -> dict[Anchor, list[PlanNode]]:
    groups: dict[Anchor, list[PlanNode]] = defaultdict(list)
    for node in nodes:
        key = node.anchor()
        if key is not None:
            groups[key].append(node)
    return groups


def scope_signature(node: PlanNode) -> tuple:
    scope = Counter(child.anchor() for child in flatten(node) if child.anchor() is not None)
    return (
        node.operator,
        node.shape.get("Parent Relationship", ""),
        node.shape.get("Subplan Name", ""),
        tuple(sorted(scope.items())),
    )


def changed_fields(baseline: PlanNode, candidate: PlanNode) -> tuple[str, ...]:
    names = []
    if baseline.operator != candidate.operator:
        names.append("Node Type")
    for field in SHAPE_FIELDS:
        if baseline.shape.get(field) != candidate.shape.get(field):
            names.append(field)
    if baseline.path != candidate.path:
        names.append("Position")
    return tuple(names)


def align(baseline: PlanNode, candidate: PlanNode) -> PlanDiff:
    left, right = flatten(baseline), flatten(candidate)
    groups_left, groups_right = anchors(left), anchors(right)
    left_matched: dict[str, Match] = {}
    right_matched: set[str] = set()
    ambiguous_left: set[str] = set()
    ambiguous_right: set[str] = set()
    queue: deque[tuple[PlanNode, PlanNode]] = deque()

    def pair(a: PlanNode, b: PlanNode, basis: str) -> None:
        left_matched[a.id] = Match(a.id, b.id, basis, changed_fields(a, b))
        right_matched.add(b.id)
        queue.append((a, b))

    for key in groups_left.keys() & groups_right.keys():
        matches_a, matches_b = groups_left[key], groups_right[key]
        if len(matches_a) == len(matches_b) == 1:
            pair(matches_a[0], matches_b[0], "unique relation and alias")
        else:
            ambiguous_left.update(node.id for node in matches_a)
            ambiguous_right.update(node.id for node in matches_b)

    if (
        baseline.id not in left_matched
        and candidate.id not in right_matched
        and baseline.anchor() is None
        and candidate.anchor() is None
        and scope_signature(baseline) == scope_signature(candidate)
    ):
        pair(baseline, candidate, "root operator and relation scope")

    while queue:
        a, b = queue.popleft()
        children_a: dict[tuple, list[PlanNode]] = defaultdict(list)
        children_b: dict[tuple, list[PlanNode]] = defaultdict(list)
        for node in a.children:
            if node.id not in left_matched:
                children_a[scope_signature(node)].append(node)
        for node in b.children:
            if node.id not in right_matched:
                children_b[scope_signature(node)].append(node)
        for key in children_a.keys() & children_b.keys():
            options_a, options_b = children_a[key], children_b[key]
            if len(options_a) == len(options_b) == 1:
                pair(options_a[0], options_b[0], "operator and scope under matched parent")
            else:
                ambiguous_left.update(node.id for node in options_a)
                ambiguous_right.update(node.id for node in options_b)

    return PlanDiff(
        fingerprint(baseline),
        fingerprint(candidate),
        left,
        right,
        tuple(left_matched[node.id] for node in left if node.id in left_matched),
        {
            n.id: ("ambiguous" if n.id in ambiguous_left else "unmatched")
            for n in left
            if n.id not in left_matched
        },
        {
            n.id: ("ambiguous" if n.id in ambiguous_right else "unmatched")
            for n in right
            if n.id not in right_matched
        },
    )
