**Their words:**

> add Grep and Glob to the matcher

**What I did:**

- I added `Grep|Glob` to the PreToolUse and PostToolUse matchers in `solution/hooks/hooks.json`.
- In `solution/scripts/nsit.py` I taught the script which folder a search touches:
  - It takes the `path` given to Grep or Glob (or the current folder).
  - It narrows that by the fixed start of the file glob (Glob's `pattern`, Grep's `glob`).
  - A search over the whole project, or of a folder above a rule's area, isn't treated as touching it.
  - `Read:` block rules now also cover Grep and Glob, and rules for specific paths also show when a search goes into their folder.
- I updated the `--block` help text and the `remember` skill to match.
- I tested it in the scratch repo:
  - Searches inside a blocked folder were warned about twice, then blocked.
  - Project-wide searches and searches elsewhere were left alone.
  - `claude plugin validate` still passes.

**Files changed:**

- `solution/hooks/hooks.json`
- `solution/scripts/nsit.py`
- `solution/skills/remember/SKILL.md`
- `.worklog/2026-12-04T215121Z-grep-glob-matcher.md` (this entry)

**Where it stands:**

Done. Still uncommitted, and not yet tried end to end with `./try-plugin`.
