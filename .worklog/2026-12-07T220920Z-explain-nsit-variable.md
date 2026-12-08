**Their words:**

> in task 3. you mention "$NSIT list", how am I supposed to call it in the target repository?

**What I did:**

I explained these points:
- `$NSIT` is a shell variable defined in the guide's "Before you start" section. The user sets it once in a second terminal, with the path to this repo filled in.
- Run from inside the target repo, the script finds the project by itself, so `--project` isn't needed there.
- The same command works from inside the Claude session with the `!` prefix.
- An alias is an optional way to make it permanent.

I offered to make step 3 of `docs/try-it.md` point back to that section. I changed no files.

**Files changed:**

- `.worklog/2026-12-07T220920Z-explain-nsit-variable.md` (this entry)

**Where it stands:**

Answered; waiting to hear whether to clarify the guide.
