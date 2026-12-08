---
name: remember
description: Record a project rule, decision, preference or lesson so later sessions know it. Use when the user states how things should be done here ("always…", "never…", "we decided…", "leave X alone until…", "from now on…"), explains why a habit exists, corrects you, or when a failed command taught you how the project really works. Also use to update or retire an entry that has gone stale.
---

# Remember it, so nobody has to say it twice

The project memory lives in `.claude/nsit/memory.json`. You never edit that file by hand: use the `nsit.py` command. The session context gives its full path as `python3 ".../scripts/nsit.py"`. Below it is written as `nsit`.

## When to record

- The user states a rule, convention, decision or preference that should outlast this session. Record it even when it was said in passing.
- The user corrects you. Record the correct way, not the mistake.
- A command failed and you found what works (the right test command, a required flag, a setup step). Record that as a lesson.

Don't record one-off task instructions ("rename this variable"), things already in CLAUDE.md, or anything you only guessed.

## How

```bash
nsit add --kind rule|decision|lesson --text "<one sentence, imperative>" --why "<the reason, in the user's words>" \
  [--scope "src/legacy/**"] [--when "release|publish"] [--until merged:redesign] [--block "Edit:src/legacy/**"] \
  [--broken] [--source user|failure]
```

- `--text`: one short, self-contained sentence. Name files and commands exactly, in backticks.
- `--why`: always give the reason if one was stated or is clear. Without it, a rule is hard to judge later.
- `--scope`: use it when the rule is about specific folders or files, so it only comes up there. Leave it out for project-wide rules.
- `--when`: use it when the rule is about a task or moment, not files: "before a release, bump the changelog" → `--when "release|publish"`. It is a case-insensitive regex matched against the user's messages, shell commands and the paths you touch; the rule is shown only when one matches, not at session start. Pick words the user would say for that task. Don't use it for project-wide habits ("always use single quotes in shell scripts" is not a task: it applies whenever you write one), and use `--scope` for rules about files.
- `--until`: use it when the rule has an end.
  - `date:YYYY-MM-DD`
  - `merged:<branch>`: ends once that branch is merged into main or master
  - `exists:<path>`: ends once the path exists
  - `gone:<path>`: ends once the path is removed
  - free text: you retire it by hand when the condition is met
- `--block`: use it for "never do X" rules where the action can be matched.
  - `Bash:<regex>` matches a command
  - `Edit:<glob>` matches a file write there, also by a shell command (`>`, `rm`, `sed -i`, `mv`)
  - `Read:<glob>` matches a file read, a Grep or Glob search, or a shell command naming a path inside that area
  - `Content:<regex>` matches new text written by an edit: "never use moment.js" → `--block "Content:from ['\"]moment"`, "no console.log" → `--block "Content:console\.log\("`. Add `--scope` to limit it to some files.

  The first breaches are warned about. After 2 the action is blocked. Add `--strict` only if the user wants a hard block from the start.
- `--broken`: add it (with `--block`) when the user corrects you for breaking a rule they had already given, in `CLAUDE.md` or earlier, so that breach counts toward the block.
- Who and when are filled in automatically: the git user name and today's date. Add `--who` if someone else decided it.
- `--source failure` marks lessons learned from a failed command.

## Keep it clean

- If `add` answers "Not saved: it repeats [rN] …", the rule already exists. If your new text updates it, rerun with `--replaces rN`. Never add a second entry that contradicts the first.
- When the user changes their mind about a rule, use `--replaces rN` with the new rule.
- `nsit list` shows what is remembered. `nsit retire rN --reason "…"` ends an entry whose condition is met or that the user says no longer applies.
- When the session context lists entries that ended or may be stale, tell the user in one line. Then update or retire them as they decide.
- After `add`, read the "Related" lines it prints. If an entry says otherwise, retire it. If a `CLAUDE.md` line says otherwise, or the session context lists it as stale, propose an edit to that line, so the instructions never contradict each other.
- When the user corrects you ("I told you…", "that's wrong"), record the correct way, so they never have to say it a third time. If the rule was already written (`CLAUDE.md`, an entry) and its action can be matched, record it with `--block … --broken`.
- Ended, replaced and retired entries are removed from `memory.json` 30 days after they end (git keeps the history). `nsit prune --days 0` removes them all now.

## Never store secrets

Never put an API key, token, password, or any value from an `.env` file into an entry. Name the variable instead: "the API key is read from `STRIPE_KEY` in `.env`". `add` refuses text that looks like a secret.

After recording, tell the user in one short line what you kept, e.g. "Noted for next time: [r4] …".
