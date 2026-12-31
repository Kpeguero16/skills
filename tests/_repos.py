"""Real temp repos for tests that run git: a main clone and the bare repo that stands in for its remote."""
from __future__ import annotations

import subprocess
from pathlib import Path


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                           "-c", "commit.gpgsign=false", *map(str, args)],
                          check=True, capture_output=True, text=True).stdout.strip()


class MainClone:
    """A main clone of `repo` under root, whose upstream remote is a bare repo at a path that names the repo.
    The base branch starts with `files`. Later commits are made in the bare repo, so the clone has only what it
    fetches."""

    def __init__(self, root: Path, repo: str, base: str, files: dict[str, str] | None = None):
        self.base = base
        self.up = root / "up" / repo
        self.path = root / "clones" / repo.split("/")[1]
        self.up.mkdir(parents=True)
        git(self.up, "init", "-q", "--bare", "-b", base)
        self.path.mkdir(parents=True)
        git(self.path, "init", "-q", "-b", base)
        git(self.path, "remote", "add", "upstream", self.up)
        for name, text in {"README.md": "hi\n", **(files or {})}.items():
            (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            (self.path / name).write_text(text, encoding="utf-8")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "base")
        git(self.path, "push", "-q", "upstream", f"{base}:refs/heads/{base}")
        self.n = 0

    def commit(self, *parents: str) -> str:
        """A new commit upstream on top of parents, with the first parent's tree."""
        self.n += 1
        return git(self.up, "commit-tree", f"{parents[0]}^{{tree}}", *(x for p in parents for x in ("-p", p)),
                   "-m", f"c{self.n}")

    def advance(self, *others: str) -> str:
        """Move the upstream base branch one commit on, a merge of `others` when given. Returns the new tip."""
        tip = self.commit(self.base, *others)
        git(self.up, "update-ref", f"refs/heads/{self.base}", tip)
        return tip

    def pr(self, n: int) -> str:
        """A PR upstream, one commit on the base branch as it is now. Returns its head."""
        head = self.commit(self.base)
        git(self.up, "update-ref", f"refs/pull/{n}/head", head)
        return head


class TasksRemote:
    """A bare repo that stands in for the private tasks repo, at a path that names it, holding one commit.
    clone() makes one machine's Tasks root from it, and a test reads what was pushed from a clone of its own."""

    def __init__(self, base: Path):
        self.base = base
        self.bare = base / "Kpeguero16/swarms-tasks.git"  # the sync refuses a clone of any other repo
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        seed = self.clone("seed")
        (seed / "README.md").write_text("records\n", encoding="utf-8")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "HEAD")

    def clone(self, name: str) -> Path:
        path = self.base / name
        subprocess.run(["git", "clone", "-q", str(self.bare), str(path)], check=True, capture_output=True)
        git(path, "config", "user.name", "t")
        git(path, "config", "user.email", "t@t")
        return path

    def head(self) -> str:
        """The commit the remote's branch is at."""
        return git(self.bare, "rev-parse", "main")

    def subjects(self) -> list[str]:
        """The subject of every commit pushed so far, newest first."""
        return git(self.bare, "log", "--format=%s", "main").splitlines()
