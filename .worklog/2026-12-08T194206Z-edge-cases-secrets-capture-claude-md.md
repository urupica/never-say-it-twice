**Their words:**

> It seems like all common scenarios are implemented and tested. Can you think of any other edge cases we should consider? Also, are we good relying only on hooks? I do like the fact that the plugin doesn't make any network calls that can slow things down and use up the user's tokens. But maybe there are some cases where a network call can improve the plugin success rate, despite slowing things down and using more tokens?

(In plan mode they also answered two questions: they chose groups A (secrets), B (capture) and C (CLAUDE.md), and "No model calls". Then they approved the plan.)

**What I did:**

Research, in plan mode:
- I probed the code read-only for edge cases.
- A read-only helper agent checked the Claude Code hooks docs for me. It reported that:
  - model-backed `prompt` and `agent` hook types exist
  - `SubagentStart` and an `agent_id` field exist
  - Stop gets `stop_hook_active` and `last_assistant_message`
  - hook context is capped at 10,000 characters
- I wrote a plan answering both questions. On model calls: the session's own Claude already does the judging; a prompt hook in a static `hooks.json` would fire on every edit or turn for every user, and can't see the conversation. Only an opt-in semantic check would justify one.
- One plan-mode reply ended with no work log entry, because plan mode blocked writing files. This entry covers it.

Built, after approval:
- **A. Secrets:**
  - new patterns catch secrets said in words or passed as flags: "password is X", `mysql -pX`, `--password=`, `sshpass -p`, `curl -u user:X`, basic auth
  - prose about secrets stays allowed
  - `.env` values are now checked first, so their more helpful message wins
  - a new `SessionEnd` hook deletes the session's scratch file, and session start prunes ones older than 2 days
- **B. Capture:**
  - corrections now trigger the nudge ("I told you", "that's wrong", "you forgot", "actually", "instead", "stop …ing", "No,")
  - a new `Stop` command hook asks once when a nudged message got no `nsit add`/`retire`. It stays quiet if Claude's last message already speaks about memory, recording or saving. I added this after e2e step 9 showed the extra ask producing a redundant message when Claude had deliberately refused to store a secret.
- **C. CLAUDE.md:**
  - session start reports lines in `CLAUDE.md`, `.claude/CLAUDE.md` and `CLAUDE.local.md` that name a project file that no longer exists. I tightened this to clear project paths only, after it flagged over 100 words in this repo's own docs.
  - `add` prints related entries and CLAUDE.md lines, so Claude retires a contradicting entry or proposes an edit
  - the skill says to do so
- Docs: README (hooks table, what it writes, secrets, limits including the unbuilt group D, "Why no model calls") and `docs/try-it.md` (steps 1, 9, 19, 22, limits).
- Tests: 23 new unit tests, all failing on the last commit's code; 196 pass in total.
- E2E harness: step 5 checks for no Stop nudge, step 19 checks the CLAUDE.md line, step 22 checks the scratch file is gone.
- E2E runs, about 20 Claude sessions in all: steps 3, 5, 6, 8, 19, 21 and 22 passed. Step 9 first failed on the message order, which I fixed, then was SOFT because of the redundant Stop message, which I also fixed; it passes now.
- Clean-up: I deleted my two `--keep` runs' transcript folders and one scratch file of mine. Three older scratch files in `/tmp/nsit-1000/` predate the e2e runs, so I left them.
- `./check`: All good. Nothing is committed.

**Files changed:**

- `solution/scripts/nsit.py`
- `solution/hooks/hooks.json`
- `solution/skills/remember/SKILL.md`
- `solution/tests/test_nsit.py`
- `tests/e2e/run_e2e.py`
- `README.md`
- `docs/try-it.md`
- `.worklog/2026-12-08T194206Z-edge-cases-secrets-capture-claude-md.md` (this entry)

**Where it stands:**

Done; waiting for them to review and commit. Group D (enforcement and robustness) is not built, by their choice; it is listed in the README's known limits. Still open for hand-in: the demo video link, and the push.
