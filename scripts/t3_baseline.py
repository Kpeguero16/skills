"""Run with a private tally path. See docs/t3-baseline.md."""

import argparse
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from pathlib import Path


def private_file(path, flags):
    return os.open(path, flags, 0o600)


@dataclass
class Period:
    days: int = 0
    switches: int = 0
    items: int = 0
    misses: set = field(default_factory=set)
    repeats: int = 0
    exclusions: Counter = field(default_factory=Counter)

    def summary(self, name):
        skipped = " ".join(f"{key}={n}" for key, n in self.exclusions.items())
        if self.days != 5:
            return f"{name}: {self.days}/5 complete {skipped}".strip()
        rates = "undefined"
        if self.items:
            rates = f"{Fraction(self.switches, self.items)},{Fraction(len(self.misses), self.items)}"
        return (f"{name}: switches={self.switches} item-days={self.items} "
                f"misses={len(self.misses)} repeats={self.repeats} "
                f"rates={rates} {skipped}").strip()


def restart(number, lines):
    if number != len(lines):
        raise ValueError("Start a new tally after a workflow change.")
    return "inconclusive: restart baseline"


def report(lines):
    period = baseline = Period()
    trial = Period()
    phase = "baseline"
    current = None
    last = date.min
    workflow = None
    for number, line in enumerate(lines, 1):
        match line.split():
            case ["workflow", "council", version] if number == 1:
                workflow = version
            case ["rollback"] | ["changed"] if workflow:
                return restart(number, lines)
            case ["unchanged", "council", version] if workflow and version != workflow:
                return restart(number, lines)
            case ["unchanged", "council", version] if (
                phase == "baseline" and baseline.days == 5 and version == workflow
                and baseline.items and baseline.switches
            ):
                phase = "trial"
                period = trial
            case [name, stamp] if (
                workflow and name == phase and current is None and period.days < 5
            ):
                day = date.fromisoformat(stamp)
                if day <= last:
                    raise ValueError("Days must increase.")
                last = day
                current = Period()
                items = set()
            case ["s"] if current:
                current.switches += 1
            case ["s", n] if current and n.isdecimal():
                current.switches += int(n)
            case ["a"] if current:
                current.repeats += 1
            case ["item", first, *others] if current:
                items.update([first, *others])
            case ["miss", item, revision] if current:
                items.add(item)
                current.misses.add((item, revision))
            case ["done"] if current:
                period.days += 1
                period.items += len(items)
                period.switches += current.switches
                period.repeats += current.repeats
                period.misses.update(current.misses)
                current = None
            case ["exclude", reason] if current and reason in (
                "gap", "holiday", "travel", "outage", "short", "rollout", "atypical"
            ):
                period.exclusions[reason] += 1
                current = None
            case _:
                raise ValueError(f"Invalid entry or sequence at line {number}.")
    output = [baseline.summary("baseline")]
    verdict = "inconclusive"
    if baseline.days == 5 and not (baseline.items and baseline.switches):
        verdict = "inconclusive: agree on a usable measure before trial"
    if phase == "trial":
        output.append(trial.summary("trial"))
        if trial.days == 5 and trial.items:
            fewer = 10 * trial.switches * baseline.items <= 7 * baseline.switches * trial.items
            safe = len(trial.misses) * baseline.items <= len(baseline.misses) * trial.items
            verdict = "pass" if fewer and safe else "fail"
    return "\n".join([*output, verdict])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    path = parser.parse_args().path.resolve()
    if any((parent / ".git").exists() for parent in path.parents):
        parser.error("Choose a private path outside Git.")
    try:
        saved = path.read_text(encoding="utf8") if path.exists() else ""
        lines = saved.splitlines()
        separator = "\n" if saved and not saved.endswith("\n") else ""
        result = report(lines)
        for line in sys.stdin:
            if not line.strip():
                continue
            result = report(lines + [line])
            with open(path, "a", encoding="utf8", opener=private_file) as stream:
                print(separator + line.strip(), file=stream)
            separator = ""
            lines.append(line.strip())
        print(result)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
