"""Read-only verification for disposable T3 fixtures."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import quote


def reopen(client, local_environment, project, thread, link):
    """Use a trusted local thread CLI callback, never fetch the URL."""
    if not all(isinstance(value, str) and value and not value.startswith("-")
               for value in (local_environment, project, thread)):
        raise ValueError("missing or invalid identity")
    canonical = (f"https://app.t3.codes/threads/{quote(local_environment, safe='')}/"
                 f"{quote(thread, safe='')}")
    if link != canonical:
        raise ValueError("foreign or invalid link")
    expected = {"projectId": project, "threadId": thread, "link": link}
    rows = client("list", "--project", project)
    matches = [row for row in rows if row["threadId"] == thread or row["link"] == link]
    if len(matches) != 1 or not expected.items() <= matches[0].items():
        raise ValueError("missing or ambiguous local thread")
    result = client("show", thread)
    if not expected.items() <= result["thread"].items():
        raise ValueError("unexpected transcript identity")
    return result


def question_policy(row):
    """A pending count cannot identify or authorize a reply."""
    return {"action": "manual in T3", "permissions": "unknown",
            "pending": row.get("pendingRequestCount")}


def validate(prefix, snapshot):
    if not isinstance(snapshot, dict) or set(snapshot) != {"A", "B"}:
        raise ValueError("expected projects A and B")
    for project, markers in snapshot.items():
        if (not isinstance(markers, list) or not markers
                or any(not isinstance(m, str) or not re.fullmatch(
                    rf"{prefix}-{project}[1-9][0-9]?", m) for m in markers)
                or len(set(markers)) != len(markers)):
            raise ValueError("invalid synthetic markers")


def snapshot(client, local_environment, saved):
    """Check a private manifest of project IDs and saved marker bindings."""
    aliases = {alias: sorted(seeds) for alias, (_, seeds) in saved.items()}
    prefix = next((m.split("-")[0] for group in aliases.values() for m in group), "")
    if prefix not in ("WIN", "MAC"):
        raise ValueError("unknown host")
    validate(prefix, aliases)
    if saved["A"][0] == saved["B"][0]:
        raise ValueError("expected distinct projects")
    seen = set()
    for project, seeds in saved.values():
        for marker, (thread, link) in seeds.items():
            result = reopen(client, local_environment, project, thread, link)
            first = result["messages"][0]
            if (thread in seen or first["role"] != "user"
                    or set(re.findall(r"(?:WIN|MAC)-[AB][0-9]+", first["text"])) != {marker}):
                raise ValueError("unexpected seed")
            seen.add(thread)
    return aliases


def merge(windows, mac):
    """Combine only synthetic aliases. Never export local T3 metadata."""
    validate("WIN", windows)
    validate("MAC", mac)
    return {"windows": windows, "mac": mac}


def fixture_page(combined, page):
    """Page the known six seeds locally, with two markers per page."""
    if page < 1:
        raise ValueError("pages start at 1")
    markers = [marker for host in ("windows", "mac") for project in ("A", "B")
               for marker in sorted(combined[host][project])]
    if markers != ["WIN-A1", "WIN-A2", "WIN-B1", "WIN-B2", "MAC-A1", "MAC-B1"]:
        raise ValueError("unexpected fixture inventory")
    return markers[2 * (page - 1):2 * page]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("windows", type=Path)
    parser.add_argument("mac", type=Path)
    parser.add_argument("--page", type=int, help="check the six saved seeds and return a local page (1-based)")
    args = parser.parse_args()
    try:
        combined = merge(json.loads(args.windows.read_text(encoding="utf-8-sig")),
                         json.loads(args.mac.read_text(encoding="utf-8-sig")))
        print(json.dumps(combined if args.page is None else fixture_page(combined, args.page)))
    except ValueError as error:
        parser.error(str(error))
