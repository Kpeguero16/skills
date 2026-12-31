#!/usr/bin/env python3
"""Check every skill in skills/. Exit 1 on any error. Run from anywhere: python3 scripts/check_skills.py

- Frontmatter: `name` matches the folder, and `description` is there and under 1,024 characters.
- Invocation: `disable-model-invocation: true` and agents/openai.yaml's `allow_implicit_invocation: false` agree.
- Links: every `../<skill>/<path>` a skill names exists in this repo, down to the file.
- CLI: every swarms.py call in backticks or a code block names a real command, subcommand and flags.
- Writing, for skills written here, the README, its docs pages, the instruction files, DECISIONS.md and
  GLOSSARY.md: no em dashes, en dashes, curly quotes or unslop rule 7 words.
  A skill folder with its own LICENSE is someone else's (unslop, Theo's tstack copies) and keeps its upstream text.
- Upstream guidance, for skills written here, the README, its docs pages and the instruction files: no copy of the title type
  to label table, a labels line with values or placeholders, a formatter setting with its value, the
  disclosure line or commit trailer with its text, or the API's docs wording. The profiles and checks own
  those. Naming one in backticks, such as the `Labels:` line or `--line-length`, is fine.
- The skill table in docs/skills.md lists every skill.
"""
from __future__ import annotations

import argparse
import functools
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
SCRIPTS = SKILLS / "swarms-tools/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import target  # noqa: E402  (each target's facts, as swarms.py and the hooks read them)

swarms = sys.modules.get("swarms_cli")  # the tests load swarms.py once under this name; share that copy
if swarms is None:
    spec = importlib.util.spec_from_file_location("swarms_cli", SCRIPTS / "swarms.py")
    swarms = sys.modules["swarms_cli"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(swarms)


# The pages the README links to for the detail.
PAGES = tuple(f"docs/{name}.md" for name in
              ("daily-run", "approvals", "tasks-root", "setup", "guards", "skills", "credits"))


def frontmatter(text: str) -> dict[str, str]:
    """The small YAML subset skills use: key: value, quoted values, and >- or | blocks."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m and not line.startswith((" ", "\t")):
            key, value = m.group(1), m.group(2).strip()
            if value in (">", ">-", "|", "|-"):
                value = ""
            elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1].replace('\\"', '"')
            out[key] = value
        elif key and line.strip():
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def implicit_policy(skill: Path) -> bool | None:
    path = skill / "agents" / "openai.yaml"
    if not path.exists():
        return None
    m = re.search(r"allow_implicit_invocation:\s*(true|false)", path.read_text(encoding="utf-8"))
    return None if not m else m.group(1) == "true"


LINK = re.compile(r"\.\./([a-z0-9-]+)/([A-Za-z0-9_./-]*)")


def link_errors(rel: str, body: str) -> list[str]:
    """Each ../<skill>/<path> must name a skill in this repo, and the file or folder after it must exist."""
    errors = []
    for skill, rest in sorted(set(LINK.findall(body))):
        rest = rest.rstrip(".")  # a path that ends a sentence
        if not (SKILLS / skill).is_dir():
            errors.append(f"{rel}: names ../{skill}/, which isn't a skill in this repo")
        elif rest and not (SKILLS / skill / rest).exists():
            errors.append(f"{rel}: names ../{skill}/{rest}, which doesn't exist")
    return errors


CALL = re.compile(r"(?:\$T|swarms\.py)\s+(.+)")
WORD = re.compile(r"[a-z][a-z-]*")


def subcommands(parser: argparse.ArgumentParser) -> dict:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def call_errors(rel: str, call: str, parser: argparse.ArgumentParser) -> list[str]:
    """One `$T <command> [<subcommand>] [--flags]` call checked against swarms.py's parser."""
    tokens = call.split()
    if not tokens or not WORD.fullmatch(tokens[0]):
        return []  # a placeholder such as <command>
    commands = subcommands(parser)
    if tokens[0] not in commands:
        return [f"{rel}: swarms.py has no command `{tokens[0]}`"]
    p, name, rest = commands[tokens[0]], tokens[0], tokens[1:]
    # ledger and publish take their action (sync, add, post...) as a positional with choices.
    choices = next((a.choices for a in p._actions if not a.option_strings and a.choices), None)
    if choices and rest and WORD.fullmatch(rest[0]):
        if rest[0] not in choices:
            return [f"{rel}: swarms.py {name} has no action `{rest[0]}`"]
        name, rest = f"{name} {rest[0]}", rest[1:]
    errors = []
    for token in rest:
        if token == "--":
            break  # what follows is the command being run
        m = re.match(r"[\[(]*(--[a-z0-9-]+)", token)
        if m and m.group(1) not in p._option_string_actions:
            errors.append(f"{rel}: swarms.py {name} has no flag `{m.group(1)}`")
    return errors


def cli_errors(rel: str, body: str, parser: argparse.ArgumentParser) -> list[str]:
    """Every swarms.py call written in backticks or a code block must name a real command, subcommand and flags."""
    errors, fenced = [], False
    for line in re.sub(r"\\\n\s*", " ", body).splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        spans = [line] if fenced else re.findall(r"`([^`]+)`", line)
        if rel.endswith("swarms-tools/SKILL.md") and line.startswith("| `"):
            spans.append("$T " + spans[0])  # the command table leaves out $T
        for span in spans:
            for m in CALL.finditer(span):
                errors.extend(call_errors(rel, m.group(1), parser))
    return errors


@functools.cache
def upstream_patterns() -> list[tuple[re.Pattern, str]]:
    """Built on first use, so a broken profile fails the skills check and not every import of this module."""
    pairs = sorted({(kind, label) for t in target.load().values() for kind, labels in t.title_types.items()
                    for label in labels})
    pair = "|".join(rf"\b{kind}\b[`\s|,]{{1,6}}(?:is\s+)?`?{label}\b`?" for kind, label in pairs)
    # One pair in a table row, a pair with the label in backticks, or two pairs in a row, is the table.
    # A lone pair in prose ("a FIX bug report") is not.
    marked = "|".join(rf"\b{t}\b`?\s*\|\s*`?{label}\b|\b{t}\b[`\s|,]{{1,6}}(?:(?:is|are)\s+)?`{label}`"
                      for t, label in pairs)
    return [
        (re.compile(rf"{marked}|(?:{pair})[\s|,;]+(?:and\s+)?(?:{pair})"), "restates the title type to label table"),
        (re.compile(r"Labels\s*:\s*[<\w]"), "restates the labels line"),
        (re.compile(r"--line-length[\s=]+\d|line-length\s*=\s*\d|\s-l\s*\d"), "restates a formatter setting"),
        (re.compile(r"Generated with\s*\[?[A-Z]|(?i:Co-Authored-By):\s*[^\s`]"), "restates the disclosure line"),
        (re.compile(r"Docs: checked|no docs for security fixes"), "restates the docs rule"),
    ]


def upstream_errors(rel: str, body: str) -> list[str]:
    """Lines that copy Kye's upstream guidance, which the profiles and checks own instead."""
    return [f"{rel}:{n}: {msg}; point to `swarms.py rules`, the profile or the check"
            for n, line in enumerate(body.splitlines(), 1) for pattern, msg in upstream_patterns() if pattern.search(line)]


def main() -> int:
    errors: list[str] = []
    sizes = []
    parser = swarms.build_parser()
    names = sorted(p.name for p in SKILLS.iterdir() if (p / "SKILL.md").exists())
    vocabulary = swarms.unslop_vocabulary()
    if not vocabulary:
        errors.append("skills/unslop/SKILL.md rule 7 not found; the writing check has no word list")
    for name in names:
        skill = SKILLS / name
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        sizes.append((len(text.encode("utf-8")), name))
        meta = frontmatter(text)
        where = f"skills/{name}/SKILL.md"
        if meta.get("name") != name:
            errors.append(f"{where}: frontmatter name is {meta.get('name')!r}, expected {name!r}")
        description = meta.get("description", "")
        if not description:
            errors.append(f"{where}: no description, so the skill never registers")
        elif len(description) > 1024:
            errors.append(f"{where}: description is {len(description)} characters; the limit is 1,024")
        disabled = meta.get("disable-model-invocation", "false").lower() == "true"
        implicit = implicit_policy(skill)
        if disabled and implicit is not False:
            errors.append(f"{where}: disable-model-invocation is true, but agents/openai.yaml doesn't set allow_implicit_invocation: false, so Codex can still start it")
        if implicit is False and not disabled:
            errors.append(f"{where}: agents/openai.yaml blocks implicit invocation, but Claude can still start it; set disable-model-invocation: true")
        for path in sorted(skill.rglob("*.md")):
            body = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT).as_posix()
            errors.extend(link_errors(rel, body))
            errors.extend(cli_errors(rel, body, parser))
            if (skill / "LICENSE").exists():
                continue
            errors.extend(upstream_errors(rel, body))
            for line, msg in swarms.lint_text(body, vocabulary=vocabulary):
                errors.append(f"{rel}:{line}: {msg}")
    table = (ROOT / "docs/skills.md").read_text(encoding="utf-8")
    for name in names:
        if f"| `{name}` |" not in table:
            errors.append(f"docs/skills.md: the skill table doesn't list `{name}`")
    for doc in ("README.md", *PAGES, "AGENTS.md", "global/AGENTS.md", "swarms/RULES.md", "swarms/DECISIONS.md", "GLOSSARY.md"):
        body = (ROOT / doc).read_text(encoding="utf-8")
        errors.extend(cli_errors(doc, body, parser))
        if not doc.endswith(("DECISIONS.md", "GLOSSARY.md")):  # these record what Kye said, and name its terms
            errors.extend(upstream_errors(doc, body))
        for line, msg in swarms.lint_text(body, vocabulary=vocabulary):
            errors.append(f"{doc}:{line}: {msg}")

    for size, name in sorted(sizes, reverse=True):
        print(f"{size:6d} bytes  {name}")
    for e in errors:
        print(f"ERROR {e}")
    print(f"{len(names)} skills, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
