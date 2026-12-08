# never-say-it-twice: a project memory for Claude Code

A Claude Code plugin that gives Claude a project memory. It keeps what you agree while you work: decisions, rules and lessons, each with who said it, when and why. It brings each one back in later sessions, at the moment and in the folder it belongs to. It ends rules when their condition is met, notices rules gone stale because the code moved, and blocks an action once its rule keeps being broken.

It is made of hooks, a skill and one Python script, using the standard library only. It makes no network calls and no model calls of its own.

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
| **Remember what was agreed, and why** | When a message sounds like a decision ("always…", "never…", "we decided…", "leave X alone until…"), a hook nudges Claude to record it with the `remember` skill. The entry keeps the text, the reason, who (the git user) and when (today). At the start of every session, global rules and lessons are put in Claude's context. |
| **Know when a rule stops applying** | A rule can end on a condition: `date:2026-12-24`, `merged:<branch>`, `exists:<path>`, `gone:<path>`, or free text. Each session start checks the conditions, ends the entries whose condition is met, and tells Claude once. Paths named in a rule are remembered, and when they disappear the rule is marked **stale**, so Claude asks you what to do with it. If the path comes back, the rule is active again. |
| **Apply a rule only where it belongs** | A rule with `--scope "src/legacy/**"` is not in the session-start context. It is shown the first time Claude reads, edits, searches or runs a command touching those paths, once per session, and again after `/clear` or `/compact`. |
| **Learn from what went wrong** | When a Bash command fails, the failure is remembered for the session, with secrets redacted. When a similar command then works, Claude is told "earlier X failed, now Y worked" and asked to record a **lesson**. Lessons are shown at every session start. |
| **Keep the instructions clean** | `add` refuses an entry that repeats or rephrases an existing one, and points to `--replaces rN`. Replacing marks the old entry `replaced` and links both, so there is never a second, contradicting line. Ended, replaced and retired entries leave the context. |
| **Stop a rule being broken again** | A rule can name an action: `--block "Edit:src/legacy/**"`, `"Bash:git push --force"` or `"Read:secrets/**"`. Breaking it is warned about and counted. Once a rule has been broken twice, a `PreToolUse` hook **denies** the action from the 3rd attempt on and says why. `--strict` blocks from the first try. |

**Never keep a secret.** Every field of an entry is checked before it is saved. That covers known key shapes (provider API keys, GitHub tokens, private keys, passwords in URLs, bearer tokens), `KEY=value` assignments, long random-looking strings, and any value found in the project's `.env` files. If one matches, the entry is refused and Claude is told to name the variable instead. Failed commands kept for lessons are redacted the same way before they are stored.

## What it writes, and where

| What | Where | When |
|---|---|---|
| The project memory | `<project>/.claude/nsit/memory.json` | When an entry is added, replaced or retired; when a session start ends an entry or marks it stale; when a block rule's counters change. Written atomically. |
| Per-session scratch | `$TMPDIR/nsit-<uid>/<session id>.json` (e.g. `/tmp/nsit-1000/…`) | During a session: which scoped rules were already shown, warned actions waiting to be counted, and the last 10 failed commands (redacted). Never read by a later session. |

Nothing else. It doesn't edit `CLAUDE.md` or your settings, and it sends nothing anywhere. `memory.json` is plain JSON that is safe to commit, so your team shares the memory, and it is meant to be edited by hand if you like. A hand-set `"enforce": "block"` or `"status": "retired"` is respected. If the file is broken, the hooks stay silent and the session works normally.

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
- `--scope <glob>` (repeatable)
- `--until date:YYYY-MM-DD|merged:<branch>|exists:<path>|gone:<path>|<free text>`
- `--block Bash:<regex>|Edit:<glob>|Read:<glob>`, `--strict`
- `--replaces rN`, `--force` (save even if it looks like a repeat)

`Edit:` covers Edit, Write, MultiEdit and NotebookEdit. `Read:` also covers Grep and Glob searches inside the area.

## How it works

| Hook | Matcher | What it does |
|---|---|---|
| `SessionStart` | (all: startup, resume, clear, compact) | Checks end conditions and stale paths, saves changes, and gives Claude the global rules, the lessons, what ended or went stale, and how to record. |
| `UserPromptSubmit` | (none: every prompt) | If the prompt sounds like a decision, reminds Claude to record it, with who and when filled in. |
| `PreToolUse` | `Bash\|Read\|Grep\|Glob\|Edit\|Write\|MultiEdit\|NotebookEdit` | Shows scoped rules for the paths involved, once per session. For block rules: warns, or denies once a rule was broken twice or is `--strict`. |
| `PostToolUse` | same | Counts a breach that went ahead after a warning. Notices "a failed command now works" and asks for a lesson. |
| `PostToolUseFailure` | `Bash` | Keeps the failed command and error for the session, redacted, and asks Claude to record a lesson once it finds what works. |

All of it is `solution/scripts/nsit.py`: `nsit.py hook <event>` for the hooks, and `add`, `list`, `retire` and `path` for the CLI. A hook never fails the session: errors go to stderr and it exits 0. The `remember` skill (`solution/skills/remember/SKILL.md`) tells Claude when and how to record, to keep entries short, to replace rather than contradict, and never to store a secret.

## Tests

- **Unit tests:** `python3 -m unittest discover -s solution/tests`, 165 tests. Each runs in its own temporary folder, with git and every subprocess mocked, so nothing touches your files or your config.
- **End to end:** `python3 tests/e2e/run_e2e.py` builds a sample repo in `/tmp` and plays through the 25 steps of [`docs/try-it.md`](docs/try-it.md). It drives real headless Claude Code sessions that load only this plugin, then prints PASS / FAIL / SOFT per step and cleans up. A full run is about 60 short sessions on your own Claude usage; `--only 7,13` runs a few. See [`tests/e2e/README.md`](tests/e2e/README.md).
- **By hand:** [`docs/try-it.md`](docs/try-it.md) is a guided tour of 25 things to try on any folder, from simple to complex, with what to expect.

## Known limits

- **Recording is up to Claude.** The hooks only nudge. A rule said very casually may not be kept; "remember …" makes it reliable.
- **Some warnings arrive late.** For a Bash command or a brand-new file, the reminder comes with the result, after the action. Edits to existing files are covered earlier, because Claude reads a file before editing it.
- **`Edit:` rules watch edit tools only.** A shell redirect into a blocked folder needs a `Bash:` rule.
- **The decision check on prompts is keyword-based**, so it fires on harmless messages too. Claude is told to ignore it when nothing is worth keeping.
- **The duplicate check is text-based.** Two short rules differing in one or two words can look like repeats. Claude is then told to use `--force` if they really differ.
- **Nothing is written to `CLAUDE.md`.** The memory lives in `.claude/nsit/memory.json` and reaches Claude through the hooks.

## Repo layout

```
solution/                    the plugin
  .claude-plugin/plugin.json   manifest
  hooks/hooks.json             the five hooks
  scripts/nsit.py              hook handler and CLI
  skills/remember/SKILL.md     when and how Claude records
  tests/test_nsit.py           unit tests
tests/e2e/                   end-to-end harness (headless Claude sessions)
docs/try-it.md               hands-on guide: 25 things to try
.claude-plugin/              marketplace entry pointing at solution/
try-plugin                   run Claude on a project with only this plugin
check                        pre-hand-in checks
.worklog/                    the work log kept while building it
```
