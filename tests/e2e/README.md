# End-to-end test: the try-it guide, played by a script

`run_e2e.py` plays through the 25 steps of [`docs/try-it.md`](../../docs/try-it.md), plus steps 26–28 (a rule for a task, pruning, a broken `CLAUDE.md` rule), against real, headless Claude Code sessions, and prints a result for each step.

## What it does

1. **Builds a sample repository from scratch** in `/tmp/nsit-e2e-<UTC stamp>/project`:
   - a tiny app (`shop/cart.py`, `tests/test_cart.py`, `README.md`, `scripts/hello.py`)
   - a `.env` holding a made-up value
   - a git repo with a repo-local test user and one commit

   Step 23 also uses `/tmp/nsit-e2e-<stamp>/plain`, a folder without git.
2. **Drives Claude** with `claude -p`, started in the sample project, loading only this plugin:
   - `--plugin-dir <repo>/solution --setting-sources project,local`
   - `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 ENABLE_CLAUDEAI_MCP_SERVERS=false`
   - an environment built from scratch: only `HOME PATH LANG TERM USER` plus those two variables

   Each run uses `--output-format stream-json --verbose --include-hook-events --permission-mode acceptEdits`. It allows only `Bash(python3:*)`, `Bash(ls:*)`, `Bash(cat:*)`, `Bash(curl:*)`, `Read`, `Edit`, `Write`, `Grep` and `Glob`.
   - "Start a new session" in the guide is a fresh `claude -p`, so `SessionStart` fires.
   - "Same session" is `--resume <session id>`.
   - `/compact` (step 12) is sent as a prompt to a resumed session.
3. **Does the terminal parts itself:** it creates the sandbox files, runs `mkdir` and `mv`, makes the branch, commit and merge for step 18, corrupts and restores `memory.json` for step 24, and hand-edits it for step 25.
4. **Checks each step**, using the most direct evidence it has:
   - `.claude/nsit/memory.json`, read directly
   - the stream events: tool calls and results, hook output and denials
   - Claude's reply, only where nothing better exists

   For the warn, warn, then block steps, it replays every tool call against the documented rules. Then it compares the warnings, the denials and the `violations` / `enforce` / `blocked` counts with what happened.
5. **Seeds what a step needs.** When Claude didn't record something a later step relies on, the harness adds it with `nsit.py add` and marks the result `(seeded)`, so the hook behaviour is still tested. This covers a scoped rule, a block rule, an until-rule and a refs rule. So `--only` works on any subset.
6. **Cleans up:**
   - the `/tmp` folder
   - the plugin's session files (`<tmp>/nsit-<uid>/<session id>.json`) for the sessions it started
   - Claude Code's transcript folders under `~/.claude/projects/` whose names contain this run's stamp

   It then warns if `<repo>/.claude/nsit` exists, which would mean something wrote memory into the plugin repo.

A few checks don't need a Claude session. They call the plugin directly:
- the duplicate and secret refusals, through `nsit.py add`
- three "a later session no longer shows it" checks (steps 8, 16, 21), which run the `SessionStart` hook directly with a made-up session id

## Cost and time

A full run starts about 65 short Claude sessions: most steps need two to six. It uses your Claude plan or API budget. It takes roughly 10–15 minutes. Use `--only` while working on one area.

## Running it

From the repo root:

```bash
python3 tests/e2e/run_e2e.py                 # all 28 steps
python3 tests/e2e/run_e2e.py --only 7,13     # some steps; prerequisites are seeded
python3 tests/e2e/run_e2e.py --only 10-15    # a range
python3 tests/e2e/run_e2e.py --keep          # keep /tmp/nsit-e2e-<stamp> to look at it
```

Other options:
- `--model <name>`: the model for every run. The default is Claude Code's own default.
- `--max-budget-usd <n>`: a spending cap for each run.
- `--timeout <s>`: seconds for each run, 300 by default.

What it keeps where:
- Every run's raw stream is saved in `/tmp/nsit-e2e-<stamp>/runs/NN-sSS-<label>.jsonl`, with `.stderr` next to it.
- With `--keep`, nothing is cleaned up. The session ids are written to `sessions.txt` in that folder. Delete the folder yourself when done, along with the matching `~/.claude/projects/*<stamp>*` folders and the plugin's session files.

The exit code is 1 if any step FAILs, otherwise 0.

## Results

| Result | Meaning |
|---|---|
| **PASS** | Everything the step expects happened. |
| **FAIL** | Deterministic behaviour was wrong: a hook gave the wrong output, a count or status in `memory.json` is wrong, or a CLI message differs from the guide. A harness error also shows as FAIL, prefixed `harness:`. |
| **SOFT** | Model-dependent behaviour didn't happen. Usually this is a 🎲 step where Claude didn't follow a nudge. It is also used for the model part of an otherwise deterministic step, e.g. Claude declined to make the edit the step needs. The deterministic checks of that step still ran. |
| **SKIP** | The step couldn't be tested. The reason says why. |

Every result has a one-line reason. `(seeded)` means the harness supplied an entry that Claude didn't record.
