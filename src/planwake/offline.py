"""Offline commands never open database connections or execute workload SQL."""

import argparse
import os
import sys
from pathlib import Path

from planwake.approvals import MAX_SNAPSHOT, approve, digest, history, packed, persist, read_json
from planwake.errors import PlanwakeError
from planwake.snapshot import capture, compare_snapshots, validate_snapshot

COMMANDS = {"capture", "approve", "history", "gate"}


def register(commands) -> None:
    new = commands.add_parser("capture", help="import an existing EXPLAIN JSON file offline")
    new.add_argument("--plan", required=True, type=Path)
    new.add_argument("--sql", required=True, type=Path)
    for key in ("server", "cohort", "settings", "schema", "statistics"):
        new.add_argument("--" + key, required=True)
    new.add_argument("--output", type=Path, required=True)
    promote = commands.add_parser("approve", help="explicitly approve a capture in a local history")
    promote.add_argument("--snapshot", required=True, type=Path)
    promote.add_argument("--store", required=True, type=Path)
    promote.add_argument(
        "--expect", required=True, help="reviewed current head, or none for first approval"
    )
    promote.add_argument("--reason", required=True, help="short review or change reference")
    trail = commands.add_parser("history", help="verify and list the approval history as JSON")
    trail.add_argument("--store", required=True, type=Path)
    gate = commands.add_parser(
        "gate", help="check a candidate against a reviewed baseline, offline"
    )
    gate.add_argument("--snapshot", required=True, type=Path)
    gate.add_argument("--store", required=True, type=Path)
    gate.add_argument(
        "--expect", required=True, help="expected active approval ID from a trusted source"
    )
    gate.add_argument(
        "--policy", choices=["observe", "new-sequential-scan", "shape-change"], default="observe"
    )
    gate.add_argument("--output", required=True, type=Path, help="new JSON decision file")
    gate.add_argument("--summary", action="store_true", help="print a compact CI Markdown summary")


def execute(args: argparse.Namespace) -> int:
    if os.name != "posix":
        raise PlanwakeError("offline approvals require a local POSIX filesystem")
    if args.command == "capture":
        value = capture(
            args.plan,
            args.sql,
            **{
                k: getattr(args, k)
                for k in ("server", "cohort", "settings", "schema", "statistics")
            },
        )
        persist(args.output, value)
        print(digest(value))
        return 0
    if args.command == "approve":
        print(
            approve(
                args.store,
                validate_snapshot(read_json(args.snapshot, MAX_SNAPSHOT)),
                args.expect,
                args.reason,
            )
        )
        return 0
    entries = history(args.store)
    if args.command == "history":
        rows = [
            {
                "id": e["id"],
                "parent": e["parent"],
                "reason": e["reason"],
                "shape": e["snapshot"]["shape"],
                "context": e["snapshot"]["context"],
            }
            for e in entries
        ]
        print(packed(rows).decode())
        return 0
    head = entries[-1]
    if head["id"] != args.expect:
        raise PlanwakeError("approved head does not match the trusted pin")
    current = validate_snapshot(read_json(args.snapshot, MAX_SNAPSHOT))
    result = compare_snapshots(head["snapshot"], current)
    changed = result["baseline_shape"] != result["candidate_shape"]
    if result["status"] != "comparable":
        status, code = "incomparable", 2
    elif (args.policy == "shape-change" and changed) or (
        args.policy == "new-sequential-scan" and result["new_sequential_scans"]
    ):
        status, code = "policy-failed", 1
    elif args.policy == "new-sequential-scan" and result["ambiguous_scan_transitions"]:
        status, code = "ambiguous", 2
    else:
        status, code = "passed", 0
    event = {
        "version": 1,
        "decision": status,
        "exit_code": code,
        "approval": head["id"],
        "baseline_snapshot": digest(head["snapshot"]),
        "candidate_snapshot": digest(current),
        "policy": args.policy,
        "comparison": result,
    }
    persist(args.output, event, limit=4 * MAX_SNAPSHOT)
    if args.summary:
        # Interpolate only validated digests, static enums, booleans and counts into shared CI logs.
        print(f"### Planwake plan review\n\nDecision **{status}** under `{args.policy}`.\n")
        print(f"Approved revision `{head['id']}`.\n")
        print(
            f"Structural change: {changed}. "
            f"New sequential scans: {len(result['new_sequential_scans'])}."
        )
        print(
            "\nSee the local decision file for evidence. "
            "This policy does not measure execution time."
        )
    else:
        print(f"{status} | {args.policy} | {head['id'][:12]}", file=sys.stderr)
    return code
