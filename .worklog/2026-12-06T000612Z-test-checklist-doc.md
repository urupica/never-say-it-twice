**Their words:**

> The @docs/try-it.md file is very useful. Can you create an artifact or any other type of document where I can document and check off all test cases? Just add the main section titles (e.g. "Level 8: robustness") and the subsections (e.g. "23. A folder without git") with checkmarks so I can mark an item as done, the @docs/try-it.md document will still be my reference as it contain all the details. And if there could be a text field for my comments under each item that would be amazing, that way I can write down what worked, what didn't and how we can expand this plugin.

**What I did:**

- I created a Claude Doc, "never-say-it-twice: test checklist", private to the user. Its link is in the reply.
- It has:
  - a one-line explanation of how to use it, pointing to `docs/try-it.md`
  - the 8 levels as headings
  - all 25 tests as checkboxes, each with a "Notes:" line inside it
  - an "Overall findings and ideas" section at the end
- Tests that depend on Claude following a nudge are marked "(may vary)".
- I read the doc back to check that each "Notes:" line sits inside its test.
- I saved the doc's link in Claude's memory for this project, so a later session can read the user's notes before improving the plugin.
- Nothing in the repo changed except this entry.

**Files changed:**

- `.worklog/2026-12-06T000612Z-test-checklist-doc.md` (this entry)
- Outside the repo: the new Claude Doc, and a memory note pointing to it

**Where it stands:**

Done. The checklist is ready to fill in. This entry is not committed.
