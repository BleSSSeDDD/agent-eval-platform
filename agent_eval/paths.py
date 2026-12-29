"""Output paths shared by report writers."""

import os
import re
from pathlib import Path


def protected(path: Path) -> bool:
    target = path.resolve()
    files = (
        "EVAL_RUNNERS_FILE",
        "EVAL_USERS_FILE",
        "EVAL_WORKSPACE_FILE",
        "EVAL_METRICS_FILE",
    )
    if any(os.getenv(k) and target == Path(os.environ[k]).resolve() for k in files):
        return True
    database = Path(os.getenv("EVAL_SQLITE", "agent-eval.sqlite3"))
    for base in (database.resolve(), database.parent.resolve() / database.name):
        if target.parent == base.parent and re.fullmatch(
            re.escape(os.path.normcase(base.name))
            + r"(?:\.[0-9a-f]{32}\.sqlite3)?(?:-wal|-shm|-journal)?",
            os.path.normcase(target.name),
        ):
            return True
    return False
