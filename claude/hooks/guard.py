#!/usr/bin/env python3
"""PreToolUse hook for Bash and PowerShell: turns the AGENTS.md rules that can't be undone into blocks.

The targets and their repos come from swarms/profiles/ in this clone, read through skills/swarms-tools/scripts/target.py.

- `git stash` anywhere, except `stash list` and `stash show`. Other sessions share the stash.
- In a main clone of a target's code or docs repo, any git but `fetch`, `worktree` and read-only commands.
  The one exception is `swarms.py prune`, whose git calls delete merged branches, worktrees and tracking
  refs there. The hook sees only the python command, so they pass.
  Git in the tasks repo is allowed, even where its clone sits inside a main clone, since its own remote is
  `Kpeguero16/swarms-tasks`.
- `gh pr merge` on a target's repos. Kye merges.
- `gh pr create` and `gh issue create` on those repos, and the `gh api` POSTs that do the same (and the PUT
  that merges). They go out through `swarms.py publish` and `open-issue`.
- `git push` to a target's code or docs repo whose destination is that repo's default branch (the profile's
  `base`), or that sends every branch.
- pytest, uv, an ASGI server, or python that imports the target's package or runs a script, inside a target's
  code tree or pointed at one by a path argument, also behind `env`, `timeout`, `nice` or `bash -c`,
  except running `swarms.py` (or `$T`, or a variable the command sets to it), whose `run` keeps telemetry
  off and the model keys blank. Python code given with -c or on stdin that doesn't import the package passes.
  So does `uv pip`, when `pip` comes right after `uv`.
- `git push` from a code worktree whose commits fail `swarms.py test-budget` or `style`. A guarded push
  sends `HEAD`, the commits the checks saw. A comment `# budget-override: <reason>` at the end of the push
  skips the checks, for a full stop run that will explain the failure in the approval question.
- `git push` from a worktree of any target repo, docs included, when a commit or the open PR's body names a model
  the profile's `models.accepted` doesn't hold, or when such a model worked in this session, which is how a rebase
  that credits nobody is caught. No comment skips this. Git that makes commits there is blocked on such a model too.
- `git push` from such a worktree in the same call as git that changes the branch, since these checks run before the
  call and would see the commits from before it.
- Starting a T3 thread for Swarms work on such a model (t3_thread_launch, create_threads, t3_thread_configure).

Exit 2 blocks the call and sends stderr back to Claude; exit 0 lets it through, and exit 1 lets it
through while showing that the profiles are missing. It reads the command text, so it is a guard
against mistakes, not a sandbox: a script that runs git on its own isn't seen.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    import target  # load_targets imports it at run time, from the skills clone

ROOT = Path(__file__).resolve().parents[2]  # the skills clone; the hook is installed as a link to it
SCRIPTS = ROOT / "skills/swarms-tools/scripts"
SWARMS_TOOLS = SCRIPTS / "swarms.py"


class NoTargets(dict):
    """What the guard knows when target.py or a profile can't be read: no Target, so only git stash is checked."""

    def owning(self, spelling: str) -> tuple[None, None]:
        return None, None

    def of_tree(self, where: Path) -> tuple[None, None]:
        return None, None


def load_targets():
    """Every Target, the function that lists a tree's remotes, and an error when either can't be loaded.
    A broken clone never blocks every command: the guard falls back to checking git stash only."""
    try:
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import target
        return target.load(), target.remotes, ""
    except Exception as e:
        return NoTargets(), (lambda where: []), (
            f"guard.py can't read the targets ({type(e).__name__}: {e}), so it checks only git stash. It reads "
            f"swarms/profiles/ through {SCRIPTS / 'target.py'}; install the hooks as links to the skills clone, not copies.")


TARGETS, remotes, PROFILE_ERROR = load_targets()
MAKES_COMMITS = {"commit", "rebase", "cherry-pick", "merge", "am", "revert", "pull", "push"}
CHANGES_FILES = {"apply", "rm", "mv"}  # git that edits the tree without a commit
WORK_TOOLS = {"Edit", "Write", "NotebookEdit"}
# Shell commands that change files, by which argument is the changed file: the last one, any, or a PowerShell path.
IN_PLACE = {"sed", "gsed", "perl", "ruby"}  # only with -i
IN_PLACE_FLAG = re.compile(r"-[nprsEe0]*i\S*|--in-place\S*")
WRITES_LAST = {"cp", "install", "ln", "rsync", "copy-item"}
WRITES_ANY = {"tee", "mv", "rm", "touch", "truncate"}
WRITES_PATH = {"set-content", "add-content", "clear-content", "out-file", "new-item", "remove-item", "move-item"}
PATH_FLAGS = {"-path", "-literalpath", "-filepath", "-destination"}
# Inline Python, Node or .NET that writes a file.
WRITES_CODE = re.compile(r"\.write_(?:text|bytes)\(|\bopen\([^\n]*?,\s*(?:mode\s*=\s*)?\\?['\"][rb]*[wax+]|\bshutil\.(?:copy|move)|"
                         r"\bos\.(?:remove|rename|replace)\(|\.unlink\(|\bwriteFile|::(?:Write|Append)All")
OUT = "__out__:"  # how segments spells a redirection to a file when asked to keep them
LAUNCHES = ("t3_thread_launch", "create_threads", "t3_thread_configure")  # T3 tools that pick a thread's model
# git that only reads, allowed in a main clone next to fetch and worktree.
READ_ONLY = {"fetch", "worktree", "status", "log", "show", "diff", "rev-parse", "rev-list", "ls-files",
             "ls-remote", "grep", "blame", "cat-file", "merge-base", "describe", "for-each-ref", "show-ref",
             "shortlog", "check-ignore", "version", "help", "ls-tree", "merge-tree", ""}
# Subcommands that only read when every argument is one of these flags (branch, remote) or when the
# first one is (config, whose later arguments are the key to read).
READ_ONLY_ARGS = {"branch": {"--list", "-l", "-a", "-r", "-v", "-vv", "--show-current", "--all", "--remotes"},
                  "remote": {"-v", "--verbose"},
                  "config": {"--get", "--get-all", "--list", "-l", "--get-regexp"}}
# gh flags that take no value, so the word after them can be a positional target.
GH_BOOL_FLAGS = {"--fill", "--draft", "-d", "--web", "-w", "--squash", "-s", "--merge", "-m", "--rebase", "-r",
                 "--auto", "--delete-branch", "--admin"}
PUSH_VALUE_FLAGS = {"-o", "--push-option", "--receive-pack", "--exec"}  # git push flags that take a value
VERSION_FLAGS = {"--version", "-V", "-VV", "-3"}  # py -3 --version on Windows
PYTHONS = {"python", "py", "pytest", "uv", "uvx", "uvicorn", "fastapi", "gunicorn", "hypercorn"}
# Words that run the command after them: their own flags, and for `env` assignments, come first.
WRAPPERS = {"env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}, "timeout": {"-s", "--signal", "-k",
            "--kill-after"}, "nice": {"-n", "--adjustment"}, "nohup": set(), "time": set(), "command": set(),
            "exec": set()}
SHELLS = {"bash", "sh", "zsh", "dash"}
TREE_FLAGS = {"--directory", "--rootdir", "--project", "--chdir", "--cwd"}  # flags whose value is the tree to run
PUNCT = "();&|\n"  # command separators
# A heredoc's body goes; the rest of its opening line stays, since it can hold more commands.
HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(?:.*?\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
OVERRIDE = re.compile(r"(?m)\bgit\s+push\b[^\n#]*\s#\s*budget-override:\s*[^\s\"']+[^\"'\n]*$")
HERESTRING = re.compile(r"@(['\"])\r?\n.*?\r?\n\1@", re.S)
# A redirection and its target, such as 2>&1, >/dev/null or < in.txt; they aren't arguments.
REDIRECT = re.compile(r"(?:(?<=\s)|^)(?:\d*|&)(?:>>?|<)(?:&\d+|\s*[^\s;&|()<>'\"]+)")
TEST_MODULES = {"pytest", "unittest", "uvicorn", "fastapi", "gunicorn", "hypercorn"}  # modules that run the tree's code, with its package


def imports(package: str) -> re.Pattern:
    return re.compile(rf"\b(?:import\s+{re.escape(package)}(?![\w])|from\s+{re.escape(package)}[\s.])")


def segments(command: str, redirects: bool = False) -> list[tuple[list[str], str]]:
    """Each simple command's words and its trailing `#` comment. Quoted text and heredoc bodies stay
    inside their word, so a commit message that mentions `git stash` isn't a command. A comment runs
    to the end of its line only. Backslashes become slashes first, which keeps Windows paths whole.
    With `redirects`, `> file` stays as the word OUT + file."""
    def redirect(m: re.Match) -> str:
        _, out, file = m.group(0).rpartition(">")
        return f" {OUT}{file.strip()} " if redirects and out and not file.startswith("&") else ""

    command = REDIRECT.sub(redirect, HEREDOC.sub(lambda m: "'' " + m.group(3), command))
    command, comments = split_comments(HERESTRING.sub("''", command).replace("\\", "/"))
    lex = shlex.shlex(command, posix=True, punctuation_chars=PUNCT)
    lex.whitespace = " \t\r"
    lex.commenters = ""
    lex.wordchars += "~-./:$={}[]@%+,*?!^#"
    out, words, comment = [], [], ""
    try:
        toks = list(lex)
    except ValueError:  # an unclosed quote: fall back to whitespace
        toks = command.split()
    for tok in toks:
        if tok and set(tok) <= set(PUNCT):
            out.append((words, comment))
            words, comment = [], ""
        elif tok in comments:
            comment = comments[tok]
        else:
            words.append(tok)
    out.append((words, comment))
    return [(w, c) for w, c in out if w]


def split_comments(command: str) -> tuple[str, dict[str, str]]:
    """Replace each unquoted `#` comment with a placeholder word, so quotes inside a comment and a `#`
    inside quotes both stay what they are. The newline after a comment stays."""
    out, comments, quote, i = [], {}, "", 0
    while i < len(command):
        c = command[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or command[i - 1] in " \t\n;&|()"):
            end = command.find("\n", i)
            end = len(command) if end < 0 else end
            key = f"__comment{len(comments)}__"
            comments[key] = command[i:end]
            out.append(" " + key)
            i = end
            continue
        out.append(c)
        i += 1
    return "".join(out), comments


def local_path(base: Path, raw: str) -> Path:
    raw = os.path.expanduser(raw)
    if os.name == "nt":  # Git Bash spells C:\x as /c/x
        raw = re.sub(r"^/([a-zA-Z])(/|$)", lambda m: m.group(1) + ":/", raw)
    return (base / raw).resolve()


def strip_env(words: list[str]) -> tuple[dict[str, str], list[str]]:
    """Leading VAR=value assignments, and the words after them and PowerShell's `&`."""
    env = {}
    while words and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]) or words[0] == "&"):
        if words[0] != "&":
            k, v = words[0].split("=", 1)
            env[k] = v
        words = words[1:]
    return env, words


def unwrap(words: list[str]) -> tuple[dict[str, str], list[str]]:
    """strip_env, and also the wrappers that run the rest of the command, such as `env`, `timeout 600` and `nice`."""
    env, words = strip_env(words)
    while words and (exe := exe_name(words[0])) in WRAPPERS:
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[2:] if words[0] in WRAPPERS[exe] else words[1:]
        if exe == "timeout" and words:
            words = words[1:]  # the duration
        more, words = strip_env(words)
        env.update(more)
    return env, words


def exe_name(word: str) -> str:
    """A command's name without its folder or .exe, and with python3 and python3.12 spelled python."""
    name = Path(word).name.lower().removesuffix(".exe")
    return "python" if re.fullmatch(r"python[\d.]*", name) else name


def git_parts(words: list[str], cwd: Path) -> tuple[Path, str, list[str]]:
    """The directory git runs in, its subcommand and the arguments after it."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            cwd = local_path(cwd, words[i + 1])
            i += 2
        elif words[i] in ("-c", "--git-dir", "--work-tree") and i + 1 < len(words):
            i += 2
        else:
            i += 1
    return cwd, (words[i] if i < len(words) else ""), words[i + 1:]


def run_git(cwd: Path, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def any_repo(spelling: str) -> bool:
    """Whether a URL, remote, path or OWNER/REPO names a code or docs repo of any target."""
    return TARGETS.owning(spelling)[0] is not None


def has_target_remote(cwd: Path) -> bool:
    return any(any_repo(url) for _, url in remotes(cwd))


def is_main_clone(cwd: Path) -> bool:
    """A target clone's main working tree, as opposed to a linked worktree."""
    dirs = run_git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").splitlines()
    return len(dirs) == 2 and Path(dirs[0]) == Path(dirs[1]) and has_target_remote(cwd)


def code_tree(cwd: Path) -> target.Target | None:
    """The Target whose code tree holds cwd, where python would import its package, or None."""
    found, side = TARGETS.of_tree(cwd)
    return found if found and side is found.code else None


def read_only(sub: str, rest: list[str]) -> bool:
    if sub in READ_ONLY:
        return True
    if sub == "tag":  # `git tag`, `git tag -l <pattern>`: listing only
        return not rest or rest[0] in ("-l", "--list")
    if sub == "config":
        return not rest or rest[0] in READ_ONLY_ARGS[sub]
    if sub in READ_ONLY_ARGS:
        return all(a in READ_ONLY_ARGS[sub] for a in rest)
    return False


def targets_swarms(words: list[str], env: dict[str, str], cwd: Path) -> bool:
    """gh's target: --repo, else GH_REPO (the command's, else the inherited one), a PR or issue URL given as the
    target, else the repo in cwd."""
    explicit, repo_flag = [], False
    for i, w in enumerate(words):
        prev = words[i - 1]
        # not the value of the flag before it; a --flag=value word takes no next word
        flag = not prev.startswith("-") or "=" in prev or prev in GH_BOOL_FLAGS
        if flag and w in ("-R", "--repo") and i + 1 < len(words):
            explicit.append(words[i + 1])
        elif flag and w.startswith(("--repo=", "-R")) and w not in ("--repo=", "-R"):
            explicit.append(w.removeprefix("--repo=").removeprefix("-R"))
        elif i >= 3 and "github.com/" in w and not w.startswith("-") and flag:
            explicit.append("github.com/" + w.split("github.com/", 1)[1])
            continue
        else:
            continue
        repo_flag = True
    if not repo_flag:
        explicit.append(env["GH_REPO"] if "GH_REPO" in env else os.environ.get("GH_REPO", ""))
    explicit = [e for e in explicit if e]
    if explicit:
        return any(any_repo(e) for e in explicit)
    return has_target_remote(cwd)


GH_API_PATH = re.compile(r"/?repos/([^/\s]+/[^/\s]+)/(pulls|issues)(/\d+/merge)?/?")


def gh_api_call(words: list[str]) -> tuple[str, str]:
    """What a `gh api` call does on a target repo, spelled as the gh command it stands for: ("pr", "create"),
    ("issue", "create"), ("pr", "merge"), or ("", "") for anything else."""
    method = ""
    for i, w in enumerate(words):
        if w in ("-X", "--method") and i + 1 < len(words):
            method = words[i + 1]
        elif w.startswith(("-X", "--method=")):
            method = w.removeprefix("--method=").removeprefix("-X")
    method = method.upper() or ("POST" if any(w.split("=")[0] in ("-f", "-F", "--field", "--raw-field", "--input")
                                              for w in words) else "GET")
    for w in words[2:]:
        m = GH_API_PATH.fullmatch(w)
        if m and any_repo(m.group(1)):
            if m.group(3) and method == "PUT":
                return "pr", "merge"
            if not m.group(3) and method == "POST":
                return ("pr" if m.group(2) == "pulls" else "issue"), "create"
    return "", ""


def pushes_only_head(rest: list[str]) -> bool:
    """Whether `git push <rest>` names its refspecs, and each sends HEAD."""
    if any(a in ("--all", "--mirror", "--tags", "--follow-tags", "--branches") for a in rest):
        return False
    specs = [a for a in rest if not a.startswith("-")][1:]
    return bool(specs) and all(s.lstrip("+").split(":", 1)[0] == "HEAD" for s in specs)


def push_refs(where: Path, rest: list[str]) -> tuple[str, list[tuple[str, str]], str]:
    """The URL `git push <rest>` sends to, its (source, destination branch) pairs, and the current branch. With no
    refspec, the destination is the current branch's push branch. A deletion has the source ""."""
    args = [a for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1] not in PUSH_VALUE_FLAGS)]
    remote = args[0] if args else ""
    specs = args[1:]
    current = run_git(where, "symbolic-ref", "--short", "-q", "HEAD")
    if not specs:  # the current branch's push destination, as `remote/branch`
        push_remote, _, dest = run_git(where, "rev-parse", "--abbrev-ref", "@{push}").partition("/")
        remote = remote or push_remote or "origin"
        specs = [f"HEAD:{dest if dest and push_remote == remote else current}"]
    url = remote if re.search(r"[/:]", remote) else run_git(where, "remote", "get-url", "--push", remote)
    delete, refs = any(a in ("--delete", "-d") for a in rest), []
    for spec in specs:
        source, colon, dest = spec.lstrip("+").partition(":")
        dest = dest if colon else source
        # git reads `main`, `heads/main` and `refs/heads/main` as the same branch
        refs.append(("" if delete else source, current if dest == "HEAD" else re.sub(r"^(refs/)?heads/", "", dest)))
    return url, refs, current


def default_branch_push(where: Path, rest: list[str]) -> str:
    """The reason to block `git push <rest>` from `where` when it would change a target repo's default
    branch, else ''."""
    url, refs, _ = push_refs(where, rest)
    every = any(a in ("--all", "--mirror", "--branches") for a in rest)
    for t in TARGETS.values():
        for block in t.repos:
            if not block.named_by(url):
                continue
            for _, dest in refs:
                if every or dest == block.base:
                    return (f"This push would change {block.base}, the default branch of {block.repo}. "
                            f"Only {t.maintainer} changes it; push a branch and open a PR.")
    return ""


def is_push(words: list[str], cwd: Path) -> bool:
    return bool(words) and Path(words[0]).name.lower().removesuffix(".exe") == "git" and \
        git_parts(words, cwd)[1] == "push"


def push_gate(cwd: Path, name: str) -> str:
    """Run test-budget and style on a target worktree's commits; return the failures, or ''."""
    top = run_git(cwd, "rev-parse", "--show-toplevel") or str(cwd)
    failed = []
    for check in ("test-budget", "style"):
        p = subprocess.run([sys.executable, str(SWARMS_TOOLS), check, "--tree", top, "--target", name],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            failed.append(f"$ swarms.py {check} --tree {top}\n{(p.stdout + p.stderr).strip()}")
    return "\n\n".join(failed)


def session_model_problem(t: target.Target, event: dict) -> str:
    """Why the model running this call may not work on the target, or ''. Claude Code before 2.1.345 doesn't send it."""
    import models
    return next((why for c in models.named(event.get("model") or "") if (why := models.refusal(c, t.models))), "")


def model_gate(where: Path, t: target.Target, rest: list[str], event: dict) -> str:
    """Why the models behind a push from a target's worktree keep it from going out, or ''."""
    import models
    from target import repo_of
    if any(a in ("--all", "--mirror", "--branches") for a in rest):
        return "Push one named branch, so the check of its commits' models sees what goes out."
    top = Path(run_git(where, "rev-parse", "--show-toplevel") or where)
    url, refs, _ = push_refs(where, rest)
    sent = [(source, dest) for source, dest in refs if source]
    if not sent:
        return ""  # a deletion
    worked = dict.fromkeys(filter(None, [session_model_problem(t, event)]))
    worked.update(dict.fromkeys(models.session_problems(event.get("transcript_path"), t.models, functools.partial(worked_in, top))))
    if worked:
        return (f"This session's work on the branch was done by {'; '.join(worked)}. It counts even when no commit credits "
                f"it, a rebase included. {models.redo(t.models, t.start_model)}")
    for source, dest in sent:
        args = ["--head-branch", f"{repo_of(url).split('/')[0]}:{dest}"] if repo_of(url) else []
        p = subprocess.run([sys.executable, str(SWARMS_TOOLS), "models", "--tree", str(top), "--commit", source,
                            "--target", t.name, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            return ("The models check fails, so this push is blocked, and no override skips it.\n\n"
                    f"$ swarms.py models --tree {top} --commit {source}\n{(p.stdout + p.stderr).strip()}")
    return ""


def launch_problem(tool: str, given: dict, cwd: Path, event: dict) -> str:
    """Why this T3 call may not start or move a thread onto its model, or ''. A thread is Swarms work when the call
    is made in a target's tree, names a target's repo, or starts from `upstream/`. With no model given it inherits
    this session's."""
    import models
    jobs = given.get("threads") if tool.endswith("create_threads") else [given]
    here = TARGETS.of_tree(cwd)[0]
    for job in jobs if isinstance(jobs, list) else []:
        text = json.dumps(job, ensure_ascii=False)
        t = next((t for t in TARGETS.values() for side in t.repos if re.search(re.escape(side.repo) + r"(?![\w-])", text, re.I)), here)
        base = (job.get("workspaceStrategy") or {}).get("baseRef") or ""
        t = t or (next(iter(TARGETS.values()), None) if base.startswith("upstream/") else None)
        picked = (job.get("modelSelection") or job.get("target") or {}).get("model")
        model = str(picked or event.get("model") or "")
        if tool.endswith("t3_thread_configure") and not picked:
            continue  # it only reads the settings
        if not t or not model:
            continue
        why = next((w for c in models.named(model) if (w := models.refusal(c, t.models))), "")
        if why or not models.named(model):
            return (f"This thread would run on {why or model + ', which is not an accepted model'}. {t.maintainer} closes a PR for one "
                    f"commit or rebase by such a model, on every {t.label} repo. Use `{t.start_model}`, whatever model "
                    "earlier threads used. If the thread changes no Swarms branch and Khalil wants that model, he can start it in the app.")
    return ""


def shell_calls(command: str, cwd: Path) -> Iterator[tuple[list[str], Path]]:
    """Each simple command and the folder it runs in, following cd, bash -c and the variables the command sets."""
    assigned: dict[str, str] = {}
    for words, _ in segments(command, redirects=True):
        env, words = unwrap(words)
        if not words or words[0] == "export":
            assigned.update(env)
            assigned.update(w.split("=", 1) for w in words[1:] if "=" in w)
            continue
        words = [re.sub(r"\$\{?(\w+)\}?", lambda m: assigned.get(m.group(1), m.group(0)), w) for w in words]
        exe = exe_name(words[0])
        if exe in SHELLS and "-c" in words[1:-1]:
            yield from shell_calls(words[words.index("-c") + 1], cwd)
        elif exe in ("cd", "set-location", "pushd", "sl") and len(words) > 1:
            cwd = local_path(cwd, words[1])
        else:
            yield words, cwd


def in_tree(raw: str, where: Path, tree: Path) -> bool:
    """Whether a path names something inside the tree. One that holds a variable we can't read doesn't count."""
    if not raw or "$" in raw or "$" in str(where):
        return False
    try:
        path = local_path(where, raw)
        return tree in path.parents and path.relative_to(tree).parts[0] != ".git"
    except (OSError, ValueError):
        return False


@functools.lru_cache(maxsize=None)
def shared_git_dir(where: Path) -> str:
    """The .git folder a clone and its worktrees share, or "" outside a git tree."""
    return run_git(where, "rev-parse", "--path-format=absolute", "--git-common-dir")


def changes_tree(words: list[str], where: Path, tree: Path, command: str) -> bool:
    """Whether one simple command makes or sends commits in the tree's repo, or changes a file in the tree."""
    outs = [w.removeprefix(OUT) for w in words if w.startswith(OUT)]
    outs += [b for a, b in zip(words, words[1:]) if a == ">" != b]  # `>> "a file"`, which segments leaves as words
    if any(in_tree(raw, where, tree) for raw in outs):
        return True
    words = [w for w in words if not w.startswith(OUT)]
    exe = exe_name(words[0]) if words else ""
    if exe in ("xargs", "find"):  # the command they run gets its files from them, so they count as the folder's
        at = next((i for i, w in enumerate(words) if exe_name(w) in IN_PLACE | WRITES_ANY), 0)
        words = words[at:] + ["./file"]
        exe = exe_name(words[0]) if at else ""
    args = [w for w in words[1:] if not w.startswith("-")]
    if exe == "git":
        where, sub, rest = git_parts(words, where)
        if sub not in MAKES_COMMITS | CHANGES_FILES or {"--abort", "--check", "--ff-only", "--dry-run"} & set(rest):
            return False
        # A folder that's gone, or that a variable names, may have been this repo's worktree.
        return not where.is_dir() or shared_git_dir(where) == shared_git_dir(tree)
    if exe in IN_PLACE:
        return any(IN_PLACE_FLAG.fullmatch(w) for w in words[1:]) and in_tree(words[-1], where, tree)
    if exe in WRITES_LAST:
        return in_tree(args[-1] if args else "", where, tree)
    if exe in WRITES_ANY:
        return any(in_tree(a, where, tree) for a in args)
    if exe in WRITES_PATH:
        named = [b for a, b in zip(words, words[1:]) if a.lower() in PATH_FLAGS] or args[:1]
        return any(in_tree(a, where, tree) for a in named)
    if exe == "patch":
        return in_tree("file", where, tree)
    if exe in ("python", "py", "node") or exe.startswith("["):  # inline code that writes, and names a path in the tree
        return bool(WRITES_CODE.search(command)) and any(
            len(p) < 260 and in_tree(p, where, tree) and local_path(where, p).exists()
            for p in re.split(r"['\"\\\n]+", command))
    return False


def worked_in(tree: Path, tool: str, given: dict, cwd: str) -> bool:
    """Whether a tool call from a session's transcript changed a file in the tree, or made or sent commits in its repo."""
    tree = tree.resolve()
    where = Path(cwd) if cwd else tree
    if tool in WORK_TOOLS:
        return in_tree(given.get("file_path") or given.get("notebook_path") or "", where, tree)
    command = str(given.get("command") or "")
    return any(changes_tree(words, folder, tree, command) for words, folder in shell_calls(command, where))


def python_target(words: list[str]) -> tuple[str, str]:
    """What a python command runs: ("-c", code), ("-m", module), ("-", "") for stdin, or ("", script)."""
    i = 1
    while i < len(words) and words[i].startswith("-") and words[i] != "-":
        if words[i] in ("-m", "-c"):
            return words[i], words[i + 1] if i + 1 < len(words) else ""
        i += 1
    if i < len(words) and words[i] == "-":
        return "-", ""
    return "", words[i] if i < len(words) else ""


def python_tree(words: list[str], cwd: Path) -> target.Target | None:
    """The code tree a python, pytest or uv call runs in: cwd's, or one a path argument or --directory names."""
    paths = []
    for prev, w in zip(words, words[1:]):
        flag, eq, value = w.partition("=")
        if prev in TREE_FLAGS or not w.startswith("-"):
            paths.append(w)
        elif eq and flag in TREE_FLAGS:
            paths.append(value)
    tree = code_tree(cwd)
    for raw in paths:
        if tree:
            break
        try:
            path = local_path(cwd, raw)
            if path.exists():
                tree = code_tree(path if path.is_dir() else path.parent)
        except (OSError, ValueError):  # inline code isn't a path
            pass
    return tree


def python_problem(words: list[str], exe: str, command: str, assigned: dict[str, str], cwd: Path,
                   tree: target.Target) -> bool:
    """Whether this python, pytest or uv call in a target's code tree should go through swarms.py run."""
    package = tree.code.package
    if exe in ("python", "py") and len(words) > 1 and all(w in VERSION_FLAGS for w in words[1:]):
        return False  # python3 --version runs no code
    if exe == "uv" and words[1:2] == ["pip"]:
        return False  # uv pip manages packages, as python -m pip does
    if exe not in ("python", "py"):
        return True  # pytest, uvx and the rest of uv run the tree's code
    kind, what = python_target(words)
    if kind == "-m":
        return what.split(".")[0] in TEST_MODULES | {package}
    if kind in ("-c", "-"):  # the code is inline or in a heredoc, so the command text shows its imports
        return bool(imports(package).search(command))
    script = re.sub(r"\$\{?(\w+)\}?", lambda m: assigned.get(m.group(1), m.group(0)), what)
    if Path(script).name == "swarms.py" or what in ("$T", "${T}"):
        return False
    path = local_path(cwd, script)
    top = run_git(path.parent, "rev-parse", "--show-toplevel")
    if top and code_tree(path.parent) is tree:
        return True  # a script of the tree's own, such as api/api.py, runs its code even without importing it
    try:  # a script elsewhere that can be read and doesn't import the package is fine
        return bool(imports(package).search(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return True


def check(command: str, cwd: Path, event: dict | None = None, changed: list[str] | None = None) -> str:
    """The reason to block this command, or '' to allow it. The hook's event gives the session's model and transcript.
    `changed` collects the git subcommands that change a branch, here and in a bash -c inside."""
    event = event or {}
    changed = [] if changed is None else changed
    parsed = segments(command)
    pushes = sum(1 for w, _ in parsed if is_push(unwrap(w)[1], cwd))
    # The override counts only as an unquoted comment on the call's one push.
    override = pushes == 1 and OVERRIDE.search(command)
    ps_env: dict[str, str] = {}
    assigned: dict[str, str] = {}
    for words, comment in parsed:
        if words[0].lower().startswith("$env:"):  # PowerShell's $env:GH_REPO = '...', applied in order
            name, _, value = " ".join(words)[5:].partition("=")
            ps_env[name.strip().upper()] = value.strip()
            continue
        env, words = unwrap(words)
        if not words or words[0] == "export":
            assigned.update(env)  # NAME=value on its own sets a shell variable for later commands
            assigned.update(w.split("=", 1) for w in words[1:] if "=" in w)
            continue
        env = {**ps_env, **{k: v for k, v in assigned.items() if k == "GH_REPO"}, **env}
        exe = exe_name(words[0])
        if exe in SHELLS and "-c" in words[1:-1]:  # bash -c '<script>': check the script
            reason = check(words[words.index("-c") + 1], cwd, event, changed)
            if reason:
                return reason
            continue
        if exe in ("cd", "set-location", "pushd", "sl") and len(words) > 1:
            cwd = local_path(cwd, words[1])
            continue
        if exe == "git":
            where, sub, rest = git_parts(words, cwd)
            if sub == "stash" and rest[:1] not in (["list"], ["show"]):
                return "git stash is shared with other sessions (AGENTS.md). Commit to a temporary branch instead."
            if not read_only(sub, rest) and is_main_clone(where):
                return (f"git {sub} in the main clone {where}. Other sessions and scheduled jobs share it; "
                        "run only fetch and worktree there, and work in a worktree (AGENTS.md).")
            reason = sub == "push" and default_branch_push(where, rest)
            if reason:
                return reason
            worked_on = TARGETS.of_tree(where)[0] if sub in MAKES_COMMITS else None
            if worked_on and sub == "push" and changed:
                return (f"Run this push in its own call, after the `git {changed[-1]}`. The checks read the branch before the "
                        "call starts, so they would miss what that command changes.")
            if not read_only(sub, rest) and sub not in ("add", "push"):
                changed.append(sub)
            refused = worked_on and sub != "push" and "--abort" not in rest and session_model_problem(worked_on, event)
            if refused:
                return (f"git {sub} on a Swarms branch from {refused}. {worked_on.maintainer} closes the PR for it, a rebase "
                        f"included. Do this in a thread on `{worked_on.start_model}`.")
            pushed = sub == "push" and code_tree(where)
            if pushed and SWARMS_TOOLS.exists():
                if not pushes_only_head(rest):
                    return ("Push `HEAD` from the worktree (`git push origin HEAD:refs/heads/<branch>`), so the "
                            "test-budget and style checks see the commits that go out.")
                if not (override and "budget-override:" in comment):
                    failures = push_gate(where, pushed.name)
                    if failures:
                        return ("The commits fail the test-budget or style check, so this push is blocked. Fix the lines named "
                                "below, commit and push again. In a full stop run that will explain a test-budget "
                                "failure in the approval question, end the push with "
                                "`# budget-override: <reason>`.\n\n" + failures)
            if worked_on and sub == "push" and SWARMS_TOOLS.exists():
                reason = model_gate(where, worked_on, rest, event)
                if reason:
                    return reason
        elif exe in PYTHONS and (tree := python_tree(words, cwd)):
            if python_problem(words, exe, command, assigned, cwd, tree):
                return (f"Run {tree.code.label} code through `swarms.py run --tree <tree> -- <command>` "
                        "(verify-swarms). It turns telemetry off, blanks the API keys and checks that "
                        f"{tree.code.package} imports from the tree under test.")
        elif exe == "gh" and len(words) >= 3:
            area, verb = gh_api_call(words) if words[1] == "api" else (words[1], words[2])
            if (area, verb) == ("pr", "merge") and (words[1] == "api" or targets_swarms(words, env, cwd)):
                return "Kye is the only one who merges PRs on the target repos (AGENTS.md)."
            if (area, verb) in (("pr", "create"), ("issue", "create")) and (
                    words[1] == "api" or targets_swarms(words, env, cwd)):
                return (f"gh {area} create on a target repo skips the approval checks. Use "
                        "`swarms.py publish` for PRs and `swarms.py open-issue` for issues.")
    return ""


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    given, cwd = event.get("tool_input") or {}, Path(event.get("cwd") or os.getcwd())
    tool = event.get("tool_name") or ""
    with contextlib.suppress(AttributeError):  # the FAIL lines quote PR text, which a cp1252 console can't print
        sys.stderr.reconfigure(errors="replace")
    reason = launch_problem(tool, given, cwd, event) if tool.endswith(LAUNCHES) else check(given.get("command") or "", cwd, event)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    if PROFILE_ERROR:  # shown to Khalil without blocking the call
        print(PROFILE_ERROR, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
