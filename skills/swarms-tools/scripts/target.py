"""Each Target's facts, read from swarms/profiles/, and which Target a repo or a code tree belongs to.

swarms.py, the guard and session hooks and check_skills.py all read Targets here, so they agree. There is no
active Target (docs/adr/0001-no-active-target.md): a caller holds the Target it works on and passes it along.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

# The skills are installed as links to the clone, so resolve() reaches the clone's swarms/profiles/.
PROFILES_DIR = Path(__file__).resolve().parents[3] / "swarms" / "profiles"
# When neither --target nor the working tree names a Target. A Ledger row with no PR and no recorded Target is
# also the Framework's: those rows were written before the API was a Target.
DEFAULT = "framework"
FORK_OWNER = "Kpeguero16"  # whose forks of the Targets' repos the branches go to
NAME = re.compile(r"[\w.-]+")
# What a Profile's docs_rule says about the docs repo. Both take a docs PR beside the code PR. The linked rule also
# has the code body name that PR on a `Docs:` line, and the docs PR open with "Docs for <code repo>#<n>. Merge after it."
DOCS_RULES = ("docs-pr", "docs-pr-linked")


class ProfileError(Exception):
    """A Profile is missing or can't be read."""


@dataclass(frozen=True)
class Repo:
    """A Target's code repo or docs repo. The fields from package to examples are empty on a docs repo."""

    repo: str  # owner/name as GitHub spells it
    label: str
    short: str
    base: str
    clone_env: str
    clone_default: str
    noise_checks: frozenset[str]
    guidance: tuple[str, ...]
    auto_close: tuple[re.Pattern, ...] = ()  # the text its workflows close an outside contributor's issue or PR for
    package: str = ""
    marker: str = ""
    source: str = ""
    tests: str = ""
    examples: str = ""

    def clone(self) -> Path:
        """This machine's main clone of the repo: the folder clone_env names, else clone_default under home."""
        return Path(os.environ.get(self.clone_env) or (Path.home() / self.clone_default)).expanduser()

    def named_by(self, spelling: str) -> bool:
        """Whether a URL, remote, path or OWNER/REPO names this repo."""
        return repo_of(spelling) == self.repo.lower()


@dataclass(frozen=True)
class Target:
    """Every fact the checks need about one Target, from its Profile."""

    name: str
    label: str
    maintainer: str
    code: Repo
    docs: Repo
    title_types: dict[str, list[str]]  # title type -> the category labels it allows, the first one preferred
    label_mode: str  # body-line: labels go in the body's first line; at-create: set when the PR opens
    ai_label: str  # "" when the repo has none
    areas: dict[str, list[str]]  # area label -> the path prefixes .github/labeler.yml gives it
    issue_link: tuple[str, ...]
    issue_link_lines: int  # 0: the issue link may sit anywhere in the body
    docs_rule: str
    proof: str
    ci: str
    body_edit: str
    test_floor: int
    disclosure: str
    disclosure_model_id: bool
    models: dict[str, str]  # each model family the maintainer accepts -> its oldest accepted version, on both repos
    start_model: str  # the model ID a thread that works on this Target starts on
    body_sections: tuple[str, ...] = ()  # the code PR template's "## " headings, in order; none when the repo has none
    style_guide: str = ""  # "google": new Python follows Google's guide and PEP 8; "" when upstream asks for neither
    security_docs: str = ""  # what a security fix's `Docs:` line says, since it gets no docs PR; "" when the rule has none

    @property
    def docs_linked(self) -> bool:
        """Whether a code PR's body must carry a `Docs:` line that links its docs PR or says none is needed."""
        return self.docs_rule == "docs-pr-linked"

    @property
    def repos(self) -> tuple[Repo, Repo]:
        return self.code, self.docs

    def repo_for(self, kind: str) -> Repo:
        """The docs repo for "docs", else the code repo: how a command's --repo or a docs#N argument picks one."""
        return self.docs if kind == "docs" else self.code

    def side(self, spelling: str) -> Repo | None:
        """This Target's code or docs repo that the spelling names, or None."""
        return next((r for r in self.repos if r.named_by(spelling)), None)


class Targets(dict):
    """Every Target by name, in file order."""

    def owning(self, spelling: str) -> tuple[Target | None, Repo | None]:
        """The Target whose code or docs repo the spelling names, and that repo; (None, None) for any other."""
        for t in self.values():
            side = t.side(spelling)
            if side:
                return t, side
        return None, None

    def of_tree(self, where: Path) -> tuple[Target | None, Repo | None]:
        """The Target of the git tree holding `where`, and which of its repos the tree is: the first remote that
        names a Target's repo, else the first that names our fork of one, else the code repo of a Target whose marker
        file is in the tree."""
        urls = [url for _, url in remotes(where)]
        for url in urls:
            found = self.owning(url)
            if found[0]:
                return found
        for t in self.values():
            for side in t.repos:
                if any(repo_of(url) == f"{FORK_OWNER}/{side.short}".lower() for url in urls):
                    return t, side
        top = probe(where, "rev-parse", "--show-toplevel")
        for t in self.values() if top else ():
            if t.code.marker and (Path(top) / t.code.marker).exists():
                return t, t.code
        return None, None


def probe(where: Path, *args: str) -> str:
    """git's output in `where`, or "" when it fails, takes longer than 10 seconds or `where` isn't in a git
    tree. The quiet way to ask git a question, for the hooks and the installer as well as this file: it never
    raises and never retries. A swarms.py command runs git through gitrun.py instead."""
    try:
        p = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def remotes(where: Path) -> list[tuple[str, str]]:
    """(name, URL) for the fetch and push URL of every remote of the git tree holding `where`, as git resolves
    them, each pair once."""
    pairs = []
    for line in probe(where, "remote", "-v").splitlines():  # "<name>\t<url> (fetch)"; a local path may hold spaces
        name, _, url = line.partition("\t")
        pairs.append((name, re.sub(r" \((fetch|push)\)( \[[^]]*\])?$", "", url)))  # a partial clone adds " [blob:none]"
    return list(dict.fromkeys(p for p in pairs if p[1]))


def _repo(block: dict) -> Repo:
    return Repo(repo=block["repo"], label=block["label"], short=block["short"], base=block["base"],
                clone_env=block["clone"]["env"], clone_default=block["clone"]["default"],
                noise_checks=frozenset(block.get("noise_checks") or ()), guidance=tuple(block.get("guidance") or ()),
                auto_close=tuple(re.compile(p, re.I) for p in block.get("auto_close") or ()),
                **{k: block.get(k, "") for k in ("package", "marker", "source", "tests", "examples")})


def _target(name: str, p: dict) -> Target:
    if p["docs_rule"] not in DOCS_RULES:
        raise ValueError(f"docs_rule {p['docs_rule']!r} is none of {', '.join(DOCS_RULES)}")
    return Target(
        name=name, label=p["label"], maintainer=p["maintainer"], code=_repo(p["code"]), docs=_repo(p["docs"]),
        title_types={t: v if isinstance(v, list) else [v] for t, v in p["title_types"].items()},
        label_mode=p["labels"]["mode"], ai_label=p["labels"]["ai"] or "", areas=p["labels"]["areas"],
        issue_link=tuple(p["issue_link"]), issue_link_lines=p.get("issue_link_lines") or 0,
        docs_rule=p["docs_rule"], proof=p["proof"], ci=p["ci"], body_edit=p["body_edit"],
        test_floor=p["test_budget"]["floor"], disclosure=p["disclosure"]["prefix"],
        disclosure_model_id=p["disclosure"]["model_id"], models=dict(p["models"]["accepted"]),
        start_model=p["models"]["start"], body_sections=tuple(p.get("body_sections") or ()),
        style_guide=p.get("style_guide") or "", security_docs=p.get("security_docs_line") or "")


def load(folder: Path = PROFILES_DIR) -> Targets:
    """Every Target, one per Profile in the folder. Raises ProfileError naming the file at fault."""
    if not folder.is_dir():
        raise ProfileError(f"no target profiles at {folder}. They live in swarms/profiles/ of the skills clone; "
                           "install the skills and hooks as links to the clone, not copies.")
    out = Targets()
    for f in sorted(folder.glob("*.json")):
        try:
            out[f.stem] = _target(f.stem, json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error) as e:
            raise ProfileError(f"the profile {f} can't be read: {type(e).__name__}: {e}") from e
    return out


GITHUB_HOSTS = ("github.com", "www.github.com", "ssh.github.com")
# The third part of a GitHub path that leaves the repo, as in OWNER/REPO/pull/5.
GITHUB_ROUTES = {"pull", "pulls", "issues", "tree", "blob", "commit", "commits", "compare", "actions", "releases"}


def repo_of(spelling: str) -> str:
    """The repo a URL, remote, path or OWNER/REPO names, as lower-case owner/repo; "" when it names none.

    A URL or scp-style remote names a repo only on GitHub, as the two parts after the host, so a PR or issue URL
    names its repo and a GitLab mirror names none. OWNER/REPO/pull/5 names OWNER/REPO. A local path, Windows or
    POSIX, names its last two folders, which is how a test's bare repo stands in for a remote.
    """
    text = (spelling or "").strip().replace("\\", "/")
    drive = re.match(r"[A-Za-z]:/", text)
    url = None if drive else re.match(r"([a-z][a-z0-9+.-]*)://(?:[^@/]*@)?([^/:]*)(?::\d+)?/(.*)", text, re.I)
    scp = None if drive or url else re.match(r"(?:[^@/\s]+@)?([^/:\s]+):(?!/)(.*)", text)
    web = lambda path: re.split(r"[?#]", path, maxsplit=1)[0].split("/")  # a URL's query or #fragment isn't the repo
    on_github = lambda host: host.lower() in GITHUB_HOSTS
    if url and url.group(1).lower() != "file":
        parts = web(url.group(3))[:2] if on_github(url.group(2)) else []
    elif scp:
        parts = web(scp.group(2))[:2] if on_github(scp.group(1)) else []
    else:
        parts = [p for p in (url.group(3) if url else text).split("/") if p]
        local = bool(drive or url or text.startswith(("/", ".")))
        if not local and len(parts) > 2 and "." in parts[0]:  # HOST/OWNER/REPO, as GH_REPO and gh -R take it
            parts = web("/".join(parts))[1:3] if on_github(parts[0]) else []
        elif not local and len(parts) > 2 and parts[2] in GITHUB_ROUTES:
            parts = parts[:2]
        else:
            parts = parts[-2:]
    parts = [p for p in parts if p]
    if len(parts) != 2:
        return ""
    owner, repo = parts[0], re.sub(r"\.git$", "", parts[1], flags=re.I)
    if not (NAME.fullmatch(owner) and NAME.fullmatch(repo)):
        return ""
    return f"{owner}/{repo}".lower()
