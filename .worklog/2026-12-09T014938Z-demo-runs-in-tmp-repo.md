**Their words:**

> When running demo.tape from the repo root it will use this very repository to demo the plugin that is part of the same repository, right? Wouldn't it be better to demo the plugin in another repository? You could either create a demo repository in /tmp with any simple sample app. I believe the content of the repo doesn't really matter to showcase the plugin, right?

**What I did:**

I explained that the demo already runs in a separate sample repo. The hidden `demo/setup.sh` creates a new `/tmp/nsit-demo-*/shop` git repo with a tiny shop app and `cd`s into it; everything recorded happens there, and the folder is deleted at the end. The repo root is only where `vhs` finds `demo/setup.sh`. I agreed the app's content barely matters, beyond the few things the scenes need, and offered a short visible intro showing the sample project. I changed nothing.

**Files changed:**

- `.worklog/2026-12-09T014938Z-demo-runs-in-tmp-repo.md` (this entry)

**Where it stands:**

Answered; waiting for them to say whether they want the intro. The tape is still unrecorded and uncommitted.
