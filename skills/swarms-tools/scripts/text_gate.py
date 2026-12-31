"""The Text gate record: publish.json, the title and body files it names, the gate question as Khalil saw it and
the hashes of what he approved, in one task folder.

Callers load the manifest, read its PR entries, and ask the functions here about the approval. Nothing here
reads beyond the task folder. A refusal is a SystemExit whose message starts with FAIL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

MANIFEST = "publish.json"
GATE_QUESTION = "text-gate.md"  # the text gate question, as Khalil saw it
HASHES = "approved.sha256"


def _raw(task: Path) -> dict:
    path = task / MANIFEST
    if not path.exists():
        raise SystemExit(f"FAIL no {MANIFEST} in {task}")
    return json.loads(path.read_text(encoding="utf-8"))


def _write(task: Path, manifest: dict) -> None:
    (task / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def exists(task: Path) -> bool:
    return (task / MANIFEST).exists()


def create(task: Path, manifest: dict) -> Path:
    """Write a new manifest, never over one that exists. Returns its path."""
    if exists(task):
        raise SystemExit(f"FAIL {task}/{MANIFEST} exists already")
    task.mkdir(parents=True, exist_ok=True)
    _write(task, manifest)
    return task / MANIFEST


def target_name(task: Path) -> str | None:
    """The Target the manifest recorded, None for one from before it did."""
    return _raw(task).get("target")


def load(task: Path, t) -> dict:
    """The manifest with its defaults filled, for the Target `t` it posts to."""
    m = _raw(task)
    ids = []
    for pr in m.get("prs") or []:
        for key in ("id", "repo", "head", "sha", "title", "body"):
            if not pr.get(key):
                raise SystemExit(f"FAIL {MANIFEST}: a PR is missing '{key}'")
        if ":" not in pr["head"]:
            raise SystemExit(f"FAIL {MANIFEST}: head must be owner:branch, got {pr['head']}")
        side = t.side(pr["repo"])
        pr.setdefault("base", side.base if side else "main")
        pr.setdefault("label", side is t.code and bool(t.ai_label))  # wait for the labeler's AI label
        pr.setdefault("labels", [])  # set at create when the target's labels.mode is at-create
        pr.setdefault("drift", "fail")
        ids.append(pr["id"])
    if not ids or len(ids) != len(set(ids)):
        raise SystemExit(f"FAIL {MANIFEST} needs at least one PR, with unique ids")
    return m


def prs(m: dict) -> list[dict]:
    """publish.json's PR entries, in the order they post."""
    return m["prs"]


def security(m: dict) -> bool:
    """Whether publish.json marks the item a security fix."""
    return bool(m.get("security"))


def texts(pr: dict) -> list[str]:
    """Every file that can end up on GitHub for this PR: title, body, and the relabel body."""
    return [pr["title"], pr["body"]] + ([pr["relabel_body"]] if pr.get("relabel_body") else [])


def destinations(m: dict) -> list[dict]:
    """Where each PR posts: its id, repo, head and base."""
    return [{k: pr[k] for k in ("id", "repo", "head", "base")} for pr in prs(m)]


def approved_files(m: dict) -> list[str]:
    """The files an approval covers, the manifest first."""
    files = [MANIFEST]  # where it posts and how it's announced are part of what Khalil approved
    for pr in prs(m):
        files += texts(pr)
    if m.get("approval"):
        files.append(GATE_QUESTION)
    return list(dict.fromkeys(files))


def _flat(text) -> str:
    return re.sub(r"\s+", " ", str(text if text is not None else "")).strip()


def _khalils_answer(question: str, shown: dict[str, str], answer: str | None) -> str:
    """Khalil's reply, word for word. Refuses a question that doesn't show every text in full, ignoring
    whitespace, or an empty reply: only Khalil approves what goes public."""
    unseen = [name for name, text in shown.items() if _flat(text) not in _flat(question)]
    if unseen:
        raise SystemExit(f"FAIL the --question file doesn't show {', '.join(unseen)} in full; "
                         "the question Khalil answers must show every text it approves")
    if not _flat(answer):
        raise SystemExit("FAIL --answer must hold Khalil's reply to that question, word for word")
    return _flat(answer)


def sha256(path: Path) -> str:
    """The hash of a text file with LF endings, so git's CRLF checkout on Windows doesn't change it."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _same_text(path: Path, want: str) -> bool:
    """Whether want is the file's hash. Approvals saved before sha256 ignored line endings hold the hash of the
    raw bytes, which were LF, CRLF or a mix."""
    raw = path.read_bytes()
    crlf = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return want in (sha256(path), hashlib.sha256(crlf).hexdigest(), hashlib.sha256(raw).hexdigest())


def approve(task: Path, t, question: str, answer: str | None, seen: dict[str, str]) -> list[str]:
    """Record Khalil's answer to the question he saw, and hash what it approves. `seen` is the head of each
    repo whose guidance the question showed. Returns the hash lines written."""
    m = load(task, t)
    missing = [f for f in approved_files(m) if f != GATE_QUESTION and not (task / f).exists()]
    if missing:
        raise SystemExit(f"FAIL missing {', '.join(missing)}")
    shown = {name: (task / name).read_text(encoding="utf-8") for pr in prs(m) for name in (pr["title"], pr["body"])}
    for pr in prs(m):  # a claim that a change is internal rests on Khalil's reading of it, so the question says it
        if t.docs_linked and pr["repo"] == t.code.repo and pr.get("public_api") is False:
            shown[f"the claim public_api: false for [{pr['id']}]"] = "public_api: false"
    answer = _khalils_answer(question, shown, answer)
    unshown = [side.repo for side in t.repos if side.repo not in seen]
    if unshown:
        raise SystemExit(f"FAIL the --question file doesn't show `swarms.py rules --target {t.name}` "
                         f"for {', '.join(unshown)}; paste its output into the question")
    (task / GATE_QUESTION).write_text(question, encoding="utf-8")
    raw = _raw(task)
    raw.pop("approved_by", None)
    raw["approval"] = {"question": GATE_QUESTION, "answer": answer,  # hashed with the manifest
                       "upstream": {side.repo: seen[side.repo] for side in t.repos}}
    _write(task, raw)
    lines = [f"{sha256(task / f)}  {f}" for f in approved_files(load(task, t))]
    (task / HASHES).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def approved_at(task: Path) -> dt.datetime | None:
    """When the approved hashes were written on this machine, None when nothing is approved."""
    path = task / HASHES
    return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc) if path.exists() else None


def changes(task: Path, m: dict) -> list[str]:
    """The approved files that changed, went missing or were never hashed since Khalil approved."""
    path = task / HASHES
    if not path.is_file():
        raise SystemExit(f"FAIL missing {path}")
    want = dict(line.split("  ", 1)[::-1] for line in path.read_text(encoding="utf-8").splitlines() if "  " in line)
    return [f for f in approved_files(m) if f not in want or not (task / f).is_file() or not _same_text(task / f, want[f])]


def answered(m: dict) -> bool:
    """Whether the manifest holds Khalil's answer. Only he approves PR text; a reviewer's APPROVE is not one."""
    return bool((m.get("approval") or {}).get("answer"))


def upstream(m: dict) -> dict[str, str] | None:
    """The head of each repo whose guidance Khalil saw when he approved: None with no approval, empty for an
    approval from before the rules watch."""
    if not m.get("approval"):
        return None
    return m["approval"].get("upstream") or {}
