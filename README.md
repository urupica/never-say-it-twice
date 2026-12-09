# never-say-it-twice: a project memory for Claude Code

A Claude Code plugin that gives Claude a project memory. It keeps what you agree while you work: decisions, rules and lessons, each with who said it, when and why. It brings each one back in later sessions, at the moment and in the folder it belongs to. It ends rules when their condition is met, notices rules gone stale because the code moved, and blocks an action once its rule keeps being broken.

It is made of hooks, a skill and one Python script, using the standard library only. It makes no network calls and no model calls of its own (see [Why no model calls](#why-no-model-calls)).

## Install

You need Claude Code and `python3` on your `PATH`.

Inside Claude Code:

```
/plugin marketplace add urupica/never-say-it-twice
/plugin install never-say-it-twice@never-say-it-twice
```

From a shell, the same:

```bash
claude plugin marketplace add urupica/never-say-it-twice
claude plugin install never-say-it-twice@never-say-it-twice
```

Restart Claude Code afterwards. `/hooks` then lists the plugin's hooks, and the `never-say-it-twice:remember` skill is available.

To try it from a clone of this repo without installing it, run `./try-plugin ~/some-project`. That starts Claude in that project with only this plugin loaded.

## What it does

| Job | How |
|---|---|
| **Remember what was agreed, and why** | When a message sounds like a decision or a correction ("always…", "never…", "we decided…", "leave X alone until…", "I told you…", "that's wrong"), a hook nudges Claude to record it with the `remember` skill. If the turn ends with nothing recorded, a `Stop` hook asks Claude once more, at most once per message. The entry keeps the text, the reason, who (the git user) and when (today). At the start of every session, global rules and lessons are put in Claude's context. |
| **Know when a rule stops applying** | A rule can end on a condition: `date:2026-12-24`, `merged:<branch>`, `exists:<path>`, `gone:<path>`, or free text. Each session start checks the conditions, ends the entries whose condition is met, and tells Claude once. Paths named in a rule are remembered, and when they disappear the rule is marked **stale**, so Claude asks you what to do with it. If the path comes back, the rule is active again. The same goes for the project's own `CLAUDE.md`, `.claude/CLAUDE.md` and `CLAUDE.local.md`: a line naming a project file that no longer exists is reported at session start, and Claude proposes an edit to it. |
| **Apply a rule only where it belongs** | A rule with `--scope "src/legacy/**"` is not in the session-start context. It is shown the first time Claude reads, edits, searches or runs a command touching those paths, once per session, and again after `/clear` or `/compact`. A rule for a task or moment, `--when "release\|publish"`, is also left out of session start, and shown once when your message, a shell command or a file touched matches the task. |
| **Learn from what went wrong** | When a Bash command fails, the failure is remembered for the session, with secrets redacted. When a similar command then works, Claude is told "earlier X failed, now Y worked" and asked to record a **lesson**. Lessons are shown at every session start. |
| **Keep the instructions clean** | `add` refuses an entry that repeats or rephrases an existing one, and points to `--replaces rN`. Replacing marks the old entry `replaced` and links both, so there is never a second, contradicting line. After every `add`, related entries and `CLAUDE.md` lines are shown, so Claude retires a contradicting entry or proposes an edit to the contradicting line. Ended, replaced and retired entries leave the context, and leave `memory.json` 30 days after they end (`nsit prune` does it now), so the file stays short. |
| **Stop a rule being broken again** | A rule can name an action: `--block "Edit:src/legacy/**"` (edits there, also by shell commands like `sed -i` or `>`), `"Bash:git push --force"`, `"Read:secrets/**"` (reads, searches and `cat` there), or what is written: `"Content:console\.log\("`. Breaking it is warned about and counted. Once a rule has been broken twice, a `PreToolUse` hook **denies** the action from the 3rd attempt on and says why. `--strict` blocks from the first try. When you correct Claude for breaking a rule that was only written in `CLAUDE.md`, Claude records it with `--broken`, so that breach already counts. |

**Never keep a secret.** Every field of an entry is checked before it is saved. That covers:
- known key shapes: provider API keys, GitHub tokens, private keys, passwords in URLs, bearer and basic auth
- `KEY=value` assignments
- secrets in words or flags: "the password is hunter2", `mysql -pX`, `--password=X`, `sshpass -p X`, `curl -u user:X`
- long random-looking strings, including those inside URL paths
- any value found in the project's `.env` files If one matches, the entry is refused and Claude is told to name the variable instead. Failed commands kept for lessons are redacted the same way before they are stored.

## What it writes, and where

| What | Where | When |
|---|---|---|
| The project memory | `<project>/.claude/nsit/memory.json` | When an entry is added, replaced or retired; when a session start ends an entry or marks it stale; when a block rule's counters change. Written atomically. |
| Per-session scratch | `$TMPDIR/nsit-<uid>/<session id>.json` (e.g. `/tmp/nsit-1000/…`) | During a session: which scoped rules were already shown, warned actions waiting to be counted, whether the last message asked for a recording, and the last 10 failed commands (redacted). When the session ends (`SessionEnd`), everything but the list of reminders already shown is dropped (that list lets `claude --resume` not repeat them); the file is removed then if empty, otherwise after 2 days, as are files left by crashed sessions. |

Nothing else. The plugin never writes `CLAUDE.md` or your settings itself: when a `CLAUDE.md` line is stale or contradicts a new rule, Claude proposes the edit and you accept it or not. It sends nothing anywhere. `memory.json` is plain JSON that is safe to commit, so your team shares the memory, and it is meant to be edited by hand if you like. A hand-set `"enforce": "block"` or `"status": "retired"` is respected. If the file is broken, the hooks stay silent and the session works normally.

An entry looks like this:

```json
{
  "id": "r2",
  "kind": "rule",
  "text": "Leave src/legacy alone until the redesign is merged",
  "why": "the redesign rewrites it",
  "who": "Ana Example",
  "when": "2026-12-08",
  "source": "user",
  "scope": ["src/legacy/**"],
  "status": "active",
  "until": {"type": "merged", "value": "redesign"},
  "block": {"tool": "Edit", "pattern": "src/legacy/**"},
  "enforce": "warn",
  "violations": 0,
  "refs": ["src/legacy"]
}
```

- `kind`: rule, decision or lesson.
- `source`: user, or failure for a lesson learned from a failed command.
- `status`: active, stale, expired, replaced or retired.
- Replacing sets `replaces` on the new entry, and `replaced_by` and `ended` on the old one.

What Claude sees at session start:

```
# Project memory (never-say-it-twice plugin, stored in .claude/nsit/memory.json)

Rules and decisions for this project. Follow them:
- [r1] Use single quotes in shell scripts — why: our scripts broke twice on $ expansion (Ana Example, 2026-12-08)

Lessons learned (how this project really works):
- [r3] Run tests with `pytest -q tests/unit` — why: plain pytest picks up the slow e2e folder (Ana Example, 2026-12-08)

1 more rule(s) apply only to specific paths; they are shown when you touch those files.
```

## Using it

Mostly you just talk. Say "we always deploy from `main`, because staging tracks it" or "leave the billing page alone until the redesign is merged". Claude records it and says so in one line ("Noted for next time: [r4] …"). Saying "remember …" makes it certain.

Ask Claude to show the memory, or run the command yourself. The plugin lives in Claude Code's plugin cache; the path is in the session-start context:

```bash
NSIT="python3 /path/to/never-say-it-twice/solution/scripts/nsit.py"
$NSIT list                    # what is active, and what is stale
$NSIT list --all              # also ended entries: [replaced] → [r5], [expired], [retired]
$NSIT add --text "Use pnpm, not npm" --why "the lockfile is pnpm's" --block "Bash:\bnpm (i|install)\b"
$NSIT add --text "Use npm again" --replaces r4
$NSIT retire r2 --reason "the redesign shipped"
$NSIT path                    # where the memory file is
```

`add` options:

- `--kind rule|decision|lesson`, `--why`, `--who` (defaults to the git user), `--source user|failure|claude`
- `--scope <glob>` (repeatable), `--when <regex>` (a task: matched against your messages and shell commands)
- `--until date:YYYY-MM-DD|merged:<branch>|exists:<path>|gone:<path>|<free text>`
- `--block Bash:<regex>|Edit:<glob>|Read:<glob>|Content:<regex>`, `--strict`, `--broken` (count one breach now)
- `--replaces rN`, `--force` (save even if it looks like a repeat)

`Edit:` covers Edit, Write, MultiEdit and NotebookEdit, and shell commands that write into the area: redirects, `tee`, `rm`, `touch`, `sed -i`, `mv`, the target of `cp`, `git checkout --`. `Read:` also covers Grep and Glob searches, and shell commands naming a path, inside the area. `Content:` matches the new text of an edit, anywhere or within `--scope`.

## How it works

| Hook | Matcher | What it does |
|---|---|---|
| `SessionStart` | (all: startup, resume, clear, compact) | Checks end conditions and stale paths, saves changes, and gives Claude the global rules, the lessons, what ended or went stale, and how to record. |
| `UserPromptSubmit` | (none: every prompt) | Shows `--when` rules whose task the prompt mentions, once per session. If the prompt sounds like a decision or a correction, reminds Claude to record it, with who and when filled in. |
| `PreToolUse` | `Bash\|Read\|Grep\|Glob\|Edit\|Write\|MultiEdit\|NotebookEdit` | Shows scoped rules for the paths involved, once per session. For block rules: warns, or denies once a rule was broken twice or is `--strict`. |
| `PostToolUse` | same | Counts a breach that went ahead after a warning. Notices "a failed command now works" and asks for a lesson. |
| `PostToolUseFailure` | `Bash` | Keeps the failed command and error for the session, redacted, and asks Claude to record a lesson once it finds what works. |
| `Stop` | (none) | If the last message was nudged and nothing was recorded, asks Claude once to record it or just finish. Never twice in a row (`stop_hook_active`). |
| `SubagentStart` | (none) | Gives a subagent the global rules and lessons. Its scoped reminders are counted separately, so it never uses up the main conversation's. |
| `SessionEnd` | (none) | Drops the session's failed commands and flags from its scratch file. |

All of it is `solution/scripts/nsit.py`: `nsit.py hook <event>` for the hooks, and `add`, `list`, `retire` and `path` for the CLI. A hook never fails the session: errors go to stderr and it exits 0. The `remember` skill (`solution/skills/remember/SKILL.md`) tells Claude when and how to record, to keep entries short, to replace rather than contradict, and never to store a secret.

## Tests

- **Unit tests:** `python3 -m unittest discover -s solution/tests`, 224 tests. Each runs in its own temporary folder, with git and every subprocess mocked, so nothing touches your files or your config.
- **End to end:** `python3 tests/e2e/run_e2e.py` builds a sample repo in `/tmp` and plays through the 25 steps of [`docs/try-it.md`](docs/try-it.md), plus steps 26–28 for its task-rule, pruning and `--broken` lines. It drives real headless Claude Code sessions that load only this plugin, then prints PASS / FAIL / SOFT per step and cleans up. A full run is about 65 short sessions on your own Claude usage; `--only 7,13` runs a few. See [`tests/e2e/README.md`](tests/e2e/README.md).
- **By hand:** [`docs/try-it.md`](docs/try-it.md) is a guided tour of 25 things to try on any folder, from simple to complex, with what to expect.

## Known limits

- **Recording is up to Claude.** The hooks nudge, and ask once more at the end of the turn, but Claude decides. A rule said very casually may not be kept; "remember …" makes it reliable.
- **Some warnings arrive late.** For a Bash command or a brand-new file, the reminder comes with the result, after the action. Edits to existing files are covered earlier, because Claude reads a file before editing it.
- **Shell commands are read, not run.** A write hidden in a script, `python -c` or `cd x && touch y` isn't seen by an `Edit:` rule; a `Bash:` rule can cover it.
- **Content rules see what an edit writes, not the whole file**, and nothing written by shell commands.
- **A very long memory is cut.** Claude Code caps hook context at 10,000 characters, so the session-start text stays under 8,000: lessons and rules newest first, then "N more: run `nsit list`".
- **Two sessions at once** can lose a counter update. Writes are atomic, so the file never breaks. `memory.json` merged across branches can hold two entries with the same id.
- **Squash-merged branches** don't count as merged: their rule shows as stale once the branch is deleted, and Claude asks.
- **The decision check on prompts is keyword-based and English-only**, so it fires on some harmless messages and misses others. Claude is told to ignore it when nothing is worth keeping.
- **Stale `CLAUDE.md` lines are found only for clear project paths**: `./x`, or a path whose top folder exists. A folder that vanished entirely isn't noticed.
- **The duplicate check is text-based.** Two short rules differing in one or two words can look like repeats. Claude is then told to use `--force` if they really differ.
- **The plugin doesn't write `CLAUDE.md` itself.** The memory lives in `.claude/nsit/memory.json` and reaches Claude through the hooks. `CLAUDE.md` changes are proposed by Claude.

## Why no model calls

The plugin already has a model: the session's own Claude. The hooks hand it the right facts at the right moment, and it does the judging: is this a decision, does it contradict a rule or a `CLAUDE.md` line, what is the lesson. That costs only the short text the hooks add, with no extra wait.

Claude Code can run model-backed hooks (`type: "prompt"` and `type: "agent"`) without an API key. They don't fit here:
- `hooks.json` is static, so such a hook would make a model call on every edit or every turn, for every user, even in projects with nothing stored.
- A prompt hook only sees the hook input, not the conversation, so it couldn't tell whether a decision went unrecorded. The `Stop` command hook can, for free.

Where one would pay off is an **opt-in semantic check**, for rules no path, command or pattern can express ("don't add dependencies"). It would run only in projects that have such rules. That is a possible extension, not built.

## Repo layout

```
solution/                    the plugin
  .claude-plugin/plugin.json   manifest
  hooks/hooks.json             the eight hooks
  scripts/nsit.py              hook handler and CLI
  skills/remember/SKILL.md     when and how Claude records
  tests/test_nsit.py           unit tests
tests/e2e/                   end-to-end harness (headless Claude sessions)
docs/try-it.md               hands-on guide: 25 things to try
.claude-plugin/              marketplace entry pointing at solution/
try-plugin                   run Claude on a project with only this plugin
demo.tape, demo/setup.sh      the demo video: `vhs demo.tape` writes demo.mp4
check                        pre-hand-in checks
.worklog/                    the work log kept while building it
```
