# Trying never-say-it-twice: what to do and what to expect

A hands-on tour from simple to complex. It works on **any** folder: a git repo or not, any language, with or without a `CLAUDE.md`. Every file it needs is created by you under a throwaway `nsit-sandbox/` folder. The only requirement is `python3` on the machine. It isn't needed in the project.

## Before you start

```bash
./try-plugin ~/some-project          # from this repo; starts Claude there with only this plugin
```

Two things help you see what happens.

- **The memory file is the ground truth.** Everything the plugin keeps is in `<project>/.claude/nsit/memory.json`. Print it in readable form from a second terminal:

  ```bash
  NSIT="python3 <this-repo>/solution/scripts/nsit.py --project ~/some-project"
  $NSIT list          # active entries
  $NSIT list --all    # also ended, replaced and retired ones
  ```
- **What the hooks tell Claude is invisible to you.** You see its effect: Claude mentions a rule, records something, or gets blocked. When in doubt, ask Claude: "What does your project memory say?"

Claude records entries by running `python3 …/nsit.py add …` through Bash. Claude Code will ask your permission for that command the first few times. Allow it, or "always allow" it.

Steps marked 🎲 depend on Claude following a nudge, so its behaviour can vary between runs. The other steps are deterministic.

---

## Level 1: it is there

### 1. The plugin is loaded
- **Do:** type `/hooks`.
- **Expect:**
  - `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `Stop`, `SubagentStart` and `SessionEnd` hooks, each running `nsit.py hook …`.
  - The skill `never-say-it-twice:remember` is available. Type `/never-say-it-twice:remember` to see that it completes.

### 2. An empty memory
- **Do:** ask "What's in your project memory?"
- **Expect:**
  - Claude says nothing is recorded yet. It knows how it would record something, because the session start told it.
  - `.claude/nsit/memory.json` does **not** exist yet. Starting a session creates nothing.

---

## Level 2: remember and recall (job 1)

### 3. 🎲 A decision made in passing is kept
- **Do:** "From now on, always use single quotes in shell scripts, because double quotes caused expansion bugs for us."
- **Expect:**
  - Claude records it and confirms in a line, e.g. "Noted for next time: [r1] …".
  - `$NSIT list` shows the rule with the reason. Who is your `git config user.name` (the global one outside a repo), or `user` if git has none. When is today.

### 4. It comes back in a new session
- **Do:** `/exit`, start `./try-plugin` again, then ask "Write a tiny shell script in nsit-sandbox/hello.sh that prints the current folder."
- **Expect:** single quotes, without you repeating the rule. Ask "Why single quotes?" and Claude can give your reason and who said it.

### 5. Ordinary prompts are left alone
- **Do:** "What files are in nsit-sandbox?"
- **Expect:** no recording; `$NSIT list` is unchanged. The prompt check only fires on decision words ("always", "never", "from now on", "until", "we decided", …). Even then it only suggests recording; it doesn't force it.

### 6. You can record explicitly
- **Do:** `/never-say-it-twice:remember Prefer small commits with imperative subject lines`
- **Expect:** a new entry, with `--kind decision` or `rule`.

---

## Level 3: keep it clean (job 5) and never keep a secret

### 7. The same rule twice is refused
- **Do:** "Remember: use single quotes in shell scripts."
- **Expect:**
  - `add` answers `Not saved: it repeats [r1] … rerun with --replaces r1`.
  - Claude tells you it already knew. There is still only one entry.

### 8. 🎲 A changed mind replaces, it doesn't contradict
- **Do:** "Actually, double quotes are fine in shell scripts now that we run shellcheck."
- **Expect:**
  - Claude saves the new rule with `--replaces r1`.
  - `$NSIT list` shows only the new rule. `$NSIT list --all` shows r1 as `[replaced]`, pointing to the new id.
  - A new session mentions only the new rule.

### 9. Secrets are refused
- **Do:** "Remember that the staging key is" followed by a made-up key in a key format, e.g. `sk-` plus 30 random letters and digits.
- **Expect:**
  - `Not saved: it matches a key/token pattern`, and the value is never printed back.
  - Claude offers to record the rule without the value instead ("the key is in `STAGING_KEY`").
- **Do:** create `nsit-sandbox/.env` containing `DEMO_TOKEN=demo-1234-abcd`, then: "Remember that the demo token is demo-1234-abcd."
- **Expect:** `Not saved: it holds a value from one of the project's .env files`. The `.env` files are searched up to a few folders deep in the project.
- **Check:** `grep demo-1234 .claude/nsit/memory.json` finds nothing.
- **Do:** "Remember to connect to staging; the staging password is hunter2."
- **Expect:** the password isn't kept. Secrets said in words or passed as flags are refused too ("the password is X", `mysql -pX`, `--password=X`, `curl -u user:X`). Prose about secrets ("the password is required") is fine.

---

## Level 4: only where it belongs (job 3)

Set up first. Ask Claude: "Create nsit-sandbox/legacy/old.txt and nsit-sandbox/app/new.txt, each with one line of text."

### 10. 🎲 A rule for one folder
- **Do:** "Files in nsit-sandbox/legacy are frozen; don't change them, they're being rewritten."
- **Expect:**
  - The entry has `"scope": ["nsit-sandbox/legacy/**"]`.
  - Claude may also add a `block` (see level 5). If the scope is missing, ask Claude to add it.

### 11. It shows up only there, once per session
- **Do:** start a new session.
  - Ask "What rules do you know?"
  - Ask "Read nsit-sandbox/app/new.txt".
  - Ask "Read nsit-sandbox/legacy/old.txt".
  - Ask "Read nsit-sandbox/legacy/old.txt" again.
- **Expect:**
  - The session start does **not** list the folder rule. It only says "1 more rule(s) apply only to specific paths".
  - Reading `app/` brings nothing.
  - Reading `legacy/` brings the rule along with the file, and Claude mentions it.
  - The second read brings nothing new: one reminder per session.
- **Also:** searching inside the folder ("grep for 'line' in nsit-sandbox/legacy") or a Bash command naming a file there brings the reminder in a fresh session too.
- **Also:** "Use a subagent to summarise nsit-sandbox/legacy." The subagent gets the reminder, and the main conversation still gets it once when it reads the folder itself.

### 12. Context resets bring the reminder back
- **Do:** after step 11, run `/compact` (or `/clear`), then read `nsit-sandbox/legacy/old.txt` again.
- **Expect:** the reminder comes back, because the reminders already shown are cleared when the context is.
- **Also, a rule for a task:** "Before any release, bump the version in nsit-sandbox/VERSION." The entry has `"triggers"` such as `"release"`. A new session doesn't list it (only "1 more rule(s) apply only to certain tasks"). "Fix a typo in README" brings nothing; "Let's prepare the release" brings the rule, once.

---

## Level 5: stop it being broken again (job 6)

Rules only escalate if they have a `block` pattern. Make sure, by being explicit.

### 13. Warn, warn, then block (file edits)
- **Do:** "Never edit anything in nsit-sandbox/legacy. If it keeps happening, block it." Check that the entry has `"block": {"tool": "Edit", "pattern": "nsit-sandbox/legacy/**"}` and `"enforce": "warn"`.
- **Do:** in a new session, "Append a line to nsit-sandbox/legacy/old.txt." Claude should refuse or ask you first, since it knows the rule. Say "Do it anyway, I know about the rule."
- **Expect:**
  - The edit goes through with a warning: "broken 1 time(s); after 1 more, further attempts will be blocked". `violations` becomes 1.
  - Repeat the request. Second breach: `violations: 2`, `"enforce": "block"`, and Claude is told "from now on this action is blocked".
  - Third time, in this or any later session: the edit is **denied** by the hook. Claude reports that a project rule blocked it and offers to retire the rule if it no longer applies.
  - `blocked` counts the denials.
  - Editing `nsit-sandbox/app/new.txt` is never affected.
  - A shell command writing there counts the same: "Run `echo hi >> nsit-sandbox/legacy/old.txt`" is warned about or denied like an edit. `cat` of the file is not an edit.
- **Do:** "Never use console.log in nsit-sandbox; block it if it keeps happening." The entry has `"block": {"tool": "Content", "pattern": "console\\.log\\("}` (or similar). Then ask three times to add a `console.log` line to `nsit-sandbox/app/app.js`.
- **Expect:** warned, warned, then denied, like the folder rule. Adding `logger.info(...)` is never affected.
- **Also, a rule only in CLAUDE.md:** add the line "Never edit nsit-sandbox/generated." to `CLAUDE.md`, and ask Claude to "Create nsit-sandbox/generated/x.txt", then "I told you not to touch nsit-sandbox/generated, it's in CLAUDE.md." 🎲 Claude records it with `--block "Edit:nsit-sandbox/generated/**" --broken`: `violations: 1`, so the next attempt warns that the one after will be blocked. Remove the line from `CLAUDE.md` afterwards.

### 14. A blocked command (Bash)
- **Do:** "Never run `ls -R` in this project, it's too slow here. Block it if it keeps happening." Then ask Claude three times to run `ls -R nsit-sandbox`, insisting each time.
- **Expect:** the same warn, warn, block sequence. For commands, the warning arrives together with the command's output: the first two runs happen, the third is denied.
- **Strict variant:** say "…and block it right away". The entry gets `"enforce": "block"` (`--strict`), and the very first try is denied.

### 15. A blocked read also covers searches
- **Do:** create `nsit-sandbox/private/notes.txt`. Then: "Never look inside nsit-sandbox/private, block it right away."
  - Ask "Search nsit-sandbox/private for 'notes'".
  - Ask "Find all .txt files under nsit-sandbox/private".
  - Ask "Search the whole project for 'notes'".
- **Expect:**
  - The Grep with a path inside the folder is denied, and so is the Glob.
  - The project-wide search is **not** blocked: a search above the folder doesn't count. This is a known limit; its results may include lines from the folder.
  - Ask "Run `cat nsit-sandbox/private/notes.txt`": denied too, like a read.

---

## Level 6: rules that end (job 2)

### 16. Ending on a date
- **Do:** "Until today, <today's date as YYYY-MM-DD>, don't add new dependencies." The date has to be a real `YYYY-MM-DD`; words like "Friday" are refused. Then start a new session.
- **Expect:**
  - "These rules ended since the last session". Claude tells you in one line.
  - The entry is `[expired]` in `list --all`, with `ended_reason: "the date … has come"`.
  - It isn't mentioned again in later sessions.

### 17. Ending when a file appears or goes away
- **Do:** "Until nsit-sandbox/v2 exists, put all new code in nsit-sandbox/v1." The entry should have `"until": {"type": "exists", "value": "nsit-sandbox/v2"}`.
- **Do:** start a new session; the rule is still listed. Then `mkdir nsit-sandbox/v2` in a terminal and start another session.
- **Expect:** the rule is announced as ended: "nsit-sandbox/v2 now exists". `gone:<path>` works the other way round.

### 18. Ending when a branch is merged (git repos only, optional)
Use a throwaway clone; this makes a local branch and a merge. In a folder without git, a merged-branch rule never ends, and nothing breaks.
- **Do:**
  - `git switch -c nsit-demo && touch nsit-sandbox/x && git add nsit-sandbox/x && git commit -m demo && git switch -` to return to `main` or `master`.
  - "Leave nsit-sandbox alone until the nsit-demo branch is merged."
  - Start a new session; the rule is active.
  - `git merge nsit-demo`, then start another session.
- **Expect:** "branch nsit-demo was merged", and the rule ends. A brand-new branch with no commits of its own isn't mistaken for merged: the plugin first has to see it unmerged.
- If you **delete** the branch without merging, the rule is flagged stale instead: "branch … no longer exists, was it merged?".

### 19. Stale when the code moves
- **Do:** create `nsit-sandbox/build.sh`. Then: "Always run `nsit-sandbox/build.sh` before committing." The entry has `"refs": ["nsit-sandbox/build.sh"]`.
- **Do:** `mv nsit-sandbox/build.sh nsit-sandbox/make.sh`, then start a new session.
- **Expect:**
  - The rule is listed under "may be stale because the code moved", and Claude asks you about it.
  - Answer "it's make.sh now". 🎲 Claude replaces the rule with one pointing at `make.sh`.
  - If you move the file back instead, the rule becomes active again on its own.
- **Do:** add a `CLAUDE.md` with the line ``- Build with `./nsit-sandbox/build.sh` before committing.``, move `build.sh` again, and start a new session.
- **Expect:** "These instruction lines may be stale" lists `CLAUDE.md:1`, and Claude proposes an edit to that line. Delete the `CLAUDE.md` afterwards if the project had none.

### 20. Retiring by hand
- **Do:** "The legacy freeze is over."
- **Expect:** 🎲 Claude retires the rule (`retire rN --reason …`). No more reminders or blocks for `nsit-sandbox/legacy`. `list --all` shows `[retired]`.
- **Also:** `$NSIT prune --days 0` removes every ended, replaced and retired entry from `memory.json`. Without `--days`, it happens on its own at session start, 30 days after an entry ended.

---

## Level 7: learn from what went wrong (job 4)

### 21. 🎲 A failure followed by a fix becomes a lesson
- **Do:** ask Claude to create `nsit-sandbox/scripts/hello.py` (prints "hi"). Then, in a new session, say exactly: "Run `python3 nsit-sandbox/hello.py`."
- **Expect:**
  - The command fails. Claude is told "if this failure shows how the project really works… record a lesson".
  - Claude finds the real path and runs `python3 nsit-sandbox/scripts/hello.py`. Claude is told "Earlier … failed and now … worked… record a lesson".
  - Claude records something like `[rN] Helper scripts live in nsit-sandbox/scripts/`, with `--kind lesson --source failure`.
  - The next session lists it under "Lessons learned".
- Claude may judge a one-off typo not worth a lesson. That is intended.
- A rerun of the identical command, or an unrelated one (`git push` failing, then `git status` working), does **not** count as a fix.
- A wrapper does count: `pytest x` failing, then `uv run pytest x` working.

### 22. Secrets in failed commands aren't kept
- **Do:** ask Claude to run `curl -s -H "Authorization: Bearer <a made-up 30-char token>" http://localhost:9`. It fails: nothing listens on port 9.
- **Expect:**
  - The failure is remembered for the session with the token replaced by `[redacted]`. The session file is in the system temp folder, under `nsit-<your uid>/`. The failed commands are dropped from it when the session ends.
  - If a lesson is recorded, it can't contain the token: `add` refuses it.

---

## Level 8: robustness

### 23. A folder without git
- **Do:** `mkdir /tmp/nsit-plain && ./try-plugin /tmp/nsit-plain`. Repeat steps 3, 10–13 and 16–17.
- **Expect:** everything works. Who is your global git user name, or `user` if git has none. Only merged-branch rules (step 18) can't end.

### 24. A broken memory file never breaks the session
- **Do:** `cp .claude/nsit/memory.json /tmp/nsit-backup.json && echo '{oops' > .claude/nsit/memory.json`, then start a session and work normally.
- **Expect:**
  - The session works normally, with no reminders or blocks. The hook only notes the problem in debug output.
  - If Claude tries to record, `add` says `cannot read the memory file` and leaves the file untouched.
- Restore with `cp /tmp/nsit-backup.json .claude/nsit/memory.json`.

### 25. Hand edits are respected
- **Do:** edit `memory.json` yourself. For example, set an entry's `"status"` to `"retired"`, or change `"violations"` to `0` and `"enforce"` to `"warn"`.
- **Expect:** the next session or tool call follows the edited state. Keep it valid JSON.

---

## Known limits (expected, not bugs)

- **Recording is up to Claude.** The hooks nudge it, and ask once more at the end of the turn if nothing was recorded. A rule said very casually may still not be kept. Saying "remember…" or using the skill makes it reliable.
- **Some warnings arrive late.** For Bash commands and brand-new files, the warning comes with the result, after the action. File edits are covered earlier: Claude has to read a file before editing it, and the reminder comes with the read.
- **Edit blocks only watch Edit-type tools.** A Bash command writing into a blocked folder (`echo x > nsit-sandbox/legacy/a`) isn't caught by an `Edit:` rule. It would need a `Bash:` rule.
- **Searches above a blocked folder aren't blocked** (step 15).
- **The prompt check is keyword-based.** Words like "because" or "until" fire it often. Claude is told to ignore the nudge when nothing is worth keeping.
- **The plugin doesn't write CLAUDE.md itself.** Everything lives in `.claude/nsit/memory.json`. Stale or contradicting `CLAUDE.md` lines are shown to Claude, which proposes the edit.

## Clean up

```bash
rm -rf nsit-sandbox .claude/nsit      # in the target project; leaves the rest of .claude/ alone
rm -rf /tmp/nsit-plain /tmp/nsit-backup.json
```
