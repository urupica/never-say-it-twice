**Their words:**

> Do you recommend also adding group D?

(In plan mode I recommended yes, in value order, on top of a checkpoint commit of A–C. They approved the plan.)

**What I did:**

- **Plan:** I read the block-matching and tool-path code, and wrote a plan recommending group D. They approved it.
- **Checkpoint:** I committed groups A–C, with the previous work log entry, as `2c44f7c`.
- **Group D**, in `nsit.py`:
  1. **Content blocks:** `--block "Content:<regex>"` matches the new text of Edit, Write, MultiEdit and NotebookEdit, optionally within `--scope`, using the same warn, warn, block flow.
  2. **Subagents:** "shown once" is counted per `agent_id`, so a subagent no longer uses up the main conversation's reminder. A new `SubagentStart` hook gives subagents the global rules and lessons.
  3. **Shell commands:** an `Edit:` rule now catches shell commands that write into the area: redirects, `tee`, `rm`, `touch`, `sed -i`, `perl -i`, `mv`, the target of `cp`, `git checkout`/`restore`. A `Read:` rule catches shell commands naming a path inside the area. Read-only commands (`cat`, `ls`, `grep`, `diff`, `cp` from the area) never count as edits. I fixed two first-version slips: a `-e` script and an input redirect were taken for file paths.
  4. **Size cap:** the session-start and subagent text is capped at 8,000 characters (Claude Code's hook limit is 10,000). Lessons and rules go newest first, then "N more: run `nsit list`".
- **Tests:** I added 15 unit tests; all of them fail or error on the checkpoint code. 211 pass in total.
- **E2E harness:**
  - Its own block logic didn't know the new cases, so for shell commands against path rules and for content rules it now asks the plugin's matcher.
  - New checks: in step 13, a content rule (console.log warned twice, then denied); in step 15, `cat` of the blocked folder is denied.
- **E2E runs:** steps 13, 14 and 15 passed. Step 11 failed, which exposed a bug in my group A change: deleting the whole scratch file at SessionEnd made a resumed session (`claude --resume`) repeat its reminders. I changed SessionEnd to drop the failed commands and flags but keep the list of reminders already shown; the file is removed when empty, or by the 2-day pruning. I added a unit test, and steps 11 and 22 then passed. About 31 Claude sessions in all.
- **Docs:** README (`Content:`, shell commands, the `SubagentStart` hook, eight hooks, scratch-file wording, limits, 211 tests), `SKILL.md` (`Content:` with examples), and `docs/try-it.md` (steps 1, 11, 13, 15, 22).
- **Checks:** `./check`: All good. Nothing left in /tmp from the e2e runs. The three older scratch files in `/tmp/nsit-1000/` are untouched.

**Files changed:**

- Committed in `2c44f7c` (the A–C checkpoint): `README.md`, `docs/try-it.md`, `solution/hooks/hooks.json`, `solution/scripts/nsit.py`, `solution/skills/remember/SKILL.md`, `solution/tests/test_nsit.py`, `tests/e2e/run_e2e.py`, `.worklog/2026-12-08T194206Z-edge-cases-secrets-capture-claude-md.md`
- Changed since, not committed: `solution/scripts/nsit.py`, `solution/hooks/hooks.json`, `solution/skills/remember/SKILL.md`, `solution/tests/test_nsit.py`, `tests/e2e/run_e2e.py`, `README.md`, `docs/try-it.md`
- `.worklog/2026-12-08T195646Z-group-d-enforcement.md` (this entry)

**Where it stands:**

Group D is done and verified, waiting for them to review and commit. Still open for hand-in: the demo video link, and the push.
