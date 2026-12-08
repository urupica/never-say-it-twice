**Their words:**

> First implement quick wins 1, 2, and 3.

**What I did:**

- **1. Rules for a task (job 3):** `add --when "<regex>"` stores a trigger. Such a rule is left out of session start and subagent start, which only count it ("N more rule(s) apply only to certain tasks"). It is shown once per session, and once per subagent, when the user's message, a shell command or a touched path matches.
- **2. Pruning (job 5):** entries that ended, were replaced or were retired more than 30 days ago are removed from `memory.json` at session start. A new `nsit prune [--days N]` command does it on demand. Ids are never reused.
- **3. Breaking a `CLAUDE.md` rule counts (job 6):**
  - `add --block … --broken` records the rule with one breach already counted, so the next breach warns that the one after will be blocked.
  - The correction nudge and the skill tell Claude to use it when the user corrects a breach of a rule that was already written.
- **Unit tests:** I added 13. The first 12 all fail on the last commit (`7c5858d`); the 13th covers the path matching I added after the first e2e run. 224 pass.
- **E2E steps:** I added steps 26, 27 and 28 to the harness, and all pass. In steps 26 and 28 Claude used `--when` and `--broken` on its own.
- **E2E reruns:**
  - I reran steps 3, 4, 5, 11 and 13. Step 4 failed once: the rule from step 3 wasn't in the next session's start text. A rerun with the project kept passed, with no trigger on the entry, so I couldn't see the cause.
  - I guessed Claude might add `--when` to a project-wide rule. As a guard, the skill now says not to use `--when` for project-wide habits, and triggers also match touched paths.
  - Steps 3, 4 and 26 then passed.
- **Clean-up:** I removed the kept run's folder, transcripts and session files. One older session file in /tmp/nsit-1000/ is from before my run; I left it.
- **Docs:** I updated `SKILL.md`, the README (the jobs table, `add` options, the hooks table, 224 tests, 28 e2e steps), `docs/try-it.md` ("Also" lines under steps 12, 13 and 20), and `tests/e2e/README.md`.
- **Check:** `./check` gives no FAIL and 1 WARN: the uncommitted work log entries.

**Files changed:**

- `solution/scripts/nsit.py`
- `solution/skills/remember/SKILL.md`
- `solution/tests/test_nsit.py`
- `tests/e2e/run_e2e.py`
- `tests/e2e/README.md`
- `README.md`
- `docs/try-it.md`
- `.worklog/2026-12-08T203804Z-quick-wins-task-rules-prune-broken.md` (this entry)

**Where it stands:**

Done, not committed: waiting for them to review and commit. The full e2e run I recommended earlier hasn't been done yet. The demo video link and the push are still open for hand-in.
