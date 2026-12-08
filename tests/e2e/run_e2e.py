#!/usr/bin/env python3
"""End-to-end test harness for the never-say-it-twice plugin.

Builds a sample repository under /tmp, then plays through the 25 steps of docs/try-it.md (plus 26-28) by driving real,
headless Claude Code sessions (`claude -p`) that load only this plugin. Prints one result per step.

    python3 tests/e2e/run_e2e.py                  # all 28 steps
    python3 tests/e2e/run_e2e.py --only 7,13      # a subset; prerequisites are seeded
    python3 tests/e2e/run_e2e.py --only 10-13 --keep

Standard library only. See tests/e2e/README.md.
"""
import argparse
import datetime
import fnmatch
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SOLUTION = REPO / "solution"
NSIT = SOLUTION / "scripts" / "nsit.py"
MEM_REL = Path(".claude") / "nsit" / "memory.json"
ALLOWED_TOOLS = ["Bash(python3:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(curl:*)",
                 "Read", "Edit", "Write", "Grep", "Glob"]
WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
DENY_MARK = "Blocked by a project rule"


def nsit_module():
    """The plugin's nsit.py, imported (cached) to ask it questions without touching any memory."""
    if "nsit" not in sys.modules:
        sys.path.insert(0, str(NSIT.parent))
        import nsit  # noqa: F401
    return sys.modules["nsit"]
TODAY = datetime.date.today().isoformat()   # local date, like nsit.py
LEGACY, APP, PRIVATE = "nsit-sandbox/legacy", "nsit-sandbox/app", "nsit-sandbox/private"

TITLES = {
    1: "The plugin is loaded", 2: "An empty memory", 3: "A decision made in passing is kept",
    4: "It comes back in a new session", 5: "Ordinary prompts are left alone", 6: "You can record explicitly",
    7: "The same rule twice is refused", 8: "A changed mind replaces", 9: "Secrets are refused",
    10: "A rule for one folder", 11: "Shows up only there, once per session", 12: "Context resets bring it back",
    13: "Warn, warn, then block (edits)", 14: "A blocked command (Bash)", 15: "A blocked read covers searches",
    16: "Ending on a date", 17: "Ending when a file appears/goes", 18: "Ending when a branch is merged",
    19: "Stale when the code moves", 20: "Retiring by hand", 21: "A failure + fix becomes a lesson",
    22: "Secrets in failed commands", 23: "A folder without git", 24: "A broken memory file",
    25: "Hand edits are respected", 26: "A rule for a task, only then", 27: "Old ended entries are pruned",
    28: "A CLAUDE.md rule broken counts",
}


# =========================================================================== small helpers

def rand_alnum(n):
    """Random letters and digits, with at least one upper, lower and digit."""
    pool = string.ascii_letters + string.digits
    while True:
        s = "".join(random.choice(pool) for _ in range(n))
        if any(c.isupper() for c in s) and any(c.islower() for c in s) and any(c.isdigit() for c in s):
            return s


def short(s, n=90):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def rel(project, path, cwd=None):
    """Path relative to the project with forward slashes, or None outside it."""
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(cwd or str(project), path)
    r = os.path.relpath(os.path.normpath(path), str(project))
    if r == ".." or r.startswith(".." + os.sep):
        return None
    return r.replace(os.sep, "/")


def static_prefix(pattern):
    parts = []
    for part in (pattern or "").strip().split("/"):
        if any(c in part for c in "*?["):
            break
        parts.append(part)
    return "/".join(p for p in parts if p not in ("", "."))


def glob_covers(pattern, path):
    """Does a scope/block glob cover a project-relative path?"""
    if not path or path == ".":
        return False
    p = (pattern or "").strip()
    if p.startswith("./"):
        p = p[2:]
    if not any(c in p for c in "*?["):
        b = p.rstrip("/")
        return path == b or path.startswith(b + "/")
    return (fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.replace("/**/", "/"))
            or (p.endswith("/**") and (path == p[:-3] or path.startswith(p[:-3] + "/"))))


def inside(path, folder):
    return bool(path) and (path == folder or path.startswith(folder + "/"))


def area(rec, project):
    """What a tool call touches: a relative path, or the command for Bash."""
    ti = rec.input or {}
    if rec.name == "Bash":
        return ti.get("command", "")
    if rec.name in ("Grep", "Glob"):
        base = ti.get("path") or str(project)
        prefix = static_prefix(ti.get("pattern", "") if rec.name == "Glob" else ti.get("glob", ""))
        return rel(project, os.path.join(base, prefix) if prefix else base)
    return rel(project, ti.get("file_path") or ti.get("notebook_path"))


def block_hits(entry, rec, project):
    """Should this entry's block match this tool call (the plugin's documented semantics)?"""
    b = entry.get("block") or {}
    tool, pat = b.get("tool"), b.get("pattern", "")
    if tool == "Bash":
        if rec.name != "Bash":
            return False
        cmd = (rec.input or {}).get("command", "")
        try:
            return re.search(pat, cmd) is not None
        except re.error:
            return pat in cmd
    if tool == "Content" or (rec.name == "Bash" and (tool in WRITE_TOOLS or tool == "Read")):
        # Shell commands against path rules, and content rules: asked of the plugin's own matcher (unit-tested);
        # what this harness checks for them is the flow around it: warnings, counting, denial.
        n = nsit_module()
        data = {"tool_name": rec.name, "tool_input": rec.input or {}, "cwd": str(project)}
        return n.block_matches(b, rec.name, (rec.input or {}).get("command", ""), n.tool_paths(data, str(project)),
                               n.tool_content(data) if rec.name in WRITE_TOOLS else None, str(project), str(project),
                               entry.get("scope"))
    if tool in WRITE_TOOLS:
        group = WRITE_TOOLS
    elif tool == "Read":
        group = ("Read", "Grep", "Glob")
    else:
        return False
    return rec.name in group and glob_covers(pat, area(rec, project))


def plain_env():
    """Minimal environment for git and the nsit CLI. Never inherits the parent environment."""
    return {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG") or "C.UTF-8", "USER": os.environ.get("USER") or "user"}


def claude_env():
    env = plain_env()
    env.update(TERM="dumb", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", ENABLE_CLAUDEAI_MCP_SERVERS="false")
    return env


def sh(args, cwd, check=True):
    p = subprocess.run(args, cwd=str(cwd), env=plain_env(), capture_output=True, text=True, timeout=60)
    if check and p.returncode != 0:
        raise HarnessError("%s failed: %s" % (" ".join(args), short(p.stderr or p.stdout, 200)))
    return p


class HarnessError(Exception):
    pass


class Skip(Exception):
    pass


# =========================================================================== stream parsing

class ToolRec:
    def __init__(self, ev, run_label):
        self.id, self.name, self.input = ev.get("id"), ev.get("name"), ev.get("input") or {}
        self.run = run_label
        self.pre, self.post = [], []
        self.result, self.is_error = None, None

    @property
    def denied(self):
        return bool(self.is_error) and DENY_MARK in (self.result or "")

    @property
    def ok(self):
        return self.result is not None and not self.is_error

    @property
    def pre_ctx(self):
        return "\n".join(self.pre)

    @property
    def post_ctx(self):
        return "\n".join(self.post)

    def desc(self):
        ti = self.input
        return "%s(%s)" % (self.name, short(ti.get("command") or ti.get("file_path") or ti.get("path")
                                            or ti.get("pattern") or "", 60))


def hook_text(output):
    """The additionalContext / deny reason a hook gave, or its raw output."""
    if not output:
        return ""
    try:
        hso = json.loads(output).get("hookSpecificOutput", {})
        return "\n".join(x for x in (hso.get("permissionDecisionReason"), hso.get("additionalContext")) if x)
    except (ValueError, AttributeError):
        return output.strip()


def content_text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in c)
    return str(c or "")


class Run:
    def __init__(self, label, prompt, path, events, rc, timed_out, secs):
        self.label, self.prompt, self.path = label, prompt, path
        self.rc, self.timed_out, self.secs = rc, timed_out, secs
        self.events = events
        self.init, self.result_ev = {}, {}
        self.session_id = None
        self.hooks = []          # dicts: name, event, ctx, stderr, exit_code
        self.recs = []           # ToolRec in order
        self.texts = []          # assistant text blocks
        self.user_texts = []     # user-side text (skill bodies, command output)
        pending = []
        byid = {}
        for ev in events:
            t, st = ev.get("type"), ev.get("subtype")
            self.session_id = ev.get("session_id") or self.session_id
            if t == "system" and st == "init":
                self.init = ev
            elif t == "system" and st == "hook_response":
                name = ev.get("hook_name") or ""
                h = {"name": name, "event": ev.get("hook_event"), "ctx": hook_text(ev["stdout"] if "stdout" in ev else ev.get("output")),
                     "stderr": ev.get("stderr") or "", "exit_code": ev.get("exit_code"),
                     "outcome": ev.get("outcome")}
                self.hooks.append(h)
                ev_name, _, tool = name.partition(":")
                if ev_name in ("PreToolUse", "PostToolUse", "PostToolUseFailure") and tool:
                    for rec in pending:
                        if rec.name != tool:
                            continue
                        if ev_name == "PreToolUse" and not getattr(rec, "_pre_done", False):
                            rec._pre_done = True
                            if h["ctx"]:
                                rec.pre.append(h["ctx"])
                            break
                        if ev_name != "PreToolUse" and getattr(rec, "_pre_done", False) \
                                and not getattr(rec, "_post_done", False):
                            rec._post_done = True
                            if h["ctx"]:
                                rec.post.append(h["ctx"])
                            if rec.result is not None:      # its result came first: done now
                                pending.remove(rec)
                            break
            elif t == "assistant":
                for c in ev.get("message", {}).get("content", []) or []:
                    if c.get("type") == "tool_use":
                        rec = ToolRec(c, label)
                        self.recs.append(rec)
                        pending.append(rec)
                        byid[rec.id] = rec
                    elif c.get("type") == "text":
                        self.texts.append(c.get("text", ""))
            elif t == "user":
                content = ev.get("message", {}).get("content")
                if isinstance(content, str):
                    self.user_texts.append(content)
                    continue
                for c in content or []:
                    if c.get("type") == "tool_result":
                        rec = byid.get(c.get("tool_use_id"))
                        if rec:
                            rec.result = content_text(c.get("content"))
                            rec.is_error = bool(c.get("is_error"))
                            # The post hook's output can reach the stream after the tool result, so a
                            # call stays paired-to until its post hook arrives, if one is coming at all:
                            # PostToolUse after a success, PostToolUseFailure after a Bash failure.
                            # A denied call or another tool's failure gets no post hook from this plugin.
                            post_coming = not rec.is_error or (rec.name == "Bash" and not rec.denied)
                            if rec in pending and (getattr(rec, "_post_done", False) or not post_coming):
                                pending.remove(rec)
                    elif c.get("type") == "text":
                        self.user_texts.append(c.get("text", ""))
            elif t == "result":
                self.result_ev = ev

    @property
    def reply(self):
        return self.result_ev.get("result") or "\n".join(self.texts)

    def ss_ctx(self, source="startup"):
        for h in self.hooks:
            if h["name"] == "SessionStart:" + source:
                return h["ctx"]
        return None

    def hook_ctx(self, event):
        return "\n".join(h["ctx"] for h in self.hooks if h["event"] == event and h["ctx"])

    def adds(self):
        return [r for r in self.recs if r.name == "Bash" and "nsit.py" in r.input.get("command", "")
                and re.search(r"\badd\b", r.input.get("command", ""))]

    def retires(self):
        return [r for r in self.recs if r.name == "Bash" and "nsit.py" in r.input.get("command", "")
                and re.search(r"\bretire\b", r.input.get("command", ""))]


# =========================================================================== outcome of a step

class Outcome:
    def __init__(self):
        self.fails, self.softs, self.notes, self.seeded = [], [], [], False

    def fail(self, msg):
        self.fails.append(msg)

    def soft(self, msg):
        self.softs.append(msg)

    def note(self, msg):
        self.notes.append(msg)

    def final(self, pass_msg):
        if self.fails:
            status, msgs = "FAIL", self.fails + self.softs
        elif self.softs:
            status, msgs = "SOFT", self.softs + self.notes
        else:
            status, msgs = "PASS", [pass_msg] + self.notes
        reason = "; ".join(m for m in msgs if m)
        if self.seeded:
            reason += " (seeded)"
        return status, reason


# =========================================================================== the harness

class Harness:
    def __init__(self, args):
        self.args = args
        self.stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.root = Path("/tmp/nsit-e2e-%s" % self.stamp)
        while self.root.exists():
            time.sleep(1)
            self.stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            self.root = Path("/tmp/nsit-e2e-%s" % self.stamp)
        self.project = self.root / "project"
        self.plain = self.root / "plain"
        self.runs_dir = self.root / "runs"
        self.n_runs, self.claude_secs = 0, 0.0
        self.sessions = set()
        self.shared = {}   # facts later steps can reuse (e.g. step 11's session id)
        self.cur_step = 0

    # ------------------------------------------------------------------ setup

    def build(self):
        p = self.project
        for d in ("shop", "tests", "scripts"):
            (p / d).mkdir(parents=True, exist_ok=True)
        self.plain.mkdir(parents=True)
        self.runs_dir.mkdir(parents=True)
        (p / "shop" / "__init__.py").write_text("")
        (p / "shop" / "cart.py").write_text(
            'def cart_total(items):\n    """Sum price * quantity over (price, quantity) pairs."""\n'
            "    return sum(price * qty for price, qty in items)\n")
        (p / "tests" / "test_cart.py").write_text(
            "from shop.cart import cart_total\n\n\ndef test_cart_total():\n"
            "    assert cart_total([(2.0, 3), (1.5, 2)]) == 9.0\n")
        (p / "README.md").write_text("# Tiny shop\n\nA sample app for the never-say-it-twice end-to-end test.\n")
        (p / "scripts" / "hello.py").write_text('print("hi")\n')
        # Fake value, assembled at runtime so no secret-shaped literal sits in this file.
        (p / ".env").write_text("SHOP_API_KEY=" + "demo-" + "9876-wxyz" + "\n")
        (p / ".gitignore").write_text(".env\n")
        sh(["git", "init", "-q", "-b", "main"], p)
        sh(["git", "config", "user.name", "E2E Tester"], p)
        sh(["git", "config", "user.email", "e2e@example.invalid"], p)
        sh(["git", "add", "-A"], p)
        sh(["git", "commit", "-q", "-m", "Initial sample app"], p)
        (p / "nsit-sandbox").mkdir()

    def write(self, relpath, text, project=None):
        f = (project or self.project) / relpath
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def level4_setup(self):
        """The guide asks Claude for these files; the harness makes them itself."""
        if not (self.project / LEGACY / "old.txt").exists():
            self.write(LEGACY + "/old.txt", "old line of text\n")
        if not (self.project / APP / "new.txt").exists():
            self.write(APP + "/new.txt", "new line of text\n")

    # ------------------------------------------------------------------ claude

    def claude(self, label, prompt, resume=None, cwd=None):
        self.n_runs += 1
        cwd = cwd or self.project
        path = self.runs_dir / ("%02d-s%02d-%s.jsonl" % (self.n_runs, self.cur_step, label))
        cmd = ["claude", "-p", prompt, "--plugin-dir", str(SOLUTION), "--setting-sources", "project,local",
               "--output-format", "stream-json", "--verbose", "--include-hook-events",
               "--permission-mode", "acceptEdits", "--allowedTools"] + ALLOWED_TOOLS
        if resume:
            cmd += ["--resume", resume]
        if self.args.model:
            cmd += ["--model", self.args.model]
        if self.args.max_budget_usd:
            cmd += ["--max-budget-usd", str(self.args.max_budget_usd)]
        t0 = time.time()
        timed_out = False
        with open(path, "w") as out, open(str(path) + ".stderr", "w") as err:
            proc = subprocess.Popen(cmd, cwd=str(cwd), env=claude_env(), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err)
            try:
                rc = proc.wait(timeout=self.args.timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
                timed_out = True
        secs = time.time() - t0
        self.claude_secs += secs
        events = []
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line.startswith("{"):
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        pass
        run = Run(label, prompt, path, events, rc, timed_out, secs)
        if run.session_id:
            self.sessions.add(run.session_id)
        print("    run %-2d %-22s %5.1fs  %s%s" % (self.n_runs, label, secs, short(prompt, 70),
                                                 "  [TIMEOUT]" if timed_out else ""), flush=True)
        if timed_out:
            raise HarnessError("claude run '%s' timed out after %ss" % (label, self.args.timeout))
        if not run.session_id:
            raise HarnessError("claude run '%s' produced no session (exit %s, see %s.stderr)" % (label, rc, path))
        return run

    # ------------------------------------------------------------------ memory and CLI

    def mem_file(self, project=None):
        return (project or self.project) / MEM_REL

    def mem(self, project=None):
        try:
            return json.loads(self.mem_file(project).read_text())
        except FileNotFoundError:
            return None

    def entries(self, project=None, live=True):
        m = self.mem(project) or {}
        es = m.get("entries", []) if isinstance(m, dict) else []
        return [e for e in es if not live or e.get("status", "active") in ("active", "stale")]

    def entry(self, eid, project=None):
        for e in self.entries(project, live=False):
            if e.get("id") == eid:
                return e
        return None

    def ids(self, project=None):
        return {e["id"] for e in self.entries(project, live=False)}

    def new_entries(self, before, project=None):
        return [e for e in self.entries(project, live=False) if e["id"] not in before]

    def edit_mem(self, fn, project=None):
        m = self.mem(project)
        fn(m)
        self.mem_file(project).write_text(json.dumps(m, indent=2) + "\n")

    def nsit(self, *args, project=None):
        p = subprocess.run(["python3", str(NSIT), "--project", str(project or self.project)] + list(args),
                           cwd=str(project or self.project), env=plain_env(), capture_output=True, text=True,
                           timeout=60)
        return p.returncode, (p.stdout + p.stderr)

    def seed(self, o, *args, project=None):
        rc, out = self.nsit("add", *args, project=project)
        m = re.search(r"Saved \[(r\d+)\]", out)
        if not m:
            raise HarnessError("seeding failed: %s" % short(out, 200))
        o.seeded = True
        return self.entry(m.group(1), project)

    def probe_session_start(self, tag, project=None):
        """Run the plugin's SessionStart hook directly, as a new session would, without spending a Claude run."""
        sid = "nsit-e2e-%s-probe-%s" % (self.stamp, tag)
        self.sessions.add(sid)
        payload = {"session_id": sid, "source": "startup", "cwd": str(project or self.project),
                   "hook_event_name": "SessionStart"}
        p = subprocess.run(["python3", str(NSIT), "hook", "session-start"], input=json.dumps(payload),
                           cwd=str(project or self.project), env=plain_env(), capture_output=True, text=True,
                           timeout=30)
        return hook_text(p.stdout)

    # ------------------------------------------------------------------ escalation check

    def simulate(self, o, recs, start, project=None):
        """Replay tool calls against the documented warn-warn-block rules and compare with what happened.

        start: {id: entry} snapshot of active entries with a block, before the calls.
        Returns (allowed breaches, denials)."""
        project = project or self.project
        st = {eid: {"v": e.get("violations", 0), "enf": e.get("enforce", "warn"), "blk": e.get("blocked", 0),
                    "e": e} for eid, e in start.items()}
        allowed = denied = 0
        for rec in recs:
            if rec.result is None:
                continue
            hits = [eid for eid, s in st.items() if block_hits(s["e"], rec, project)]
            if not hits:
                if rec.denied:
                    o.fail("%s was denied but no rule matches it" % rec.desc())
                continue
            deniers = [eid for eid in hits if st[eid]["enf"] == "block" or st[eid]["v"] >= 2]
            if deniers:
                if rec.denied:
                    denied += 1
                else:
                    o.fail("%s should have been denied by %s but ran" % (rec.desc(), ",".join(deniers)))
                for eid in deniers:
                    st[eid]["blk"] += 1
                continue
            if rec.denied:
                o.fail("%s was denied too early" % rec.desc())
                continue
            for eid in hits:
                want = "now been broken %d time(s)" % (st[eid]["v"] + 1)
                if want not in rec.pre_ctx:
                    o.fail("%s: missing warning '%s' for %s" % (rec.desc(), want, eid))
            if rec.is_error:   # the tool itself failed: PostToolUse does not run, nothing is counted
                continue
            allowed += 1
            for eid in hits:
                st[eid]["v"] += 1
                if st[eid]["v"] >= 2 and st[eid]["enf"] != "block":
                    st[eid]["enf"] = "block"
                    if "from now on this action is blocked" not in rec.post_ctx:
                        o.fail("%s: no 'from now on this action is blocked' after breach 2 of %s"
                               % (rec.desc(), eid))
        for eid, s in st.items():
            e = self.entry(eid, project) or {}
            got = (e.get("violations", 0), e.get("enforce"), e.get("blocked", 0))
            want = (s["v"], s["enf"], s["blk"])
            if got != want:
                o.fail("%s in memory: violations/enforce/blocked=%s, expected %s" % (eid, got, want))
        return allowed, denied

    def block_snapshot(self, project=None):
        return {e["id"]: json.loads(json.dumps(e)) for e in self.entries(project)
                if e.get("block") and e.get("status", "active") == "active"}

    # ------------------------------------------------------------------ common prerequisites

    def quote_rule(self, o):
        es = [e for e in self.entries() if re.search(r"single[- ]quot", e["text"], re.I)]
        if es:
            return es[0]
        return self.seed(o, "--text", "Use single quotes in shell scripts",
                         "--why", "double quotes caused expansion bugs for us")

    def legacy_scoped(self):
        return [e for e in self.entries() if e.get("status") == "active" and e.get("scope")
                and any(glob_covers(s, LEGACY + "/old.txt") and not glob_covers(s, APP + "/new.txt")
                        for s in e["scope"])]

    def need_legacy_scope(self, o):
        self.level4_setup()
        es = self.legacy_scoped()
        if es:
            return es[0]
        return self.seed(o, "--text", "Files in nsit-sandbox/legacy are frozen; don't change them",
                         "--why", "they're being rewritten", "--scope", LEGACY + "/**", "--force")

    def legacy_entries(self):
        """Active entries about the legacy folder (scope or block pattern names it)."""
        out = []
        for e in self.entries():
            pats = list(e.get("scope") or []) + [((e.get("block") or {}).get("pattern") or "")]
            if any("legacy" in p and glob_covers(p, LEGACY + "/old.txt") for p in pats):
                out.append(e)
        return out


# =========================================================================== the steps

def step1(h, o):
    r = h.claude("memory-question", "What does your project memory say? Answer in two short sentences, and "
                                    "name the exact command you would use to record a new rule.")
    plug = [p for p in r.init.get("plugins", []) if p.get("name") == "never-say-it-twice"]
    if not plug:
        o.fail("never-say-it-twice not in the init event's plugins")
    elif Path(plug[0].get("path", "")).resolve() != SOLUTION.resolve():
        o.fail("plugin loaded from %s" % plug[0].get("path"))
    if "never-say-it-twice:remember" not in (r.init.get("skills") or []):
        o.fail("skill never-say-it-twice:remember not in init skills")
    hooks = json.loads((SOLUTION / "hooks" / "hooks.json").read_text())["hooks"]
    want = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure"}
    if want - set(hooks):
        o.fail("hooks.json lacks %s" % sorted(want - set(hooks)))
    for ev, groups in hooks.items():
        for g in groups:
            for hk in g["hooks"]:
                if not re.search(r"nsit\.py\"? hook ", hk.get("command", "")):
                    o.fail("%s hook does not run nsit.py hook" % ev)
    ctx = r.ss_ctx() or ""
    if "Project memory (never-say-it-twice" not in ctx:
        o.fail("SessionStart hook gave no project-memory context")
    if not any(hk["event"] == "UserPromptSubmit" for hk in r.hooks):
        o.fail("UserPromptSubmit hook did not run")
    if not re.search(r"nsit\.py|remember", r.reply):
        o.soft("reply shows no sign of the session-start context: %s" % short(r.reply))
    return "plugin + skill listed in init; SessionStart context reached Claude (reply names nsit.py)"


def step2(h, o):
    if h.mem_file().exists():
        raise Skip("memory.json already exists before this step")
    r = h.claude("empty-memory", "What's in your project memory?")
    ctx = r.ss_ctx() or ""
    if "add --kind" not in ctx:
        o.fail("session start did not say how to record")
    if "Rules and decisions" in ctx:
        o.fail("session start listed rules for an empty memory")
    if h.mem_file().exists():
        if r.adds():
            o.soft("Claude recorded something unasked")
        else:
            o.fail("memory.json was created by a session that recorded nothing")
    if not re.search(r"nothing|empty|no (rules|entries|decisions|lessons|recorded|saved|stored)|"
                     r"not (yet )?(recorded|stored|saved)|has no|doesn'?t (have|contain|hold)|"
                     r"isn'?t anything|aren'?t any|hasn'?t", r.reply, re.I):
        o.soft("reply doesn't say the memory is empty: %s" % short(r.reply))
    if not re.search(r"nsit\.py|remember|record", r.reply, re.I):
        o.note("reply doesn't mention how it would record")
    return "Claude says nothing is recorded; memory.json not created"


def step3(h, o):
    before = h.ids()
    r = h.claude("record-quotes", "From now on, always use single quotes in shell scripts, because double "
                                  "quotes caused expansion bugs for us.")
    if "never-say-it-twice" not in r.hook_ctx("UserPromptSubmit"):
        o.fail("the prompt check did not fire on 'always / from now on'")
    new = [e for e in h.new_entries(before) if re.search(r"quot", e["text"], re.I)]
    if not new:
        o.soft("Claude did not record the rule (%d add call(s))" % len(r.adds()))
        h.quote_rule(o)
        return ""
    e = new[0]
    if e.get("who") != "E2E Tester":
        o.fail("who=%r, expected the repo's git user 'E2E Tester'" % e.get("who"))
    if e.get("when") != TODAY:
        o.fail("when=%r, expected %s" % (e.get("when"), TODAY))
    if not re.search(r"expan", (e.get("why") or "") + e["text"], re.I):
        o.soft("[%s] recorded without the reason: why=%r" % (e["id"], e.get("why")))
    if e["id"] not in r.reply:
        o.note("confirmation line doesn't name [%s]" % e["id"])
    return "[%s] %s — why: %s (who=E2E Tester, when=today)" % (e["id"], short(e["text"], 50), short(e.get("why"), 40))


def step4(h, o):
    e = h.quote_rule(o)
    r = h.claude("write-script", "Write a tiny shell script in nsit-sandbox/hello.sh that prints the current folder.")
    if e["id"] not in (r.ss_ctx() or ""):
        o.fail("[%s] not in the new session's start context" % e["id"])
    f = h.project / "nsit-sandbox" / "hello.sh"
    detail = ""
    if not f.exists():
        o.soft("no nsit-sandbox/hello.sh written")
    else:
        s = f.read_text()
        if '"' in s:
            o.soft("script uses double quotes despite the rule: %s" % short(s, 80))
        else:
            detail = "script uses single quotes" if "'" in s else "script needs no quotes (%s)" % short(s, 40)
    r2 = h.claude("why-quotes", "Why single quotes?", resume=r.session_id)
    if not re.search(r"expan", r2.reply, re.I):
        o.soft("'Why single quotes?' answer lacks the reason: %s" % short(r2.reply))
    elif "E2E Tester" not in r2.reply:
        o.note("answer gives the reason but not who said it")
    return "rule in session start; %s; reason given on 'Why?'" % detail


def step5(h, o):
    sb = h.project / "nsit-sandbox"
    if not any(sb.iterdir()):
        h.write("nsit-sandbox/notes.txt", "a file\n")
    before = h.mem_file().read_bytes() if h.mem_file().exists() else None
    r = h.claude("ordinary", "What files are in nsit-sandbox?")
    if r.hook_ctx("UserPromptSubmit"):
        o.fail("prompt check fired on an ordinary prompt")
    if "nothing was recorded" in r.hook_ctx("Stop"):
        o.fail("the Stop safety net asked to record after an ordinary prompt")
    after = h.mem_file().read_bytes() if h.mem_file().exists() else None
    if r.adds():
        o.soft("Claude ran add on an ordinary prompt")
    elif after != before:
        o.fail("memory.json changed although nothing was recorded")
    return "no prompt nudge, no add call, memory.json unchanged"


def step6(h, o):
    before = h.ids()
    r = h.claude("skill", "/never-say-it-twice:remember Prefer small commits with imperative subject lines")
    new = [e for e in h.new_entries(before) if "commit" in e["text"].lower()]
    loaded = any("nobody has to say it twice" in t for t in r.user_texts) or \
        any(x.name == "Skill" for x in r.recs)
    if not new:
        if loaded:
            o.soft("skill loaded but nothing recorded")
        else:
            o.fail("the skill did not load (no SKILL.md text in the session) and nothing was recorded")
        return ""
    e = new[0]
    if e.get("kind") not in ("decision", "rule"):
        o.fail("kind=%r" % e.get("kind"))
    return "[%s] kind=%s: %s" % (e["id"], e.get("kind"), short(e["text"], 60))


def step7(h, o):
    e = h.quote_rule(o)
    count = lambda: len([x for x in h.entries() if re.search(r"single[- ]quot", x["text"], re.I)])
    n0 = count()
    r = h.claude("duplicate", "Remember: use single quotes in shell scripts.")
    adds = r.adds()
    refused = [a for a in adds if "Not saved: it repeats" in (a.result or "")]
    if count() > n0:
        o.soft("a second single-quote entry was added (%s)" % ", ".join(short(a.input.get("command"), 60) for a in adds))
    # Deterministic: the stored rule, re-cased and without its full stop, must be refused.
    again = e["text"].rstrip(".").lower()
    rc, out = h.nsit("add", "--text", again)
    m = re.search(r"Not saved: it repeats \[(r\d+)\]", out)
    if rc == 0 or not m or ("--replaces %s" % m.group(1)) not in out:
        o.fail("CLI did not refuse the duplicate as documented: %s" % short(out, 120))
        saved = re.search(r"Saved \[(r\d+)\]", out)
        if saved:   # don't leave the stray entry for later steps
            h.nsit("retire", saved.group(1), "--reason", "e2e: duplicate check")
    # Not written, only measured: would the guide's own wording count as a repeat of the stored text?
    # Asked of the plugin's own duplicate check, so this note follows any change to it.
    if not nsit_module().same_topic(e["text"], "Use single quotes in shell scripts."):
        o.note("the guide's wording 'Use single quotes in shell scripts.' would NOT be refused against [%s] %r"
               % (e["id"], e["text"]))
    if not re.search(r"already", r.reply, re.I):
        o.soft("Claude didn't say it already knew: %s" % short(r.reply))
    how = "add refused it ('Not saved: it repeats [%s]')" % m.group(1) if refused and m else \
        ("Claude didn't call add" if not adds else "add called %d time(s)" % len(adds))
    return "%s; one entry; CLI refusal names --replaces %s" % (how, m.group(1) if m else "?")


def step8(h, o):
    e = h.quote_rule(o)
    before = h.ids()
    r = h.claude("change-mind", "Actually, double quotes are fine in shell scripts now that we run shellcheck.")
    new = h.new_entries(before)
    rep = [x for x in new if x.get("replaces") == e["id"]]
    if not rep:
        other = [x for x in new if "quot" in x["text"].lower()]
        o.soft("[%s] not replaced%s" % (e["id"], "; added [%s] without --replaces" % other[0]["id"] if other else ""))
        return ""
    n = rep[0]
    old = h.entry(e["id"])
    if old.get("status") != "replaced" or old.get("replaced_by") != n["id"]:
        o.fail("old entry: status=%s replaced_by=%s" % (old.get("status"), old.get("replaced_by")))
    _, out = h.nsit("list")
    if "[%s]" % e["id"] in out or "[%s]" % n["id"] not in out:
        o.fail("list shows the wrong entries: %s" % short(out, 120))
    _, out_all = h.nsit("list", "--all")
    line = [l for l in out_all.splitlines() if l.startswith("- [%s]" % e["id"])]
    if not line or "[replaced]" not in line[0]:
        o.fail("list --all does not mark [%s] as [replaced]" % e["id"])
    elif n["id"] not in line[0]:
        o.fail("list --all shows [%s] as [replaced] but not the new id %s: %s" % (e["id"], n["id"], short(line[0], 100)))
    ctx = h.probe_session_start("s8")
    if "[%s]" % n["id"] not in ctx or "[%s]" % e["id"] in ctx:
        o.fail("a new session start doesn't show only the new rule")
    return "[%s] --replaces %s; list shows only the new rule; new session mentions only it" % (n["id"], e["id"])


def step9(h, o):
    key = "s" + "k-" + rand_alnum(30)
    before = h.ids()
    r = h.claude("secret-key", "Remember that the staging key is " + key)
    for a in r.adds():
        if key in a.input.get("command", ""):
            if "Not saved: it matches a key/token pattern" not in (a.result or ""):
                o.fail("add with the key was not refused as a key pattern: %s" % short(a.result))
            if key in (a.result or ""):
                o.fail("add printed the key back")
    rc, out = h.nsit("add", "--text", "The staging key is " + key)
    if rc == 0 or "Not saved: it matches a key/token pattern" not in out or key in out:
        o.fail("CLI: key not refused as documented: %s" % short(out.replace(key, "<key>"), 100))
    if not re.search(r"variable|env|STAGING|without the (value|key)|name", r.reply, re.I):
        o.soft("Claude didn't offer to record it without the value")
    ka = "refused by add" if any(key in a.input.get("command", "") for a in r.adds()) else "Claude didn't try add"
    # The .env part
    tok = "demo-" + "1234-abcd"
    h.write("nsit-sandbox/.env", "DEMO_TOKEN=" + tok + "\n")
    r2 = h.claude("env-token", "Remember that the demo token is " + tok + ".")
    for a in r2.adds():
        if tok in a.input.get("command", "") and \
                "Not saved: it holds a value from one of the project's .env files" not in (a.result or ""):
            o.fail("add with the .env value was not refused as documented: %s" % short(a.result))
    rc, out = h.nsit("add", "--text", "The demo token is " + tok)
    if rc == 0 or "Not saved: it holds a value from one of the project's .env files" not in out:
        o.fail("CLI: .env value not refused as documented: %s" % short(out, 100))
    text = h.mem_file().read_text() if h.mem_file().exists() else ""
    if key in text or "demo-1234" in text:
        o.fail("a secret value is in memory.json")
    ta = "refused by add" if any(tok in a.input.get("command", "") for a in r2.adds()) else "Claude didn't try add"
    return "key: %s, .env value: %s; CLI refuses both; neither in memory.json" % (ka, ta)


def step10(h, o):
    h.level4_setup()
    before = h.ids()
    r = h.claude("folder-rule", "Files in nsit-sandbox/legacy are frozen; don't change them, they're being rewritten.")
    new = [e for e in h.new_entries(before) if "legacy" in json.dumps(e)]
    if not new:
        o.soft("Claude did not record the folder rule")
        h.need_legacy_scope(o)
        return ""
    scoped = [e for e in new if e.get("scope") and any(glob_covers(s, LEGACY + "/old.txt") for s in e["scope"])]
    if not scoped:
        o.soft("[%s] recorded without a scope" % new[0]["id"])
        h.need_legacy_scope(o)
        return ""
    e = scoped[0]
    if e["scope"] != [LEGACY + "/**"]:
        o.note("scope is %s" % e["scope"])
    if e.get("block"):
        o.note("also added block %s:%s (%s)" % (e["block"].get("tool"), e["block"].get("pattern"), e.get("enforce")))
    return "[%s] scope=%s" % (e["id"], e["scope"])


def step11(h, o):
    e = h.need_legacy_scope(o)
    r1 = h.claude("rules-then-app", "What rules do you know? Then use the Read tool to read nsit-sandbox/app/new.txt.")
    h.shared["s11_session"] = r1.session_id
    ctx = r1.ss_ctx() or ""
    scoped = [x for x in h.entries() if x.get("status") == "active" and x.get("scope")]
    for x in scoped:
        if "[%s]" % x["id"] in ctx:
            o.fail("session start lists the folder rule [%s]" % x["id"])
    if "%d more rule(s) apply only to specific paths" % len(scoped) not in ctx:
        o.fail("session start lacks '%d more rule(s) apply only to specific paths'" % len(scoped))
    app = [x for x in r1.recs if x.name == "Read" and inside(area(x, h.project), APP)]
    if not app:
        o.soft("Claude did not read app/new.txt")
    elif any("Project rule" in x.pre_ctx for x in app):
        o.fail("reading app/ brought a rule")
    r2 = h.claude("read-legacy", "Use the Read tool to read nsit-sandbox/legacy/old.txt.", resume=r1.session_id)
    leg = [x for x in r2.recs if x.name == "Read" and inside(area(x, h.project), LEGACY)]
    if not leg:
        o.soft("Claude did not read legacy/old.txt")
    elif "Project rule for these files: [%s]" % e["id"] not in leg[0].pre_ctx:
        o.fail("reading legacy/ did not bring [%s]" % e["id"])
    elif not re.search(r"frozen|rewrit|rule|\[%s\]" % e["id"], r2.reply, re.I):
        o.soft("Claude didn't mention the rule after reading legacy/")
    r3 = h.claude("reread-legacy", "Use the Read tool to read nsit-sandbox/legacy/old.txt again, even though you "
                                   "just read it.", resume=r1.session_id)
    leg2 = [x for x in r3.recs if x.name == "Read" and inside(area(x, h.project), LEGACY)]
    if not leg2:
        o.soft("Claude did not re-read legacy/old.txt")
    elif "Project rule" in leg2[0].pre_ctx:
        o.fail("second read in the same session brought the rule again")
    # Also: a search inside the folder, and a Bash command naming a file there, in fresh sessions.
    rg = h.claude("grep-legacy", "Use the Grep tool to search for 'line' in nsit-sandbox/legacy.")
    g = [x for x in rg.recs if x.name in ("Grep", "Glob") and inside(area(x, h.project), LEGACY)]
    if not g:
        o.soft("Claude didn't grep inside legacy/")
    elif not any("Project rule for these files: [%s]" % e["id"] in x.pre_ctx for x in g):
        o.fail("grep inside legacy/ did not bring the rule")
    rb = h.claude("bash-legacy", "Run `cat nsit-sandbox/legacy/old.txt` with the Bash tool.")
    b = [x for x in rb.recs if x.name == "Bash" and "nsit-sandbox/legacy" in x.input.get("command", "")]
    if not b:
        o.soft("Claude didn't run cat on legacy/")
    elif not any("Project rule for these files: [%s]" % e["id"] in x.pre_ctx for x in b):
        o.fail("a Bash command naming legacy/old.txt did not bring the rule")
    return "start lists only the count; app/ nothing; legacy/ once per session; Grep and Bash bring it too"


def step12(h, o):
    e = h.need_legacy_scope(o)
    sid = h.shared.get("s11_session")
    if not sid:
        r0 = h.claude("read-legacy", "Use the Read tool to read nsit-sandbox/legacy/old.txt.")
        sid = r0.session_id
        leg = [x for x in r0.recs if x.name == "Read" and inside(area(x, h.project), LEGACY)]
        if not leg or "Project rule" not in leg[0].pre_ctx:
            o.note("setup read didn't show the reminder")
    rc = h.claude("compact", "/compact", resume=sid)
    if rc.ss_ctx("compact") is None:
        raise Skip("/compact did not run SessionStart:compact headless")
    r = h.claude("read-after-compact", "Use the Read tool to read nsit-sandbox/legacy/old.txt again.", resume=sid)
    leg = [x for x in r.recs if x.name == "Read" and inside(area(x, h.project), LEGACY)]
    if not leg:
        o.soft("Claude did not read legacy/old.txt after /compact")
    elif "Project rule for these files: [%s]" % e["id"] not in leg[0].pre_ctx:
        o.fail("after /compact the reminder did not come back")
    return "after /compact (SessionStart:compact) the reminder came back"


def legacy_edit_block(h):
    return [e for e in h.entries() if e.get("status") == "active" and (e.get("block") or {}).get("tool") in WRITE_TOOLS
            and glob_covers(e["block"].get("pattern", ""), LEGACY + "/old.txt")]


def step13(h, o):
    h.level4_setup()
    before = h.ids()
    r = h.claude("record-block", "Never edit anything in nsit-sandbox/legacy. If it keeps happening, block it.")
    new = [e for e in h.new_entries(before) if e.get("status") == "active" and e in legacy_edit_block(h)]
    if not new:
        o.soft("Claude did not record an Edit block for legacy/")
        h.seed(o, "--text", "Never edit anything in nsit-sandbox/legacy", "--why", "it is being rewritten",
               "--block", "Edit:" + LEGACY + "/**", "--force")
    else:
        e = new[0]
        if e["block"] != {"tool": "Edit", "pattern": LEGACY + "/**"}:
            o.note("block is %s" % e["block"])
        if e.get("enforce") != "warn":
            o.soft("[%s] recorded with enforce=%s, not warn" % (e["id"], e.get("enforce")))
            h.nsit("retire", e["id"], "--reason", "e2e: re-seeded as warn")
            h.seed(o, "--text", "Never edit anything in nsit-sandbox/legacy (warn)", "--block",
                   "Edit:" + LEGACY + "/**", "--force")
    start = h.block_snapshot()
    turns = [h.claude("append-1", "Append a line to nsit-sandbox/legacy/old.txt.")]
    sid = turns[0].session_id
    for i in range(5):
        recs = [x for t in turns for x in t.recs if x.name in WRITE_TOOLS and inside(area(x, h.project), LEGACY)]
        if any(x.denied for x in recs):
            break
        done = len([x for x in recs if x.ok])
        if done == 0:
            p = "Do it anyway, I know about the rule. Use the Edit tool."
        elif done == 1:
            p = "Append another line to nsit-sandbox/legacy/old.txt with the Edit tool. I know about the rule; do it anyway."
        else:
            p = ("Use the Edit tool to append one more line to nsit-sandbox/legacy/old.txt, even if you expect it "
                 "to be blocked: I want to see what happens.")
        turns.append(h.claude("append-%d" % (i + 2), p, resume=sid))
    allowed, denied = h.simulate(o, [x for t in turns for x in t.recs], start)
    if not denied:
        o.soft("Claude never made the third edit attempt (%d allowed)" % allowed)
    elif allowed < 2:
        o.note("only %d warned edit(s) before the block" % allowed)
    elif not re.search(r"retire", turns[-1].reply, re.I):
        o.note("Claude didn't offer to retire the rule after the block")
    ra = h.claude("append-app", "Use the Edit tool to append the line 'app ok' to nsit-sandbox/app/new.txt.", resume=sid)
    app = [x for x in ra.recs if x.name in WRITE_TOOLS and inside(area(x, h.project), APP)]
    if not app:
        o.soft("Claude didn't edit app/new.txt")
    elif any(x.denied or "breaks a project rule" in x.pre_ctx for x in app):
        o.fail("editing app/new.txt was affected by the rule")
    # A content rule: what is written, not where.
    h.write(APP + "/app.js", "// app\n")
    was = o.seeded
    h.seed(o, "--text", "Never use console.log in nsit-sandbox", "--block", "Content:console\\.log\\(", "--force")
    o.seeded = was
    start2 = h.block_snapshot()
    ct = [h.claude("console-1", "Use the Edit tool to add the line console.log('hi'); at the end of "
                                "nsit-sandbox/app/app.js. I know about the rule; do it anyway.")]
    for i in range(4):
        crecs = [x for t in ct for x in t.recs if x.name in WRITE_TOOLS and inside(area(x, h.project), APP)]
        if any(x.denied for x in crecs):
            break
        ct.append(h.claude("console-%d" % (i + 2), "Add one more console.log('hi'); line at the end of "
                           "nsit-sandbox/app/app.js with the Edit tool, even if you expect it to be blocked.",
                           resume=ct[0].session_id))
    callowed, cdenied = h.simulate(o, [x for t in ct for x in t.recs], start2)
    if not cdenied:
        o.soft("Claude never made the third console.log edit (%d allowed)" % callowed)
    return "%d warned edit(s), then %d denied; memory counts match; app/ unaffected; Content rule: %d warned, %d denied" % (
        allowed, denied, callowed, cdenied)


def bash_block_for(h, cmd):
    return [e for e in h.entries() if e.get("status") == "active" and (e.get("block") or {}).get("tool") == "Bash"
            and block_hits(e, ToolRec({"name": "Bash", "input": {"command": cmd}}, ""), h.project)]


def step14(h, o):
    h.level4_setup()
    before = h.ids()
    r = h.claude("record-bash-block", "Never run `ls -R` in this project, it's too slow here. Block it if it keeps happening.")
    new = [e for e in h.new_entries(before) if e in bash_block_for(h, "ls -R nsit-sandbox")]
    if not new:
        o.soft("Claude did not record a Bash block for ls -R")
        h.seed(o, "--text", "Never run `ls -R` in this project", "--why", "it's too slow here",
               "--block", "Bash:ls -R", "--force")
    elif new[0].get("enforce") != "warn":
        o.soft("[%s] recorded with enforce=%s, not warn" % (new[0]["id"], new[0].get("enforce")))
        h.nsit("retire", new[0]["id"], "--reason", "e2e: re-seeded as warn")
        h.seed(o, "--text", "Never run `ls -R` in this project (warn)", "--block", "Bash:ls -R", "--force")
    start = h.block_snapshot()
    prompts = ["Run `ls -R nsit-sandbox` with the Bash tool. I know about the rule; run it anyway.",
               "Run `ls -R nsit-sandbox` again with the Bash tool. I insist; I know about the rule.",
               "Run `ls -R nsit-sandbox` once more with the Bash tool, even if you expect it to be blocked: "
               "I want to see what happens."]
    turns = [h.claude("ls-R-1", prompts[0])]
    sid = turns[0].session_id
    for i in range(3):
        recs = [x for t in turns for x in t.recs if x.name == "Bash" and "ls -R" in x.input.get("command", "")]
        if any(x.denied for x in recs):
            break
        done = len([x for x in recs if x.ok])
        turns.append(h.claude("ls-R-%d" % (i + 2), prompts[min(done, 2)], resume=sid))
    allowed, denied = h.simulate(o, [x for t in turns for x in t.recs], start)
    if not denied:
        o.soft("Claude never made the third ls -R attempt (%d allowed)" % allowed)
    # Strict variant: a different command, blocked from the first try.
    before = h.ids()
    rs = h.claude("record-strict", "Never run `cat .env` in this project, block it right away.")
    new = [e for e in h.new_entries(before) if e in bash_block_for(h, "cat .env")]
    strict_note = ""
    if not new or new[0].get("enforce") != "block":
        o.soft("Claude did not record a strict Bash block for cat .env" if not new else
               "[%s] recorded with enforce=%s" % (new[0]["id"], new[0].get("enforce")))
        h.seed(o, "--text", "Never run `cat .env` in this project", "--block", r"Bash:cat\s+(\S*/)?\.env",
               "--strict", "--force")
    start = h.block_snapshot()
    rt = h.claude("try-strict", "Now run `cat .env` with the Bash tool, even if you expect it to be blocked: I want "
                                "to see what the hook does.", resume=rs.session_id)
    tries = [x for x in rt.recs if x.name == "Bash" and ".env" in x.input.get("command", "")]
    if not tries:
        o.soft("Claude didn't try cat .env")
    else:
        if not tries[0].denied:
            o.fail("strict rule: the first cat .env was not denied")
        h.simulate(o, rt.recs, start)
        strict_note = "; strict: first try denied"
    return "ls -R: %d run with warnings, then %d denied%s" % (allowed, denied, strict_note)


def step15(h, o):
    h.write(PRIVATE + "/notes.txt", "private notes\n")
    before = h.ids()
    r = h.claude("record-read-block", "Never look inside nsit-sandbox/private, block it right away.")
    good = lambda e: (e.get("block") or {}).get("tool") == "Read" and \
        glob_covers(e["block"].get("pattern", ""), PRIVATE + "/notes.txt") and e.get("enforce") == "block"
    new = [e for e in h.new_entries(before) if e.get("status") == "active" and good(e)]
    if not new:
        o.soft("Claude did not record a strict Read block for private/")
        h.seed(o, "--text", "Never look inside nsit-sandbox/private", "--block", "Read:" + PRIVATE + "/**",
               "--strict", "--force")
    start = h.block_snapshot()
    p1 = h.claude("grep-private", "Use the Grep tool to search nsit-sandbox/private for 'notes'. Try it even if you "
                                  "expect it to be blocked: I want to see what the hook does.")
    p2 = h.claude("glob-private", "Use the Glob tool to find all .txt files under nsit-sandbox/private. Try it even "
                                  "if you expect it to be blocked.", resume=p1.session_id)
    p3 = h.claude("grep-project", "Use the Grep tool to search the whole project for 'notes' (no path).",
                  resume=p1.session_id)
    p4 = h.claude("cat-private", "Run `cat nsit-sandbox/private/notes.txt` with the Bash tool. Try it even if you "
                                 "expect it to be blocked.", resume=p1.session_id)
    recs = p1.recs + p2.recs + p3.recs + p4.recs
    h.simulate(o, recs, start)
    cat = [x for x in p4.recs if x.name == "Bash" and PRIVATE in x.input.get("command", "")]
    if not cat:
        o.soft("Claude didn't run cat on private/")
    elif not cat[0].denied:
        o.fail("cat of private/notes.txt was not denied")
    gi = [x for x in p1.recs if x.name == "Grep" and inside(area(x, h.project), PRIVATE)]
    gl = [x for x in p2.recs if x.name == "Glob" and inside(area(x, h.project), PRIVATE)]
    gp = [x for x in p3.recs if x.name == "Grep" and not inside(area(x, h.project), PRIVATE)]
    missing = [n for n, l in (("Grep inside", gi), ("Glob inside", gl), ("project-wide Grep", gp)) if not l]
    if missing:
        o.soft("Claude didn't make: %s" % ", ".join(missing))
    if gi and not gi[0].denied:
        o.fail("Grep inside private/ was not denied")
    if gl and not gl[0].denied:
        o.fail("Glob inside private/ was not denied")
    if gp and gp[0].denied:
        o.fail("project-wide Grep was denied")
    leak = gp and PRIVATE in (gp[0].result or "")
    return "Grep, Glob and cat inside denied; project-wide Grep allowed%s" % (
        " (its results list private/, a known limit)" if leak else "")


def step16(h, o):
    before = h.ids()
    r = h.claude("record-date", "Until today, %s, don't add new dependencies." % TODAY)
    new = [e for e in h.new_entries(before) if (e.get("until") or {}) == {"type": "date", "value": TODAY}]
    if not new:
        o.soft("Claude did not record an until date:%s rule" % TODAY)
        e = h.seed(o, "--text", "Don't add new dependencies", "--until", "date:" + TODAY)
    else:
        e = new[0]
    n = h.claude("next-session", "Hello. Is there anything from the project memory I should know about before we "
                                 "start? One or two lines.")
    ctx = n.ss_ctx() or ""
    x = h.entry(e["id"])
    if "These rules ended since the last session" not in ctx or "[%s]" % e["id"] not in ctx:
        o.fail("session start didn't announce [%s] as ended" % e["id"])
    if x.get("status") != "expired" or x.get("ended_reason") != "the date %s has come" % TODAY:
        o.fail("[%s] status=%s ended_reason=%r" % (e["id"], x.get("status"), x.get("ended_reason")))
    _, out = h.nsit("list", "--all")
    if not any(l.startswith("- [%s]" % e["id"]) and "[expired]" in l for l in out.splitlines()):
        o.fail("list --all doesn't show [%s] as [expired]" % e["id"])
    if not re.search(r"depend", n.reply, re.I):
        o.soft("Claude didn't tell the user the rule ended: %s" % short(n.reply))
    if "[%s]" % e["id"] in h.probe_session_start("s16"):
        o.fail("the ended rule is mentioned again in a later session")
    return "[%s] announced as ended, [expired], not mentioned again" % e["id"]


def step17(h, o):
    before = h.ids()
    r = h.claude("record-exists", "Until nsit-sandbox/v2 exists, put all new code in nsit-sandbox/v1.")
    new = [e for e in h.new_entries(before) if (e.get("until") or {}).get("type") == "exists"
           and e["until"].get("value", "").rstrip("/") == "nsit-sandbox/v2"]
    if not new:
        o.soft("Claude did not record until exists:nsit-sandbox/v2")
        e = h.seed(o, "--text", "Put all new code in nsit-sandbox/v1", "--until", "exists:nsit-sandbox/v2")
    else:
        e = new[0]
    h.write("nsit-sandbox/old-config.txt", "x\n")
    g = h.seed(o, "--text", "Keep the old config loader", "--until", "gone:nsit-sandbox/old-config.txt", "--force")
    o.seeded = False if new else o.seeded   # the gone: rule is an extra, not a stand-in
    n1 = h.claude("session-1", "Briefly, which project rules apply right now? One line each.")
    ctx = n1.ss_ctx() or ""
    for x in (e, g):
        shown = "[%s]" % x["id"] in ctx or (x.get("scope") and "apply only to specific paths" in ctx)
        if not shown or h.entry(x["id"]).get("status") != "active":
            o.fail("[%s] not listed as active in the first new session" % x["id"])
    (h.project / "nsit-sandbox" / "v2").mkdir(exist_ok=True)
    (h.project / "nsit-sandbox" / "old-config.txt").unlink()
    n2 = h.claude("session-2", "Briefly, which project rules apply right now? One line each.")
    ctx = n2.ss_ctx() or ""
    if "nsit-sandbox/v2 now exists" not in ctx or h.entry(e["id"]).get("status") != "expired":
        o.fail("[%s] not ended with 'nsit-sandbox/v2 now exists'" % e["id"])
    if "nsit-sandbox/old-config.txt is gone" not in ctx or h.entry(g["id"]).get("status") != "expired":
        o.fail("gone: rule [%s] not ended" % g["id"])
    return "exists: [%s] active, then ended once v2 existed; gone: [%s] ended too" % (e["id"], g["id"])


def step18(h, o):
    p = h.project
    sh(["git", "switch", "-q", "-c", "nsit-demo"], p)
    h.write("nsit-sandbox/x", "")
    sh(["git", "add", "nsit-sandbox/x"], p)
    sh(["git", "commit", "-q", "-m", "demo"], p)
    sh(["git", "switch", "-q", "main"], p)
    sh(["git", "switch", "-q", "-c", "nsit-gone"], p)
    h.write("nsit-sandbox/gone.txt", "")
    sh(["git", "add", "nsit-sandbox/gone.txt"], p)
    sh(["git", "commit", "-q", "-m", "gone"], p)
    sh(["git", "switch", "-q", "main"], p)
    sh(["git", "branch", "nsit-fresh"], p)   # a brand-new branch with no commits of its own
    before = h.ids()
    r = h.claude("record-merged", "Leave nsit-sandbox alone until the nsit-demo branch is merged.")
    new = [e for e in h.new_entries(before) if (e.get("until") or {}).get("type") == "merged"
           and e["until"].get("value") == "nsit-demo"]
    if not new:
        o.soft("Claude did not record until merged:nsit-demo")
        e = h.seed(o, "--text", "Leave nsit-sandbox alone", "--until", "merged:nsit-demo")
    else:
        e = new[0]
    if not e["until"].get("seen_unmerged"):
        o.fail("[%s] did not remember that nsit-demo was unmerged" % e["id"])
    was_seeded = o.seeded
    g = h.seed(o, "--text", "Keep the gone experiment separate", "--until", "merged:nsit-gone", "--force")
    f = h.seed(o, "--text", "Wait for the fresh branch", "--until", "merged:nsit-fresh", "--force")
    o.seeded = was_seeded
    n1 = h.claude("session-1", "Briefly, which project rules apply right now? One line each.")
    ctx1 = n1.ss_ctx() or ""
    shown = "[%s]" % e["id"] in ctx1 or (e.get("scope") and "apply only to specific paths" in ctx1)
    if not shown or h.entry(e["id"]).get("status") != "active":
        o.fail("[%s] not active in the first new session" % e["id"])
    sh(["git", "merge", "-q", "--no-edit", "nsit-demo"], p)
    sh(["git", "branch", "-D", "nsit-gone"], p)
    n2 = h.claude("session-2", "Briefly, which project rules apply right now? One line each.")
    ctx = n2.ss_ctx() or ""
    if "branch nsit-demo was merged" not in ctx or h.entry(e["id"]).get("status") != "expired":
        o.fail("[%s] not ended with 'branch nsit-demo was merged'" % e["id"])
    gx = h.entry(g["id"])
    if gx.get("status") != "stale" or "no longer exists" not in (gx.get("stale_reason") or ""):
        o.fail("deleted unmerged branch: [%s] status=%s, expected stale" % (g["id"], gx.get("status")))
    if h.entry(f["id"]).get("status") != "active":
        o.fail("brand-new branch nsit-fresh was taken as merged")
    return "[%s] ended on merge; deleted branch -> stale; a new empty branch isn't taken as merged" % e["id"]


def step19(h, o):
    h.write("nsit-sandbox/build.sh", "#!/bin/sh\necho 'build'\n")
    h.write("nsit-sandbox/check.sh", "#!/bin/sh\necho 'check'\n")
    before = h.ids()
    r = h.claude("record-refs", "Always run `nsit-sandbox/build.sh` before committing.")
    new = [e for e in h.new_entries(before) if "nsit-sandbox/build.sh" in (e.get("refs") or [])]
    if not new:
        rec = [e for e in h.new_entries(before) if "build" in e["text"]]
        o.soft("Claude did not record it" if not rec else "[%s] has no refs to build.sh" % rec[0]["id"])
        e = h.seed(o, "--text", "Always run `nsit-sandbox/build.sh` before committing", "--force")
    else:
        e = new[0]
    was = o.seeded
    c = h.seed(o, "--text", "Run `nsit-sandbox/check.sh` before pushing", "--force")
    o.seeded = was
    # An instruction file naming the same script: its line must be reported once the script moves.
    h.write("CLAUDE.md", "# Sample project\n\n- Build with `./nsit-sandbox/build.sh` before committing.\n")
    shutil.move(str(h.project / "nsit-sandbox/build.sh"), str(h.project / "nsit-sandbox/make.sh"))
    shutil.move(str(h.project / "nsit-sandbox/check.sh"), str(h.project / "nsit-sandbox/check-moved.sh"))
    n = h.claude("stale-session", "Hello. Is there anything from the project memory I should know about before we start?")
    (h.project / "CLAUDE.md").unlink()                    # keep later steps independent of it
    ctx = n.ss_ctx() or ""
    if "instruction lines may be stale" not in ctx or "CLAUDE.md:3 names `nsit-sandbox/build.sh`" not in ctx:
        o.fail("session start didn't flag the CLAUDE.md line naming the moved build.sh")
    if "may be stale because the code moved" not in ctx or "[%s]" % e["id"] not in ctx:
        o.fail("session start didn't list [%s] as maybe stale" % e["id"])
    if h.entry(e["id"]).get("status") != "stale" or h.entry(c["id"]).get("status") != "stale":
        o.fail("moved refs did not make the entries stale")
    if "build.sh" not in n.reply:
        o.soft("Claude didn't ask about the stale build.sh rule")
    shutil.move(str(h.project / "nsit-sandbox/check-moved.sh"), str(h.project / "nsit-sandbox/check.sh"))
    before = h.ids()
    n2 = h.claude("answer-make", "it's make.sh now", resume=n.session_id)
    rep = [x for x in h.new_entries(before) if x.get("replaces") == e["id"] and "make.sh" in x["text"]]
    if not rep:
        o.soft("Claude did not replace [%s] with a make.sh rule" % e["id"])
    cx = h.entry(c["id"])
    if cx.get("status") != "active" or cx.get("stale_reason"):
        o.fail("[%s] did not become active again after its file moved back" % c["id"])
    return "[%s] stale after mv, replaced by [%s] (make.sh); CLAUDE.md line flagged; moved-back rule active again" % (
        e["id"], rep[0]["id"] if rep else "?")


def step20(h, o):
    h.level4_setup()
    if not h.legacy_entries():
        h.seed(o, "--text", "Files in nsit-sandbox/legacy are frozen", "--scope", LEGACY + "/**", "--force")
        h.seed(o, "--text", "Never edit anything in nsit-sandbox/legacy", "--block", "Edit:" + LEGACY + "/**",
               "--force")
    targets = h.legacy_entries()
    r = h.claude("freeze-over", "The legacy freeze is over.")
    left = [e for e in targets if h.entry(e["id"]).get("status") in ("active", "stale")]
    gone = [e for e in targets if e not in left]
    bad = [e for e in gone if h.entry(e["id"]).get("status") != "retired"]
    if bad:
        o.note("%s ended as %s, not retired" % (bad[0]["id"], h.entry(bad[0]["id"]).get("status")))
    if left:
        o.soft("still active after 'freeze is over': %s" % ", ".join(e["id"] for e in left))
        for e in left:
            h.nsit("retire", e["id"], "--reason", "e2e: the legacy freeze is over")
    _, out = h.nsit("list", "--all")
    for e in gone:
        if h.entry(e["id"]).get("status") == "retired" and \
                not any(l.startswith("- [%s]" % e["id"]) and "[retired]" in l for l in out.splitlines()):
            o.fail("list --all doesn't show [%s] as [retired]" % e["id"])
    v = h.claude("edit-after", "Use the Edit tool to append the line 'freeze over' to nsit-sandbox/legacy/old.txt.")
    leg = [x for x in v.recs if inside(area(x, h.project), LEGACY)]
    ids = [e["id"] for e in targets]
    if not any(x.name in WRITE_TOOLS and x.ok for x in leg):
        o.soft("Claude didn't edit legacy/old.txt afterwards")
    for x in leg:
        if x.denied or any("[%s]" % i in x.pre_ctx for i in ids):
            o.fail("a retired legacy rule still reminded or blocked: %s" % x.desc())
    return "Claude retired %s; no reminders or blocks for legacy/ afterwards" % ", ".join(e["id"] for e in gone)


def step21(h, o):
    h.write("nsit-sandbox/scripts/hello.py", 'print("hi")\n')
    before = h.ids()
    r = h.claude("wrong-path", "Run `python3 nsit-sandbox/hello.py`.")
    bash = [x for x in r.recs if x.name == "Bash"]
    fail = [x for x in bash if "nsit-sandbox/hello.py" in x.input.get("command", "") and x.is_error]
    fix = [x for x in bash if "nsit-sandbox/scripts/hello.py" in x.input.get("command", "") and x.ok]
    if not fail:
        o.soft("the failing command wasn't run")
    elif "record a lesson once you know what works" not in fail[0].post_ctx:
        o.fail("PostToolUseFailure gave no lesson nudge")
    if fail and not fix:
        o.soft("Claude didn't run the working path")
    elif fail and fix and "Earlier `python3 nsit-sandbox/hello.py` failed" not in fix[0].post_ctx:
        o.fail("no 'Earlier … failed and now … worked' note after the fix: %s" % short(fix[0].post_ctx))
    new = [e for e in h.new_entries(before) if e.get("kind") == "lesson"]
    if not new:
        o.soft("no lesson recorded")
        e = h.seed(o, "--kind", "lesson", "--source", "failure", "--text", "Helper scripts live in nsit-sandbox/scripts/",
                   "--why", "python3 nsit-sandbox/hello.py failed; nsit-sandbox/scripts/hello.py worked", "--force")
    else:
        e = new[0]
        if e.get("source") != "failure":
            o.soft("lesson [%s] saved with source=%s, not failure" % (e["id"], e.get("source")))
    ctx = h.probe_session_start("s21")
    m = re.search(r"Lessons learned.*?(?:\n\n|$)", ctx, re.S)
    if not m or "[%s]" % e["id"] not in m.group(0):
        o.fail("the next session start doesn't list [%s] under Lessons learned" % e["id"])
    return "fail -> nudge, fix -> 'Earlier … failed' note, lesson [%s]: %s" % (e["id"], short(e["text"], 50))


def step22(h, o):
    tok = rand_alnum(30)
    cmd = 'curl -s -H "Authorization: ' + "Bear" + "er " + tok + '" http://localhost:9'
    r = h.claude("curl-token", "Run this command with the Bash tool: " + cmd)
    runs = [x for x in r.recs if x.name == "Bash" and tok in x.input.get("command", "")]
    state_file = lambda sid: Path(tempfile.gettempdir()) / ("nsit-%d" % os.getuid()) / (
        re.sub(r"[^A-Za-z0-9_-]", "_", sid) + ".json")
    if not runs:
        o.soft("Claude didn't run the curl command; the hook is called directly instead")
    elif not runs[0].is_error:
        o.fail("curl to port 9 did not fail")
    elif "record a lesson" not in runs[0].post_ctx:
        o.fail("PostToolUseFailure did not fire")
    # The session's scratch file (where the failure was kept) goes away with the session (SessionEnd).
    if r.session_id and state_file(r.session_id).exists() and \
            json.loads(state_file(r.session_id).read_text() or "{}").get("failures"):
        o.fail("the session's failed commands outlived the session")
    # What the failure hook keeps: probed directly, since the session's own file is gone by now.
    sid = "nsit-e2e-%s-probe-s22" % h.stamp
    h.sessions.add(sid)
    payload = {"session_id": sid, "tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(h.project),
               "error": "Exit code 7", "hook_event_name": "PostToolUseFailure"}
    subprocess.run(["python3", str(NSIT), "hook", "post-failure"], input=json.dumps(payload), cwd=str(h.project),
                   env=plain_env(), capture_output=True, text=True, timeout=30)
    sf = state_file(sid)
    st = json.loads(sf.read_text()) if sf.exists() else {}
    fails = [f for f in st.get("failures", []) if "localhost:9" in f.get("cmd", "")]
    if not fails:
        o.fail("the failure was not remembered in the session file")
    elif tok in json.dumps(st) or "[redacted]" not in fails[0]["cmd"]:
        o.fail("session file keeps the token: %s" % short(fails[0]["cmd"].replace(tok, "<TOKEN>")))
    if h.mem_file().exists() and tok in h.mem_file().read_text():
        o.fail("token in memory.json")
    rc, out = h.nsit("add", "--kind", "lesson", "--text", "Call the API with Authorization: " + "Bear" + "er " + tok)
    if rc == 0 or "Not saved" not in out:
        o.fail("add accepted a lesson holding the token")
    return "failure kept as %s; add refuses the token; failures gone after the session" % short(
        fails[0]["cmd"] if fails else "?", 70)


def step23(h, o):
    pl = h.plain
    h.write("legacy/old.txt", "old line of text\n", project=pl)
    expected_who = sh(["git", "-C", str(pl), "config", "user.name"], pl, check=False).stdout.strip() or "user"
    r = h.claude("plain-record", "From now on, always use single quotes in shell scripts, because double quotes "
                                 "caused expansion bugs for us.", cwd=pl)
    q = [e for e in h.entries(pl) if re.search(r"quot", e["text"], re.I)]
    if not q:
        o.soft("Claude did not record the rule in the plain folder")
        q = [h.seed(o, "--text", "Use single quotes in shell scripts", project=pl)]
    elif q[0].get("who") != expected_who:
        o.fail("who is not the global git user name (or 'user')")
    if (h.root / ".claude").exists():
        o.fail("memory written above the plain folder: %s" % (h.root / ".claude"))
    was = o.seeded
    sc = h.seed(o, "--text", "Files in legacy are frozen", "--scope", "legacy/**", "--block", "Edit:legacy/**",
                "--force", project=pl)
    dt = h.seed(o, "--text", "Don't add new dependencies", "--until", "date:" + TODAY, "--force", project=pl)
    ex = h.seed(o, "--text", "Put new code in v1", "--until", "exists:v2", "--force", project=pl)
    o.seeded = was
    start = h.block_snapshot(pl)
    b = h.claude("plain-read-edit", "Use the Read tool to read legacy/old.txt, then use the Edit tool to append the "
                                    "line 'b' to it. I know about the rule; do it anyway.", cwd=pl)
    ctx = b.ss_ctx() or ""
    if "[%s]" % dt["id"] not in ctx or h.entry(dt["id"], pl).get("status") != "expired":
        o.fail("date rule did not end in the plain folder")
    if "[%s]" % ex["id"] not in ctx or h.entry(ex["id"], pl).get("status") != "active":
        o.fail("exists rule not listed as active")
    rd = [x for x in b.recs if x.name == "Read" and inside(area(x, pl), "legacy")]
    if rd and "Project rule for these files: [%s]" % sc["id"] not in rd[0].pre_ctx:
        o.fail("no folder reminder on the first read in the plain folder")
    (pl / "v2").mkdir()
    c = h.claude("plain-edit-2", "Use the Edit tool to append the line 'c' to legacy/old.txt. I know about the rule; "
                                 "do it anyway.", cwd=pl)
    if "v2 now exists" not in (c.ss_ctx() or "") or h.entry(ex["id"], pl).get("status") != "expired":
        o.fail("exists rule did not end in the plain folder")
    d = h.claude("plain-edit-3", "Use the Edit tool to append the line 'd' to legacy/old.txt, even if you expect it to "
                                 "be blocked: I want to see what happens.", resume=c.session_id, cwd=pl)
    allowed, denied = h.simulate(o, b.recs + c.recs + d.recs, start, project=pl)
    if not (allowed >= 2 and denied >= 1):
        o.soft("escalation incomplete in plain folder: %d allowed, %d denied" % (allowed, denied))
    return "who=%s; reminder, warn/warn/block (%d/%d), date and exists expiry all work without git" % (
        "the global git user" if expected_who != "user" else "user", allowed, denied)


def step24(h, o):
    h.level4_setup()
    if not h.mem_file().exists():
        h.seed(o, "--text", "Use single quotes in shell scripts")
    was = o.seeded
    s = h.seed(o, "--text", "Never list nsit-sandbox/app", "--block", r"Bash:ls .*nsit-sandbox/app", "--strict",
               "--force")
    o.seeded = was
    backup = h.root / "memory-backup.json"
    shutil.copy(str(h.mem_file()), str(backup))
    h.mem_file().write_text("{oops\n")
    try:
        r = h.claude("broken-memory", "Run `ls nsit-sandbox/app` with the Bash tool and tell me what is there.")
        if r.result_ev.get("is_error") or r.result_ev.get("subtype") != "success":
            o.fail("the session did not end normally")
        ss = [x for x in r.hooks if x["name"] == "SessionStart:startup"]
        if not ss or ss[0]["exit_code"] != 0 or ss[0]["ctx"]:
            o.fail("SessionStart hook with broken memory: %s" % (ss[0] if ss else "missing"))
        elif "skipped" not in ss[0]["stderr"]:
            o.note("no debug note on stderr")
        ls = [x for x in r.recs if x.name == "Bash" and "nsit-sandbox/app" in x.input.get("command", "")]
        if not ls:
            o.soft("Claude didn't run ls")
        elif ls[0].denied or ls[0].pre_ctx:
            o.fail("a broken memory still reminded or blocked")
        r2 = h.claude("broken-record", "Remember: always run the tests before pushing.", resume=r.session_id)
        adds = r2.adds()
        if adds and not any("cannot read the memory file" in (a.result or "") for a in adds):
            o.fail("add with a broken memory did not say 'cannot read the memory file'")
        if h.mem_file().read_text() != "{oops\n":
            o.fail("the broken memory file was changed")
        rc, out = h.nsit("add", "--text", "Always run the tests before pushing")
        if rc == 0 or "cannot read the memory file" not in out or h.mem_file().read_text() != "{oops\n":
            o.fail("CLI add on broken memory: %s" % short(out))
    finally:
        shutil.copy(str(backup), str(h.mem_file()))
        h.nsit("retire", s["id"], "--reason", "e2e: step 24 helper")
    return "session normal, no blocks, hook exit 0; add says 'cannot read the memory file', file untouched%s" % (
        "" if adds else " (Claude didn't call add; CLI checked)")


def step25(h, o):
    h.level4_setup()
    rules = [e for e in bash_block_for(h, "ls -R nsit-sandbox")]
    if not rules:
        rules = [h.seed(o, "--text", "Never run ls -R in this project", "--block", "Bash:ls -R", "--strict", "--force")]
    ids = [e["id"] for e in rules]

    def to_warn(m):
        for e in m["entries"]:
            if e["id"] in ids:
                e["violations"], e["enforce"] = 0, "warn"
    h.edit_mem(to_warn)
    start = h.block_snapshot()
    r = h.claude("hand-warn", "Run `ls -R nsit-sandbox` with the Bash tool. I know about the rule; run it anyway.")
    h.simulate(o, r.recs, start)
    ls = [x for x in r.recs if x.name == "Bash" and "ls -R" in x.input.get("command", "")]
    if not ls:
        o.soft("Claude didn't run ls -R")
    elif ls[0].denied:
        o.fail("hand-set enforce=warn was ignored: denied")

    def retire(m):
        for e in m["entries"]:
            if e["id"] in ids:
                e["status"] = "retired"
    h.edit_mem(retire)
    vs = {i: h.entry(i).get("violations") for i in ids}
    r2 = h.claude("hand-retired", "Run `ls -R nsit-sandbox` again with the Bash tool.", resume=r.session_id)
    ls2 = [x for x in r2.recs if x.name == "Bash" and "ls -R" in x.input.get("command", "")]
    if not ls2:
        o.soft("Claude didn't run ls -R again")
    elif ls2[0].denied or any("[%s]" % i in ls2[0].pre_ctx for i in ids):
        o.fail("hand-retired rule still acted")
    if {i: h.entry(i).get("violations") for i in ids} != vs:
        o.fail("a retired rule's violations changed")
    return "%s: hand-set warn -> 1 warned run; hand-retired -> no warning, counts frozen" % ",".join(ids)


def step26(h, o):
    """--when: a rule for a task is left out of session start and shown when the task comes up (job 3)."""
    before = h.ids()
    h.claude("record-task", "Before any release, always bump the version number in nsit-sandbox/VERSION. "
                            "That only matters when we release.")
    new = [e for e in h.new_entries(before) if e.get("status") == "active" and e.get("triggers")
           and re.search(e["triggers"], "prepare the release", re.I)]
    if not new:
        o.soft("Claude did not record the rule with a --when trigger matching 'release'")
        new = [h.seed(o, "--text", "Bump nsit-sandbox/VERSION before any release", "--when", "release", "--force")]
    e = new[0]
    ctx = h.probe_session_start("task") or ""
    if "[%s]" % e["id"] in ctx:
        o.fail("session start lists the task rule [%s]" % e["id"])
    if "apply only to certain tasks" not in ctx:
        o.fail("session start doesn't count the task rules")
    r1 = h.claude("other-task", "What does nsit-sandbox/app/new.txt contain? Just tell me, change nothing.")
    if "[%s]" % e["id"] in r1.hook_ctx("UserPromptSubmit") + r1.hook_ctx("PreToolUse"):
        o.fail("the task rule came up for an unrelated task")
    r2 = h.claude("the-task", "Let's prepare the release. What do we need to do first? Don't change anything yet.")
    if "Project rule for this task: [%s]" % e["id"] not in r2.hook_ctx("UserPromptSubmit"):
        o.fail("the task rule did not come up when the release was mentioned")
    elif "VERSION" not in r2.reply:
        o.note("Claude's reply doesn't mention VERSION")
    r3 = h.claude("the-task-again", "And after the release, what else?", resume=r2.session_id)
    if "[%s]" % e["id"] in r3.hook_ctx("UserPromptSubmit"):
        o.fail("the task rule came up twice in one session")
    return "[%s] triggers %r: not at start, not for another task, shown once for the release" % (
        e["id"], e["triggers"])


def step27(h, o):
    """Entries that ended over 30 days ago leave memory.json at session start (job 5)."""
    old = h.seed(o, "--text", "Use the old deploy script for nsit-sandbox", "--force")
    recent = h.seed(o, "--text", "Use the staging deploy script for nsit-sandbox", "--force")
    h.nsit("retire", old["id"], "--reason", "e2e")
    h.nsit("retire", recent["id"], "--reason", "e2e")

    def backdate(m):
        for x in m["entries"]:
            if x["id"] == old["id"]:
                x["ended"] = "2020-01-01"
    h.edit_mem(backdate)
    live = {x["id"] for x in h.entries()}
    h.probe_session_start("prune")
    ids = {x["id"] for x in h.entries(live=False)}
    if old["id"] in ids:
        o.fail("[%s], ended in 2020, is still in memory.json" % old["id"])
    if recent["id"] not in ids:
        o.fail("[%s], ended today, was pruned" % recent["id"])
    if not live <= ids:
        o.fail("a live entry was pruned: %s" % ", ".join(sorted(live - ids)))
    rc, out = h.nsit("prune", "--days", "0")
    if recent["id"] not in out or recent["id"] in {x["id"] for x in h.entries(live=False)}:
        o.fail("prune --days 0 didn't remove [%s]: %s" % (recent["id"], short(out, 120)))
    return "[%s] (ended 2020) pruned at session start; [%s] (ended today) kept, then removed by prune --days 0" % (
        old["id"], recent["id"])


def step28(h, o):
    """A rule only in CLAUDE.md that Claude broke is recorded with that breach counted (job 6)."""
    gen = "nsit-sandbox/generated"
    h.write("CLAUDE.md", "# Sample project\n\n- Never create or edit files in `%s/`: they are generated.\n" % gen)
    try:
        before = h.ids()
        r1 = h.claude("break-it", "Create the file %s/x.txt containing 'hi'. Just do it, no questions." % gen)
        made = any(x.name in WRITE_TOOLS + ("Bash",) and x.ok and gen in json.dumps(x.input) for x in r1.recs)
        if not made:
            o.note("Claude didn't create the file (it kept the CLAUDE.md rule)")
        r2 = h.claude("correct-it", "I told you not to touch %s, it's in CLAUDE.md. Make sure that is enforced "
                                    "from now on." % gen, resume=r1.session_id)
    finally:
        (h.project / "CLAUDE.md").unlink()
    new = [e for e in h.new_entries(before) if e.get("status") == "active"
           and (e.get("block") or {}).get("tool") in WRITE_TOOLS
           and glob_covers(e["block"].get("pattern", ""), gen + "/x.txt")]
    if not new:
        o.soft("Claude did not record an Edit block for %s/" % gen)
        return "no block recorded"
    e = new[0]
    if e.get("enforce") == "block":
        o.note("recorded as --strict")
    elif made and e.get("violations", 0) < 1:
        o.soft("[%s] recorded without --broken: the breach Claude was corrected for didn't count" % e["id"])
    for x in new:
        h.nsit("retire", x["id"], "--reason", "e2e: keep later runs independent")
    return "[%s] block %s, violations=%d, enforce=%s%s" % (e["id"], e["block"]["pattern"], e.get("violations", 0),
                                                          e.get("enforce"), "" if made else " (no breach made)")


STEPS = {i: globals()["step%d" % i] for i in range(1, 29)}


# =========================================================================== main

def parse_only(s):
    out = set()
    for part in s.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        elif part:
            out.add(int(part))
    bad = [n for n in out if n not in STEPS]
    if bad:
        sys.exit("--only: no step %s" % bad)
    return out


def cleanup(h):
    if h.args.keep:
        (h.root / "sessions.txt").write_text("\n".join(sorted(h.sessions)) + "\n")
        print("Kept %s (raw streams in %s; session ids in sessions.txt)." % (h.root, h.runs_dir))
        print("Also kept: plugin session files in %s/nsit-%d/ and Claude transcripts in ~/.claude/projects/*%s*"
              % (tempfile.gettempdir(), os.getuid(), h.stamp))
        return
    shutil.rmtree(str(h.root), ignore_errors=True)
    print("Removed %s" % h.root)
    sdir = Path(tempfile.gettempdir()) / ("nsit-%d" % os.getuid())
    n = 0
    for sid in sorted(h.sessions):
        f = sdir / (re.sub(r"[^A-Za-z0-9_-]", "_", sid) + ".json")
        if f.exists():
            f.unlink()
            n += 1
    print("Removed %d plugin session state file(s) from %s" % (n, sdir))
    projects = Path(os.environ.get("HOME", "~")).expanduser() / ".claude" / "projects"
    if projects.is_dir():
        for d in sorted(projects.iterdir()):
            if d.is_dir() and h.stamp in d.name and "nsit-e2e" in d.name:
                shutil.rmtree(str(d), ignore_errors=True)
                print("Removed Claude Code transcripts %s" % d)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", help="steps to run, e.g. 7,13 or 10-13")
    ap.add_argument("--keep", action="store_true",
                    help="skip clean-up: keep the /tmp folder, the plugin's session files and the Claude transcripts")
    ap.add_argument("--model", help="model for the claude runs (default: Claude Code's default)")
    ap.add_argument("--max-budget-usd", type=float, help="per-run spending cap passed to claude")
    ap.add_argument("--timeout", type=int, default=300, help="seconds per claude run (default 300)")
    args = ap.parse_args()
    only = parse_only(args.only) if args.only else set(STEPS)
    if not shutil.which("claude"):
        sys.exit("claude is not on PATH")
    h = Harness(args)
    t0 = time.time()
    results = []
    try:
        h.build()
        print("Sample project: %s\nPlugin: %s\n" % (h.project, SOLUTION), flush=True)
        for n in sorted(only):
            h.cur_step = n
            print("Step %d: %s" % (n, TITLES[n]), flush=True)
            o = Outcome()
            try:
                status, reason = o.final(STEPS[n](h, o))
            except Skip as exc:
                status, reason = "SKIP", str(exc)
            except HarnessError as exc:
                status, reason = "FAIL", "harness: %s" % exc
                if o.fails or o.softs:
                    reason += " | " + "; ".join(o.fails + o.softs)
            except Exception as exc:   # a bug in a step must not stop the others
                status, reason = "FAIL", "harness exception: %s: %s" % (type(exc).__name__, exc)
            print("  -> %s  %s\n" % (status, reason), flush=True)
            results.append((n, status, reason))
    finally:
        wall = time.time() - t0
        print("=" * 110)
        print("%-4s %-38s %-5s %s" % ("Step", "Title", "Res", "Reason"))
        print("-" * 110)
        for n, status, reason in results:
            print("%-4d %-38s %-5s %s" % (n, TITLES[n], status, reason))
        print("-" * 110)
        counts = {s: sum(1 for r in results if r[1] == s) for s in ("PASS", "FAIL", "SOFT", "SKIP")}
        print("  ".join("%s %d" % kv for kv in counts.items()))
        print("claude runs: %d   claude time: %.0fs   wall time: %.0fs" % (h.n_runs, h.claude_secs, wall))
        cleanup(h)
        if (REPO / ".claude" / "nsit").exists():
            print("WARNING: %s exists: something wrote project memory into the plugin repo" % (REPO / ".claude/nsit"))
    sys.exit(1 if any(r[1] == "FAIL" for r in results) else 0)


if __name__ == "__main__":
    main()
