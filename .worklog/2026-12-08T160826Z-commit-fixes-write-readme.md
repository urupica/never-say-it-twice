**Their words:**

> commit the fixes (excluding file @docs/test-sheet.html ), then write the README

**What I did:**

- I committed the five bug fixes as `ff666e6`: `nsit.py`, its unit tests, the e2e harness fix and the work log entry for that work. `docs/test-sheet.html` stays uncommitted, as asked.
- I read the challenge brief, the `./check` rules, the manifests, the hooks, the skill and the CLI help.
- I made a throwaway sample memory in the scratchpad, so the README's examples (an entry, and the session-start text) are real output. I deleted it afterwards.
- I checked that the install commands `claude plugin marketplace add` and `claude plugin install name@marketplace` exist in this Claude Code version.
- I replaced `README.md` with the plugin's own README:
  - what it does, per job
  - how to install it
  - what it writes and where (the memory file and per-session scratch; no CLAUDE.md edits, no network calls)
  - the secret rules, how to use the CLI, the hooks, tests, known limits and the repo layout
- I checked the README's claims against the code, and fixed two: `--source` also takes `claude`, and I removed a `/skills` claim I couldn't verify.
- `./check` treats a README starting with "# Never say it twice" as the brief, so I changed the title. Now every check passes.

**Files changed:**

- `README.md` (rewritten, not committed)
- Committed in `ff666e6`: `solution/scripts/nsit.py`, `solution/tests/test_nsit.py`, `tests/e2e/run_e2e.py`, `.worklog/2026-12-08T153603Z-fix-five-e2e-bugs.md`
- `.worklog/2026-12-08T160826Z-commit-fixes-write-readme.md` (this entry)

**Where it stands:**

The README is written and `./check` passes, waiting for them to review and commit it. Still needed for hand-in: the demo video link, and a push to the public repo.
