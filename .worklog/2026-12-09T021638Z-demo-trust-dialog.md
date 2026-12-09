**Their words:**

> It looks like creating the demo failed at the first time it entered claude code because it didn't confirm that it trusts the folder. Please fix that.

**What I did:**

- **Cause, found with short probe tapes in my scratchpad** (each started Claude Code in a new /tmp folder and took screenshots, with no prompt sent, and deleted the folder):
  - In this Claude Code version (2.1.340) the trust dialog defaults to "No, exit", so the tape's blind Enter quit Claude.
  - Keys only take effect about 2 seconds after the dialog is drawn. Down pressed right away, and `2`, did nothing; Down after a 2-second pause moved to "Yes, I trust this folder".
- **The sequence that works:** `Wait+Screen@60s /I trust this folder/`, a 2-second pause, Down, Enter. Claude Code then reached its ready prompt. Starting `claude` again in the same folder showed no dialog.
- **Fixes in `demo.tape`:**
  - Session 1 now uses that sequence.
  - Session 2 no longer presses Enter, since the folder is trusted by then.
  - The hidden waits for Claude are longer (75–100 s), because the probes showed their default is Opus 5.5 at high effort. The waits are hidden, so the video length doesn't change.
  - I kept their added GIF and WebM outputs.
- **Checks:** `vhs validate demo.tape` passes. I removed the probe files. I did not rerun the whole tape, because that reinstalls their plugin and runs Claude turns.

**Files changed:**

- `demo.tape`
- `.worklog/2026-12-09T021638Z-demo-trust-dialog.md` (this entry)

**Where it stands:**

Fixed, not recorded by me and not committed: waiting for them to run `vhs demo.tape` again.
