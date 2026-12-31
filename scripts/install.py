#!/usr/bin/env python3
"""Set this machine up to run the skills from this clone. Run once per machine, from the clone you want to use.

- Links each skill in ~/.agents/skills (Codex), ~/.claude/skills (Claude Code) and, where Antigravity is installed,
  ~/.gemini/config/skills to this clone's skills/ folder: a symlink on macOS and Linux, a directory junction on Windows, which needs no admin rights. A copy that was
  there before moves to ~/.agents/replaced-<time>/, and the skills CLI's lock file forgets these skills, so
  `npx skills update` can't write into the clone.
- Imports global/AGENTS.md in ~/.claude/CLAUDE.md, in place of an import of this repo's AGENTS.md.
- Links ~/.codex/AGENTS.md to global/AGENTS.md, or copies it when Windows refuses a file symlink. A file that was
  there before, not a link, moves to ~/.agents/replaced-<time>/codex/.
- Merges claude/settings.json into ~/.claude/settings.json: adds the deny and autoMode entries that aren't there,
  replaces this clone's hooks and keeps everything else, with a .bak copy.

After that the session hook keeps the clone current: see update().

    python3 scripts/install.py [--dry-run] [--force]

It refuses a linked worktree or a clone in a temp folder, since every skill and hook would break when that folder
goes, unless --force is given.
"""
from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOTS = (".agents/skills", ".claude/skills")
ANTIGRAVITY = ".gemini/config"  # Antigravity's settings folder; its skills go in skills/ there


def skill_roots(home: Path) -> tuple[str, ...]:
    """The folders that get a link per skill. Antigravity's only on a machine that has it."""
    return SKILL_ROOTS + ((f"{ANTIGRAVITY}/skills",) if (home / ANTIGRAVITY).is_dir() else ())


def skills(clone: Path) -> list[str]:
    return sorted(p.parent.name for p in (clone / "skills").glob("*/SKILL.md"))


def is_link(path: Path) -> bool:
    """A symlink, or on Windows a junction too."""
    try:
        os.readlink(path)
        return True
    except (OSError, ValueError):
        return False


def unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:  # a junction or directory symlink on Windows
        os.rmdir(path)


def link_dir(target: Path, path: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        os.symlink(target, path, target_is_directory=True)


def same(a: Path, b: Path) -> bool:
    return os.path.normcase(a.resolve()) == os.path.normcase(b.resolve())


def link_skills(home: Path, clone: Path, dry: bool, backup: Path) -> list[str]:
    done, names = [], skills(clone)
    for root in skill_roots(home):
        folder = home / root
        for name in names:
            path, target = folder / name, clone / "skills" / name
            if same(path, target) and is_link(path):
                continue
            done.append(f"link {path} -> {target}")
            if dry:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            if is_link(path):
                unlink(path)
            elif path.exists():
                dest = backup / root.split("/")[0].lstrip(".") / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(dest))
                done.append(f"moved the old copy to {dest}")
            link_dir(target, path)
        for path in sorted(folder.glob("*")) if folder.exists() else []:
            # A link to a skill this clone no longer has.
            if is_link(path) and not path.exists() and path.resolve().parent == (clone / "skills").resolve():
                done.append(f"remove {path}, a link to a deleted skill")
                if not dry:
                    unlink(path)
    lock = home / ".agents/.skill-lock.json"
    if lock.exists():
        data = json.loads(lock.read_text(encoding="utf-8"))
        ours = [n for n, e in data.get("skills", {}).items()
                if n in names and "kpeguero16/skills" in json.dumps(e).lower()]
        if ours:
            done.append(f"drop {len(ours)} skills from {lock}")
            if not dry:
                for n in ours:
                    del data["skills"][n]
                lock.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return done


def import_line(home: Path, clone: Path) -> str:
    target = clone / "global/AGENTS.md"
    try:
        return "@~/" + target.relative_to(home).as_posix()
    except ValueError:
        return "@" + target.as_posix()


def expand(home: Path, line: str) -> Path:
    path = line[1:].strip()
    return home / path[2:] if path.startswith("~/") else Path(path)


def write_import(home: Path, clone: Path, dry: bool) -> list[str]:
    path, want = home / ".claude/CLAUDE.md", import_line(home, clone)
    old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    ours = (clone / "AGENTS.md", clone / "global/AGENTS.md")
    kept = [x for x in old if not (x.startswith("@") and any(same(expand(home, x), p) for p in ours))]
    if kept + [want] == old:
        return []
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(kept + [want]) + "\n", encoding="utf-8")
    return [f"import {want} in {path}"]


def link_codex(home: Path, clone: Path, dry: bool, backup: Path) -> list[str]:
    path, target = home / ".codex/AGENTS.md", clone / "global/AGENTS.md"
    if same(path, target):
        return []
    if dry:
        return [f"link {path} -> {target}"]
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = []
    if is_link(path):
        path.unlink()
    elif path.exists():  # a file of its own, such as notes kept on one machine
        dest = backup / "codex/AGENTS.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))
        kept = [f"moved the old file to {dest}"]
    try:
        os.symlink(target, path)
        return [*kept, f"link {path} -> {target}"]
    except OSError:  # Windows without Developer Mode
        shutil.copyfile(target, path)
        return [*kept, f"copied {target} to {path}: no symlink rights, so run the installer again after it changes"]


def union(have: list, add: list) -> list:
    return have + [x for x in add if x not in have]


def merge(settings: dict, fragment: dict, clone: Path) -> dict:
    out = json.loads(json.dumps(settings))
    perms = out.setdefault("permissions", {})
    perms["deny"] = union(perms.get("deny", []), fragment["permissions"]["deny"])
    auto = out.setdefault("autoMode", {})
    for key, entries in fragment["autoMode"].items():
        auto[key] = union(auto.get(key, []), entries)
    # The fragment's placeholders and the scripts they stand for: {guard} -> <clone>/claude/hooks/guard.py.
    hook_paths = {f"{{{p.stem}}}": p.as_posix() for p in (clone / "claude/hooks").glob("*.py")}
    hooks = out.setdefault("hooks", {})
    for event, groups in fragment["hooks"].items():
        kept = []
        for g in hooks.get(event, []):  # drop only this clone's hooks, wherever they sit
            rest = [h for h in g.get("hooks", []) if not any(p in h.get("command", "") for p in hook_paths.values())]
            if rest:
                kept.append({**g, "hooks": rest})
        python = Path(sys.executable).as_posix()
        for g in groups:
            kept.append({**g, "hooks": [{**h, "command": f'"{python}" "{hook_paths[h["command"]]}"'} for h in g["hooks"]]})
        hooks[event] = kept
    return out


def merge_settings(home: Path, clone: Path, dry: bool) -> list[str]:
    path = home / ".claude/settings.json"
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    merged = merge(current, json.loads((clone / "claude/settings.json").read_text(encoding="utf-8")), clone)
    if merged == current:
        return []
    if not dry:
        if path.exists():
            shutil.copyfile(path, path.with_suffix(".json.bak"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return [f"merge claude/settings.json into {path}"]


def install(home: Path, clone: Path, dry: bool = False) -> list[str]:
    backup = home / ".agents" / time.strftime("replaced-%Y%m%d-%H%M%S")  # where replaced copies go
    return [*link_skills(home, clone, dry, backup), *write_import(home, clone, dry),
            *link_codex(home, clone, dry, backup), *merge_settings(home, clone, dry)]


@functools.cache
def target():
    """The Target module, loaded by path the way the session hook loads this file. Its probe asks git a question
    quietly: the answer is "" when git fails.

    It's loaded under a name of the installer's own, not as `target`. update() runs before the session hook imports
    target, and that import must read the file as the fast-forward left it."""
    name = "install_target"
    spec = importlib.util.spec_from_file_location(name, ROOT / "skills/swarms-tools/scripts/target.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # before it runs: its dataclasses look their module up there
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def fetch(clone: Path, wait: float) -> bool:
    """Fetch origin main, waiting at most `wait` seconds. A slower fetch keeps running in the background and is
    never killed, so it can't leave a ref lock behind; the next session uses what it fetched."""
    cmd = ["git", "-C", str(clone), "-c", "gc.auto=0", "-c", "maintenance.auto=false",
           "fetch", "--quiet", "--no-tags", "origin", "main"]
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, **extra)
        return p.wait(timeout=wait) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def state(clone: Path) -> dict:
    git = target().probe
    counts = git(clone, "rev-list", "--left-right", "--count", "HEAD...origin/main").split()
    return {"branch": git(clone, "symbolic-ref", "--quiet", "--short", "HEAD"),
            "dirty": bool(git(clone, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no")),
            "ahead": int(counts[0]) if counts else 0, "behind": int(counts[1]) if counts else 0,
            "known": bool(counts)}


def update(home: Path, clone: Path = ROOT, wait: float = 4) -> None:
    """Fast-forward an installed clone to origin/main when it's clean, on main and behind. Never raises."""
    try:
        if not same(home / ".agents/skills/swarms-tools", clone / "skills/swarms-tools"):
            return  # not the installed clone, such as a worktree
        fetch(clone, wait)
        s = state(clone)
        if s["branch"] == "main" and not s["dirty"] and not s["ahead"] and s["behind"]:
            target().probe(clone, "merge", "--ff-only", "--quiet", "origin/main")
    except Exception:
        pass


def problems(home: Path, clone: Path = ROOT) -> list[str]:
    """Why the skills this machine runs may not be this clone's origin/main. Empty when all is well."""
    out = []
    fix = f"Run `python3 {(clone / 'scripts/install.py').as_posix()}`."
    unlinked = [f"~/{root}/{n}" for root in skill_roots(home) for n in skills(clone)
                if not same(home / root / n, clone / "skills" / n)]
    if unlinked:
        out.append(f"{len(unlinked)} installed skills aren't links to {clone.as_posix()}, such as {unlinked[0]}. {fix}")
    claude_md = home / ".claude/CLAUDE.md"
    if import_line(home, clone) not in (claude_md.read_text(encoding="utf-8").splitlines() if claude_md.exists() else []):
        out.append(f"~/.claude/CLAUDE.md doesn't import global/AGENTS.md. {fix}")
    codex, rules = home / ".codex/AGENTS.md", clone / "global/AGENTS.md"
    if not codex.exists() or codex.read_bytes() != rules.read_bytes():
        out.append(f"~/.codex/AGENTS.md isn't global/AGENTS.md. {fix}")
    settings = home / ".claude/settings.json"
    if (clone / "claude/hooks/session.py").as_posix() not in (settings.read_text(encoding="utf-8") if settings.exists() else ""):
        out.append(f"~/.claude/settings.json doesn't run this clone's session hook. {fix}")
    s = state(clone)
    where = f"The skills clone {clone.as_posix()}"
    if s["branch"] != "main":
        out.append(f"{where} is on {s['branch'] or 'a detached HEAD'}, not main, so it isn't updated.")
    if s["dirty"]:
        out.append(f"{where} has uncommitted changes, so it isn't updated.")
    if not s["known"]:
        out.append(f"{where} has no origin/main. Fetch it.")
    elif s["ahead"] and s["behind"]:
        out.append(f"{where} has diverged from origin/main ({s['ahead']} ahead, {s['behind']} behind), so it isn't updated.")
    elif s["behind"]:
        out.append(f"{where} is {s['behind']} commit{'s' * (s['behind'] > 1)} behind origin/main.")
    return out


def refusal(clone: Path) -> str:
    """Why `clone` shouldn't be installed, or "" when it can be. The links and hooks would break when it's removed."""
    if (clone / ".git").is_file():
        return f"{clone} is a linked worktree."
    temps = {Path(tempfile.gettempdir()).resolve(), *([Path("/tmp").resolve()] if os.name != "nt" else [])}
    if any(clone.resolve().is_relative_to(t) for t in temps):
        return f"{clone} is in a temp folder."
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what it would change and change nothing")
    parser.add_argument("--force", action="store_true", help="install from a linked worktree or a temp folder")
    a = parser.parse_args()
    reason = refusal(ROOT)
    if reason and not a.force:
        print(f"{reason} Install from a lasting clone on main, such as ~/skills, or pass --force.", file=sys.stderr)
        return 1
    done = install(Path.home(), ROOT, a.dry_run)
    print("\n".join(done) if done else "nothing to change")
    for p in problems(Path.home(), ROOT):
        print(f"WARN {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
