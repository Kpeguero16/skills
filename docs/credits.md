# Credits

`unslop` comes from [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/unslop) under the MIT license. Her license is in [`skills/unslop/LICENSE`](../skills/unslop/LICENSE). The one file added to her folder is `agents/openai.yaml`, which keeps it explicit-only in Codex.

`full-send`, `full-stop`, `sol-loop`, `file-pr`, `babysit-pr`, `modernize` and `leaving-pr-comments` come from [Theo Browne's tstack](https://github.com/t3dotgg/tstack) under the MIT license. His license is in each of those folders. They're unchanged except for these edits. One paragraph in `file-pr` has it apply `unslop` to the title and description, so every PR that `full-send` and `full-stop` file goes through it. `sol-loop` runs Sol at `medium` effort, because T3 starts it at `low`, and it no longer adds its verdict to the PR body. `full-send`'s testing permission, which `full-stop` shares, doesn't cover a run that spends real money. `swarms-own` holds my changes to how they run on swarms, so the copies can be updated from upstream.

`diagnosing-bugs` comes from [Matt Pocock's skills](https://github.com/mattpocock/skills) under the MIT license. His license is in `skills/diagnosing-bugs/LICENSE`, and `SOURCE.md` there says which version. It's unchanged; `swarms-own` uses its phases 1, 2 and 5.

`verify-swarms` follows the Launch, Doctor, Drive, Evidence and Cleanup layout from pstack's `create-verification-skill`. `swarms-retro` draws on Matt Pocock's `retro` skill.
