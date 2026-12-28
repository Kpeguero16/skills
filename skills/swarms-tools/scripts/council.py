"""The owner writes the record. Each reply echoes its dispatch, even if the spec changed."""
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

MODELS = {"proof": ("sol", "hydrogen"), "kye": ("opus", "sonnet"),
          "minimalist": ("hydrogen", "sol"), "portfolio": ("sonnet", "opus")}
STAND_INS = {"proof": "sonnet", "minimalist": "sonnet"}  # when neither of the seat's own models can run

TRIGGERS = ["public-api", "dependency", "size", "security"]


def parser(sub, command):
    p = sub.add_parser("council", help="record and check direction in a task folder")
    p.set_defaults(func=command)
    p.add_argument("action", choices=["init", "dispatch", "save", "check", "update", "status",
                                      "decide", "retry", "legacy", "migrate"])
    p.add_argument("task", type=Path)
    p.add_argument("args", nargs="*")
    p.add_argument("--source")
    p.add_argument("--owner")
    p.add_argument("--issue")
    p.add_argument("--repo", choices=["code", "docs"], default="code")
    p.add_argument("--ask-me", action="store_true")
    p.add_argument("--trigger", action="append", choices=TRIGGERS)
    p.add_argument("--question", type=Path)
    p.add_argument("--answer")
    p.add_argument("--unavailable", help="the usage limit or sign-in error that stopped the last model")
    p.add_argument("--push", action="store_true")
    p.add_argument("--changes", help="what the council changed in the spec")


def require(ok, message):
    if not ok:
        raise SystemExit("FAIL " + message)


def read(path):
    require(path.is_file(), f"missing {path}")
    return path.read_text(encoding="utf-8")


def load(task):
    return json.loads(read(task / "item.json"))


def write(task, item):
    tmp = task / "item.json.tmp"
    tmp.write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
    tmp.replace(task / "item.json")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def revision(task, item):
    spec = read(task / "spec.md")
    require(spec.strip(), "empty spec")
    if item["mode"] == "new" and item.get("number"):
        spec = re.sub(rf"(?im)^Issue: #{item['number']}$", "Issue: new", spec, count=1)
    facts = {k: v for k, v in item.items() if k not in ("runs", "decisions", "number", "opened", "changes", "approved_at")}
    return digest(json.dumps(facts, sort_keys=True) + "\n" + spec)


def latest(item, rev):
    return {r["seat"]: r for r in item["runs"] if r["revision"] == rev}


def require_active(item, finishing=None):
    require(not any(d["result"] == "drop" for d in item["decisions"]), "dropped item")
    for run in item["runs"]:
        if run.get("standing") and finishing != (run["revision"], str(run["round"])):
            raise SystemExit(f"FAIL drop item, standing blocker from {run['seat']}")


def dispatch(item, rev, seat, number, model):
    require_active(item, (rev, number))
    require(seat in MODELS and model in MODELS[seat] and model != item["owner"], f"invalid model for {seat}")
    previous = latest(item, rev).get(seat)
    require(not previous or "reply" in previous, "pending dispatch, use retry")
    runs = item["runs"]
    last = runs[-1] if runs else {}
    current = last.get("round", 0)
    requested = last.get("requested", False)
    ruling = number == "ruling"
    if ruling:
        require(current == 3 and previous and previous["round"] == 3 and previous.get("blocker")
                and not previous["ruling"] and not previous["standing"], "only a new round 3 blocker gets a ruling")
        n = 3
    else:
        require(number.isdecimal(), "invalid round")
        n = int(number)
        if last.get("revision") != rev:
            prior = last.get("revision")
            requested = any(answer(item, kind, prior) == "change" for kind in ("split", "escalation"))
            if requested:
                require(n == current + 1, "requested revision needs the next round")
                require(not latest(item, rev), "requested revision needs a new spec")
            elif current and n == 1:
                # Rework or a trigger discovered during coding starts a fresh council.
                check_votes(item, prior)
            else:
                require(n == current + 1, "new revision needs the next round")
                require(current < 3 and not last.get("requested"), "revision needs Khalil's change request")
        else:
            require(not any(answer(item, kind, rev) == "change" for kind in ("split", "escalation")),
                    "revise the spec first")
            require(n == current or (not requested and n == current + 1 and n <= 3), "invalid round")
            if n > current:
                require(round_finished(latest(item, rev)), "missing seat")
            if previous:
                require(previous["round"] < n and previous.get("verdict") == "CHANGES",
                        "only seats with open findings rerun")
    run = dict(seat=seat, round=n, requested=requested, ruling=ruling, model=model, revision=rev)
    header = f"{item['item']} {seat} {number} {model} {rev}"
    require(all(r["header"] != header for r in item["runs"]), "duplicate dispatch")
    item["runs"].append(dict(run, header=header))
    print(header)


def next_model(item, seat, previous, unavailable):
    """One more try for the first model unless it's unavailable, then each model the seat hasn't tried this round."""
    if previous.get("attempt", 1) == 1 and not unavailable:
        return previous["model"]
    tried = {r["model"] for r in item["runs"]
             if all(r[k] == previous[k] for k in ("seat", "revision", "round", "ruling")) and "reply" not in r}
    return next((m for m in (*MODELS[seat], STAND_INS.get(seat)) if m and m != item["owner"] and m not in tried), None)


def retry(item, rev, seat, model, words=None, unavailable=None):
    previous = latest(item, rev).get(seat)
    require(previous and "reply" not in previous, "no pending dispatch")
    count = previous.get("attempt", 1) + 1
    if words:
        # Khalil named a model outside the seat's pair, so keep his words with the run.
        # init keeps an owner it doesn't know as typed, so match names inside each other and refuse a bare vendor.
        owner = item["owner"]
        require(re.fullmatch("[a-z]+", model) and model not in owner and owner not in model
                and model not in ("claude", "gpt", "gemini"), f"invalid model for {seat}")
    else:
        expected = next_model(item, seat, previous, unavailable)
        require(expected, f"no model left for {seat}, stop and ask Khalil")
        require(model == expected, f"{seat} goes to {expected} next, ask Khalil before using another model")
    previous["failed"] = True
    header = f"{item['item']} {seat} retry-{count} {previous['round']} {model} {rev}"
    item["runs"].append(dict(previous, failed=False, header=header, model=model, attempt=count, substitute=words))
    if unavailable:
        previous["unavailable"] = unavailable
    print(header)


def save(item, reply):
    lines = [line for line in reply.strip().splitlines() if line.strip()]
    require(len(lines) >= 2, "missing dispatch or verdict")
    header, verdict, *findings = lines
    run = next((r for r in item["runs"] if r["header"] == header and "reply" not in r and not r.get("failed")), None)
    require(run, "no matching dispatch")
    require(verdict in ("APPROVE", "CHANGES"), "expected APPROVE or CHANGES")
    levels, triggers = [], []
    for line in findings:
        if line.startswith("note "):
            continue
        level = line.split(" ")[0]
        if level == "trigger":
            name = line.split(" ")[1:2]
            require(name and name[0] in TRIGGERS and re.search(r"\S+:\d+\b|`.+`", line),
                    f"trigger needs one of {', '.join(TRIGGERS)} and command or file:line")
            triggers += name
            continue
        require(level in ("blocker", "should", "nit") and re.search(r"\S+:\d+\b|`.+`", line),
                "finding needs severity and command or file:line")
        levels.append(level)
    changes = bool({"blocker", "should"}.intersection(levels))
    require(changes == (verdict == "CHANGES") or levels and set(levels) == {"nit"}, "invalid findings")
    prior = [r for r in item["runs"] if r["seat"] == run["seat"] and r["revision"] == run["revision"]
             and "reply" in r]
    previous = {line for line in prior[-1]["reply"].splitlines() if line.startswith("blocker ")} if prior else set()
    resolved = {line.removeprefix("note resolved ") for line in findings if line.startswith("note resolved ")}
    upheld = previous - resolved or previous.intersection(findings)
    run["standing"] = "blocker" in levels and (
        run.get("requested") or run["round"] > 3 or run["ruling"] or bool(upheld)
    )
    run.update(reply=reply, verdict="CHANGES" if changes else "APPROVE", blocker="blocker" in levels)
    if triggers:
        run["triggers"] = triggers


def complete(votes):
    return len(votes) == len(MODELS) and all("verdict" in v for v in votes.values())


def round_finished(votes):
    if not complete(votes):
        return False
    current = max(v["round"] for v in votes.values())
    return all(v["round"] == current or v["verdict"] == "APPROVE" for v in votes.values())


def split(votes):
    return (round_finished(votes) and any(v["round"] >= 3 or v.get("requested") for v in votes.values())
            and not any(v["blocker"] for v in votes.values())
            and any(v["verdict"] == "CHANGES" for v in votes.values()))


def answer(item, kind, rev):
    return next((d["result"] for d in reversed(item["decisions"])
                 if d["kind"] == kind and d["revision"] == rev), None)


def named_triggers(item):
    """Triggers a seat named. They stay on its run, since adding one to the item's own would void the votes."""
    return sorted({t for r in item["runs"] for t in r.get("triggers", ())} - set(item["triggers"]))


def summary(item, rev):
    votes = latest(item, rev)
    named = {s: " on Khalil's word" if v.get("substitute") else " standing in" if v["model"] == STAND_INS.get(s) else ""
             for s, v in votes.items()}
    seats = ", ".join(f"{s} {v.get('verdict', 'pending')} ({v['model']}{named[s]}, round {v['round']})"
                      for s, v in votes.items())
    found = named_triggers(item)
    return (f"Council {seats}. Changes: {item['changes'].get(rev, 'none')}"
            + (f". Triggers a seat named: {', '.join(found)}" if found else ""))


def check_votes(item, rev):
    votes = latest(item, rev)
    require_active(item)
    decision = answer(item, "split", rev)
    require(decision != "change" and answer(item, "escalation", rev) != "change", "change requested")
    if not (split(votes) and decision == "approve"):
        for seat in MODELS:
            require(votes.get(seat, {}).get("verdict") == "APPROVE", f"{seat} missing approval on {rev}")


def check(item, rev, push=False):
    check_votes(item, rev)
    if item["ask"] or item["triggers"] or named_triggers(item):
        require(answer(item, "escalation", rev) == "approve", f"missing escalation approval on {rev}")
    if push:
        require(item.get("number") or item["mode"] == "security", "missing recorded issue")
    return summary(item, rev)


def record_approval(task, item):
    """Keep the first time direction passed. Items from before approved_at existed have no key and stay without one,
    since a later approval would look like their first."""
    if item.get("approved_at", "") is not None:
        return
    try:
        check(item, revision(task, item))
    except SystemExit:
        return
    item["approved_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def early_commits(item, commits):
    """The SHAs of GitHub's commits written before direction was approved, by author date, which a rebase keeps."""
    if not item.get("approved_at"):
        return []
    approved = dt.datetime.fromisoformat(item["approved_at"])
    return [c["sha"] for c in commits
            if dt.datetime.fromisoformat(c["commit"]["author"]["date"].replace("Z", "+00:00")) < approved]


def decide(a, item, rev):
    require(len(a.args) == 2 and a.question and (a.answer or "").strip(), "give kind result --question --answer")
    kind, result = a.args
    require(kind in ("split", "escalation", "issue") and result in ("approve", "change", "drop"), "bad decision")
    votes = latest(item, rev)
    if kind == "split":
        require(answer(item, kind, rev) != "change", "revise the spec first")
        last_blocker = round_finished(votes) and any(v["round"] == 3 and v["blocker"] and not v["standing"]
                                               for v in votes.values())
        require(split(votes) or (last_blocker and result != "approve"), "not a qualifying split")
    else:
        if kind == "escalation":
            require(answer(item, kind, rev) != "change", "revise the spec first")
            check_votes(item, rev)
        else:
            check(item, rev)
            require(item["mode"] == "new" and not item.get("number"), "not a new issue")
            draft = read(a.task / "issue.md")
            rev = digest(draft)
    question = read(a.question)
    require(rev in question, f"question must show revision {rev}")
    if kind == "issue":
        require(draft.strip() in question, "show the whole issue draft")
    item["decisions"].append(dict(kind=kind, result=result, revision=rev, question=question, answer=a.answer))


def run(a):
    task = a.task
    if a.action == "init":
        require(a.source and a.owner and a.issue, "give --source --owner --issue")
        if (task / "item.json").exists():
            require("legacy" in load(task), "item already exists")
        owner = a.owner.strip().lower()
        for family in sorted({model for pair in MODELS.values() for model in pair}):
            if re.search(rf"\b{family}\b", owner):
                owner = family
                break
        item = dict(item=task.resolve().name, target=a.t.name, source=a.source, owner=owner,
                    repo=a.repo, mode=a.issue, runs=[], decisions=[], ask=a.ask_me, triggers=a.trigger or [], changes={},
                    approved_at=None)
        if a.issue not in ("new", "security"):
            require(re.fullmatch("[1-9][0-9]*", a.issue), "invalid issue")
            item["number"] = int(a.issue)
    else:
        item = load(task)
        require("legacy" not in item, "legacy PR only, use init for a rework")
        require(not a.target_given or item["target"] == a.t.name, "target mismatch")
        if a.action == "update":
            item["triggers"] = sorted(set(item["triggers"] + (a.trigger or [])))
            item["ask"] |= a.ask_me
    if a.action == "save":
        require(len(a.args) == 1, "give reply file")
        save(item, read(Path(a.args[0])))
    else:
        rev = revision(task, item)
        if a.changes:
            item["changes"][rev] = a.changes
        if a.action == "status":
            print(rev, summary(item, rev))
            if (task / "issue.md").exists():
                print("Issue", digest(read(task / "issue.md")))
            return
        if a.action == "decide":
            decide(a, item, rev)
        elif a.action == "retry":
            require(len(a.args) == 2, "give seat model")
            retry(item, rev, *a.args, (a.answer or "").strip() or None, (a.unavailable or "").strip() or None)
        elif a.action == "dispatch":
            require(len(a.args) == 3, "give seat round model")
            dispatch(item, rev, *a.args)
        elif a.action == "check":
            print(check(item, rev, a.push), rev)
            return
        else:
            print(rev)
    record_approval(task, item)
    write(task, item)
