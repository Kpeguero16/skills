"""The Tasks root: this machine's clone of the private repo REPO, and its sync with the other machines.

A reader calls pull() first. A writer does its writing inside write(message), which holds the lock, pulls, and
afterwards commits everything under the root and pushes. A write can also stay on disk for the next one to
commit. access(task, message) does one or the other for a task folder, and nothing for a folder outside the root.
sync(message) sends what's already written. Each machine writes only its own files, so two machines' commits never
touch the same lines and a rejected push is fixed by a rebase and another push.

A sync that can't go on raises SyncError. Git runs through gitrun.py.
"""
from __future__ import annotations

import contextlib
import os
import platform
import random
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import target
from gitrun import LOCK_ERROR, git

REPO = "Kpeguero16/swarms-tasks"  # private; one clone per machine
MAX_BYTES = 2_000_000  # bigger files, such as full test logs, stay on the machine that wrote them
STALE_LOCK = 1800  # seconds; a lock this old belongs to a swarms.py that died
# A push that lost to another machine's push, in git's words. The remote ref moved, so the same push again
# can't win: it takes a rebase first.
REJECTED = re.compile(r"rejected|fetch first|non-fast-forward|failed to update ref")
_HELD: dict[Path, int] = {}  # lock depth per root, so a write inside a write doesn't wait on itself
_PULLED: set[Path] = set()
# The waits, under a name of this file's own, so a test replaces them without replacing time.sleep, which
# subprocess polls a child with.
sleep = time.sleep


class SyncError(RuntimeError):
    """Why the Tasks root couldn't be pulled, committed or locked."""


def root() -> Path:
    """The Tasks root: SWARMS_TASKS, else the clone under the home folder."""
    return Path(os.environ.get("SWARMS_TASKS") or (Path.home() / "Documents/Programming/swarms-tasks")).expanduser()


def machine() -> str:
    """This machine's name, which names the files only it writes."""
    system = platform.system()
    return os.environ.get("SWARMS_MACHINE") or {"Darwin": "mac", "Windows": "pc"}.get(system, system.lower())


def is_tasks_clone(root: Path) -> bool:
    """Whether the folder is a git clone whose origin fetches from and pushes only to REPO, as git resolves its
    URLs. A Windows path such as C:\\...\\Kpeguero16\\swarms-tasks.git counts, as its POSIX form does."""
    if not (root / ".git").exists():
        return False
    urls = [git(root, "remote", "get-url", *flags, "origin", check=False).stdout.splitlines()
            for flags in ([], ["--push", "--all"])]
    return all(urls) and all(target.repo_of(u) == REPO.lower() for u in sum(urls, []))


def _synced(root: Path) -> bool:
    """Whether this root is committed and pulled. A plain folder isn't. A git checkout of another repo fails, so
    its files are never pushed to the wrong place."""
    if not (root / ".git").exists():
        return False
    if not is_tasks_clone(root):
        raise SyncError(f"tasks: {root}'s origin isn't {REPO}, so nothing there is committed or pushed. "
                        "Set SWARMS_TASKS to a clone of it.")
    return True


@contextlib.contextmanager
def _lock(root: Path, wait: float = 300):
    """One swarms.py at a time in a Tasks root on this machine."""
    root = root.resolve()
    if _HELD.get(root):
        _HELD[root] += 1
        try:
            yield
        finally:
            _HELD[root] -= 1
        return
    lock = root / ".git" / "swarms.lock" if (root / ".git").is_dir() else root / ".swarms.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > STALE_LOCK:
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise SyncError(f"{lock} was held for {wait:.0f}s. Delete it if no swarms.py is running.")
            sleep(0.1)
    _HELD[root] = 1
    try:
        yield
    finally:
        _HELD.pop(root, None)
        lock.unlink(missing_ok=True)


def _gitignore_escape(path: str) -> str:
    return "/" + re.sub(r"([\\\[\]*?!# ])", r"\\\1", path)


def _commit_all(root: Path, message: str) -> bool:
    """Commit every change under the root, leaving out files over MAX_BYTES. Returns whether it committed.

    A new big file is ignored on this machine. A tracked file that grew past the limit keeps its last committed
    copy in the repo, and git stops looking at this machine's bigger copy (skip-worktree), so it is never
    committed as a deletion and doesn't block a rebase."""
    git(root, "add", "-A", check=False)
    big = {}
    for kind in "AM":
        staged = git(root, "diff", "--cached", "--name-only", "-z", f"--diff-filter={kind}",
                     check=False).stdout.split("\0")
        big.update({f: kind for f in staged
                    if f and (root / f).is_file() and (root / f).stat().st_size > MAX_BYTES})
    if big:
        new = [f for f, kind in big.items() if kind == "A"]
        for f, kind in big.items():
            if kind == "A":
                git(root, "rm", "-q", "--cached", "--", f, check=False)
            else:
                git(root, "restore", "-q", "--staged", "--", f, check=False)
                git(root, "update-index", "--skip-worktree", "--", f, check=False)
        exclude = root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as out:
            out.write("".join(_gitignore_escape(f) + "\n" for f in new))
        names = list(big)
        print(f"WARN tasks: {len(names)} files over {MAX_BYTES // 1_000_000} MB stay on {machine()} only; "
              "the repo keeps the last committed copy of any that were already in it: "
              + ", ".join(names[:5]) + (" ..." if len(names) > 5 else ""), file=sys.stderr)
    if git(root, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    done = git(root, "commit", "-q", "-m", message, check=False)
    if done.returncode:
        raise SyncError(f"tasks: git commit failed in {root}: {(done.stdout + done.stderr).strip()}")
    return True


def _rebase_started(root: Path) -> bool:
    """Whether a rebase is in progress in the root, as when one stopped on a conflict."""
    return any((root / git(root, "rev-parse", "--git-path", d, check=False).stdout.strip()).exists()
               for d in ("rebase-merge", "rebase-apply"))


def _rebase_on_remote(root: Path, again: bool = True) -> None:
    if git(root, "rev-parse", "-q", "--verify", "@{u}", check=False).returncode:
        return  # the remote branch doesn't exist yet
    done = git(root, "rebase", "-q", "@{u}", check=False)
    if not done.returncode:
        return
    said = (done.stdout + done.stderr).strip()
    if _rebase_started(root):
        git(root, "rebase", "--abort", check=False)
        raise SyncError(f"tasks: this machine and {REPO} changed the same file, so the rebase in {root} "
                        f"stopped. Resolve it there by hand.\n{said}")
    # The rebase refused to start: another session sharing the clone wrote a file after this one committed.
    # Commit that too and try once more; never stash or discard another session's work.
    if again and _commit_all(root, f"Files written on {machine()}"):
        return _rebase_on_remote(root, again=False)
    raise SyncError(f"tasks: the rebase in {root} didn't start, most likely because another session changed "
                    f"a file there after this one committed. Run the command again.\n{said}")


def _require(root: Path) -> None:
    """Fail when the default Tasks root is missing, so a read doesn't see an empty Ledger and a write doesn't
    make a plain folder where the clone belongs. A SWARMS_TASKS root may be a plain folder."""
    if not root.exists() and not os.environ.get("SWARMS_TASKS"):
        raise SyncError(f"no tasks root at {root}. Clone {REPO} there, or set SWARMS_TASKS.")


def pull(again: bool = False) -> None:
    """Bring in the other machines' commits. Once per process unless again. Loose files are committed only when
    there's something to rebase on, since a rebase needs a clean tree."""
    here = root().resolve()
    _require(here)
    if not _synced(here) or (here in _PULLED and not again):
        return
    with _lock(here):
        fetched = git(here, "fetch", "-q", "origin", check=False)
        if fetched.returncode:
            print(f"WARN tasks: couldn't fetch, so {here} reads its last copy: {fetched.stderr.strip()}",
                  file=sys.stderr)
            return
        if git(here, "rev-list", "--count", "HEAD..@{u}", check=False).stdout.strip() not in ("", "0"):
            _commit_all(here, f"Files written on {machine()}")
            _rebase_on_remote(here)
    _PULLED.add(here)


def _push(root: Path, tries: int = 5) -> bool:
    """Push the Tasks root. A push that lost to another machine's, or to a lock, is rebased on the remote and
    pushed again.

    This loop is the push's only retry. gitrun's own lock retry is off for the push: it would wait two seconds
    and send the same commits again, and when the lock was another machine's push the remote has moved by then,
    so that second push is rejected too. The loop waits less, fetches and rebases before each new push, and
    tries more times, so it covers a lock as well."""
    if git(root, "rev-list", "--count", "@{u}..HEAD", check=False).stdout.strip() == "0":
        return True
    for attempt in range(tries):
        done = git(root, "push", "-q", "-u", "origin", "HEAD", check=False, lock_retry=False)
        if done.returncode == 0:
            return True
        if not (REJECTED.search(done.stderr) or LOCK_ERROR.search(done.stderr)):
            break
        sleep(random.uniform(0, 0.3 * (attempt + 1)))
        git(root, "fetch", "-q", "origin", check=False)
        _rebase_on_remote(root)
    print(f"WARN tasks: committed in {root} but not pushed; the next write sends it. "
          f"{(done.stdout + done.stderr).strip()}", file=sys.stderr)
    return False


@contextlib.contextmanager
def write(message: str | Callable[[], str | None]):
    """Hold the lock and pull, yield the Tasks root, then commit everything under it and push. A callable message
    is asked after the writing, and None from it leaves the files on disk for the next write to commit.
    Commits an earlier push left behind are sent either way."""
    here = root()
    _require(here)
    here.mkdir(parents=True, exist_ok=True)
    with _lock(here):
        pull(again=True)
        yield here
        if _synced(here):
            said = message() if callable(message) else message
            if said:
                _commit_all(here, said)
            _push(here)


def sync(message: str | None = None) -> None:
    """Commit what's lying in the Tasks root under this message, pull and push."""
    message = message or f"Files written on {machine()}"
    here = root()
    _require(here)  # before the lock, which would make the folder
    with _lock(here):
        if _synced(here):
            _commit_all(here, message)
        with write(message):
            pass


def access(task: Path, message: str | Callable[[], str | None] | None = None):
    """A context for working in a task folder: a write when there's a commit message, else a pull first. A
    folder outside the Tasks root takes no part in the sync."""
    if Path(task).resolve().is_relative_to(root().resolve()):
        if message:
            return write(message)
        pull()
    return contextlib.nullcontext()
