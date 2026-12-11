from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import psycopg

from planwake.errors import PlanwakeError

MAX_ROWS = 10_000
MAX_COLUMNS = 128
MAX_CELLS = 160_000
MAX_VALUE_BYTES = 8 * 1024 * 1024
MAX_DIFFERENCES = 12
BOOL = 16
INTS = frozenset({20, 21, 23})
TEXT = frozenset({25, 1043})
NUMERIC = 1700
DATE = 1082
TIMESTAMP = 1114
TIMESTAMPTZ = 1184
TYPE_NAMES = {
    BOOL: "boolean",
    20: "bigint",
    21: "smallint",
    23: "integer",
    25: "text",
    1043: "varchar",
    NUMERIC: "numeric",
    DATE: "date",
    TIMESTAMP: "timestamp",
    TIMESTAMPTZ: "timestamptz",
}
type CanonicalRow = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Column:
    name: str
    oid: int
    type_name: str


@dataclass(frozen=True)
class Result:
    columns: tuple[Column, ...]
    rows: Counter[CanonicalRow]
    total: int


@dataclass(frozen=True)
class Difference:
    row: tuple[str | None, ...]
    baseline_count: int
    candidate_count: int


@dataclass(frozen=True)
class ResultCheck:
    status: str
    baseline_columns: tuple[Column, ...]
    candidate_columns: tuple[Column, ...]
    baseline_rows: int
    candidate_rows: int
    different_rows: int
    differences: tuple[Difference, ...]


def decimal_text(value: Decimal) -> str:
    if not value.is_finite():
        raise PlanwakeError("non-finite numeric values are outside the result contract")
    if not value:
        return "0"
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    coefficient = "".join(str(digit) for digit in digits)
    trimmed = coefficient.rstrip("0")
    power = exponent + len(coefficient) - len(trimmed)
    prefix = "-" if sign else ""
    normalized = Decimal((sign, tuple(map(int, trimmed)), power))
    if -6 <= normalized.adjusted() <= 18:
        return format(normalized, "f")
    return f"{prefix}{trimmed}e{power}"


def canonical_value(oid: int, value: object) -> tuple[str, str]:
    if value is None:
        return ("null", "")
    if oid == BOOL and type(value) is bool:
        return ("boolean", "true" if value else "false")
    if oid in INTS and type(value) is int:
        return ("integer", str(value))
    if oid in TEXT and type(value) is str:
        return ("text", value)
    if oid == NUMERIC and isinstance(value, Decimal):
        return ("numeric", decimal_text(value))
    if oid == DATE and type(value) is date:
        return ("date", value.isoformat())
    if isinstance(value, datetime):
        if oid == TIMESTAMP and value.tzinfo is None:
            return ("timestamp", value.isoformat())
        if oid == TIMESTAMPTZ and value.utcoffset() is not None:
            return ("timestamptz", value.astimezone(UTC).isoformat())
    raise PlanwakeError("query returned a value outside the supported result types")


def columns_for(cursor: psycopg.RawServerCursor) -> tuple[Column, ...]:
    if cursor.description is None:
        raise PlanwakeError("query did not return a result schema")
    if len(cursor.description) > MAX_COLUMNS:
        raise PlanwakeError("query exceeded the result column limit")
    columns = []
    for column in cursor.description:
        if column.type_code not in TYPE_NAMES:
            raise PlanwakeError(f"unsupported PostgreSQL result type OID {column.type_code}")
        columns.append(Column(column.name, column.type_code, TYPE_NAMES[column.type_code]))
    return tuple(columns)


def read_result(connection: psycopg.Connection, statement: str, params: tuple) -> Result:
    counts: Counter[CanonicalRow] = Counter()
    total = 0
    value_bytes = 0
    # A named portal lets the client stop reading when the comparison limit is reached.
    with psycopg.RawServerCursor(connection, "planwake_result") as cursor:
        cursor.execute(statement, params or None)
        columns = columns_for(cursor)
        while batch := cursor.fetchmany(256):
            total += len(batch)
            if total > MAX_ROWS:
                raise PlanwakeError(f"query exceeded the {MAX_ROWS} row comparison limit")
            if total * len(columns) > MAX_CELLS:
                raise PlanwakeError("query exceeded the result cell limit")
            for raw in batch:
                row = tuple(
                    canonical_value(column.oid, value)
                    for column, value in zip(columns, raw, strict=True)
                )
                value_bytes += sum(len(value.encode("utf-8")) for _, value in row)
                if value_bytes > MAX_VALUE_BYTES:
                    raise PlanwakeError("query exceeded the result value byte limit")
                counts[row] += 1
    return Result(columns, counts, total)


def compare_results(baseline: Result, candidate: Result) -> ResultCheck:
    summary = (baseline.columns, candidate.columns, baseline.total, candidate.total)
    if baseline.columns != candidate.columns:
        return ResultCheck("schema-mismatch", *summary, 0, ())
    if baseline.rows == candidate.rows:
        return ResultCheck("equal", *summary, 0, ())

    differences = []
    different_rows = 0
    for row in sorted(baseline.rows.keys() | candidate.rows.keys()):
        left, right = baseline.rows[row], candidate.rows[row]
        if left == right:
            continue
        different_rows += 1
        if len(differences) < MAX_DIFFERENCES:
            rendered = tuple(None if tag == "null" else value for tag, value in row)
            differences.append(Difference(rendered, left, right))
    return ResultCheck("row-mismatch", *summary, different_rows, tuple(differences))
