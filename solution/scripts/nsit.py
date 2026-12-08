#!/usr/bin/env python3
"""never-say-it-twice: a project memory for Claude Code.

One script, two faces:

  nsit.py hook <event>     called by the plugin's hooks (reads the hook JSON on stdin)
  nsit.py <command> ...    a small CLI Claude calls to record, list and retire entries

Everything the plugin keeps lives in <project>/.claude/nsit/memory.json.
Per-session scratch state (which reminders were already shown, recent failures)
lives in the system temp folder and is never needed again after the session.

Standard library only. No network calls.
"""
import argparse
import datetime
import difflib
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

BLOCK_AFTER = 2        # a rule broken this many times is blocked from then on
SIMILAR = 0.8          # text similarity above which a new entry counts as a duplicate
CONTAINED_MIN = 3      # a text with at least this many content words, all found in another entry, is a rephrase of it
CONTAINED_SHARE = 0.7  # ... if they are at least this share of the other entry's content words
STOPWORDS = {"a", "an", "the", "in", "on", "of", "to", "for", "and", "or", "is", "are", "be", "we", "our",
             "it", "its", "with", "at", "by", "this", "that", "always", "please", "should", "must"}
MEM_REL = os.path.join(".claude", "nsit", "memory.json")
SCRIPT = os.path.abspath(__file__)
CLI = 'python3 "%s"' % SCRIPT
WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SEARCH_TOOLS = ("Grep", "Glob")   # a Read: rule covers these too
ACTIVE = ("active", "stale")
UNTIL_TYPES = ("date", "merged", "exists", "gone", "manual")


# --------------------------------------------------------------------------- helpers

def today_date():
    return datetime.date.today()


def today():
    return today_date().isoformat()


def git(project, *args):
    try:
        r = subprocess.run(["git", "-C", project] + list(args),
                           capture_output=True, text=True, timeout=5)
        return r.returncode, r.stdout.strip()
    except Exception:
        return 1, ""


def git_user(project):
    code, name = git(project, "config", "user.name")
    return name if code == 0 and name else "user"


def find_project(explicit=None):
    if explicit:
        return os.path.abspath(explicit)
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and os.path.isdir(env):
        return env
    d = os.getcwd()
    while True:
        if os.path.exists(os.path.join(d, MEM_REL)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    code, top = git(os.getcwd(), "rev-parse", "--show-toplevel")
    return top if code == 0 and top else os.getcwd()


def to_rel(project, path, cwd=None):
    """Path relative to the project, or None when it lies outside it."""
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(cwd or project, path)
    path = os.path.normpath(path)
    rel = os.path.relpath(path, project)
    if rel == ".." or rel.startswith(".." + os.sep):
        return None
    return rel.replace(os.sep, "/")


def path_matches(rel, pattern):
    pattern = pattern.strip()
    if pattern.startswith("./"):
        pattern = pattern[2:]
    if not any(c in pattern for c in "*?["):
        base = pattern.rstrip("/")
        return rel == base or rel.startswith(base + "/")
    return (fnmatch.fnmatchcase(rel, pattern)
            or fnmatch.fnmatchcase(rel, pattern.replace("/**/", "/"))
            or (pattern.startswith("**/") and fnmatch.fnmatchcase(rel, pattern[3:]))
            or (pattern.endswith("/**") and rel == pattern[:-3]))


def static_prefix(pattern):
    """The part of a glob before its first wildcard component: src/legacy/** -> src/legacy."""
    parts = []
    for part in pattern.strip().split("/"):
        if any(c in part for c in "*?["):
            break
        parts.append(part)
    prefix = "/".join(p for p in parts if p not in ("", "."))
    return "/" + prefix if pattern.strip().startswith("/") and prefix else prefix


# --------------------------------------------------------------------------- secrets

SECRET_RES = [re.compile(p) for p in (
    r"sk-(ant-)?[A-Za-z0-9_-]{20,}",
    r"(ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}",
    r"github_pat_[A-Za-z0-9_]{30,}",
    r"npm_[A-Za-z0-9]{30,}",
    r"AKIA[0-9A-Z]{16}",
    r"xox[abprs]-[A-Za-z0-9-]{10,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@",
    r"[Bb]earer [A-Za-z0-9._~+/-]{20,}",
    r"\b[A-Z0-9_]*(SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]*\s*[=:]\s*['\"]?[^\s'\"$<{]{8,}",
    # Said in words: "the staging password is hunter2", "db password: Sup3rS3cret!". A value made only of
    # lower-case letters ("is required", "is rotated weekly") is prose, not a password; one with a
    # digit, a symbol or an inner capital is taken for a secret.
    r"(?i:\b(?:password|passwd|pwd|passphrase|secret|token|api[ _-]?key|access[ _-]?key|credentials?)\b"
    r"\s*(?:is|was|=|:=|:)\s*)['\"]?(?![<$*])(?=[^\s'\"]*(?:\d|[!@#%^&*+=?~]|[^\s'\"][A-Z]))[^\s'\"]{4,}",
    r"\b(?:mysql\w*|mariadb\w*)\b[^|;&\n]*?\s-p[^\s-]\S*",        # mysql -u root -pSECRET
    r"--pass(?:word)?[= ](?![-<$*])\S{3,}",                          # --password=SECRET, --pass SECRET
    r"\bsshpass\s+-p\s*\S+",                                        # sshpass -p SECRET
    r"(?:(?<=\s)-u|--user)[= ]?\s*['\"]?[^\s:'\"@]+:[^\s'\"@]{3,}",     # curl -u user:SECRET
    r"\bBasic [A-Za-z0-9+/=]{12,}",                                   # Authorization: Basic base64
)]
TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
WORD_RE = re.compile(r"[A-Z]?[a-z]{3,}")
WORDY = 0.55  # paths and identifiers are mostly words; random keys almost never are


def looks_random(tok):
    """A long token mixing upper case, lower case and digits that is not mostly made of words."""
    if not (any(c.isupper() for c in tok) and any(c.islower() for c in tok) and any(c.isdigit() for c in tok)):
        return False
    return sum(len(w) for w in WORD_RE.findall(tok)) / float(len(tok)) < WORDY


def env_values(project):
    """Values from the project's .env files, so that none of them is ever stored."""
    values = set()
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "venv", ".env", "vendor")]
        if root[len(project):].count(os.sep) > 2:
            dirs[:] = []
        for name in files:
            if not name.startswith(".env") or name.endswith((".example", ".sample", ".template")):
                continue
            try:
                with open(os.path.join(root, name), errors="ignore") as f:
                    for line in f:
                        if "=" not in line or line.lstrip().startswith("#"):
                            continue
                        v = line.split("=", 1)[1].strip()
                        if v[:1] in ("'", '"'):
                            v = v[1:].split(v[0], 1)[0]
                        else:
                            v = v.split(" #", 1)[0].strip()
                        if len(v) >= 16 or (len(v) >= 8 and not v.isalpha()):
                            values.add(v)
            except OSError:
                pass
    return values


PATH_WORD_RE = re.compile(r"[a-z]*[aeiouy][a-z]*")   # a plain folder name: tmp, home, project, src
# What a path may hold that is long and mixed but not secret: UUIDs, dates and timestamps, hashes
# (lower-case hex), words and numbers of 4+ digits (random keys rarely hold those). What is left of a path once these are taken out is judged.
NOT_SECRET_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|\d{4}-?\d{2}-?\d{2}(?:[T_]?\d{2}:?\d{2}(?::?\d{2})?(?:\.\d+)?Z?)?"
    r"|[0-9a-f]{7,}|[A-Z]?[a-z]{3,}|\d{4,}|[-_.=+]")
REST_MIN = 16    # this many leftover characters, mixing cases and digits, make a path hold a secret
PART_MIN = 4     # a segment with this many leftover characters is redacted with it


def leftover(seg):
    return NOT_SECRET_RE.sub("", seg)


def random_parts(tok):
    """The parts of a long token that look like a secret.

    A token that is clearly a path (two plain folder names, or one after a leading "/") is judged by
    what is left once UUIDs, timestamps, hashes, words and numbers are taken out of it, so
    /tmp/run-20261207T230917Z/project is fine while a webhook URL's key or a base64 key with "/" in
    it is not. Then every segment with real leftovers is returned. Any other token is judged whole.
    """
    segments = tok.split("/")
    words = sum(1 for seg in segments if len(seg) >= 3 and PATH_WORD_RE.fullmatch(seg))
    if words >= 2 or (tok.startswith("/") and words >= 1):
        rest = "".join(leftover(seg) for seg in segments)
        if len(rest) < REST_MIN or not looks_random(rest):
            return []
        return [seg for seg in segments if len(leftover(seg)) >= PART_MIN]
    return [tok] if looks_random(tok) else []


def find_secret(text, project):
    """Describe why text looks like it holds a secret, or None. Never returns the value."""
    if not text:
        return None
    for v in env_values(project):       # first: the most useful answer ("name the variable instead")
        if v in text:
            return "it holds a value from one of the project's .env files"
    for r in SECRET_RES:
        if r.search(text):
            return "it matches a key/token pattern"
    for tok in TOKEN_RE.findall(text):
        if random_parts(tok):
            return "it holds a long random-looking string"
    return None


def redact(text, project):
    if not text:
        return text
    for r in SECRET_RES:
        text = r.sub("[redacted]", text)
    def hide(m):
        tok = m.group(0)
        for part in random_parts(tok):
            tok = tok.replace(part, "[redacted]")
        return tok
    text = TOKEN_RE.sub(hide, text)
    for v in env_values(project):
        text = text.replace(v, "[redacted]")
    return text


# --------------------------------------------------------------------------- store

def mem_path(project):
    return os.path.join(project, MEM_REL)


def load(project):
    try:
        with open(mem_path(project)) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("entries", []), list):
        raise ValueError("%s is not a never-say-it-twice memory file" % mem_path(project))
    data.setdefault("version", 1)
    data.setdefault("next_id", 1)
    data.setdefault("entries", [])
    return data


def save(project, data):
    path = mem_path(project)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".memory-", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def active(data):
    return [e for e in data["entries"] if e.get("status", "active") in ACTIVE]


def by_id(data, eid):
    for e in data["entries"]:
        if e["id"] == eid:
            return e
    return None


# --------------------------------------------------------------------------- session state

def state_path(session_id):
    folder = os.path.join(tempfile.gettempdir(), "nsit-%s" % getattr(os, "getuid", lambda: 0)())
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "none") + ".json")


def load_state(session_id):
    try:
        with open(state_path(session_id)) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("shown", [])
    st.setdefault("pending", {})
    st.setdefault("failures", [])
    return st


def save_state(session_id, st):
    with open(state_path(session_id), "w") as f:
        json.dump(st, f)


STATE_MAX_AGE = 2 * 24 * 3600   # scratch files of sessions that crashed before SessionEnd


def drop_state(session_id):
    try:
        os.remove(state_path(session_id))
    except OSError:
        pass


def prune_states(keep):
    """Remove other sessions' scratch files that are older than STATE_MAX_AGE."""
    folder = os.path.dirname(state_path(keep))
    cutoff = time.time() - STATE_MAX_AGE
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        try:
            if name.endswith(".json") and path != state_path(keep) and os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


# --------------------------------------------------------------------------- formatting

def describe_until(u):
    t, v = u.get("type"), u.get("value", "")
    return {"date": "%s" % v, "merged": "branch %s is merged" % v, "exists": "%s exists" % v,
            "gone": "%s is removed" % v}.get(t, v)


def fmt(e):
    s = "[%s] %s" % (e["id"], e["text"])
    if e.get("why"):
        s += " — why: %s" % e["why"]
    s += " (%s, %s" % (e.get("who", "?"), e.get("when", "?"))
    if e.get("scope"):
        s += "; applies to %s" % ", ".join(e["scope"])
    if e.get("triggers"):
        s += "; for tasks matching %s" % e["triggers"]
    if e.get("until"):
        s += "; until %s" % describe_until(e["until"])
    if e.get("block"):
        if e.get("enforce") == "block":
            s += "; blocked"
        elif e.get("violations"):
            s += "; broken %d time(s)" % e["violations"]
    return s + ")"


# --------------------------------------------------------------------------- expiry & staleness

def resolve_branch(project, branch):
    for ref in (branch, "origin/" + branch):
        if git(project, "rev-parse", "--verify", "--quiet", ref)[0] == 0:
            return ref
    return None


def branch_merged(project, branch):
    """True if merged, False if not, None if the branch cannot be found."""
    ref = resolve_branch(project, branch)
    if not ref:
        return None
    for target in ("main", "master", "origin/main", "origin/master"):
        if target in (branch, ref) or git(project, "rev-parse", "--verify", "--quiet", target)[0]:
            continue
        if git(project, "merge-base", "--is-ancestor", ref, target)[0] == 0:
            return True
    return False


def check_until(project, e):
    """Return why the entry's end condition is met, or None."""
    u = e.get("until") or {}
    t, v = u.get("type"), u.get("value", "")
    if t == "date":
        try:
            if today_date() >= datetime.date.fromisoformat(v):
                return "the date %s has come" % v
        except ValueError:
            pass
    elif t == "exists" and os.path.exists(os.path.join(project, v)):
        return "%s now exists" % v
    elif t == "gone" and not os.path.exists(os.path.join(project, v)):
        return "%s is gone" % v
    elif t == "merged":
        merged = branch_merged(project, v)
        # A brand-new branch is an ancestor of main too: only count it once we saw it unmerged.
        if merged is False:
            u["seen_unmerged"] = True
        elif merged and u.get("seen_unmerged"):
            return "branch %s was merged" % v
    return None


PATH_CANDIDATE = re.compile(r"`([^`\s]+)`|((?:\./)?[\w.-]+(?:/[\w.-]+)+/?|[\w-]+\.[A-Za-z]{1,5})")


def existing_refs(project, text, scope):
    """Paths mentioned in an entry that exist now; if one disappears later, the entry is stale."""
    refs = []
    for m in PATH_CANDIDATE.finditer(text or ""):
        cand = (m.group(1) or m.group(2)).rstrip("/.,;:")
        if "://" in cand or not cand:
            continue
        rel = to_rel(project, cand)
        if rel and rel != "." and os.path.exists(os.path.join(project, rel)) and rel not in refs:
            refs.append(rel)
    for pat in scope or []:
        rel = to_rel(project, static_prefix(pat))
        if rel and rel != "." and os.path.exists(os.path.join(project, rel)) and rel not in refs:
            refs.append(rel)
    return refs


INSTRUCTION_FILES = ("CLAUDE.md", os.path.join(".claude", "CLAUDE.md"), "CLAUDE.local.md")
NOT_A_PATH = re.compile(r"[<>*?{}$~|:=\"'\[\]()]|^-|^\.+$")
GENERATED = (".git", ".claude", "node_modules")   # top folders whose contents come and go


def instruction_lines(project):
    """(file, line number, text) for every non-empty line of the project's own instruction files."""
    out = []
    for rel in INSTRUCTION_FILES:
        try:
            with open(os.path.join(project, rel), errors="ignore") as f:
                for n, line in enumerate(f, 1):
                    if line.strip():
                        out.append((rel.replace(os.sep, "/"), n, line.strip()))
        except OSError:
            pass
    return out


def missing_paths(project, text):
    """Project paths a line names that don't exist.

    Only clear project paths count, so that example text and command words are never called stale: one
    starting with "./", or one with a "/" whose top folder exists in the project (`scripts/build.sh`
    while scripts/ exists). A wrong "stale" warning would make Claude propose a needless edit.
    """
    missing = []
    for m in PATH_CANDIDATE.finditer(text):
        cand = (m.group(1) or m.group(2) or "").rstrip("/.,;:)")
        if not cand or "/" not in cand or NOT_A_PATH.search(cand) or os.path.isabs(cand):
            continue
        rel = to_rel(project, cand)
        if not rel or rel == "." or rel.startswith("..") or os.path.exists(os.path.join(project, rel)):
            continue
        top = rel.replace(os.sep, "/").split("/")[0]
        if top in GENERATED or not (cand.startswith("./") or ("/" in rel and os.path.isdir(os.path.join(project, top)))):
            continue
        if rel not in missing:
            missing.append(rel)
    return missing


def stale_instructions(project, limit=5):
    found = []
    for rel, n, text in instruction_lines(project):
        gone = missing_paths(project, text)
        if gone:
            found.append("- %s:%d names %s, which no longer exists: \"%s\"" % (
                rel, n, ", ".join("`%s`" % g for g in gone), text[:160]))
    return found[:limit]


def stale_reason(project, e):
    missing = [r for r in e.get("refs", []) if not os.path.exists(os.path.join(project, r))]
    if missing:
        return "it mentions %s, which no longer exists" % ", ".join(missing)
    u = e.get("until") or {}
    if u.get("type") == "merged" and u.get("seen_unmerged") and branch_merged(project, u["value"]) is None:
        return "branch %s no longer exists — was it merged?" % u["value"]
    return None


# --------------------------------------------------------------------------- hook output

def emit(event, context=None, deny=None):
    out = {"hookEventName": event}
    if deny:
        out["permissionDecision"] = "deny"
        out["permissionDecisionReason"] = deny
    if context:
        out["additionalContext"] = context
    if deny or context:
        print(json.dumps({"hookSpecificOutput": out}))


# --------------------------------------------------------------------------- hooks

def hook_session_start(data, project):
    prune_states(data.get("session_id"))
    if data.get("source") in ("clear", "compact"):
        st = load_state(data.get("session_id"))
        st["shown"] = []
        save_state(data.get("session_id"), st)

    mem = load(project)
    before = json.dumps(mem, sort_keys=True)
    prune(mem, PRUNE_DAYS)
    ended, stale = [], []
    for e in active(mem):
        reason = check_until(project, e)
        if reason:
            e.update(status="expired", ended=today(), ended_reason=reason)
            ended.append(e)
            continue
        s = stale_reason(project, e)
        if s and e.get("status") != "stale":
            e.update(status="stale", stale_reason=s)
        elif not s and e.get("status") == "stale":
            e["status"] = "active"
            e.pop("stale_reason", None)
        if e.get("status") == "stale":
            stale.append(e)
    if json.dumps(mem, sort_keys=True) != before and os.path.exists(mem_path(project)):
        save(project, mem)

    housekeeping = []
    if ended:
        housekeeping += ["", "These rules ended since the last session. Tell the user in one line:"]
        housekeeping += ["- [%s] %s — %s" % (e["id"], e["text"], e["ended_reason"]) for e in ended[:LIST_MAX]]
    if stale:
        housekeeping += ["", "These entries may be stale because the code moved. Ask the user, then update one "
                             "(add --replaces ID) or retire it:"]
        housekeeping += ["- [%s] %s — %s" % (e["id"], e["text"], e["stale_reason"]) for e in stale[:LIST_MAX]]
    old_lines = stale_instructions(project)
    if old_lines:
        housekeeping += ["", "These instruction lines may be stale: they name files that no longer exist. Tell the "
                             "user, and propose an edit to each line (point it at the new place, or drop it):"] + old_lines
    emit("SessionStart", memory_brief(mem, housekeeping))


BRIEF_MAX = 8000    # Claude Code moves hook context over 10,000 characters to a file Claude isn't told to read
LIST_MAX = 10       # ended / stale entries listed at session start


def memory_brief(mem, housekeeping=()):
    """The rules and lessons Claude must know, within BRIEF_MAX characters: lessons first, newest first."""
    live = [e for e in active(mem) if e.get("status") == "active"]
    rules = [e for e in live if e.get("kind") != "lesson" and not e.get("scope") and not e.get("triggers")]
    lessons = [e for e in live if e.get("kind") == "lesson" and not e.get("scope") and not e.get("triggers")]
    scoped = [e for e in live if e.get("scope") and not e.get("triggers")]
    tasks = [e for e in live if e.get("triggers")]
    head = ["# Project memory (never-say-it-twice plugin, stored in %s)" % MEM_REL.replace(os.sep, "/")]
    tail = list(housekeeping)
    if tasks:
        tail = ["", "%d more rule(s) apply only to certain tasks; they are shown when the task comes up."
                % len(tasks)] + tail
    if scoped:
        tail = ["", "%d more rule(s) apply only to specific paths; they are shown when you touch those files."
                % len(scoped)] + tail
    tail += ["", "Keeping the memory: when the user states a rule, decision or preference worth keeping "
                 "beyond this session, or a failure teaches you how the project works, record it with the "
                 "`remember` skill. The command is: %s add --kind rule|decision|lesson --text \"...\" --why \"...\" "
                 "(see `%s --help`). Never put secret values in it." % (CLI, CLI)]
    budget = BRIEF_MAX - len("\n".join(head + tail)) - 200
    kept, left = set(), 0
    for e in sorted(lessons, key=lambda e: e.get("when", ""), reverse=True) + \
            sorted(rules, key=lambda e: e.get("when", ""), reverse=True):
        size = len(fmt(e)) + 3
        if size <= budget:
            kept.add(e["id"])
            budget -= size
        else:
            left += 1
    body = []
    if any(e["id"] in kept for e in rules):
        body += ["", "Rules and decisions for this project. Follow them:"] + \
                ["- " + fmt(e) for e in rules if e["id"] in kept]
    if any(e["id"] in kept for e in lessons):
        body += ["", "Lessons learned (how this project really works):"] + \
                ["- " + fmt(e) for e in lessons if e["id"] in kept]
    if left:
        body += ["", "%d more entries didn't fit here: run `%s list` to see them." % (left, CLI)]
    return "\n".join(head + body + tail)


def hook_subagent_start(data, project):
    """Subagents start without the session's context: give them the project's rules and lessons too."""
    if not os.path.exists(mem_path(project)):
        return
    mem = load(project)
    if any(e.get("status") == "active" for e in active(mem)):
        emit("SubagentStart", memory_brief(mem))


DECISION_RE = re.compile(
    r"\b(always|never|don'?t|do not|from now on|going forward|until|we (decided|agreed)|"
    r"let'?s (use|keep|stick|go with)|make sure|remember|prefer|instead of|because|"
    r"leave \S+( \S+){0,4} alone|stop (using|doing)|no more|"
    # corrections: what the user had to say twice is what most needs remembering
    r"(i|we) (already )?(told|asked) you|you (forgot|ignored|missed)|that'?s (wrong|not (right|how|what))|"
    r"(that|it|this) ?'?(s|is) wrong|actually|instead|stop \w+ing|not like that)\b|^\s*no[,.!]", re.I)


def task_notes(project, text, st, agent=None):
    """Rules tied to a task (--when) whose trigger matches this text: shown once per session (and subagent)."""
    if not text or not os.path.exists(mem_path(project)):
        return []
    notes = []
    for e in active(load(project)):
        key = "%s#task%s" % (e["id"], "@" + agent if agent else "")
        if e.get("status") != "active" or not e.get("triggers") or key in st["shown"]:
            continue
        try:
            hit = re.search(e["triggers"], text, re.I)
        except re.error:
            hit = e["triggers"].lower() in text.lower()
        if hit:
            st["shown"].append(key)
            notes.append("Project rule for this task: " + fmt(e))
    return notes


def hook_prompt(data, project):
    prompt = data.get("prompt") or ""
    decision = not prompt.lstrip().startswith("/") and bool(DECISION_RE.search(prompt))
    sid = data.get("session_id")
    st = load_state(sid)
    notes = task_notes(project, prompt, st)
    if st.get("decision_turn") or decision or notes:  # the flag only ever covers the latest prompt
        st["decision_turn"] = decision
        save_state(sid, st)
    if decision:
        notes.append(
            "never-say-it-twice: if this message states a rule, decision or preference that should outlast "
            "this session, record it with the `remember` skill (who: %s, when: %s; include the reason, and a "
            "--scope/--when/--until/--block if the user implied one). If the user is correcting you for breaking "
            "a rule they had already given (in CLAUDE.md or earlier), record it with --block and --broken, so "
            "the breach counts. If an existing entry says otherwise, replace it with --replaces. Otherwise "
            "ignore this note." % (git_user(project), today()))
    if notes:
        emit("UserPromptSubmit", "\n".join(notes))


def tool_paths(data, project):
    tool, ti = data.get("tool_name"), data.get("tool_input") or {}
    cwd = data.get("cwd") or project
    if tool == "Bash":
        cmd = ti.get("command", "")
        try:
            toks = shlex.split(cmd)
        except ValueError:
            toks = cmd.split()
        rels = []
        for t in toks:
            t = t.split("=", 1)[-1] if t.startswith("-") else t
            if "/" in t or os.path.exists(os.path.join(cwd, t)):
                r = to_rel(project, t, cwd)
                if r and r != "." and r not in rels:
                    rels.append(r)
        return rels
    if tool in SEARCH_TOOLS:
        # The folder searched, narrowed by the fixed start of the file glob (Glob: pattern, Grep: glob).
        # A search of the whole project, or of a folder above a rule's area, does not count as touching it.
        base = ti.get("path") or cwd
        prefix = static_prefix(ti.get("pattern", "") if tool == "Glob" else ti.get("glob", ""))
        r = to_rel(project, os.path.join(base, prefix) if prefix else base, cwd)
        return [r] if r and r != "." else []
    r = to_rel(project, ti.get("file_path") or ti.get("notebook_path"), cwd)
    return [r] if r else []


WRITE_CMDS = {"rm", "rmdir", "unlink", "truncate", "touch", "chmod", "chown", "tee", "mkdir", "shred"}
TARGET_LAST_CMDS = {"cp", "ln", "install", "rsync"}       # only their last argument is written
SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|&\n]")
REDIRECT = re.compile(r"(?:^|[^0-9&<>])>>?\s*([^\s;&|<>]+)")


def bash_write_targets(cmd):
    """Paths a shell command writes to, changes or removes: redirects, rm/touch/tee…, sed -i, mv, cp's target."""
    targets = [m.group(1) for m in REDIRECT.finditer(cmd) if not m.group(1).startswith(("&", "/dev/"))]
    for seg in SEGMENT_SPLIT.split(REDIRECT.sub(" ", cmd)):
        seg = re.sub(r"<+\s*\S+", " ", seg)                    # input redirects and heredocs are read, not written
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        while toks and (re.match(r"^\w+=", toks[0]) or toks[0] in ("sudo", "env", "command", "nohup")):
            toks = toks[1:]
        if not toks:
            continue
        prog, args, flags, skip = os.path.basename(toks[0]), [], [], False
        for t in toks[1:]:
            if skip:                                               # the script after -e is code, not a file
                skip = False
            elif t.startswith("-"):
                flags.append(t)
                skip = t in ("-e", "--expression") or (len(t) > 2 and t[0] == "-" != t[1] and t.endswith("e"))
            else:
                args.append(t)
        if prog in WRITE_CMDS or prog == "mv":
            targets += args
        elif prog in TARGET_LAST_CMDS and args:
            targets.append(args[-1])
        elif prog in ("sed", "perl") and any(f == "--in-place" or re.match(r"^-[a-zA-Z]*i", f) for f in flags):
            has_e = any(f in ("-e", "--expression") or (f[1:2] != "-" and f.endswith("e")) for f in flags)
            targets += args[1:] if prog == "sed" and not has_e else args
        elif prog == "git" and args[:1] in (["checkout"], ["restore"], ["rm"], ["mv"]):
            targets += args[1:]
    return targets


def tool_content(data):
    """The new text an edit tool is about to write."""
    ti = data.get("tool_input") or {}
    parts = [ti.get("new_string"), ti.get("content"), ti.get("new_source")]
    parts += [e.get("new_string") for e in ti.get("edits") or [] if isinstance(e, dict)]
    return "\n".join(p for p in parts if isinstance(p, str))


def block_matches(block, tool, cmd, rels, content=None, project=None, cwd=None, scope=None):
    """Does this tool call do what the rule forbids?

    Bash:<regex> matches a command. Read:<glob> matches reading or searching the area, also with a shell
    command that names a path there (cat, less, grep). Edit:<glob> matches the edit tools there, and a
    shell command that writes there (redirect, rm, sed -i, mv, cp to it). Content:<regex> matches new
    text written by an edit tool, anywhere or within the rule's scope.
    """
    btool, pat = block.get("tool"), block.get("pattern", "")
    if btool == "Bash":
        if tool != "Bash":
            return False
        try:
            return re.search(pat, cmd) is not None
        except re.error:
            return pat in cmd
    if btool == "Content":
        if tool not in WRITE_TOOLS or not content:
            return False
        if scope and not any(path_matches(r, p) for r in rels for p in scope):
            return False
        try:
            return re.search(pat, content) is not None
        except re.error:
            return pat in content
    if tool == "Bash":
        if btool == "Read":
            return any(path_matches(r, pat) for r in rels)
        if project is None:
            return False
        written = [to_rel(project, t, cwd) for t in bash_write_targets(cmd)]
        return any(r and path_matches(r, pat) for r in written)
    group = WRITE_TOOLS if btool in WRITE_TOOLS else ("Read",) + SEARCH_TOOLS
    return tool in group and any(path_matches(r, pat) for r in rels)


def hook_pre_tool(data, project):
    if not os.path.exists(mem_path(project)):
        return
    tool, ti = data.get("tool_name"), data.get("tool_input") or {}
    cmd = ti.get("command", "") if tool == "Bash" else ""
    if SCRIPT in cmd or "nsit.py" in cmd:
        return
    mem, sid = load(project), data.get("session_id")
    st = load_state(sid)
    rels = tool_paths(data, project)
    content = tool_content(data) if tool in WRITE_TOOLS else None
    agent = data.get("agent_id")
    denies, notes, mem_changed = [], [], False
    for e in active(mem):
        if e.get("status") != "active":
            continue
        if e.get("block") and block_matches(e["block"], tool, cmd, rels, content, project,
                                            data.get("cwd") or project, e.get("scope")):
            if e.get("enforce") == "block" or e.get("violations", 0) >= BLOCK_AFTER:
                e["blocked"] = e.get("blocked", 0) + 1
                mem_changed = True
                n = e.get("violations", 0)
                denies.append("%s — %s" % (fmt(e), "it was broken %d time(s) after warnings, so it is now enforced" % n
                                           if n > 0 else "it is enforced from the first try"))
            else:
                n = e.get("violations", 0) + 1
                notes.append("This action breaks a project rule: %s. It has now been broken %d time(s); %s "
                             "Unless the user explicitly asked for this, undo it."
                             % (fmt(e), n, "the next attempt will be blocked." if n >= BLOCK_AFTER else
                                "after %d more, further attempts will be blocked." % (BLOCK_AFTER - n)))
                st["pending"].setdefault(data.get("tool_use_id", ""), []).append(e["id"])
            continue
        key = "%s@%s" % (e["id"], agent) if agent else e["id"]     # once per session, and once per subagent
        if e.get("scope") and key not in st["shown"] and \
                any(path_matches(r, p) for r in rels for p in e["scope"]):
            st["shown"].append(key)
            notes.append("Project rule for these files: " + fmt(e))
    if cmd or rels:                               # a task shows in its commands and in the files it touches
        notes += task_notes(project, " ".join([cmd] + rels), st, agent)
    if mem_changed:
        save(project, mem)
    save_state(sid, st)
    if denies:
        emit("PreToolUse", deny="Blocked by a project rule: %s. If the user says the rule no longer applies, "
                                "retire it with: %s retire ID --reason \"...\"" % ("; ".join(denies), CLI))
    elif notes:
        emit("PreToolUse", "\n".join(notes))


def contains_run(longer, shorter):
    n = len(shorter)
    return any(longer[i:i + n] == shorter for i in range(len(longer) - n + 1))


def similar_cmd(a, b):
    """Could command b be the working version of failed command a?"""
    ta, tb = a.split(), b.split()
    if a == b or not ta or not tb:
        return False
    if ta[0] != tb[0]:
        # A different program only counts as a wrapper around the same command: uv run, npx, cd x && ...
        short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        return contains_run(long_, short)
    if ta[:2] == tb[:2] or len(ta) == 1 or len(tb) == 1:
        return True
    # Same program, different arguments: close enough (pytest tests -> pytest test/), not git push -> git status.
    return difflib.SequenceMatcher(None, " ".join(ta[1:]), " ".join(tb[1:])).ratio() >= 0.6


def hook_post_tool(data, project):
    sid = data.get("session_id")
    st = load_state(sid)
    notes = []
    ids = st["pending"].pop(data.get("tool_use_id", ""), [])
    if ids and os.path.exists(mem_path(project)):
        mem = load(project)
        for eid in ids:
            e = by_id(mem, eid)
            if not e:
                continue
            e["violations"] = e.get("violations", 0) + 1
            e["last_violation"] = today()
            if e["violations"] >= BLOCK_AFTER and e.get("enforce") != "block":
                e["enforce"] = "block"
                notes.append("Rule [%s] has now been broken %d times: from now on this action is blocked."
                             % (eid, e["violations"]))
        save(project, mem)
    cmd = (data.get("tool_input") or {}).get("command", "") if data.get("tool_name") == "Bash" else ""
    if recorded(cmd):
        st["decision_turn"] = False
    if cmd and "nsit.py" not in cmd:
        for f in list(st["failures"]):
            if similar_cmd(f["cmd"], redact(cmd, project)[:200]):
                st["failures"].remove(f)
                notes.append("Earlier `%s` failed (%s) and now `%s` worked. If that is how this project really "
                             "works, record a lesson so the next session gets it right the first time: "
                             "%s add --kind lesson --source failure --text \"...\" --why \"...\"" % (f["cmd"], f["err"], cmd[:200], CLI))
                break
    save_state(sid, st)
    if notes:
        emit("PostToolUse", "\n".join(notes))


def hook_post_failure(data, project):
    if data.get("tool_name") != "Bash" or data.get("is_interrupt"):
        return
    cmd = (data.get("tool_input") or {}).get("command", "")
    sid = data.get("session_id")
    if recorded(cmd):                 # a refused add ("it repeats rN") still settles the question
        st = load_state(sid)
        if st.get("decision_turn"):
            st["decision_turn"] = False
            save_state(sid, st)
    if not cmd or "nsit.py" in cmd:
        return
    st = load_state(sid)
    err = " ".join((data.get("error") or "").split())[:240]
    st["failures"] = (st["failures"] + [{"cmd": redact(cmd, project)[:200], "err": redact(err, project)}])[-10:]
    save_state(sid, st)
    emit("PostToolUseFailure",
         "never-say-it-twice: if this failure shows how the project really works (wrong command, missing flag "
         "or setup step, wrong folder), record a lesson once you know what works: %s add --kind lesson --source failure "
         "--text \"...\" --why \"...\". Skip it for one-off typos or flaky runs." % CLI)


def recorded(cmd):
    """Did this Bash command record, replace or retire an entry?"""
    return "nsit.py" in (cmd or "") and re.search(r"\b(add|retire)\b", cmd) is not None


STOP_NOTE = ("never-say-it-twice: the user's last message looked like a rule, decision or correction, and nothing "
             "was recorded. If it states something worth keeping beyond this session, record it now with the "
             "`remember` skill and tell the user in one line. If it doesn't, just finish.")


# Claude's last message already speaks about keeping it ("I won't save that key to project memory",
# "Noted for next time"): it made its choice, and asking again would only add a redundant message.
ADDRESSED_RE = re.compile(r"\b(memory|remember\w*|record\w*|noted|sav(e|ed|ing)|kept|keep it)\b", re.I)


def hook_stop(data, project):
    """Ask Claude once, at the end of a turn, to record a decision it was nudged about but didn't keep."""
    sid = data.get("session_id")
    st = load_state(sid)
    if not st.get("decision_turn"):
        return
    st["decision_turn"] = False
    save_state(sid, st)
    if data.get("stop_hook_active") or ADDRESSED_RE.search(data.get("last_assistant_message") or ""):
        return
    print(json.dumps({"decision": "block", "reason": STOP_NOTE}))


def hook_session_end(data, project):
    """Failed commands never outlive their session. Only the list of reminders already shown stays, so a
    resumed session (claude --resume) doesn't repeat them; it goes with the 2-day pruning."""
    sid = data.get("session_id")
    st = load_state(sid)
    if not st["shown"]:
        drop_state(sid)
        return
    save_state(sid, {"shown": st["shown"]})


HOOKS = {
    "session-start": hook_session_start,
    "prompt": hook_prompt,
    "pre-tool": hook_pre_tool,
    "post-tool": hook_post_tool,
    "post-failure": hook_post_failure,
    "stop": hook_stop,
    "subagent-start": hook_subagent_start,
    "session-end": hook_session_end,
}


def run_hook(event):
    try:
        data = json.load(sys.stdin)
        project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
        HOOKS[event](data, project)
    except Exception as exc:  # a broken memory must never break the session
        if os.environ.get("NSIT_DEBUG"):
            raise
        print("never-say-it-twice hook %s skipped: %s" % (event, exc), file=sys.stderr)
    return 0


# --------------------------------------------------------------------------- CLI

def parse_until(s):
    t, _, v = (s or "").partition(":")
    if t not in UNTIL_TYPES:
        t, v = "manual", s
    v = (v or "").strip()
    if not v:
        sys.exit("--until needs a value, e.g. date:2026-12-31, merged:<branch>, exists:<path>, gone:<path>")
    if t == "date":
        try:
            datetime.date.fromisoformat(v)
        except ValueError:
            sys.exit("--until date must be YYYY-MM-DD, not %r" % v)
    return {"type": t, "value": v}


def parse_block(s):
    t, sep, p = s.partition(":")
    if not sep or t not in ("Bash", "Read", "Content") + WRITE_TOOLS or not p:
        sys.exit("--block must look like Bash:<regex>, Edit:<glob>, Read:<glob> or Content:<regex>")
    if t in ("Bash", "Content"):
        try:
            re.compile(p)
        except re.error as exc:
            sys.exit("--block regex does not compile: %s" % exc)
    return {"tool": "Edit" if t in WRITE_TOOLS else t, "pattern": p}


TEXT_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def same_topic(a, b):
    """Is b a repeat or a rephrase of a? Then it should replace a, not stand beside it.

    Either the texts are nearly the same, or the shorter one's content words appear in the longer one,
    in the same order, and make up most of it ("Use single quotes in shell scripts" inside "Always
    use single quotes (not double quotes) in shell scripts"). A short rule inside a long, different
    one, the same words in another order ("npm not yarn" / "yarn not npm"), or one differing word
    (legacy/ versus vendor/) keep two rules apart.
    """
    norm = lambda s: " ".join(s.lower().split())
    if difflib.SequenceMatcher(None, norm(a), norm(b)).ratio() >= SIMILAR:
        return True
    wa, wb = ([w for w in TEXT_WORD_RE.findall(t.lower()) if w not in STOPWORDS] for t in (a, b))
    small, big = (wa, wb) if len(set(wa)) <= len(set(wb)) else (wb, wa)
    if len(set(small)) < CONTAINED_MIN or len(set(small)) < CONTAINED_SHARE * len(set(big)):
        return False
    rest = iter(big)
    return all(w in rest for w in small)          # small is an in-order subsequence of big


def content_words(text):
    return {w for w in TEXT_WORD_RE.findall((text or "").lower()) if w not in STOPWORDS and len(w) > 2}


def related(project, text, skip_ids, limit=3):
    """Active entries and instruction-file lines that share 2+ content words with text: they may say otherwise."""
    words = content_words(text)
    if len(words) < 2:
        return []
    out = []
    for e in active(load(project)):
        if e["id"] not in skip_ids and len(words & content_words(e["text"])) >= 2:
            out.append("- " + fmt(e))
    out = out[:limit]
    lines = [("- %s:%d: %s" % (rel, n, t[:160])) for rel, n, t in instruction_lines(project)
             if len(words & content_words(t)) >= 2]
    return out + lines[:limit]


def cmd_add(a, project):
    if not (a.text or "").strip():
        sys.exit("--text is empty.")
    scope = [s.strip() for item in (a.scope or []) for s in item.split(",") if s.strip()]
    fields = [a.text, a.why, a.who, a.until, a.block, a.when] + scope
    if a.when:
        try:
            re.compile(a.when)
        except re.error as exc:
            sys.exit("--when regex does not compile: %s" % exc)
    if a.broken and not a.block:
        sys.exit("--broken needs --block: it counts a breach of the action the rule blocks.")
    for f in fields:
        why = find_secret(f, project)
        if why:
            sys.exit("Not saved: %s. Write the rule without the secret value (name the variable instead)." % why)
    mem = load(project)
    old = by_id(mem, a.replaces) if a.replaces else None
    if a.replaces and not old:
        sys.exit("No entry %s." % a.replaces)
    if not old and not a.force:
        for e in active(mem):
            if same_topic(e["text"], a.text):
                sys.exit("Not saved: it repeats %s\nIf the new text updates or changes it, rerun with --replaces %s. "
                         "If it really is a different rule, add --force." % (fmt(e), e["id"]))
    eid = "r%d" % mem["next_id"]
    mem["next_id"] += 1
    e = {"id": eid, "kind": a.kind, "text": a.text.strip(), "why": (a.why or "").strip(),
         "who": a.who or git_user(project), "when": today(), "source": a.source,
         "scope": scope, "status": "active"}
    if a.until:
        e["until"] = parse_until(a.until)
        if e["until"]["type"] == "merged":
            check_until(project, e)  # remembers whether the branch was still unmerged now
    if a.block:
        e["block"] = parse_block(a.block)
        e["enforce"] = "block" if a.strict else "warn"
        e["violations"] = 1 if a.broken else 0
        if a.broken:
            e["last_violation"] = today()
    if a.when:
        e["triggers"] = a.when.strip()
    e["refs"] = existing_refs(project, e["text"], scope)
    if old:
        old.update(status="replaced", replaced_by=eid, ended=today())
        e["replaces"] = old["id"]
    mem["entries"].append(e)
    save(project, mem)
    print("Saved %s to %s%s" % (fmt(e), MEM_REL.replace(os.sep, "/"),
                                " (replaces %s)" % old["id"] if old else ""))
    near = related(project, a.text, {eid} | ({old["id"]} if old else set()))
    if near:
        print("\nRelated, check that none says otherwise:\n%s\nIf an entry contradicts the new one, retire it: "
              "%s retire ID --reason \"replaced by %s\". If an instruction-file line does, propose an edit to "
              "that line, so the instructions never contradict each other." % ("\n".join(near), CLI, eid))


def cmd_list(a, project):
    mem = load(project)
    entries = mem["entries"] if a.all else active(mem)
    if not entries:
        print("Nothing remembered yet.")
    for e in entries:
        status = e.get("status", "active")
        mark = "" if status == "active" else "  [%s]" % status
        if status == "replaced" and e.get("replaced_by"):
            mark += " → [%s]" % e["replaced_by"]
        print("- " + fmt(e) + mark)


PRUNE_DAYS = 30     # ended entries older than this leave memory.json at session start


def prune(mem, days):
    """Drop entries that ended at least `days` ago. Ids are never reused (next_id stays)."""
    cutoff = (today_date() - datetime.timedelta(days=days)).isoformat()
    keep, gone = [], []
    for e in mem["entries"]:
        ended = e.get("ended") or ""
        if e.get("status", "active") not in ACTIVE and ended and ended <= cutoff:
            gone.append(e)
        else:
            keep.append(e)
    mem["entries"] = keep
    return gone


def cmd_prune(a, project):
    if not os.path.exists(mem_path(project)):
        print("Nothing remembered yet.")
        return
    mem = load(project)
    gone = prune(mem, PRUNE_DAYS if a.days is None else max(a.days, 0))
    if gone:
        save(project, mem)
    print("Removed %d ended entr%s%s" % (len(gone), "y" if len(gone) == 1 else "ies",
                                         ": " + ", ".join(e["id"] for e in gone) if gone else ""))


def cmd_retire(a, project):
    mem = load(project)
    e = by_id(mem, a.id)
    if not e:
        sys.exit("No entry %s." % a.id)
    e.update(status="retired", ended=today(), ended_reason=a.reason or "retired")
    save(project, mem)
    print("Retired %s" % fmt(e))


def main(argv):
    if len(argv) >= 2 and argv[0] == "hook":
        return run_hook(argv[1])
    p = argparse.ArgumentParser(prog="nsit.py", description="never-say-it-twice project memory")
    p.add_argument("--project", help="project folder (default: the current project)")
    sub = p.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="remember a rule, decision or lesson")
    add.add_argument("--kind", choices=("rule", "decision", "lesson"), default="rule")
    add.add_argument("--text", required=True, help="the rule itself, one sentence")
    add.add_argument("--why", help="the reason behind it")
    add.add_argument("--who", help="who said it (default: git user.name)")
    add.add_argument("--source", choices=("user", "failure", "claude"), default="user")
    add.add_argument("--scope", action="append", help="path or glob it applies to (repeatable, or comma-separated)")
    add.add_argument("--until", help="when it ends: date:YYYY-MM-DD, merged:<branch>, exists:<path>, "
                                     "gone:<path>, or free text")
    add.add_argument("--block", help="action it forbids: Bash:<regex>, Edit:<glob> (any file write) or Read:<glob> (reads, and Grep/Glob searches inside it)")
    add.add_argument("--strict", action="store_true", help="block from the first time, not only after repeats")
    add.add_argument("--when", help="task it is for, as a regex matched against the user's messages, shell commands "
                                    "and paths touched, e.g. 'release|deploy': shown only then, not at session start")
    add.add_argument("--broken", action="store_true",
                     help="the rule was just broken (the user is correcting you): count that breach now")
    add.add_argument("--replaces", help="id of the entry this one updates")
    add.add_argument("--force", action="store_true", help="save even if a similar entry exists")
    ls = sub.add_parser("list", help="show what is remembered")
    ls.add_argument("--all", action="store_true", help="include ended, replaced and retired entries")
    rt = sub.add_parser("retire", help="end an entry that no longer applies")
    rt.add_argument("id")
    rt.add_argument("--reason")
    sub.add_parser("path", help="print where the memory file is")
    pr = sub.add_parser("prune", help="remove ended, replaced and retired entries (history stays in git)")
    pr.add_argument("--days", type=int, default=None,
                    help="only those that ended at least this many days ago (default: %d; 0 = all)" % 30)
    a = p.parse_args(argv)
    project = find_project(a.project)
    try:
        return run_cli(a, project)
    except ValueError as exc:  # includes invalid JSON
        sys.exit("never-say-it-twice: cannot read the memory file: %s" % exc)


def run_cli(a, project):
    if a.cmd == "add":
        cmd_add(a, project)
    elif a.cmd == "list":
        cmd_list(a, project)
    elif a.cmd == "retire":
        cmd_retire(a, project)
    elif a.cmd == "prune":
        cmd_prune(a, project)
    else:
        print(mem_path(project))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
