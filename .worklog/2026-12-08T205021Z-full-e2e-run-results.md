**Their words:**

(no new message: this entry reports the full e2e run started in the previous reply)

**What I did:**

- **Full run:** 68 Claude sessions in about 8 minutes, with 27 PASS, 0 FAIL, 1 SOFT and 0 SKIP.
  - Step 4, the one that failed once before, passed.
  - **Step 21 was SOFT:** Claude didn't run the working command after the failure, so the lesson capture wasn't exercised. Rerun alone, step 21 passed: a nudge after the failure, then a note at the fix, then the lesson recorded.
- **Step 28 note:** Claude recorded the `CLAUDE.md` rule as `--strict` (blocked from now on) rather than `--broken`. The user had asked for it to be "enforced from now on", so that is a fair reading, and the step passes either way.
- **Clean-up:** the harness removed its /tmp folder, 8 session files and its transcripts. Only the user's four older session files remain in /tmp/nsit-1000/.

**Files changed:**

- `.worklog/2026-12-08T205021Z-full-e2e-run-results.md` (this entry)

**Where it stands:**

Done. The quick-win changes are verified but not committed; waiting for them to commit. The demo video link and the push are still open.
