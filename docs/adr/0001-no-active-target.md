# No active Target

swarms.py used to keep one active Target in module globals that `use_target` rewrote. Commands that cover every Target switched it partway through a run, sometimes as a side effect of loading a manifest. Four fixes landed on bugs where code read the wrong Target: f49df7b, 9cac2c9, 0c04300 and aa81eed. So there is no active Target. `main` builds one Target value from `--target` or the working tree, and every function that needs Target facts takes a Target as a parameter. Don't add a module-level Target back for convenience, even one wrapped in a context manager.

## Consequences

- A Ledger row with no PR and no recorded Target belongs to the Framework. Those rows predate the API target.
- publish.json records its Target (a docs-issue state file did too, until the `docs-issues` command went on 2026-12-08), and that Target is the one used. A `--target` typed on the command line that disagrees fails. A Target detected from the working tree is overridden.
