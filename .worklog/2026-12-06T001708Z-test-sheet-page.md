**Their words:**

> Maybe instead of just checking items off can you add passed / failed checkboxes just using checkmark or cross buttons, only one of them can be clicked, and if it passed mark it green, otherwise red?

**What I did:**

- A Claude Doc's checkboxes can't do this: no two-way exclusive choice, and no colour that follows the choice. So I built a small artifact page, "Plugin test sheet", instead. Its source is `docs/test-sheet.html`.
- On the page:
  - Each of the 25 tests has a ✓ and a ✗ button. Only one can be on at a time, clicking it again clears it, and the row turns green or red.
  - Each test has a notes box, and there are three "overall" boxes at the end.
  - A tally bar counts passed, failed and not tried, and the list can be filtered by those.
  - "Copy as Markdown" puts the results on the clipboard.
- Results are saved to the page's own database, one document per test. Only the owner can write. When the database isn't available, the page falls back to the browser's storage.
- I checked the script's syntax, published the page, declared the database, and checked that the empty storage answers. I couldn't look at the page in a browser from here.
- Before replacing the doc, I checked it: the user had typed only a space, so nothing was lost. I left the old doc in place.
- I updated Claude's memory for this project to point to the new page and its data.

**Files changed:**

- `docs/test-sheet.html` (new)
- `.worklog/2026-12-06T001708Z-test-sheet-page.md` (this entry)
- Outside the repo: the new artifact page, and the memory note

**Where it stands:**

Done. The page is live and private to the user. Nothing is committed. The old Claude Doc checklist still exists, waiting for the user to decide whether to delete it.
