**Their words:**

> Can you explain what "matcher" is for in each hook? Sometimes it's defined, sometimes not, why? And what does it do?

**What I did:**

I explained what `matcher` does in `solution/hooks/hooks.json`:
- It is a filter Claude Code applies before it runs the hook command.
- For tool events it matches the tool name.
- For SessionStart it matches how the session started; UserPromptSubmit has no matcher.
- I said why each hook in our config has or lacks one.

I also pointed out a gap: Grep and Glob aren't covered by the PreToolUse matcher, so a `Read:` block rule can't see them. I changed no code.

**Files changed:**

- `.worklog/2026-12-04T214349Z-explain-hook-matchers.md` (this entry)

**Where it stands:**

Done, it was a question. The plugin work is still uncommitted.
