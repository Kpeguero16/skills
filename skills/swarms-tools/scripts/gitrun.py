"""The one way swarms.py runs git.

git() raises SystemExit with a FAIL line when git exits non-zero. A caller that reads the exit code itself passes
check=False and gets the finished process back. Either way a lock error, such as another session's git holding
index.lock in a shared clone, is waited out once and the command tried again, unless the caller says it retries
by itself.

The hooks and the installer never load this file. They use the quiet probe in target.py.
"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Callable

# git's own words for a lock it couldn't take. Not any line that names a .lock file: "path 'swarms/rules.lock'
# exists on disk, but not in <commit>" is a missing file, and waiting wouldn't bring it back.
LOCK_ERROR = re.compile(r"Unable to create .*\.lock|\.lock'?: File exists|cannot lock ref", re.I)
LOCK_WAIT = 2  # seconds before the one retry
# The wait under a name of this file's own. A test that replaces time.sleep itself also replaces the sleep that
# subprocess polls a child with, and counts thousands of calls on a slow exit.
sleep = time.sleep


class Stale(Exception):
    """What a `before` check found changed since the caller planned its git command: the reason not to run it."""


def git(where: Path | str | None, *args, check: bool = True, before: Callable[[], None] | None = None,
        lock_retry: bool = True) -> subprocess.CompletedProcess:
    """Run git in `where` (`git -C where ...`), or with the arguments alone when `where` is None, as for a clone.

    Returns the finished process, with stdout and stderr as text. A non-zero exit raises SystemExit unless check is
    False. After a lock error it waits LOCK_WAIT seconds and tries once more, unless lock_retry is False: a caller
    with a retry of its own, as the Tasks root's push has, turns this one off. `before`, when given, runs before
    each try and raises Stale to stop: a deleting caller uses it to look again at what it's about to delete.
    """
    cmd = ["git", *(["-C", str(where)] if where is not None else []), *map(str, args)]
    for attempt in range(2):
        if before:
            before()
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode == 0 or attempt or not lock_retry or not LOCK_ERROR.search(p.stderr):
            break
        sleep(LOCK_WAIT)
    if check and p.returncode != 0:
        place = f" in {where}" if where is not None else ""
        raise SystemExit(f"FAIL git {' '.join(map(str, args))}{place}: {p.stderr.strip()}")
    return p
