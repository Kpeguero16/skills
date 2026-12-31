#!/usr/bin/env python3
"""Draw the README's images, each as a light and a dark SVG.

    python3 scripts/readme_images.py diagrams              # docs/images: the item flow and the day, from the text below
    python3 scripts/readme_images.py charts --out <folder> # the results charts, from public PR data through gh

The diagrams are committed on main, and a test fails when they don't match this script. The charts are not:
.github/workflows/charts.yml redraws them weekly and overwrites the `charts` branch, which the README loads.

The charts read public repos only. For the private Swarms API repo they use the private count that the portfolio
publishes, which is a number and a date, so the README and the portfolio agree. Nothing else about that repo may
appear here. To refresh the count, run scripts/count-private.mjs in the portfolio repo.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUTHOR = "Kpeguero16"
CODE = "kyegomez/swarms"
REPOS = {  # public repos only: everything fetched here is published
    CODE: "Swarms framework",
    "The-Swarm-Corporation/swarms-framework-docs": "Framework docs",
    "The-Swarm-Corporation/swarms-api-docs": "API docs",
}
FIRST_MONTH = date(2026, 10, 1)
PRIVATE_COUNT = "https://raw.githubusercontent.com/Kpeguero16/portfolio/main/data/private-count.json"
MAX_WEEKS = 26

THEMES = {
    "light": dict(surface="#ffffff", card="#f6f8fa", ink="#191919", soft="#57606a", grid="#e7e7e7", axis="#c2c2c2",
                  border="#d0d7de", me="#257de0", me_ink="#ffffff", code="#257de0", docs="#f47230",
                  merged="#6a4ce2", open="#00b894", closed="#ec4647"),
    "dark": dict(surface="#0d1117", card="#161b22", ink="#efefef", soft="#9da7b1", grid="#262c36", axis="#474e58",
                 border="#30363d", me="#2370cd", me_ink="#ffffff", code="#338ced", docs="#e76624",
                 merged="#9887ef", open="#00a888", closed="#eb6263"),
}
WIDTH = 840


# ---------------------------------------------------------------- drawing

def text(x: float, y: float, s: object, fill: str, size: int = 15, weight: int = 400, anchor: str = "start") -> str:
    return (f'<text x="{x:g}" y="{y:g}" fill="{fill}" font-size="{size}" font-weight="{weight}" '
            f'text-anchor="{anchor}">{escape(str(s))}</text>')


def rect(x: float, y: float, w: float, h: float, fill: str, r: float = 0, stroke: str = "") -> str:
    edge = f' stroke="{stroke}"' if stroke else ""
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{r:g}" fill="{fill}"{edge}/>'


def line(points: list[tuple[float, float]], stroke: str, width: float = 1.5, arrow: bool = False) -> str:
    d = "M" + " L".join(f"{x:g} {y:g}" for x, y in points)
    head = ' marker-end="url(#arrow)"' if arrow else ""
    return f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{width:g}" stroke-linejoin="round"{head}/>'


def svg(height: float, title: str, desc: str, body: list[str], c: dict) -> str:
    marker = (f'<defs><marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" '
              f'orient="auto"><path d="M0 0L8 4L0 8z" fill="{c["soft"]}"/></marker></defs>')
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height:g}" width="{WIDTH}" height="{height:g}" '
        'role="img" aria-labelledby="t d" font-family="system-ui, -apple-system, \'Segoe UI\', sans-serif">',
        f'<title id="t">{escape(title)}</title>', f'<desc id="d">{escape(desc)}</desc>', marker,
        rect(0.5, 0.5, WIDTH - 1, height - 1, c["surface"], 10, c["border"]), *body, "</svg>", ""])


# ---------------------------------------------------------------- diagrams

# (phase, [(who, name, two lines of detail)]). `me` boxes are my decisions, `them` is the maintainer's.
FLOW = [
    ("Find", [("agent", "Scan", "issues, meetings, bugs,", "unused code, slow paths"),
              ("agent", "Rank", "by what merged before,", "one lead per item"),
              ("me", "I pick", "the leads worth", "running today"),
              ("agent", "Start", "one thread per item,", "in its own worktree")]),
    ("Decide", [("agent", "Prove", "reproduce the problem", "or drop the item"),
                ("agent", "Spec", "the exact change,", "its limits and its check"),
                ("agent", "Council", "four reviewers who don't", "see each other's verdicts"),
                ("me", "I settle", "splits, escalations", "and new issues")]),
    ("Build", [("agent", "Code", "the smallest change", "that meets the spec"),
               ("agent", "Check", "fails on the base,", "passes on the branch"),
               ("agent", "Review", "code and PR text, by", "GPT Sol, up to 3 rounds"),
               ("me", "I approve", "the exact title and", "body of the PR")]),
    ("Ship", [("agent", "Post", "only if the approved", "text still matches"),
              ("agent", "Follow up", "fix CI failures and", "real review findings"),
              ("them", "Merge", "by the maintainer,", "never by an agent"),
              ("agent", "Record", "the outcome, which", "ranks the next picks")]),
]


def flow(c: dict) -> str:
    left, w, h, gap, top, step = 24, 183, 84, 20, 78, 126
    body = [rect(24, 25, 14, 14, c["card"], 3, c["border"]), text(45, 37, "Agents", c["soft"], 14),
            rect(111, 25, 14, 14, c["me"], 3), text(132, 37, "My decision", c["soft"], 14),
            rect(228, 25, 14, 14, c["surface"], 3, c["ink"]), text(249, 37, "Maintainer", c["soft"], 14)]
    for r, (phase, boxes) in enumerate(FLOW):
        y = top + r * step
        body.append(text(left, y - 9, phase, c["soft"], 14, 600))
        for i, (who, name, one, two) in enumerate(boxes):
            x = left + i * (w + gap)
            fill, edge = {"agent": (c["card"], c["border"]), "me": (c["me"], c["me"]), "them": (c["surface"], c["ink"])}[who]
            ink, soft = (c["me_ink"], c["me_ink"]) if who == "me" else (c["ink"], c["soft"])
            body += [rect(x, y, w, h, fill, 8, edge), text(x + 13, y + 26, name, ink, 17, 600),
                     text(x + 13, y + 48, one, soft, 14), text(x + 13, y + 67, two, soft, 14)]
            if i:
                body.append(line([(x - gap + 2, y + h / 2), (x - 2, y + h / 2)], c["soft"], arrow=True))
        if r + 1 < len(FLOW):  # from the last box, back to the first one of the next phase
            end, start, mid = left + 3 * (w + gap) + w / 2, left + w / 2, y + h + 15
            body.append(line([(end, y + h + 2), (end, mid), (start, mid), (start, y + step - 2)], c["soft"], arrow=True))
    return svg(top + 3 * step + h + 24, "How one item moves",
               ". ".join(f"{phase}: " + "; ".join(f"{name}, {one} {two}" for _, name, one, two in boxes)
                         for phase, boxes in FLOW) + ".", body, c)


WATCHES = ("13:30", "16:30", "19:30", "21:30")


def day(c: dict) -> str:
    def at(clock: str) -> float:
        h, m = map(int, clock.split(":"))
        return 40 + (h + m / 60 - 7) * 48  # 07:00 to 23:00

    axis = 154
    body = [text(816, 38, "Eastern time", c["soft"], 14, anchor="end"),
            f'<circle cx="31" cy="33" r="7" fill="{c["soft"]}"/>', text(45, 38, "Scheduled", c["soft"], 14),
            f'<circle cx="143" cy="33" r="7" fill="{c["me"]}"/>', text(157, 38, "When I ask for it", c["soft"], 14),
            line([(at("7:00"), axis), (at("23:00"), axis)], c["axis"], 2)]

    def event(clock: str, name: str, detail: str, up: bool, me: bool = False) -> None:
        x, y = at(clock), (76 if up else 208)
        body.extend([line([(x, axis), (x, y + 26 if up else y - 18)], c["axis"]),
                     f'<circle cx="{x:g}" cy="{axis}" r="7" fill="{c["me"] if me else c["soft"]}" stroke="{c["surface"]}" stroke-width="2"/>',
                     text(x - 7, y, name, c["ink"], 15, 600), text(x - 7, y + 19, detail, c["soft"], 14)])

    event("7:45", "7:45 Morning status", "which open PRs need me", True)
    event("8:00", "8:00 Today's picks", "up to 13 ranked leads", False)
    event("12:00", "I pick, agents run", "one thread per item, all day", True, me=True)
    for clock in WATCHES:
        event(clock, clock, "", False)
    body.append(text(at(WATCHES[0]) - 7, 227, "Issue watch: leads from the maintainer's new issues", c["soft"], 14))
    event("18:30", "End of day", "standup notes and PR lists", True, me=True)
    body.append(line([(24, 256), (816, 256)], c["grid"], 1))
    for x, when, what in ((24, "Sundays, 18:00", "Retro: up to three proposed changes to the skills"),
                          (430, "Mondays, from 10:00", "Cleanup: merged branches and old worktrees")):
        body += [text(x, 282, when, c["ink"], 15, 600), text(x, 301, what, c["soft"], 14)]
    return svg(322, "A day on the pipeline",
               "7:45 morning status. 8:00 today's picks. Then I pick and agents run one thread per item. Issue watches at "
               + ", ".join(WATCHES) + ". Standup notes and PR lists at the end of the day. A retro on Sundays at 18:00 "
               "and branch cleanup on Mondays from 10:00. All times are Eastern. I start the picks and the end-of-day notes by hand, at no fixed time.", body, c)


# ---------------------------------------------------------------- data

QUERY = """query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 100, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { state createdAt mergedAt repository { nameWithOwner } } }
  }
}"""


def months(today: date) -> list[str]:
    out, d = [], FIRST_MONTH
    while d <= today:
        out.append(d.strftime("%Y-%m"))
        d = (d + timedelta(days=32)).replace(day=1)
    return out


def fetch_prs(today: date) -> list[dict]:
    """Every PR I opened on the public repos. A month at a time, because a search returns 1,000 results at most."""
    repos = " ".join(f"repo:{r}" for r in REPOS)
    prs = []
    for month in months(today):
        q, after, got = f"author:{AUTHOR} is:pr created:{month} {repos}", None, []
        while True:
            cmd = ["gh", "api", "graphql", "-f", f"query={QUERY}", "-f", f"q={q}"] + (["-f", f"after={after}"] if after else [])
            page = json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60).stdout)["data"]["search"]
            got += page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        if len(got) != page["issueCount"]:  # a partial search would publish numbers that are too low
            raise SystemExit(f"{month}: GitHub counts {page['issueCount']} PRs but returned {len(got)}; nothing drawn")
        prs += got
    return prs


def fetch_private_count() -> int:
    with urllib.request.urlopen(PRIVATE_COUNT, timeout=30) as r:
        count = json.load(r)["count"]
    if type(count) is not int or count < 1:
        raise SystemExit(f"{PRIVATE_COUNT} has no valid count; nothing drawn")
    return count


def when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def summarize(prs: list[dict], private: int, today: date) -> dict:
    """The numbers the charts show. The private count is all code, as in the portfolio."""
    if not any(p["mergedAt"] for p in prs):
        raise SystemExit("No merged PRs found; nothing drawn")
    states = {repo: Counter() for repo in REPOS}
    weeks: dict[date, Counter] = {}
    hours = []
    for p in prs:
        repo = p["repository"]["nameWithOwner"]
        states[repo][p["state"].lower()] += 1
        if p["mergedAt"]:
            merged = when(p["mergedAt"])
            monday = merged.date() - timedelta(days=merged.weekday())
            weeks.setdefault(monday, Counter())["code" if repo == CODE else "docs"] += 1
            if repo == CODE:
                hours.append((merged - when(p["createdAt"])).total_seconds() / 3600)
    this_week = today - timedelta(days=today.weekday())
    full, d = [], min(weeks)
    while d < this_week:  # full weeks only, so the last column isn't short because its week isn't over
        full.append((d, weeks.get(d, Counter())["code"], weeks.get(d, Counter())["docs"]))
        d += timedelta(days=7)
    code = states[CODE]["merged"] + private
    docs = sum(s["merged"] for repo, s in states.items() if repo != CODE)
    return dict(asof=today, total=code + docs, code=code, docs=docs, private=private,
                median_hours=statistics.median(hours) if hours else None, weeks=full[-MAX_WEEKS:], states=states)


# ---------------------------------------------------------------- charts

def long_date(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def totals(s: dict, c: dict) -> str:
    hours = f"{s['median_hours']:.1f} h" if s["median_hours"] is not None else "n/a"
    tiles = [("Merged PRs", s["total"], f"{s['private']} in a private repo"), ("Code", s["code"], "framework and API"),
             ("Docs", s["docs"], "framework and API"), ("Median time to merge", hours, "framework code PRs")]
    body = []
    for i, (label, value, note) in enumerate(tiles):
        x = 24 + i * 203
        body += [text(x, 36, label, c["soft"], 15), text(x, 80, value, c["ink"], 38, 600), text(x, 105, note, c["soft"], 14)]
        if i:
            body.append(line([(x - 18, 22), (x - 18, 106)], c["grid"], 1))
    body.append(text(24, 138, f"As of {long_date(s['asof'])}", c["soft"], 13))
    return svg(154, "Merged pull requests", ". ".join(f"{a}: {b}, {n}" for a, b, n in tiles)
               + f". As of {long_date(s['asof'])}.", body, c)


def weekly(s: dict, c: dict) -> str:
    weeks, base, plot, left = s["weeks"], 268, 176, 62
    peak = max((code + docs for _, code, docs in weeks), default=0)
    tick = next(t for t in (5, 10, 20, 25, 50, 100, 200, 500, 1000) if peak <= 4 * t)
    top = tick * -(-max(peak, 1) // tick)
    body = [text(24, 38, "PRs merged per week, public repos", c["ink"], 20, 600),
            rect(650, 25, 13, 13, c["code"], 3), text(670, 37, "Code", c["soft"], 14),
            rect(735, 25, 13, 13, c["docs"], 3), text(755, 37, "Docs", c["soft"], 14)]
    for v in range(0, top + 1, tick):
        y = base - plot * v / top
        body += [line([(left, y), (816, y)], c["axis"] if v == 0 else c["grid"], 1), text(left - 10, y + 5, v, c["soft"], 14, anchor="end")]
    band = (816 - left) / max(len(weeks), 1)
    w = min(24, band * 0.6)
    best = max(range(len(weeks)), key=lambda i: weeks[i][1] + weeks[i][2], default=None)
    every = -(-len(weeks) // 13) or 1
    for i, (monday, code, docs) in enumerate(weeks):
        x, y = left + band * i + (band - w) / 2, base
        parts = [(n, c[k]) for n, k in ((code, "code"), (docs, "docs")) if n]
        for j, (n, fill) in enumerate(parts):
            h = plot * n / top
            gap = 2 if j else 0  # the surface gap between the two parts
            last = j == len(parts) - 1
            r = min(4, max(h - gap, 1) / 2) if last else 0
            y0, y1 = y - gap, y - h
            body.append(f'<path d="M{x:g} {y0:g}V{y1 + r:g}Q{x:g} {y1:g} {x + r:g} {y1:g}H{x + w - r:g}'
                        f'Q{x + w:g} {y1:g} {x + w:g} {y1 + r:g}V{y0:g}Z" fill="{fill}"/>')
            y = y1
        if i == best:
            body.append(text(x + w / 2, y - 8, code + docs, c["ink"], 15, 600, "middle"))
        if i % every == 0:
            body.append(text(x + w / 2, base + 22, f"{monday:%b} {monday.day}", c["soft"], 13, anchor="middle"))
    body.append(text(24, 320, f"Weeks start on Monday. Full weeks only, as of {long_date(s['asof'])}.", c["soft"], 13))
    return svg(336, "PRs merged per week, public repos",
               "; ".join(f"week of {d:%b} {d.day}: {code} code, {docs} docs" for d, code, docs in weeks) + ".", body, c)


def outcomes(s: dict, c: dict) -> str:
    kinds = (("merged", 590), ("open", 690), ("closed", 790))
    body = [text(24, 38, "What happened to the PRs, public repos", c["ink"], 20, 600)]
    for kind, x in kinds:
        body += [text(x, 72, kind.capitalize(), c["soft"], 14, anchor="end"),
                 rect(x - {"merged": 66, "open": 54, "closed": 63}[kind], 61, 12, 12, c[kind], 3)]
    for i, (repo, name) in enumerate(REPOS.items()):
        y, counts = 90 + i * 44, s["states"][repo]
        body.append(text(24, y + 17, name, c["ink"], 15))
        shown = [k for k, _ in kinds if counts[k]]
        x, room = 170, 330 - 2 * max(len(shown) - 1, 0)
        for kind in shown:
            w = room * counts[kind] / sum(counts.values())
            body.append(rect(x, y + 2, w, 20, c[kind], min(4, w / 2)))
            x += w + 2
        body += [text(tx, y + 17, counts[kind], c["ink"], 15, anchor="end") for kind, tx in kinds]
    y = 90 + len(REPOS) * 44
    body.append(text(24, y + 14, f"Each bar is all the PRs I opened in that repo. As of {long_date(s['asof'])}.", c["soft"], 13))
    return svg(y + 32, "What happened to the PRs, public repos",
               "; ".join(f"{name}: " + ", ".join(f"{s['states'][repo][k]} {k}" for k, _ in kinds) for repo, name in REPOS.items())
               + ".", body, c)


def numbers(s: dict) -> str:
    """The charts' numbers as tables, for anyone who can't read the images."""
    rows = [f"# Results as of {long_date(s['asof'])}", "",
            f"{s['total']} merged PRs: {s['code']} code and {s['docs']} docs, {s['private']} of them in a private repo.", "",
            "## PRs by outcome, public repos", "", "| Repo | Merged | Open | Closed |", "| --- | --- | --- | --- |"]
    rows += [f"| {name} | " + " | ".join(str(s["states"][repo][k]) for k in ("merged", "open", "closed")) + " |"
             for repo, name in REPOS.items()]
    rows += ["", "## PRs merged per week, public repos", "", "| Week of | Code | Docs |", "| --- | --- | --- |"]
    rows += [f"| {long_date(d)} | {code} | {docs} |" for d, code, docs in s["weeks"]]
    return "\n".join(rows) + "\n"


def draw(images: dict, *args) -> dict[str, str]:
    """File name to SVG text: a light and a dark file per image."""
    return {f"{name}-{theme}.svg": fn(*args, colors) for name, fn in images.items() for theme, colors in THEMES.items()}


def diagrams() -> dict[str, str]:
    return draw({"flow": flow, "day": day})


def charts(summary: dict) -> dict[str, str]:
    return {**draw({"totals": totals, "weekly": weekly, "outcomes": outcomes}, summary), "README.md": numbers(summary)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("diagrams")
    sub.add_parser("charts").add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "diagrams":
        out, files = ROOT / "docs/images", diagrams()
    else:
        today = datetime.now(timezone.utc).date()
        out, files = args.out, charts(summarize(fetch_prs(today), fetch_private_count(), today))
    out.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (out / name).write_text(body, encoding="utf-8", newline="\n")
        print(out / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
