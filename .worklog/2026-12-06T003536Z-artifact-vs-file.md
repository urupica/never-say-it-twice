**Their words:**

> What's the difference between the page that's an artifact and the @docs/test-sheet.html document? Where is the data saved?

**What I did:**

I explained these points:
- `docs/test-sheet.html` is the page's source. The artifact is a copy of that file published to claude.ai. Editing the local file changes nothing online until it is published again.
- Results saved from the artifact go to its own database on claude.ai, not into the HTML or the repo. They live in collection `results`, with docs `t01`–`t25` and `overall`.
- Opening the local file directly in a browser has no database. It falls back to that browser's local storage, which is separate from the artifact's data.
- The database's read rule lets anyone the page is shared with read the notes.

I changed no code.

**Files changed:**

- `.worklog/2026-12-06T003536Z-artifact-vs-file.md` (this entry)

**Where it stands:**

Done, it was a question. `docs/test-sheet.html` and the last two log entries are still uncommitted.
