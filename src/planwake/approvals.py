"""Reviewable baseline history for a single query and parameter cohort on a local filesystem."""

import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile

from planwake.errors import PlanwakeError
from planwake.snapshot import validate_snapshot

MAX_HISTORY = 8 * 1024 * 1024
MAX_SNAPSHOT = 1024 * 1024
MAX_REVISIONS = 128
DIGEST = re.compile("[a-f0-9]{64}")
REASON = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")


def packed(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")


def digest(value: object) -> str:
    return hashlib.sha256(packed(value)).hexdigest()


def unique(pairs: list) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise PlanwakeError("duplicate JSON key")
        obj[key] = value
    return obj


def read_json(path: Path, limit: int, *, absent: bool = False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise PlanwakeError("expected a bounded regular file")
            data = source.read(limit + 1)
        if len(data) > limit:
            raise PlanwakeError("JSON exceeds the file limit")
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number
        )
    except FileNotFoundError as exc:
        if absent:
            return None
        raise PlanwakeError("input file does not exist") from exc
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise PlanwakeError("cannot read a valid bounded JSON input") from exc


def invalid_number(_):
    raise PlanwakeError("JSON number must be finite")


def persist(path: Path, value: object, *, replace: bool = False, limit: int = MAX_SNAPSHOT) -> None:
    data = packed(value) + b"\n"
    if len(data) > limit:
        raise PlanwakeError("output exceeds the file limit")
    pending = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".planwake-", delete=False) as output:
            pending = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if replace:
            os.replace(pending, path)
        else:
            os.link(pending, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except FileExistsError as exc:
        raise PlanwakeError("output already exists. Choose a fresh output path") from exc
    except OSError as exc:
        raise PlanwakeError(
            "could not persist output. Check the directory and reread before retrying"
        ) from exc
    finally:
        if pending:
            with suppress(FileNotFoundError):
                pending.unlink()


@contextmanager
def locked(path: Path):
    """The sibling lock stays on disk so cooperating writers always lock the same inode."""
    import fcntl

    try:
        fd = os.open(
            path.with_name(path.name + ".lock"),
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
    except OSError as exc:
        raise PlanwakeError("cannot open the history lock") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PlanwakeError("expected a regular history lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PlanwakeError(
                "another reviewer is updating this baseline. Read history and retry"
            ) from exc
        yield
    finally:
        os.close(fd)


def history(path: Path, *, create: bool = False) -> list[dict]:
    obj = read_json(path, MAX_HISTORY, absent=create)
    if obj is None and create:
        # A present JSON null must never be interpreted as an empty store.
        if os.path.lexists(path):
            raise PlanwakeError("history is not a versioned object")
        return []
    if (
        type(obj) is not dict
        or set(obj) != {"version", "revisions"}
        or type(obj["version"]) is not int
        or obj["version"] != 1
        or type(obj["revisions"]) is not list
        or not 1 <= len(obj["revisions"]) <= MAX_REVISIONS
    ):
        raise PlanwakeError("invalid or unsupported baseline history")
    previous = "none"
    identity = None
    for entry in obj["revisions"]:
        if type(entry) is not dict or set(entry) != {"parent", "reason", "snapshot", "id"}:
            raise PlanwakeError("invalid approval fields")
        snap = validate_snapshot(entry["snapshot"])
        if type(entry["reason"]) is not str or not REASON.fullmatch(entry["reason"]):
            raise PlanwakeError("invalid review reference")
        if entry["parent"] != previous or entry["id"] != digest(
            {k: v for k, v in entry.items() if k != "id"}
        ):
            raise PlanwakeError("baseline history chain does not match")
        scope = (snap["query"], snap["context"]["cohort"])
        if identity and identity != scope:
            raise PlanwakeError("baseline history crosses query or parameter cohorts")
        identity = scope
        previous = entry["id"]
    return obj["revisions"]


def approve(path: Path, snapshot: dict, expected: str, reason: str) -> str:
    validate_snapshot(snapshot)
    if not REASON.fullmatch(reason) or (expected != "none" and not DIGEST.fullmatch(expected)):
        raise PlanwakeError("expected a review reference and an explicit current head")
    with locked(path):
        entries = history(path, create=True)
        head = entries[-1]["id"] if entries else "none"
        if expected != head:
            raise PlanwakeError("baseline head changed. Review history before approving")
        if len(entries) >= MAX_REVISIONS:
            raise PlanwakeError(
                "history revision limit reached. Archive it and start a new history"
            )
        if entries:
            old = entries[-1]["snapshot"]
            if (
                old["query"] != snapshot["query"]
                or old["context"]["cohort"] != snapshot["context"]["cohort"]
            ):
                raise PlanwakeError("use a separate history for another query or cohort")
            if snapshot == old:
                raise PlanwakeError("this snapshot is already the active baseline")
        body = {"parent": head, "reason": reason, "snapshot": snapshot}
        entry = {**body, "id": digest(body)}
        persist(
            path,
            {"version": 1, "revisions": [*entries, entry]},
            replace=bool(entries),
            limit=MAX_HISTORY,
        )
        return entry["id"]
