"""Reject paths outside the caller workspace before invoking the action command."""

import os
import sys
from pathlib import Path


def main() -> int:
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
    for name in ("PW_SNAPSHOT", "PW_STORE", "PW_OUT"):
        relative = Path(os.environ[name])
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            return 2
        try:
            path = workspace / relative
            location = (
                path.parent.resolve(strict=True) if name == "PW_OUT" else path.resolve(strict=True)
            )
            if not location.is_relative_to(workspace):
                return 2
        except (OSError, RuntimeError):
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
