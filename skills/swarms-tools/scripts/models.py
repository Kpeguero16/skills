"""Which models a commit message or a PR body credits, and whether a Target's maintainer accepts them.

The accepted models are in each Profile, `models.accepted`: a family and the oldest version of it that passes. A model
that isn't there is refused, and so is a credit with no version. swarms.py runs this over commits and PR bodies, and
the guard hook also over the models that worked in the session. Only credits are read, meaning co-author trailers and
the 🤖 line, so a model named in test evidence is never a finding.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

VERSION = r"(\d+(?:[.-]\d{1,2})?(?!\d))"  # 5, 5.5, 5-5; not the date that ends claude-opus-4-20250514
TIERS = "sol|terra|luna|astra|mini|nano|flash|lite|pro|max|ultra|turbo|codex"
MODELS = [
    re.compile(rf"\bclaude[\s-]+{VERSION}(?:[\s-]+(?P<known>[a-z]+))?", re.I),  # Claude 3.5 Sonnet, Claude 4
    # Claude Opus 5.5, claude-opus-5-5, Opus 5.5, and a family this file has never heard of. Claude Code is a harness.
    re.compile(rf"\b(?:claude[\s-]+(?!code\b|and\b|with\b)(?P<new>[a-z]+)|(?P<known>opus|sonnet|haiku|fable))\b[\s-]*{VERSION}?", re.I),
    re.compile(rf"\b(?P<other>gpt|gemini|grok|llama|deepseek|qwen|kimi|glm|mistral)[\s-]*{VERSION}?"
               rf"(?P<tier>(?:-[a-z]+|\s+(?:{TIERS})\b)*)", re.I),
]
TRAILER = re.compile(r"^[ \t]*co-authored-by:[ \t]*(.+?)[ \t]*$", re.I | re.M)
# A co-author that is a coding agent and not a person.
AGENT = re.compile(r"\b(?:claude|anthropic|openai|codex|chatgpt|gpt|gemini|cursor|cursoragent|copilot|devin|windsurf|aider|"
                   r"jules|opencode|grok|opus|sonnet|haiku|fable)\b", re.I)
WORK_TOOLS = {"Edit", "Write", "NotebookEdit"}
WORK_GIT = re.compile(r"\bgit\b[^\n;&|]*\s(?:commit|rebase|cherry-pick|merge|am|revert|apply|push)\b")


@dataclass(frozen=True)
class Credit:
    """One model as a trailer, a 🤖 line or a session names it. The version is "" when none was given."""

    family: str
    version: str = ""

    def __str__(self) -> str:
        return f"{self.family} {self.version}".strip()


def named(text: str) -> list[Credit]:
    """Every model a credit's text names, once each, in order."""
    text = re.sub(r"\]\([^)]*\)|https?://\S+", "] ", text)
    found = {}
    for pattern in MODELS:
        matches = list(pattern.finditer(text))
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)  # so the next pattern can't read it twice
        for m in matches:
            g = m.groupdict()
            if g.get("other"):
                other = g["other"].upper() if g["other"].lower() in ("gpt", "glm") else g["other"].title()
                family = " ".join([other, *re.findall(r"[a-z]+", (g["tier"] or "").lower())]).strip()
                family = " ".join([other, *(w.title() for w in family.split()[1:])])
            else:
                family = f"Claude {(g.get('known') or g.get('new') or '').title()}".strip()
            version = next((v for v in m.groups() if v and v[0].isdigit()), "")
            found.setdefault(Credit(family, version.replace("-", ".")), m.start())
    return sorted(found, key=found.get)


def commit_credits(message: str) -> list[Credit]:
    """The models a commit message credits. An agent credited with no model is a Credit with no version, unless
    another credit in the same message names one, as when Cursor's own trailer sits beside the model's."""
    out, unnamed = [], []
    for trailer in TRAILER.findall(message):
        if not AGENT.search(trailer):
            continue  # a person
        name = trailer.split("<")[0].strip() or trailer
        models = named(name)
        out += models
        if not models:
            (out if re.search(r"claude\b(?!\s+code)", name, re.I) else unnamed).append(Credit(name))
    out += [c for line in message.splitlines() if line.lstrip().startswith("🤖") for c in named(line)]
    return list(dict.fromkeys(out or unnamed))


def body_lines(body: str, prefix: str) -> list[str]:
    """A PR or issue body's disclosure lines: the ones with the Profile's prefix, or that open with the robot. A code
    block, inline code and an HTML comment hold none."""
    out, fence = [], False
    for line in re.sub(r"<!--.*?-->", "", body, flags=re.S).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and (prefix in re.sub(r"`[^`]*`", "", line) or line.lstrip().startswith("🤖")):
            out.append(line)
    return out


def body_credits(body: str, prefix: str) -> list[Credit]:
    return list(dict.fromkeys(c for line in body_lines(body, prefix) for c in named(line)))


def number(version: str) -> tuple[int, ...]:
    parts = [int(n) for n in version.split(".")]
    return tuple(parts + [0] * (2 - len(parts)))


def refusal(credit: Credit, accepted: dict[str, str]) -> str:
    """Why the maintainer refuses this model, or ""."""
    if not credit.version:
        return f"{credit}, which names no exact model version and counts as refused"
    oldest = accepted.get(credit.family)
    if not oldest:
        return f"{credit}, which isn't an accepted model"
    return f"{credit}, which is older than {credit.family} {oldest}" if number(credit.version) < number(oldest) else ""


def accepted_text(accepted: dict[str, str]) -> str:
    return ", ".join(f"{family} {oldest} or newer" for family, oldest in accepted.items())


def redo(accepted: dict[str, str], start: str) -> str:
    """What to do about a refused model. It never offers changing the credit."""
    return (f"Accepted: {accepted_text(accepted)}. Never remove or change a credit to pass: Kye requires each one to name the "
            "model that did the work, and one refused commit closes the whole PR, a rebase included. Redo the refused "
            f"work in a thread on `{start}`, from the last commit no refused model touched, and credit the model that "
            "redoes it. Rebasing, squashing or cherry-picking the refused commits doesn't redo them.")


def commit_problems(commits: list[tuple[str, str, int]], accepted: dict[str, str]) -> list[str]:
    """What's wrong with (sha, message, parent count) commits. A merge commit may credit nobody: GitHub's Update
    branch button makes those."""
    out = []
    for sha, message, parents in commits:
        credits = commit_credits(message)
        out += [f"commit {sha[:8]} credits {why}" for c in credits if (why := refusal(c, accepted))]
        if not credits and parents < 2:
            out.append(f"commit {sha[:8]} credits no model, which counts as refused")
    return out


def body_problems(body: str, prefix: str, commits: list[tuple[str, str, int]], accepted: dict[str, str]) -> list[str]:
    """What's wrong with the models a body's disclosure line names, alone and against the commits."""
    credits = body_credits(body, prefix)
    if not credits:
        return ["names no exact model version on its disclosure line, which counts as refused"]
    out = [f"credits {why}" for c in credits if (why := refusal(c, accepted))]
    made = dict.fromkeys(c for _, message, _ in commits for c in commit_credits(message) if c.version)
    left = [str(c) for c in made if c not in credits]
    if left:
        out.append(f"leaves out {' and '.join(left)}, which its commits credit; its disclosure line must name every "
                   "model that worked on the PR")
    return out


def session_problems(transcript: str | Path | None, tree: Path, accepted: dict[str, str]) -> list[str]:
    """Refused models that edited files in `tree` or ran git that makes commits, in a Claude Code session or its
    subagents. This finds work no commit credits, such as a rebase, which leaves the old trailers as they were."""
    main = Path(transcript) if transcript else None
    if not main or not main.is_file():
        return []
    found = {}
    for path in [main, *sorted(main.with_suffix("").glob("subagents/**/*.jsonl"))]:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                # A cheap look first: parse only a line that names some refused model, then trust its own model field.
                if '"tool_use"' not in line or not any(
                        refusal(c, accepted) for m in re.findall(r'"model"\s*:\s*"(claude-[^"]+)"', line) for c in named(m)):
                    continue
                try:
                    message = json.loads(line)["message"]
                    content, model = message["content"], message.get("model") or ""
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                why = next((w for c in named(model) if (w := refusal(c, accepted))), "")
                if why and why not in found and isinstance(content, list) and any(
                        use.get("type") == "tool_use" and worked(use, tree) for use in content):
                    found[why] = True
    return list(found)


def worked(use: dict, tree: Path) -> bool:
    """Whether a tool call changed a file in the tree or made or sent commits."""
    given = use.get("input") or {}
    if use.get("name") in WORK_TOOLS:
        path = given.get("file_path") or given.get("notebook_path") or ""
        try:
            return bool(path) and tree.resolve() in Path(path).resolve().parents
        except OSError:
            return True
    return bool(WORK_GIT.search(str(given.get("command") or "")))
