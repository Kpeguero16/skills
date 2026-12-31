"""The scripts under test, each loaded once, so every test file shares one copy of each module.

unittest's discover puts this folder on sys.path, so a test file starts with `from _load import swarms, target`.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills/swarms-tools/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import target  # noqa: E402  (the path above makes it importable)


def script(name: str, path: Path):
    """The module at path, loaded under name the first time and shared after that."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


swarms = script("swarms_cli", SCRIPTS / "swarms.py")
__all__ = ["ROOT", "script", "swarms", "target"]

# No test may reach the real gh. On 2026-12-31 a test that called main() with no hub opened a real issue on
# kyegomez/swarms, because main() makes the real adapter when it's given none. So both ways to gh fail here
# unless a test replaces them: the adapter when its program is the real gh, and swarms.py's own gh().
import github  # noqa: E402  (the copy swarms.py imported)

_run = github.Gh._run


def _fake_program_only(self, *args, **kwargs):
    if self.program == ("gh",):
        raise AssertionError(f"a test reached the real gh ({' '.join(map(str, args[:3]))}); "
                             "give main() or the function a github.Memory as its hub")
    return _run(self, *args, **kwargs)


def _no_gh(*args, **kwargs):
    raise AssertionError(f"a test reached the real gh ({' '.join(map(str, args[:3]))}); replace swarms.gh in the test")


github.Gh._run = _fake_program_only
swarms.gh = _no_gh


def approved_item(task, target="framework", mode="1", draft=None, repo="code"):
    """A task after the four seats approved its spec, before the text gate, as a record from before the
    approval time was kept."""
    council = swarms.council
    (task / "spec.md").write_text("Fix lookup", encoding="utf-8")
    item = dict(item=task.name, target=target, owner="astra", source="lead", repo=repo, mode=mode,
                ask=False, triggers=[], changes={}, decisions=[], runs=[])
    if mode.isdigit():
        item["number"] = int(mode)
    rev = council.revision(task, item)
    for seat, models in council.MODELS.items():
        item["runs"].append(dict(seat=seat, round=1, model=models[0], verdict="APPROVE",
                                 revision=rev, blocker=False, reply="APPROVE"))
    if draft:
        item["decisions"].append(dict(kind="issue", result="approve",
                                      revision=council.digest(draft.read_text(encoding="utf-8"))))
    (task / "item.json").write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
