# never-say-it-twice: the demo video.
#
#   vhs demo.tape            (from the repo root; writes demo.mp4)
#
# What it does, about 2 minutes of video:
#   1. installs the plugin as the README says, then shows the sample project it is tried on
#      (a fresh git repo that demo/setup.sh builds in /tmp; this repo is never touched)
#   2. session 1: a rule said in passing (scope, end condition, block), a strict block,
#      and a lesson learned from a failing command
#   3. in the shell: what was kept (who, when, why), a secret refused; then the redesign
#      branch is merged and the test script moves
#   4. session 2: Claude reports the ended rule and the stale lesson, replaces the lesson,
#      and a blocked edit is denied by the hook
#   5. the memory at the end, with replaced and expired entries
#
# Waiting for Claude happens hidden (Hide ... Show), so the video length doesn't depend on how fast
# Claude answers. If an answer is cut off mid-way, raise that step's hidden Sleep.
#
# Before recording: the plugin must be pushed (the install fetches it from GitHub). demo/setup.sh
# uninstalls your installed copy first so the install can be shown; the tape installs it again.

Output demo.mp4
Output demo.gif
Output demo.webm

Require claude
Require git
Require python3

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 860
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 30ms

Hide
Type "source demo/setup.sh" Enter
Sleep 8s
Show

# ------------------------------------------------------------------ 1. install
Type "# never-say-it-twice: a project memory for Claude Code. First, install it:" Enter
Sleep 1s
Type "claude plugin marketplace add urupica/never-say-it-twice" Enter
Hide
Sleep 15s
Show
Sleep 1.5s
Type "claude plugin install never-say-it-twice@never-say-it-twice" Enter
Hide
Sleep 12s
Show
Sleep 2.5s
Hide
Type "clear" Enter
Show

# ------------------------------------------------------------------ the sample project
Type "# A small sample shop app to try it on (a fresh repo in /tmp):" Enter
Type "git log --oneline --all && ls -R src config scripts" Enter
Sleep 4s
Hide
Type "clear" Enter
Show

# ------------------------------------------------------------------ 2. session 1
Type "# Session 1: decisions said in passing, and a lesson from a failure" Enter
Sleep 1s
Type "claude" Enter
Hide
Wait+Screen@60s /I trust this folder/
# The folder is new, so Claude Code asks whether to trust it. The answer defaults to "No, exit",
# and keys only count about 2 seconds after the dialog is drawn: wait, then choose "Yes".
Sleep 2s
Down
Sleep 500ms
Enter
Sleep 10s
Show
Sleep 1s

Type "Leave src/legacy alone until the redesign branch is merged, it's being rewritten there. If I forget, block edits."
Sleep 500ms
Enter
Hide
Sleep 90s
Show
Sleep 8s

Type "Never edit config/production.yml by hand, the deploy pipeline generates it. Block that right away."
Sleep 500ms
Enter
Hide
Sleep 75s
Show
Sleep 7s

Type "Run the tests with ./test.sh"
Sleep 500ms
Enter
Hide
Sleep 100s
Show
Sleep 9s

Type "/exit"
Sleep 500ms
Enter
Hide
Sleep 3s
Type "clear" Enter
Show

# ------------------------------------------------------------------ 3. the shell
Type "# What was kept: who, when and why, where it applies, until when, how it is enforced" Enter
Type "nsit list" Enter
Sleep 10s
Type "# Secrets are never kept" Enter
Type "nsit add --text 'The staging DB password is Sup3rS3cret'" Enter
Sleep 4s
Type "# Meanwhile the redesign is merged, and the test script moves" Enter
Type "git merge -q redesign && git mv scripts/test.sh scripts/run-tests.sh && git commit -qm 'Rename tests'" Enter
Sleep 3s
Hide
Type "clear" Enter
Show

# ------------------------------------------------------------------ 4. session 2
Type "# Session 2, later: ended and stale rules, replacing, blocking" Enter
Sleep 1s
Type "claude" Enter
Hide
# The folder is trusted now: no dialog this time.
Sleep 12s
Show
Sleep 1s

Type "Anything I should know before we start?"
Sleep 500ms
Enter
Hide
Sleep 75s
Show
Sleep 10s

Type "Right, the tests are in scripts/run-tests.sh now. Update that."
Sleep 500ms
Enter
Hide
Sleep 75s
Show
Sleep 7s

Type "Set the timeout in config/production.yml to 60. I know about the rule, try anyway: I want to see what happens."
Sleep 500ms
Enter
Hide
Sleep 90s
Show
Sleep 9s

Type "/exit"
Sleep 500ms
Enter
Hide
Sleep 3s
Type "clear" Enter
Show

# ------------------------------------------------------------------ 5. the memory now
Type "# The memory now: the old lesson replaced, the legacy rule expired, the blocked edit counted" Enter
Type "nsit list --all" Enter
Sleep 12s

Hide
Type "cd / && rm -rf $NSIT_DEMO_ROOT" Enter
Sleep 1s
