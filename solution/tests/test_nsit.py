"""Tests for solution/scripts/nsit.py.

Run from the repo root:   python3 -m unittest discover -s solution/tests -v

Isolation, so the tests never depend on or touch the machine they run on:
- Every test works in its own temporary folder, deleted afterwards. The session-state folder is moved
  there too.
- git is never run: nsit.git is replaced by FakeGit, and subprocess.run fails the test if anything
  still calls it. Only TestGit, which checks the wrapper itself, puts in its own stand-in.
- CLAUDE_PROJECT_DIR and NSIT_DEBUG are removed from the environment, and "today" is pinned to
  2026-12-04.
- Secret-shaped test values are put together at runtime, so this file itself never looks like it
  holds a secret (./check scans every file in the repo).
"""
import contextlib
import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import nsit  # noqa: E402

ORIGINAL_STATE_PATH = nsit.state_path   # kept before any test swaps it out

TODAY = datetime.date(2026, 12, 4)

# Secret-shaped values, assembled so that no line of this file matches a secret pattern.
FAKE = {
    "anthropic": "sk-" + "ant-" + "a1B2" * 6,
    "openai": "sk-" + "Q" * 24,
    "github": "ghp" + "_" + "A1b2C3" * 6,
    "github_pat": "github" + "_pat_" + "x" * 32,
    "npm": "npm" + "_" + "z" * 32,
    "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
    "slack": "xox" + "b-" + "1234567890-abc",
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "url": "postgres://admin" + ":" + "hunter2pw" + "@db.local/app",
    "bearer": "Bear" + "er " + "abcDEF123456ghiJKL7890",
    "assign": "API" + "_KEY=" + "abc123def456",
}
RANDOM_TOKEN = "Zq8xR2mK9vT4pL7wN3bY6cH1jF5gD0sA"   # 32 chars, mixed case and digits, no words


class FakeGit(object):
    """Stands in for nsit.git: answers from in-memory refs instead of running git."""

    def __init__(self):
        self.user = "Test User"
        self.refs = set()          # names that `rev-parse --verify` finds
        self.ancestors = set()     # (ref, target) pairs where ref is merged into target
        self.toplevel = None
        self.calls = []

    def __call__(self, project, *args):
        self.calls.append(args)
        if args[:2] == ("config", "user.name"):
            return (0, self.user) if self.user is not None else (1, "")
        if args[:1] == ("rev-parse",) and "--show-toplevel" in args:
            return (0, self.toplevel) if self.toplevel else (128, "")
        if args[:1] == ("rev-parse",) and "--verify" in args:
            return (0 if args[-1] in self.refs else 1), ""
        if args[:2] == ("merge-base", "--is-ancestor"):
            return (0 if (args[2], args[3]) in self.ancestors else 1), ""
        return 1, ""


def no_subprocess(*args, **kwargs):
    raise AssertionError("a test tried to run a real command: %r" % (args,))


class Base(unittest.TestCase):
    """A fresh project folder, fake git, pinned date and private session state for every test."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="nsit-test-")
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.project = os.path.join(self.root, "project")
        os.makedirs(self.project)
        self.state_dir = os.path.join(self.root, "state")
        os.makedirs(self.state_dir)

        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLAUDE_PROJECT_DIR", "NSIT_DEBUG"):
            os.environ.pop(name, None)

        self.git = FakeGit()
        self.patch(nsit, "git", self.git)
        self.patch(nsit.subprocess, "run", no_subprocess)
        self.patch(nsit, "today_date", lambda: TODAY)
        self.patch(nsit, "state_path", lambda sid: os.path.join(
            self.state_dir, re.sub(r"[^A-Za-z0-9_-]", "_", sid or "none") + ".json"))

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    # -- helpers ---------------------------------------------------------------------------------

    def write(self, rel, content=""):
        path = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        return path

    def mem_file(self):
        return os.path.join(self.project, ".claude", "nsit", "memory.json")

    def memory(self):
        with open(self.mem_file()) as f:
            return json.load(f)

    def entry(self, eid):
        return nsit.by_id(self.memory(), eid)

    def seed(self, *entries):
        """Write a memory file holding these entries (defaults filled in)."""
        full = []
        for i, e in enumerate(entries, 1):
            d = {"id": "r%d" % i, "kind": "rule", "text": "rule %d" % i, "why": "", "who": "Ann",
                 "when": "2026-12-01", "source": "user", "scope": [], "status": "active", "refs": []}
            d.update(e)
            full.append(d)
        nsit.save(self.project, {"version": 1, "next_id": len(full) + 1, "entries": full})

    def cli(self, *args):
        """Run the CLI; return (stdout, exit code or message)."""
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                nsit.main(["--project", self.project] + list(args))
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), code

    def hook(self, event, payload, cwd=True):
        """Run a hook as Claude Code would; return its parsed JSON output, or None if it printed nothing."""
        payload = dict(payload)
        payload.setdefault("session_id", "s1")
        if cwd:
            payload.setdefault("cwd", self.project)
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(nsit.run_hook(event), 0)
        self.last_stderr = err.getvalue()
        text = out.getvalue().strip()
        return json.loads(text)["hookSpecificOutput"] if text else None

    def context(self, event, payload):
        out = self.hook(event, payload)
        return (out or {}).get("additionalContext", "")

    def state(self, sid="s1"):
        with open(nsit.state_path(sid)) as f:
            return json.load(f)


# ================================================================================ small helpers

class TestGit(unittest.TestCase):
    """The git() wrapper itself, with subprocess.run replaced."""

    def test_returns_code_and_stripped_stdout(self):
        done = subprocess.CompletedProcess(["git"], 0, stdout="  main\n", stderr="")
        with mock.patch.object(nsit.subprocess, "run", return_value=done) as run:
            self.assertEqual(nsit.git("/p", "rev-parse", "HEAD"), (0, "main"))
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["git", "-C", "/p", "rev-parse", "HEAD"])
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["timeout"], 5)

    def test_passes_nonzero_exit_code_through(self):
        done = subprocess.CompletedProcess(["git"], 128, stdout="", stderr="fatal")
        with mock.patch.object(nsit.subprocess, "run", return_value=done):
            self.assertEqual(nsit.git("/p", "status"), (128, ""))

    def test_git_missing_or_hanging_is_a_failure_not_a_crash(self):
        for exc in (FileNotFoundError("git"), subprocess.TimeoutExpired("git", 5), OSError("boom")):
            with self.subTest(exc=type(exc).__name__), mock.patch.object(nsit.subprocess, "run", side_effect=exc):
                self.assertEqual(nsit.git("/p", "status"), (1, ""))


class TestDates(unittest.TestCase):
    def test_today_is_iso_format_of_today_date(self):
        with mock.patch.object(nsit, "today_date", lambda: datetime.date(2027, 1, 2)):
            self.assertEqual(nsit.today(), "2027-01-02")

    def test_today_date_is_a_date(self):
        self.assertIsInstance(nsit.today_date(), datetime.date)


class TestGitUser(Base):
    def test_uses_git_user_name(self):
        self.git.user = "Ann Example"
        self.assertEqual(nsit.git_user(self.project), "Ann Example")

    def test_falls_back_when_git_has_no_user(self):
        self.git.user = None
        self.assertEqual(nsit.git_user(self.project), "user")

    def test_falls_back_on_empty_name(self):
        self.git.user = ""
        self.assertEqual(nsit.git_user(self.project), "user")


class TestFindProject(Base):
    def setUp(self):
        super(TestFindProject, self).setUp()
        # A memory-file name no real folder can hold, so a file above the temp folder can't interfere.
        self.patch(nsit, "MEM_REL", os.path.join(".claude", "nsit-test-%s" % uuid.uuid4().hex, "memory.json"))

    def cwd(self, path):
        self.patch(nsit.os, "getcwd", lambda: path)

    def test_explicit_folder_wins_and_is_made_absolute(self):
        os.environ["CLAUDE_PROJECT_DIR"] = self.root
        self.cwd(self.root)
        self.assertEqual(nsit.find_project("project"), self.project)

    def test_claude_project_dir_is_used_when_it_exists(self):
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        self.cwd(self.root)
        self.assertEqual(nsit.find_project(), self.project)

    def test_claude_project_dir_is_ignored_when_missing(self):
        os.environ["CLAUDE_PROJECT_DIR"] = os.path.join(self.root, "does-not-exist")
        self.cwd(self.project)
        self.assertEqual(nsit.find_project(), self.project)

    def test_walks_up_to_the_folder_holding_the_memory_file(self):
        nsit.save(self.project, {"entries": []})
        deep = os.path.join(self.project, "a", "b")
        os.makedirs(deep)
        self.cwd(deep)
        self.git.toplevel = "/somewhere/else"
        self.assertEqual(nsit.find_project(), self.project)

    def test_uses_git_toplevel_when_there_is_no_memory_file(self):
        deep = os.path.join(self.project, "a")
        os.makedirs(deep)
        self.cwd(deep)
        self.git.toplevel = self.project
        self.assertEqual(nsit.find_project(), self.project)

    def test_falls_back_to_cwd_outside_git(self):
        self.cwd(self.root)
        self.assertEqual(nsit.find_project(), self.root)


class TestToRel(unittest.TestCase):
    P = "/work/proj"

    def test_cases(self):
        cases = [
            ("/work/proj/src/a.py", None, "src/a.py"),
            ("src/a.py", None, "src/a.py"),                       # relative to the project
            ("a.py", "/work/proj/src", "src/a.py"),               # relative to cwd
            ("/work/proj", None, "."),
            ("/work/proj/", None, "."),
            ("/work/proj/a/../b.py", None, "b.py"),               # normalised
            ("/work/other/a.py", None, None),                     # outside
            ("/work/proj2/a.py", None, None),                     # sibling with the same prefix
            ("..", None, None),
            ("a/../../x", None, None),                            # escapes through ..
            ("../proj/a.py", "/work/proj", "a.py"),               # leaves and comes back
            ("", None, None),
            (None, None, None),
        ]
        for path, cwd, want in cases:
            with self.subTest(path=path, cwd=cwd):
                self.assertEqual(nsit.to_rel(self.P, path, cwd), want)


class TestPathMatches(unittest.TestCase):
    def test_cases(self):
        cases = [
            # plain folder or file: itself and everything below
            ("src/legacy", "src/legacy", True),
            ("src/legacy/a.py", "src/legacy", True),
            ("src/legacy/a/b.py", "src/legacy/", True),
            ("src/legacy/a.py", "./src/legacy", True),
            ("src/legacyX/a.py", "src/legacy", False),            # no prefix match across names
            ("src", "src/legacy", False),                         # a parent is not inside
            ("README.md", "README.md", True),
            ("README.md.bak", "README.md", False),
            # globs
            ("src/legacy/a.py", "src/legacy/**", True),
            ("src/legacy/a/b/c.py", "src/legacy/**", True),
            ("src/legacy", "src/legacy/**", True),                # the folder itself
            ("src/legacyX/a.py", "src/legacy/**", False),
            ("src/app/a.py", "src/legacy/**", False),
            ("a/b.py", "a/**/b.py", True),                        # ** may be empty
            ("a/x/y/b.py", "a/**/b.py", True),
            ("test_x.py", "**/test_*.py", True),                  # ** may be empty at the start too
            ("pkg/test_x.py", "**/test_*.py", True),
            ("pkg/x_test.py", "**/test_*.py", False),
            ("a/b/c.py", "*.py", True),                           # like fnmatch: * also crosses /
            ("a/b/c.js", "*.py", False),
            ("src/a.py", "src/?.py", True),
            ("src/ab.py", "src/?.py", False),
            ("src/a.py", "src/[ab].py", True),
            ("src/c.py", "src/[ab].py", False),
            ("Src/a.py", "src/**", False),                        # case-sensitive
            ("src/a.py", "  src/**  ", True),                     # surrounding spaces ignored
        ]
        for rel, pattern, want in cases:
            with self.subTest(rel=rel, pattern=pattern):
                self.assertEqual(nsit.path_matches(rel, pattern), want)


class TestStaticPrefix(unittest.TestCase):
    def test_cases(self):
        cases = [
            ("src/legacy/**", "src/legacy"),
            ("src/legacy/**/*.py", "src/legacy"),
            ("src/*.py", "src"),
            ("**/*.py", ""),
            ("*.py", ""),
            ("src/[ab]/x.py", "src"),
            ("src/a?/x", "src"),
            ("./src/app/**", "src/app"),
            ("src/app/", "src/app"),
            ("src//app/**", "src/app"),
            ("/abs/path/**/*.py", "/abs/path"),                   # an absolute glob stays absolute
            ("/**/*.py", ""),
            ("plain/path", "plain/path"),
            ("", ""),
            ("  src/** ", "src"),
        ]
        for pattern, want in cases:
            with self.subTest(pattern=pattern):
                self.assertEqual(nsit.static_prefix(pattern), want)


# ================================================================================ secrets

class TestLooksRandom(unittest.TestCase):
    def test_random_tokens_are_random(self):
        for tok in (RANDOM_TOKEN, "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY", "q9W8e7R6t5Y4u3I2o1P0a9S8d7F6g5H4j3K2"):
            with self.subTest(tok=tok):
                self.assertTrue(nsit.looks_random(tok))

    def test_paths_and_identifiers_are_not(self):
        for tok in ("src/components/UserProfile2Card/index", "useAuthenticationProviderContext2",
                    "tests/integration/test_UserApi2Flow.py", "MyVeryLongComponentNameForTesting2",
                    "packages/web-app/src/pages/Checkout2Page", "XMLHttpRequestEventTargetHandler2",
                    "lib/DB/SQLQueryBuilder/v2/MySQLAdapter"):
            with self.subTest(tok=tok):
                self.assertFalse(nsit.looks_random(tok))

    def test_needs_upper_lower_and_digit(self):
        for tok in ("a" * 40, "A" * 40, "1" * 40, "abcdef0123456789" * 3,        # a git hash: lower + digits
                    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh", "ABC123DEF456GHI789JKL012MNO345PQ"):
            with self.subTest(tok=tok):
                self.assertFalse(nsit.looks_random(tok))


class TestEnvValues(Base):
    def test_reads_values_from_env_files(self):
        self.write(".env", "DB_PASS=s3cr3t-value\n")
        self.write(".env.local", "OTHER=another-Value-123\n")
        self.write(".envrc", "export TOKEN=envrc-token-999\n")
        self.assertEqual(nsit.env_values(self.project), {"s3cr3t-value", "another-Value-123", "envrc-token-999"})

    def test_skips_examples_comments_and_lines_without_equals(self):
        self.write(".env.example", "KEY=example-value-123\n")
        self.write(".env.sample", "KEY=sample-value-123\n")
        self.write(".env.template", "KEY=template-value-123\n")
        self.write(".env", "# KEY=commented-value-1\n  # X=also-commented-2\nNOEQUALS\n\n")
        self.assertEqual(nsit.env_values(self.project), set())

    def test_short_and_plain_word_values_are_ignored(self):
        self.write(".env", "A=abc\nB=production\nC=development\nD=true\nE=12345678\nF=abcdefghijklmnopq\n")
        # 12345678: 8 chars, not alphabetic -> kept. abcdefghijklmnopq: alphabetic but 17 chars -> kept.
        self.assertEqual(nsit.env_values(self.project), {"12345678", "abcdefghijklmnopq"})

    def test_quotes_inline_comments_and_equals_in_values(self):
        self.write(".env", 'A="quoted value 123"\n'
                           "B='single-quoted-456' # note\n"
                           "C=bare-value-789 # trailing comment\n"
                           "D=base64==padding==\n"
                           'E="has # hash 0000"\n')
        self.assertEqual(nsit.env_values(self.project),
                         {"quoted value 123", "single-quoted-456", "bare-value-789", "base64==padding==",
                          "has # hash 0000"})

    def test_looks_in_subfolders_but_not_vendored_or_too_deep_ones(self):
        self.write("api/.env", "A=nested-value-1\n")
        self.write("node_modules/pkg/.env", "B=vendored-value-2\n")
        self.write(".git/.env", "C=git-value-3\n")
        self.write(".venv/.env", "D=venv-value-4\n")
        self.write(".env/lib/.env", "E=venv-named-env-5\n")              # a virtualenv called .env
        self.write("a/b/c/d/e/.env", "F=too-deep-value-6\n")
        self.assertEqual(nsit.env_values(self.project), {"nested-value-1"})

    def test_unreadable_file_is_skipped(self):
        self.write(".env", "A=readable-value-1\n")
        path = self.write("sub/.env.prod", "B=hidden-value-2\n")
        real_open = open

        def fake_open(p, *a, **k):
            if p == path:
                raise PermissionError(p)
            return real_open(p, *a, **k)
        with mock.patch("builtins.open", fake_open):
            self.assertEqual(nsit.env_values(self.project), {"readable-value-1"})


class TestFindSecret(Base):
    def test_known_key_shapes_are_found(self):
        for name, value in FAKE.items():
            with self.subTest(kind=name):
                reason = nsit.find_secret("use %s for it" % value, self.project)
                self.assertIsNotNone(reason)
                self.assertNotIn(value, reason)

    def test_random_token_is_found(self):
        self.assertEqual(nsit.find_secret("the key is %s" % RANDOM_TOKEN, self.project),
                         "it holds a long random-looking string")

    def test_an_env_value_is_named_as_such_even_when_a_pattern_also_matches(self):
        # e2e step 9: "the demo token is demo-1234-abcd" also matches "token is X"; the .env answer is more useful.
        self.write(".env", "DEMO_TOKEN=demo-1234-abcd\n")
        self.assertEqual(nsit.find_secret("the demo token is demo-1234-abcd", self.project),
                         "it holds a value from one of the project's .env files")

    def test_env_value_is_found_without_being_repeated(self):
        self.write(".env", "PAYMENT_KEY=pay_live_1234abcd\n")
        reason = nsit.find_secret("prod uses pay_live_1234abcd", self.project)
        self.assertEqual(reason, "it holds a value from one of the project's .env files")
        self.assertNotIn("pay_live_1234abcd", reason)

    def test_ordinary_text_is_not_a_secret(self):
        self.write(".env", "PAYMENT_KEY=pay_live_1234abcd\n")
        for text in ("Never edit src/legacy until the redesign is merged",
                     "The API key is read from PAYMENT_KEY in .env",
                     "API_KEY=${API_KEY} is set by CI", "TOKEN=<your-token>", "PASSWORD: short",
                     "set the token: see the wiki", "the PASSWORD env var is needed", "commit 3f2a9c4e1b7d8a6f5e4d3c2b1a0f9e8d7c6b5a49",
                     "uuid 123e4567-e89b-12d3-a456-426614174000",
                     "see https://example.com/docs/setup", "src/components/UserProfile2Card/index.tsx",
                     "", None):
            with self.subTest(text=text):
                self.assertIsNone(nsit.find_secret(text, self.project))

    def test_config_style_assignments_are_refused_even_if_harmless(self):
        # KEY: value can't be told apart from a real YAML password, so it is refused on purpose:
        # a stored secret costs far more than asking Claude to rephrase.
        self.assertIsNotNone(nsit.find_secret("PASSWORD: required", self.project))


class TestRedact(Base):
    def test_redacts_every_kind_of_secret(self):
        self.write(".env", "PAYMENT_KEY=pay_live_1234abcd\n")
        values = list(FAKE.values()) + [RANDOM_TOKEN, "pay_live_1234abcd"]
        text = " | ".join(values)
        out = nsit.redact(text, self.project)
        for v in values:
            with self.subTest(value=v[:12]):
                self.assertNotIn(v, out)
        self.assertIn("[redacted]", out)

    def test_leaves_ordinary_text_alone(self):
        text = "pytest tests/unit -q failed: ModuleNotFoundError: No module named 'useAuthenticationProvider2'"
        self.assertEqual(nsit.redact(text, self.project), text)

    def test_empty(self):
        self.assertEqual(nsit.redact("", self.project), "")
        self.assertIsNone(nsit.redact(None, self.project))


class TestPathsAreNotSecrets(Base):
    """A long path with a timestamp or a hash in it is a path, not a key (found by the e2e run)."""

    PATHS = ("run /tmp/nsit-e2e-20261207T230917Z/project/hello.py",
             "cache at /var/cache/app/3f2a9c4e1b7d8a6f/Data.bin",
             "logs in build/output/2026-12-07T230917Z-run42/report.txt",
             "/home/dev/work/shop/RELEASE_20261207T230917Z/notes.md")

    def test_paths_with_timestamps_or_hashes_are_kept(self):
        for text in self.PATHS:
            with self.subTest(text=text):
                self.assertIsNone(nsit.find_secret(text, self.project))
                self.assertEqual(nsit.redact(text, self.project), text)

    def test_a_key_with_slashes_in_it_is_still_a_secret(self):
        # base64 keys contain "/": without clear folder names the token is judged whole
        for tok in (RANDOM_TOKEN[:12] + "/" + RANDOM_TOKEN[12:],
                    RANDOM_TOKEN[:8] + "/" + RANDOM_TOKEN[8:20] + "/" + RANDOM_TOKEN[20:],
                    "abc/" + RANDOM_TOKEN):
            with self.subTest(tok=tok[:12]):
                self.assertEqual(nsit.find_secret("key " + tok, self.project), "it holds a long random-looking string")
                self.assertNotIn(RANDOM_TOKEN[12:], nsit.redact("key " + tok, self.project))

    def test_a_key_inside_a_path_is_found_and_only_it_is_redacted(self):
        text = "/home/dev/%s/config" % RANDOM_TOKEN
        self.assertEqual(nsit.find_secret(text, self.project), "it holds a long random-looking string")
        self.assertEqual(nsit.redact(text, self.project), "/home/dev/[redacted]/config")

    def test_secrets_in_url_paths_are_found(self):
        # Found by code review: a token with folder words in it was judged only by 32+ char segments.
        webhook = "https://hooks.slack.com/services/T0ABCD123/B0XYZ7890/" + "aBcD3fGh" + "1jKlMn0pQrStUvWx"
        b64 = "Xy7Gh2Kl9Qw3" + "/route/" + "Er5Ty8Ui1" + "/data/" + "As6Df4Gh"
        for secret, value in ((webhook, "aBcD3fGh1jKlMn0pQrStUvWx"), (b64, "Er5Ty8Ui1")):
            with self.subTest(secret=secret[:20]):
                self.assertEqual(nsit.find_secret("Post alerts to " + secret, self.project),
                                 "it holds a long random-looking string")
                out = nsit.redact("curl -X POST " + secret, self.project)
                self.assertNotIn(value, out)
                self.assertIn("[redacted]", out)
        self.assertIn("https://hooks.slack.com/services/", nsit.redact(webhook, self.project))  # the path stays

    def test_more_paths_that_are_not_secrets(self):
        for text in ("/srv/data/uploads/123e4567-e89b-12d3-a456-426614174000/Avatar.png",
                     "/tmp/claude-1000/s/217997637816/scratchpad/demo/src",
                     "src/components/UserProfile2Card/index.tsx",
                     "see /home/dev/builds/2026-12-07T23:09:17.123Z/output/report"):
            with self.subTest(text=text):
                self.assertIsNone(nsit.find_secret(text, self.project))
                self.assertEqual(nsit.redact(text, self.project), text)

    def test_leftover(self):
        self.assertEqual(nsit.leftover("nsit-e2e-20261207T230917Z"), "e2e")
        self.assertEqual(nsit.leftover("123e4567-e89b-12d3-a456-426614174000"), "")
        self.assertEqual(nsit.leftover("3f2a9c4e1b7d8a6f"), "")
        self.assertEqual(nsit.leftover(RANDOM_TOKEN), RANDOM_TOKEN.replace("_", ""))   # nothing taken out

    def test_random_parts(self):
        self.assertEqual(nsit.random_parts(RANDOM_TOKEN), [RANDOM_TOKEN])
        self.assertEqual(nsit.random_parts("/tmp/nsit-e2e-20261207T230917Z/project"), [])
        self.assertEqual(nsit.random_parts("/home/" + RANDOM_TOKEN), [RANDOM_TOKEN])
        self.assertEqual(nsit.random_parts("/srv/" + RANDOM_TOKEN), ["/srv/" + RANDOM_TOKEN])  # unsure: whole
        self.assertEqual(nsit.random_parts("src/components/UserProfileCard"), [])


class TestSecretsInWordsAndFlags(Base):
    """Short secrets said in words or passed as command-line flags (found in the edge-case review)."""

    SECRETS = (("the staging password is hunter2", "hunter2"),
               ("db password: Sup3rS3cret!", "Sup3rS3cret!"),
               ("the api key is AbCd1234efgh", "AbCd1234efgh"),
               ("token: 9f8e7d6c5b4a", "9f8e7d6c5b4a"),
               ("mysql -u root -pSup3rS3cret shop", "Sup3rS3cret"),
               ("psql --password=Sup3r9 db", "Sup3r9"),
               ("sshpass -p hunter2 ssh box", "hunter2"),
               ("curl -u admin:Passw0rd123 http://localhost:9", "Passw0rd123"),
               ("Authorization: Basic " + "YWRtaW46" + "cGFzc3dvcmQ=", "cGFzc3dvcmQ="))

    def test_they_are_refused_and_redacted(self):
        for text, value in self.SECRETS:
            with self.subTest(text=text):
                self.assertEqual(nsit.find_secret(text, self.project), "it matches a key/token pattern")
                self.assertNotIn(value, nsit.redact(text, self.project))

    def test_add_refuses_them_in_any_field(self):
        self.assertIn("Not saved", str(self.cli("add", "--text", "Connect to staging", "--why",
                                                "the staging password is hunter2")[1]))
        self.assertFalse(os.path.exists(self.mem_file()))

    def test_prose_about_secrets_is_not_a_secret(self):
        for text in ("the password is required", "the password is rotated weekly", "the token is stored in Vault",
                     "the secret is in 1Password", "password: $DB_PASSWORD", "token: see the wiki",
                     "the access key is set per environment", "the password is in the vault, named DB_PASS",
                     "Use `mkdir -p build/out` first", "cp -pr assets dist", "git log -p --stat",
                     "Run `npm test -- --passWithNoTests`", "curl -u $USER http://x"):
            with self.subTest(text=text):
                self.assertIsNone(nsit.find_secret(text, self.project))

    def test_redaction_keeps_the_rest_of_the_command(self):
        self.assertEqual(nsit.redact("curl -u admin:Passw0rd123 http://x", self.project), "curl [redacted] http://x")


# ================================================================================ store

class TestStore(Base):
    def test_missing_file_gives_defaults_and_creates_nothing(self):
        self.assertEqual(nsit.load(self.project), {"version": 1, "next_id": 1, "entries": []})
        self.assertFalse(os.path.exists(os.path.join(self.project, ".claude")))

    def test_save_then_load_round_trips(self):
        data = {"version": 1, "next_id": 3, "entries": [{"id": "r1", "text": "Grüße — ünïcode"}]}
        nsit.save(self.project, data)
        self.assertEqual(nsit.load(self.project), data)
        with open(self.mem_file(), encoding="utf-8") as f:
            raw = f.read()
        self.assertIn("Grüße", raw)                              # stored readable, not \u-escaped
        self.assertTrue(raw.endswith("\n"))

    def test_save_leaves_no_temp_files(self):
        nsit.save(self.project, {"entries": []})
        nsit.save(self.project, {"entries": [{"id": "r1"}]})
        self.assertEqual(os.listdir(os.path.dirname(self.mem_file())), ["memory.json"])

    def test_load_fills_in_missing_keys(self):
        nsit.save(self.project, {"entries": [{"id": "r1"}]})
        data = nsit.load(self.project)
        self.assertEqual((data["version"], data["next_id"]), (1, 1))

    def test_broken_files_raise_value_error(self):
        for content in ("{oops", "[]", '"text"', '{"entries": {}}', ""):
            with self.subTest(content=content):
                self.write(".claude/nsit/memory.json", content)
                with self.assertRaises(ValueError):
                    nsit.load(self.project)

    def test_active_and_by_id(self):
        data = {"entries": [{"id": "r1", "status": "active"}, {"id": "r2", "status": "stale"},
                            {"id": "r3", "status": "expired"}, {"id": "r4", "status": "replaced"},
                            {"id": "r5", "status": "retired"}, {"id": "r6"}]}
        self.assertEqual([e["id"] for e in nsit.active(data)], ["r1", "r2", "r6"])
        self.assertEqual(nsit.by_id(data, "r4")["status"], "replaced")
        self.assertIsNone(nsit.by_id(data, "r99"))


class TestSessionState(Base):
    def test_state_path_lives_in_the_temp_folder_and_is_sanitised(self):
        # Base.setUp swapped nsit.state_path out; call the real one with the temp folder moved to ours.
        state_path = ORIGINAL_STATE_PATH
        with mock.patch.object(nsit.tempfile, "gettempdir", lambda: self.root):
            p = state_path("abc-123_X")
            self.assertEqual(p, os.path.join(self.root, "nsit-%s" % os.getuid(), "abc-123_X.json"))
            self.assertTrue(os.path.isdir(os.path.dirname(p)))
            evil = state_path("../../etc/passwd")
            self.assertEqual(os.path.dirname(evil), os.path.dirname(p))   # cannot leave the folder
            self.assertEqual(os.path.basename(state_path(None)), "none.json")
            self.assertEqual(os.path.basename(state_path("")), "none.json")

    def test_missing_or_broken_state_gives_defaults(self):
        self.assertEqual(nsit.load_state("new"), {"shown": [], "pending": {}, "failures": []})
        with open(nsit.state_path("bad"), "w") as f:
            f.write("{nope")
        self.assertEqual(nsit.load_state("bad"), {"shown": [], "pending": {}, "failures": []})

    def test_round_trip(self):
        nsit.save_state("s", {"shown": ["r1"], "pending": {"t": ["r2"]}, "failures": []})
        self.assertEqual(nsit.load_state("s")["shown"], ["r1"])





# ================================================================================ formatting

class TestFormatting(unittest.TestCase):
    def test_describe_until(self):
        cases = [({"type": "date", "value": "2026-12-31"}, "2026-12-31"),
                 ({"type": "merged", "value": "redesign"}, "branch redesign is merged"),
                 ({"type": "exists", "value": "src/new"}, "src/new exists"),
                 ({"type": "gone", "value": "src/old"}, "src/old is removed"),
                 ({"type": "manual", "value": "the launch is over"}, "the launch is over"),
                 ({}, "")]
        for until, want in cases:
            with self.subTest(until=until):
                self.assertEqual(nsit.describe_until(until), want)

    def test_fmt_minimal(self):
        self.assertEqual(nsit.fmt({"id": "r1", "text": "Do X"}), "[r1] Do X (?, ?)")

    def test_fmt_full(self):
        e = {"id": "r2", "text": "Leave it", "why": "redesign", "who": "Ann", "when": "2026-12-04",
             "scope": ["a/**", "b"], "until": {"type": "merged", "value": "redesign"},
             "block": {"tool": "Edit", "pattern": "a/**"}, "enforce": "warn", "violations": 1}
        self.assertEqual(nsit.fmt(e), "[r2] Leave it — why: redesign (Ann, 2026-12-04; applies to a/**, b; "
                                      "until branch redesign is merged; broken 1 time(s))")

    def test_fmt_block_states(self):
        base = {"id": "r1", "text": "t", "who": "A", "when": "d", "block": {"tool": "Bash", "pattern": "x"}}
        self.assertEqual(nsit.fmt(dict(base, enforce="warn", violations=0)), "[r1] t (A, d)")
        self.assertIn("; blocked)", nsit.fmt(dict(base, enforce="block", violations=5)))


# ================================================================================ expiry & staleness

class TestBranchMerged(Base):
    def test_unknown_branch(self):
        self.git.refs = {"main"}
        self.assertIsNone(nsit.branch_merged(self.project, "nope"))

    def test_merged_into_main(self):
        self.git.refs = {"main", "redesign"}
        self.git.ancestors = {("redesign", "main")}
        self.assertTrue(nsit.branch_merged(self.project, "redesign"))

    def test_merged_into_master_or_remote(self):
        for target in ("master", "origin/main", "origin/master"):
            with self.subTest(target=target):
                self.git.refs = {target, "redesign"}
                self.git.ancestors = {("redesign", target)}
                self.assertTrue(nsit.branch_merged(self.project, "redesign"))

    def test_not_merged(self):
        self.git.refs = {"main", "redesign"}
        self.assertFalse(nsit.branch_merged(self.project, "redesign"))

    def test_remote_only_branch(self):
        self.git.refs = {"main", "origin/redesign"}
        self.git.ancestors = {("origin/redesign", "main")}
        self.assertTrue(nsit.branch_merged(self.project, "redesign"))

    def test_main_is_not_merged_into_itself(self):
        self.git.refs = {"main"}
        self.git.ancestors = {("main", "main")}
        self.assertFalse(nsit.branch_merged(self.project, "main"))

    def test_missing_targets_are_skipped(self):
        self.git.refs = {"redesign"}
        self.assertFalse(nsit.branch_merged(self.project, "redesign"))
        self.assertFalse([c for c in self.git.calls if c[:1] == ("merge-base",)])


class TestCheckUntil(Base):
    def check(self, until):
        return nsit.check_until(self.project, {"until": until} if until is not None else {})

    def test_dates(self):
        self.assertIsNone(self.check({"type": "date", "value": "2026-12-05"}))
        self.assertEqual(self.check({"type": "date", "value": "2026-12-04"}), "the date 2026-12-04 has come")
        self.assertEqual(self.check({"type": "date", "value": "2020-01-01"}), "the date 2020-01-01 has come")
        self.assertIsNone(self.check({"type": "date", "value": "next friday"}))

    def test_exists_and_gone(self):
        self.assertIsNone(self.check({"type": "exists", "value": "src/new"}))
        self.assertEqual(self.check({"type": "gone", "value": "src/old"}), "src/old is gone")
        self.write("src/new/x.py")
        self.write("src/old/x.py")
        self.assertEqual(self.check({"type": "exists", "value": "src/new"}), "src/new now exists")
        self.assertIsNone(self.check({"type": "gone", "value": "src/old"}))

    def test_merged_only_counts_after_it_was_seen_unmerged(self):
        self.git.refs = {"main", "redesign"}
        self.git.ancestors = {("redesign", "main")}        # a brand-new branch looks merged
        e = {"until": {"type": "merged", "value": "redesign"}}
        self.assertIsNone(nsit.check_until(self.project, e))
        self.git.ancestors = set()                          # work lands on the branch
        self.assertIsNone(nsit.check_until(self.project, e))
        self.assertTrue(e["until"]["seen_unmerged"])
        self.git.ancestors = {("redesign", "main")}         # and it is merged
        self.assertEqual(nsit.check_until(self.project, e), "branch redesign was merged")

    def test_missing_branch_does_not_end_the_rule(self):
        self.assertIsNone(self.check({"type": "merged", "value": "ghost", "seen_unmerged": True}))

    def test_manual_and_none(self):
        self.assertIsNone(self.check({"type": "manual", "value": "when the launch is over"}))
        self.assertIsNone(self.check(None))
        self.assertIsNone(nsit.check_until(self.project, {"until": None}))


class TestExistingRefs(Base):
    def test_finds_paths_that_exist(self):
        self.write("scripts/build.sh")
        self.write("package.json")
        self.write("src/app/main.py")
        refs = nsit.existing_refs(self.project, "Run `scripts/build.sh` and check package.json, "
                                                "src/app/main.py.", [])
        self.assertEqual(refs, ["scripts/build.sh", "package.json", "src/app/main.py"])

    def test_ignores_missing_paths_urls_and_outside_paths(self):
        self.write("docs/a.md")
        text = ("e.g. see src/missing.py, https://example.com/docs/a.md, `/etc/hosts`, `..`, `.`, "
                "v1.2 and `%s`" % os.path.join(self.root, "state"))
        self.assertEqual(nsit.existing_refs(self.project, text, []), [])

    def test_absolute_paths_inside_the_project_are_stored_relative(self):
        self.write("src/a.py")
        refs = nsit.existing_refs(self.project, "edit `%s`" % os.path.join(self.project, "src/a.py"), [])
        self.assertEqual(refs, ["src/a.py"])

    def test_scope_bases_and_no_duplicates(self):
        self.write("src/legacy/x.py")
        refs = nsit.existing_refs(self.project, "Leave `src/legacy` alone",
                                  ["src/legacy/**", "**/*.py", "src/legacy", "../outside/**", "src/new/**"])
        self.assertEqual(refs, ["src/legacy"])

    def test_empty(self):
        self.assertEqual(nsit.existing_refs(self.project, "", None), [])
        self.assertEqual(nsit.existing_refs(self.project, None, []), [])


class TestStaleReason(Base):
    def test_missing_ref(self):
        self.write("a.py")
        e = {"refs": ["a.py", "b/c.py"]}
        self.assertEqual(nsit.stale_reason(self.project, e), "it mentions b/c.py, which no longer exists")

    def test_all_present(self):
        self.write("a.py")
        self.assertIsNone(nsit.stale_reason(self.project, {"refs": ["a.py"]}))
        self.assertIsNone(nsit.stale_reason(self.project, {}))

    def test_branch_gone_after_it_was_seen(self):
        e = {"until": {"type": "merged", "value": "redesign", "seen_unmerged": True}}
        self.assertEqual(nsit.stale_reason(self.project, e), "branch redesign no longer exists — was it merged?")

    def test_branch_never_seen_is_not_stale(self):
        e = {"until": {"type": "merged", "value": "redesign"}}
        self.assertIsNone(nsit.stale_reason(self.project, e))


# ================================================================================ hook plumbing

class TestEmit(unittest.TestCase):
    def run_emit(self, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nsit.emit(*args, **kwargs)
        return out.getvalue()

    def test_nothing_to_say_prints_nothing(self):
        self.assertEqual(self.run_emit("PreToolUse"), "")
        self.assertEqual(self.run_emit("PreToolUse", "", None), "")

    def test_context(self):
        self.assertEqual(json.loads(self.run_emit("SessionStart", "hi")),
                         {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "hi"}})

    def test_deny(self):
        out = json.loads(self.run_emit("PreToolUse", deny="no"))["hookSpecificOutput"]
        self.assertEqual(out, {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                               "permissionDecisionReason": "no"})

    def test_deny_and_context(self):
        out = json.loads(self.run_emit("PreToolUse", "ctx", deny="no"))["hookSpecificOutput"]
        self.assertEqual((out["permissionDecision"], out["additionalContext"]), ("deny", "ctx"))


class TestRunHook(Base):
    def run_raw(self, event, stdin):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = nsit.run_hook(event)
        return code, out.getvalue(), err.getvalue()

    def test_bad_input_never_breaks_the_session(self):
        code, out, err = self.run_raw("session-start", "{not json")
        self.assertEqual((code, out), (0, ""))
        self.assertIn("never-say-it-twice hook session-start skipped", err)

    def test_unknown_event(self):
        code, out, err = self.run_raw("no-such-event", "{}")
        self.assertEqual((code, out), (0, ""))
        self.assertIn("skipped", err)

    def test_broken_memory_file_is_skipped(self):
        self.write(".claude/nsit/memory.json", "{oops")
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        code, out, err = self.run_raw("pre-tool", json.dumps({"tool_name": "Read", "tool_input": {}}))
        self.assertEqual((code, out), (0, ""))
        with open(self.mem_file()) as f:
            self.assertEqual(f.read(), "{oops")                  # left exactly as it was

    def test_debug_mode_raises(self):
        os.environ["NSIT_DEBUG"] = "1"
        with mock.patch.object(sys, "stdin", io.StringIO("{bad")), self.assertRaises(ValueError):
            nsit.run_hook("session-start")

    def test_project_comes_from_env_then_cwd(self):
        seen = []
        self.patch(nsit, "HOOKS", {"x": lambda data, project: seen.append(project)})
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        self.run_raw("x", json.dumps({"cwd": self.root}))
        del os.environ["CLAUDE_PROJECT_DIR"]
        self.run_raw("x", json.dumps({"cwd": self.root}))
        self.assertEqual(seen, [self.project, self.root])


# ================================================================================ SessionStart

class TestSessionStart(Base):
    def start(self, source="startup", sid="s1"):
        return self.context("session-start", {"source": source, "session_id": sid})

    def test_without_memory_it_only_explains_how_to_record(self):
        ctx = self.start()
        self.assertIn("Project memory", ctx)
        self.assertIn("remember", ctx)
        self.assertIn(nsit.CLI, ctx)
        self.assertNotIn("Rules and decisions", ctx)
        self.assertFalse(os.path.exists(self.mem_file()))       # nothing created

    def test_lists_global_rules_and_lessons_but_only_counts_scoped_ones(self):
        self.seed({"text": "Use pytest", "why": "team standard"},
                  {"kind": "lesson", "text": "Run make setup first"},
                  {"text": "Leave legacy alone", "scope": ["src/legacy/**"]},
                  {"kind": "decision", "text": "Postgres over MySQL"})
        ctx = self.start()
        self.assertIn("[r1] Use pytest — why: team standard", ctx)
        self.assertIn("[r4] Postgres over MySQL", ctx)
        lessons = ctx.split("Lessons learned")[1]
        self.assertIn("[r2] Run make setup first", lessons)
        self.assertNotIn("Leave legacy alone", ctx)
        self.assertIn("1 more rule(s) apply only to specific paths", ctx)

    def test_ended_replaced_and_retired_entries_are_not_shown(self):
        self.seed({"text": "old one", "status": "replaced"}, {"text": "gone one", "status": "retired"},
                  {"text": "done one", "status": "expired"})
        ctx = self.start()
        for text in ("old one", "gone one", "done one"):
            self.assertNotIn(text, ctx)

    def test_expired_rules_are_announced_once_and_saved(self):
        self.seed({"text": "No deploys this week", "until": {"type": "date", "value": "2026-12-04"}},
                  {"text": "Keep this", "until": {"type": "date", "value": "2026-12-05"}})
        ctx = self.start()
        self.assertIn("ended since the last session", ctx)
        self.assertIn("[r1] No deploys this week — the date 2026-12-04 has come", ctx)
        self.assertIn("[r2] Keep this", ctx.split("ended since")[0])
        e = self.entry("r1")
        self.assertEqual((e["status"], e["ended"], e["ended_reason"]),
                         ("expired", "2026-12-04", "the date 2026-12-04 has come"))
        self.assertNotIn("No deploys", self.start())            # not repeated next session

    def test_stale_rules_are_flagged_and_recover_when_the_path_returns(self):
        self.seed({"text": "Run `scripts/build.sh`", "refs": ["scripts/build.sh"]})
        ctx = self.start()
        self.assertIn("may be stale", ctx)
        self.assertIn("scripts/build.sh, which no longer exists", ctx)
        self.assertNotIn("Run `scripts/build.sh`", ctx.split("may be stale")[0])
        self.assertEqual(self.entry("r1")["status"], "stale")
        self.assertIn("may be stale", self.start())             # repeated until someone acts
        self.write("scripts/build.sh")
        ctx = self.start()
        self.assertNotIn("may be stale", ctx)
        e = self.entry("r1")
        self.assertEqual(e["status"], "active")
        self.assertNotIn("stale_reason", e)

    def test_a_stale_rule_can_still_expire(self):
        self.seed({"text": "x", "status": "stale", "refs": ["gone.py"],
                   "until": {"type": "date", "value": "2026-01-01"}})
        self.assertIn("ended since", self.start())
        self.assertEqual(self.entry("r1")["status"], "expired")

    def test_branch_merge_tracking_is_saved_between_sessions(self):
        self.seed({"text": "Leave legacy", "until": {"type": "merged", "value": "redesign"}})
        self.git.refs = {"main", "redesign"}
        self.start()                                             # unmerged now: must be remembered
        self.assertTrue(self.entry("r1")["until"].get("seen_unmerged"))
        self.git.ancestors = {("redesign", "main")}
        self.assertIn("branch redesign was merged", self.start())
        self.assertEqual(self.entry("r1")["status"], "expired")

    def test_unchanged_memory_is_not_rewritten(self):
        self.seed({"text": "Use pytest"})
        before = os.stat(self.mem_file()).st_mtime_ns
        with mock.patch.object(nsit, "save") as save:
            self.start()
        save.assert_not_called()
        self.assertEqual(os.stat(self.mem_file()).st_mtime_ns, before)

    def test_clear_and_compact_reset_shown_reminders_but_startup_and_resume_do_not(self):
        for source, reset in (("startup", False), ("resume", False), ("clear", True), ("compact", True)):
            with self.subTest(source=source):
                nsit.save_state("s1", {"shown": ["r1"], "pending": {}, "failures": []})
                self.start(source)
                self.assertEqual(self.state()["shown"], [] if reset else ["r1"])


# ================================================================================ UserPromptSubmit

class TestPrompt(Base):
    def test_decision_language_gets_a_nudge(self):
        for prompt in ("Always run the linter", "never use print", "don't touch the CSS", "dont do that",
                       "Do not edit migrations", "From now on use tabs", "going forward we use uv",
                       "freeze deploys until friday", "we decided to drop py2", "We agreed on REST",
                       "let's use pnpm", "lets stick with jest", "make sure tests pass", "remember this",
                       "I prefer small commits", "use ruff instead of flake8", "because CI is slow",
                       "leave the billing page alone", "stop using moment.js", "no more globals"):
            with self.subTest(prompt=prompt):
                ctx = self.context("prompt", {"prompt": prompt})
                self.assertIn("remember", ctx)
                self.assertIn("who: Test User, when: 2026-12-04", ctx)

    def test_other_prompts_are_left_alone(self):
        for prompt in ("rename foo to bar", "what does this function do?", "fix the hallways bug",
                       "Fix the failing test", "", "   "):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.hook("prompt", {"prompt": prompt}))

    def test_slash_commands_and_missing_prompt_are_skipped(self):
        self.assertIsNone(self.hook("prompt", {"prompt": "/review never mind"}))
        self.assertIsNone(self.hook("prompt", {"prompt": "  /help always"}))
        self.assertIsNone(self.hook("prompt", {}))


# ================================================================================ tool matching

class TestToolPaths(Base):
    def paths(self, tool, tool_input, cwd=None):
        return nsit.tool_paths({"tool_name": tool, "tool_input": tool_input, "cwd": cwd or self.project},
                               self.project)

    def test_file_tools(self):
        p = os.path.join(self.project, "src/a.py")
        for tool in ("Read", "Edit", "Write", "MultiEdit"):
            with self.subTest(tool=tool):
                self.assertEqual(self.paths(tool, {"file_path": p}), ["src/a.py"])
        self.assertEqual(self.paths("NotebookEdit", {"notebook_path": "nb/x.ipynb"}), ["nb/x.ipynb"])

    def test_file_outside_project_or_missing(self):
        self.assertEqual(self.paths("Read", {"file_path": "/etc/hosts"}), [])
        self.assertEqual(self.paths("Read", {}), [])
        self.assertEqual(self.paths("WebFetch", {"url": "https://x"}), [])
        self.assertEqual(nsit.tool_paths({"tool_name": "Read"}, self.project), [])

    def test_bash_picks_out_paths(self):
        self.write("Makefile")
        cmd = 'rm -rf src/legacy/old.py --out=build/x "docs/a b.md" Makefile -v . /etc/passwd ../elsewhere'
        self.assertEqual(self.paths("Bash", {"command": cmd}),
                         ["src/legacy/old.py", "build/x", "docs/a b.md", "Makefile"])

    def test_bash_paths_relative_to_cwd(self):
        sub = os.path.join(self.project, "pkg")
        self.assertEqual(self.paths("Bash", {"command": "cat lib/x.py"}, cwd=sub), ["pkg/lib/x.py"])

    def test_bash_unbalanced_quotes_fall_back_to_whitespace_split(self):
        self.assertEqual(self.paths("Bash", {"command": "echo 'oops src/a.py"}), ["src/a.py"])

    def test_bash_without_paths_and_duplicates(self):
        self.assertEqual(self.paths("Bash", {"command": "ls -la"}), [])
        self.assertEqual(self.paths("Bash", {"command": "cat a/b a/b"}), ["a/b"])
        self.assertEqual(self.paths("Bash", {}), [])

    def test_grep(self):
        self.assertEqual(self.paths("Grep", {"pattern": "def", "path": os.path.join(self.project, "src/app")}),
                         ["src/app"])
        self.assertEqual(self.paths("Grep", {"pattern": "def", "path": "src/app"}), ["src/app"])
        self.assertEqual(self.paths("Grep", {"pattern": "def", "glob": "src/app/**/*.py"}), ["src/app"])
        self.assertEqual(self.paths("Grep", {"pattern": "def", "path": "src", "glob": "app/*.py"}), ["src/app"])
        self.assertEqual(self.paths("Grep", {"pattern": "def", "glob": "*.py"}), [])      # whole project
        self.assertEqual(self.paths("Grep", {"pattern": "src/app/x"}), [])                # pattern is a regex
        self.assertEqual(self.paths("Grep", {"pattern": "x", "path": "/etc"}), [])

    def test_glob(self):
        self.assertEqual(self.paths("Glob", {"pattern": "src/app/**/*.py"}), ["src/app"])
        self.assertEqual(self.paths("Glob", {"pattern": "*.py", "path": "src/legacy"}), ["src/legacy"])
        self.assertEqual(self.paths("Glob", {"pattern": "**/*.py"}), [])
        self.assertEqual(self.paths("Glob", {"pattern": os.path.join(self.project, "src/app/*.py")}), ["src/app"])
        self.assertEqual(self.paths("Glob", {"pattern": "/etc/*.conf"}), [])

    def test_search_from_a_subfolder(self):
        self.assertEqual(self.paths("Glob", {"pattern": "*.py"}, cwd=os.path.join(self.project, "src")), ["src"])


class TestBlockMatches(unittest.TestCase):
    def test_cases(self):
        bash = {"tool": "Bash", "pattern": r"git push.*--force"}
        edit = {"tool": "Edit", "pattern": "src/legacy/**"}
        read = {"tool": "Read", "pattern": "secrets/**"}
        cases = [
            (bash, "Bash", "git push origin main --force", [], True),
            (bash, "Bash", "git push origin main", [], False),
            (bash, "Edit", "", ["src/a.py"], False),
            ({"tool": "Bash", "pattern": "rm -rf ("}, "Bash", "rm -rf (", [], True),     # bad regex: plain text
            ({"tool": "Bash", "pattern": "rm -rf ("}, "Bash", "rm -rf x", [], False),
            (edit, "Edit", "", ["src/legacy/a.py"], True),
            (edit, "Write", "", ["src/legacy/new.py"], True),
            (edit, "MultiEdit", "", ["src/legacy/a.py"], True),
            (edit, "NotebookEdit", "", ["src/legacy/n.ipynb"], True),
            (edit, "Edit", "", ["src/app/a.py"], False),
            (edit, "Read", "", ["src/legacy/a.py"], False),       # reading a write-protected area is fine
            (edit, "Bash", "rm src/legacy/a.py", ["src/legacy/a.py"], False),
            (edit, "Edit", "", [], False),
            ({"tool": "Write", "pattern": "x/**"}, "Edit", "", ["x/a"], True),   # hand-written tool names
            (read, "Read", "", ["secrets/a.txt"], True),
            (read, "Grep", "", ["secrets"], True),
            (read, "Glob", "", ["secrets/sub"], True),
            (read, "Edit", "", ["secrets/a.txt"], False),
            (read, "Read", "", ["other/a.txt", "secrets/b"], True),             # any path counts
        ]
        for block, tool, cmd, rels, want in cases:
            with self.subTest(block=block, tool=tool, cmd=cmd, rels=rels):
                self.assertEqual(nsit.block_matches(block, tool, cmd, rels), want)


class TestSimilarCmd(unittest.TestCase):
    def test_cases(self):
        cases = [
            ("pytest tests", "pytest test/ -q", True),            # same program, close arguments
            ("npm test", "npm test -- --watch=false", True),      # same first two words
            ("make", "make test", True),                          # bare program, then with a target
            ("make test", "make", True),
            ("pytest tests", "uv run pytest tests", True),        # wrapped in a runner
            ("npm test", "cd web && npm test", True),             # run from another folder
            ("pytest tests", "pytest tests", False),              # the same command is not a fix
            ("git push", "git status", False),                    # same program, different job
            ("git push origin main", "git log --oneline", False),
            ("ls", "cargo build --release", False),
            ("npm test", "yarn test", False),                     # different program, not a wrapper
            ("", "ls", False),
            ("ls", "   ", False),
        ]
        for a, b, want in cases:
            with self.subTest(a=a, b=b):
                self.assertEqual(nsit.similar_cmd(a, b), want)


# ================================================================================ PreToolUse

class TestPreTool(Base):
    def pre(self, tool, tool_input, sid="s1", tid="t1"):
        return self.hook("pre-tool", {"tool_name": tool, "tool_input": tool_input, "session_id": sid,
                                      "tool_use_id": tid})

    def read(self, rel, **kw):
        return self.pre("Read", {"file_path": os.path.join(self.project, rel)}, **kw)

    def edit(self, rel, **kw):
        return self.pre("Edit", {"file_path": os.path.join(self.project, rel)}, **kw)

    def test_no_memory_means_no_output_and_no_state(self):
        self.assertIsNone(self.read("src/a.py"))
        self.assertEqual(os.listdir(self.state_dir), [])

    def test_scoped_rule_shown_once_per_session_and_only_in_scope(self):
        self.seed({"text": "Legacy is frozen", "scope": ["src/legacy/**"]})
        self.assertIsNone(self.read("src/app/a.py"))
        out = self.read("src/legacy/a.py")
        self.assertIn("Project rule for these files: [r1] Legacy is frozen", out["additionalContext"])
        self.assertNotIn("permissionDecision", out)
        self.assertIsNone(self.read("src/legacy/b.py"))                     # once per session
        self.assertIsNotNone(self.read("src/legacy/b.py", sid="s2"))        # new session, shown again
        self.assertIsNotNone(self.pre("Bash", {"command": "cat src/legacy/c.py"}, sid="s3"))
        self.assertIsNotNone(self.pre("Grep", {"pattern": "x", "path": "src/legacy"}, sid="s4"))

    def test_global_and_non_active_rules_are_not_injected(self):
        self.seed({"text": "global"},
                  {"text": "stale", "scope": ["src/**"], "status": "stale"},
                  {"text": "old", "scope": ["src/**"], "status": "replaced"},
                  {"text": "stale block", "status": "stale", "block": {"tool": "Edit", "pattern": "src/**"},
                   "violations": 9, "enforce": "block"})
        self.assertIsNone(self.edit("src/a.py"))

    def test_breaking_a_rule_warns_then_blocks(self):
        self.seed({"text": "Leave legacy alone", "why": "redesign", "scope": ["src/legacy/**"],
                   "block": {"tool": "Edit", "pattern": "src/legacy/**"}, "enforce": "warn", "violations": 0})
        # First breach: a warning (instead of the plain scope reminder), counted after the tool ran.
        out = self.edit("src/legacy/a.py", tid="e1")
        self.assertIn("breaks a project rule", out["additionalContext"])
        self.assertIn("broken 1 time(s); after 1 more, further attempts will be blocked", out["additionalContext"])
        self.assertNotIn("permissionDecision", out)
        self.assertEqual(self.state()["pending"], {"e1": ["r1"]})
        self.hook("post-tool", {"tool_name": "Edit", "tool_use_id": "e1"})
        self.assertEqual(self.entry("r1")["violations"], 1)
        # Second breach: warned again, and the rule switches to blocking.
        out = self.edit("src/legacy/a.py", tid="e2")
        self.assertIn("broken 2 time(s); the next attempt will be blocked", out["additionalContext"])
        self.assertNotIn("permissionDecision", out)                           # the 2nd breach still goes ahead
        note = self.context("post-tool", {"tool_name": "Edit", "tool_use_id": "e2"})
        self.assertIn("from now on this action is blocked", note)
        e = self.entry("r1")
        self.assertEqual((e["violations"], e["enforce"], e["last_violation"]), (2, "block", "2026-12-04"))
        # Third try: denied, in this and any later session.
        for sid in ("s1", "s9"):
            out = self.edit("src/legacy/a.py", sid=sid, tid="e3")
            self.assertEqual(out["permissionDecision"], "deny")
            self.assertIn("Leave legacy alone — why: redesign", out["permissionDecisionReason"])
            self.assertIn("retire ID", out["permissionDecisionReason"])
        self.assertEqual(self.entry("r1")["blocked"], 2)
        self.assertIsNone(self.edit("src/app/a.py"))                         # elsewhere: no effect

    def test_violation_count_alone_also_blocks(self):
        self.seed({"text": "x", "block": {"tool": "Edit", "pattern": "a/**"}, "enforce": "warn", "violations": 2})
        self.assertEqual(self.edit("a/b.py")["permissionDecision"], "deny")

    def test_strict_rule_blocks_the_first_time(self):
        self.seed({"text": "No force push", "block": {"tool": "Bash", "pattern": r"push .*--force"},
                   "enforce": "block", "violations": 0})
        out = self.pre("Bash", {"command": "git push origin main --force"})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIsNone(self.pre("Bash", {"command": "git push origin main"}))

    def test_several_rules_at_once(self):
        self.seed({"text": "A", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "block"},
                  {"text": "B", "block": {"tool": "Edit", "pattern": "x/y/**"}, "enforce": "block"},
                  {"text": "C", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "warn"})
        out = self.edit("x/y/z.py")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("[r1] A", out["permissionDecisionReason"])
        self.assertIn("[r2] B", out["permissionDecisionReason"])

    def test_reading_an_edit_blocked_area_shows_the_rule_instead(self):
        self.seed({"text": "Hands off", "scope": ["src/legacy/**"],
                   "block": {"tool": "Edit", "pattern": "src/legacy/**"}, "enforce": "block"})
        out = self.read("src/legacy/a.py")
        self.assertNotIn("permissionDecision", out)
        self.assertIn("Project rule for these files: [r1] Hands off", out["additionalContext"])

    def test_read_block_covers_searches(self):
        self.seed({"text": "Do not look in secrets", "block": {"tool": "Read", "pattern": "secrets/**"},
                   "enforce": "block"})
        self.assertEqual(self.pre("Grep", {"pattern": "x", "path": "secrets"})["permissionDecision"], "deny")
        self.assertEqual(self.pre("Glob", {"pattern": "secrets/**"})["permissionDecision"], "deny")
        self.assertIsNone(self.pre("Grep", {"pattern": "x"}))                # whole-project search

    def test_the_plugins_own_command_is_never_blocked(self):
        self.seed({"text": "No force push", "block": {"tool": "Bash", "pattern": "--force"}, "enforce": "block"})
        self.assertIsNone(self.pre("Bash", {"command": '%s add --text "x" --block "Bash:--force"' % nsit.CLI}))
        self.assertIsNone(self.pre("Bash", {"command": 'python3 nsit.py add --force --text "x"'}))


class TestDenyWording(Base):
    """The deny reason says why: enforced from the start, or broken too often (found by the e2e run)."""

    def edit(self):
        return self.hook("pre-tool", {"tool_name": "Edit", "tool_use_id": "t1",
                                      "tool_input": {"file_path": os.path.join(self.project, "x/a.py")}})

    def test_strict_rule_never_broken_is_not_called_broken(self):
        self.seed({"text": "Hands off x", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "block",
                   "violations": 0})
        reason = self.edit()["permissionDecisionReason"]
        self.assertTrue(reason.startswith("Blocked by a project rule: [r1] Hands off x"))
        self.assertIn("enforced from the first try", reason)
        self.assertNotIn("kept being broken", reason)
        self.assertNotIn("broken", reason.split("retire")[0].replace("Blocked by", ""))

    def test_escalated_rule_says_how_often_it_was_broken(self):
        self.seed({"text": "Hands off x", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "block",
                   "violations": 3})
        reason = self.edit()["permissionDecisionReason"]
        self.assertIn("broken 3 time(s) after warnings, so it is now enforced", reason)
        self.assertNotIn("first try", reason)

    def test_hand_set_block_after_a_breach_is_not_called_first_try(self):
        # Found by code review: wording keyed on violations >= BLOCK_AFTER, not on any breach at all.
        self.seed({"text": "Hands off x", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "block",
                   "violations": 1})
        reason = self.edit()["permissionDecisionReason"]
        self.assertIn("broken 1 time(s) after warnings, so it is now enforced", reason)
        self.assertNotIn("first try", reason)

    def test_warn_rule_reaching_the_limit_is_escalated_wording(self):
        self.seed({"text": "Hands off x", "block": {"tool": "Edit", "pattern": "x/**"}, "enforce": "warn",
                   "violations": nsit.BLOCK_AFTER})
        self.assertIn("broken %d time(s) after warnings" % nsit.BLOCK_AFTER,
                      self.edit()["permissionDecisionReason"])


# ================================================================================ PostToolUse / failures

class TestPostTool(Base):
    def post(self, tool, tool_input=None, tid="t1", sid="s1"):
        return self.context("post-tool", {"tool_name": tool, "tool_input": tool_input or {},
                                          "tool_use_id": tid, "session_id": sid})

    def fail(self, cmd, error="Exit code 1\nboom", sid="s1", **extra):
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "error": error, "session_id": sid}
        payload.update(extra)
        return self.context("post-failure", payload)

    def test_nothing_pending_does_nothing(self):
        self.seed({"text": "x"})
        self.assertEqual(self.post("Edit"), "")
        self.assertEqual(self.entry("r1").get("violations"), None)

    def test_pending_entry_that_vanished_is_ignored(self):
        self.seed({"text": "x"})
        nsit.save_state("s1", {"shown": [], "pending": {"t1": ["r42"]}, "failures": []})
        self.assertEqual(self.post("Edit"), "")
        self.assertEqual(self.state()["pending"], {})

    def test_pending_without_memory_file_is_dropped(self):
        nsit.save_state("s1", {"shown": [], "pending": {"t1": ["r1"]}, "failures": []})
        self.assertEqual(self.post("Edit"), "")
        self.assertEqual(self.state()["pending"], {})
        self.assertFalse(os.path.exists(self.mem_file()))

    def test_failure_is_remembered_redacted_and_nudged(self):
        secret = FAKE["github"]
        ctx = self.fail("curl -H 'Authorization: token %s' https://api" % secret,
                        error="Exit code 22\n  curl: (22)   401 for %s  " % secret)
        self.assertIn("record a lesson", ctx)
        failure = self.state()["failures"][0]
        self.assertNotIn(secret, json.dumps(failure))
        self.assertEqual(failure["err"], "Exit code 22 curl: (22) 401 for [redacted]")

    def test_failure_text_is_truncated_and_only_ten_are_kept(self):
        for i in range(12):
            self.fail("cmd%d %s" % (i, "x" * 300), error="e" * 500)
        failures = self.state()["failures"]
        self.assertEqual(len(failures), 10)
        self.assertTrue(failures[0]["cmd"].startswith("cmd2 "))
        self.assertEqual((len(failures[0]["cmd"]), len(failures[0]["err"])), (200, 240))

    def test_failures_that_teach_nothing_are_skipped(self):
        self.assertEqual(self.context("post-failure", {"tool_name": "Edit", "error": "old_string not found"}), "")
        self.assertEqual(self.fail("sleep 100", is_interrupt=True), "")
        self.assertEqual(self.fail('python3 "/x/nsit.py" add --text ""'), "")
        self.assertEqual(self.context("post-failure", {"tool_name": "Bash", "tool_input": {}}), "")
        self.assertFalse(os.listdir(self.state_dir))

    def test_a_fix_after_a_failure_suggests_a_lesson_once(self):
        self.fail("pytest tests", error="Exit code 4\nERROR: file or directory not found: tests")
        ctx = self.post("Bash", {"command": "pytest test/ -q"})
        self.assertIn("Earlier `pytest tests` failed (Exit code 4 ERROR: file or directory not found: tests)", ctx)
        self.assertIn("now `pytest test/ -q` worked", ctx)
        self.assertEqual(self.state()["failures"], [])
        self.assertEqual(self.post("Bash", {"command": "pytest test/ -q"}), "")   # not twice

    def test_rerunning_the_same_or_an_unrelated_command_is_not_a_fix(self):
        self.fail("npm run build")
        self.assertEqual(self.post("Bash", {"command": "npm run build"}), "")
        self.assertEqual(self.post("Bash", {"command": "ls"}), "")
        self.assertEqual(self.post("Edit", {"file_path": "x"}), "")
        self.assertEqual(len(self.state()["failures"]), 1)

    def test_long_commands_compare_like_they_were_stored(self):
        long_cmd = "pytest " + "x" * 300
        self.fail(long_cmd)
        self.assertEqual(self.post("Bash", {"command": long_cmd}), "")     # same command, not a fix

    def test_failures_are_per_session(self):
        self.fail("pytest tests", sid="a")
        self.assertEqual(self.post("Bash", {"command": "pytest test/"}, sid="b"), "")

    def test_the_plugins_own_command_is_not_a_fix(self):
        self.fail("python3 x.py add")
        self.assertEqual(self.post("Bash", {"command": "python3 nsit.py add --text x"}), "")


class TestLessonNudgesSaySource(Base):
    """Both lesson nudges give a command that records the lesson as learned from a failure."""

    def hook_ctx(self, event, payload):
        payload.setdefault("session_id", "s1")
        return self.context(event, payload)

    def test_failure_nudge(self):
        ctx = self.hook_ctx("post-failure", {"tool_name": "Bash", "tool_input": {"command": "pytest tests"},
                                         "error": "Exit code 4\nnot found: tests"})
        self.assertIn("add --kind lesson --source failure --text", ctx)

    def test_fixed_after_failure_nudge(self):
        self.hook_ctx("post-failure", {"tool_name": "Bash", "tool_input": {"command": "pytest tests"},
                                  "error": "Exit code 4\nnot found: tests"})
        ctx = self.hook_ctx("post-tool", {"tool_name": "Bash", "tool_input": {"command": "pytest test/ -q"},
                                     "tool_use_id": "t9"})
        self.assertIn("Earlier `pytest tests` failed", ctx)
        self.assertIn("add --kind lesson --source failure --text", ctx)

    def test_the_suggested_command_works_as_given(self):
        out, code = self.cli("add", "--kind", "lesson", "--source", "failure", "--text", "Tests live in test/",
                             "--why", "pytest tests fails")
        self.assertEqual(code, 0)
        self.assertEqual((self.entry("r1")["kind"], self.entry("r1")["source"]), ("lesson", "failure"))


# ================================================================================ CLI

class TestParseUntil(unittest.TestCase):
    def test_types(self):
        self.assertEqual(nsit.parse_until("date:2026-12-31"), {"type": "date", "value": "2026-12-31"})
        self.assertEqual(nsit.parse_until("merged: redesign "), {"type": "merged", "value": "redesign"})
        self.assertEqual(nsit.parse_until("exists:src/new"), {"type": "exists", "value": "src/new"})
        self.assertEqual(nsit.parse_until("gone:src/old"), {"type": "gone", "value": "src/old"})
        self.assertEqual(nsit.parse_until("manual:launch is over"), {"type": "manual", "value": "launch is over"})

    def test_anything_else_is_a_manual_condition(self):
        self.assertEqual(nsit.parse_until("the launch is over"), {"type": "manual", "value": "the launch is over"})
        self.assertEqual(nsit.parse_until("note: after the launch"),
                         {"type": "manual", "value": "note: after the launch"})
        self.assertEqual(nsit.parse_until("https://x/issue/1 is closed"),
                         {"type": "manual", "value": "https://x/issue/1 is closed"})

    def test_bad_values_are_refused(self):
        for value in ("date:", "date:friday", "date:2026-13-01", "merged:", "exists:  ", "gone:", "", "   "):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                nsit.parse_until(value)


class TestParseBlock(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(nsit.parse_block("Bash:git push.*--force"), {"tool": "Bash", "pattern": "git push.*--force"})
        self.assertEqual(nsit.parse_block("Bash:git push origin:main"),
                         {"tool": "Bash", "pattern": "git push origin:main"})
        self.assertEqual(nsit.parse_block("Read:secrets/**"), {"tool": "Read", "pattern": "secrets/**"})
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertEqual(nsit.parse_block(tool + ":src/**"), {"tool": "Edit", "pattern": "src/**"})

    def test_invalid(self):
        for value in ("Bash", "Bash:", "Delete:src/**", "bash:ls", ":x", "Bash:rm (", "Grep:src/**"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                nsit.parse_block(value)


class TestCliAdd(Base):
    def test_saves_a_complete_entry(self):
        self.write("src/legacy/a.py")
        self.git.refs = {"main", "redesign"}
        out, code = self.cli("add", "--text", "Leave `src/legacy` alone", "--why", "redesign rewrites it",
                             "--scope", "src/legacy/**", "--until", "merged:redesign",
                             "--block", "Write:src/legacy/**")
        self.assertEqual(code, 0)
        self.assertIn("Saved [r1] Leave `src/legacy` alone", out)
        self.assertIn(".claude/nsit/memory.json", out)
        e = self.entry("r1")
        self.assertEqual(e["kind"], "rule")
        self.assertEqual((e["who"], e["when"], e["source"], e["status"]), ("Test User", "2026-12-04", "user", "active"))
        self.assertEqual(e["scope"], ["src/legacy/**"])
        self.assertEqual(e["until"], {"type": "merged", "value": "redesign", "seen_unmerged": True})
        self.assertEqual(e["block"], {"tool": "Edit", "pattern": "src/legacy/**"})
        self.assertEqual((e["enforce"], e["violations"]), ("warn", 0))
        self.assertEqual(e["refs"], ["src/legacy"])
        self.assertEqual(self.memory()["next_id"], 2)

    def test_options(self):
        self.cli("add", "--kind", "lesson", "--text", "Run make setup first", "--who", "Bo",
                 "--source", "failure", "--block", "Bash:^pytest", "--strict")
        e = self.entry("r1")
        self.assertEqual((e["kind"], e["who"], e["source"], e["enforce"]), ("lesson", "Bo", "failure", "block"))

    def test_scopes_can_repeat_or_be_comma_separated(self):
        self.cli("add", "--text", "x", "--scope", "a/**, b/**", "--scope", "c", "--scope", " , ")
        self.assertEqual(self.entry("r1")["scope"], ["a/**", "b/**", "c"])

    def test_ids_keep_counting(self):
        self.cli("add", "--text", "first rule about tabs")
        self.cli("add", "--text", "second rule about commits")
        self.cli("retire", "r2")
        self.cli("add", "--text", "third rule about the database")
        self.assertEqual([e["id"] for e in self.memory()["entries"]], ["r1", "r2", "r3"])

    def test_secrets_are_refused_in_every_field_and_nothing_is_written(self):
        secret = FAKE["anthropic"]
        for args in (["--text", "key " + secret], ["--text", "x", "--why", secret],
                     ["--text", "x", "--who", secret], ["--text", "x", "--until", "gone:" + secret],
                     ["--text", "x", "--block", "Bash:" + secret], ["--text", "x", "--scope", secret]):
            with self.subTest(args=args[-1][:8]):
                out, code = self.cli("add", *args)
                self.assertIn("Not saved", str(code))
                self.assertNotIn(secret, str(code) + out)
        self.assertFalse(os.path.exists(self.mem_file()))

    def test_env_values_are_refused(self):
        self.write(".env", "STRIPE=rk_live_abc123\n")
        out, code = self.cli("add", "--text", "prod uses rk_live_abc123")
        self.assertIn("value from one of the project's .env files", str(code))

    def test_empty_text_is_refused(self):
        for text in ("", "   "):
            with self.subTest(text=text):
                self.assertEqual(self.cli("add", "--text", text)[1], "--text is empty.")

    def test_duplicates_are_refused_with_a_pointer_to_replaces(self):
        self.cli("add", "--text", "Use pytest, not unittest, for new tests")
        out, code = self.cli("add", "--text", "use   PYTEST not unittest for new tests")
        self.assertIn("Not saved: it repeats [r1]", str(code))
        self.assertIn("--replaces r1", str(code))
        self.assertEqual(len(self.memory()["entries"]), 1)

    def test_duplicates_of_stale_entries_are_refused_too_but_not_of_ended_ones(self):
        self.seed({"text": "Run the build script first", "status": "stale"},
                  {"text": "Deploy only on Tuesdays", "status": "expired"})
        self.assertIn("repeats [r1]", str(self.cli("add", "--text", "Run the build script first!")[1]))
        self.assertEqual(self.cli("add", "--text", "Deploy only on Tuesdays")[1], 0)

    def test_force_saves_a_near_duplicate(self):
        self.cli("add", "--text", "Use pytest for new tests")
        self.assertEqual(self.cli("add", "--text", "Use pytest for new tests!", "--force")[1], 0)
        self.assertEqual(len(self.memory()["entries"]), 2)

    def test_replaces_ends_the_old_entry(self):
        self.cli("add", "--text", "Use pytest for new tests")
        out, code = self.cli("add", "--text", "Use pytest for all tests", "--replaces", "r1")
        self.assertEqual(code, 0)
        self.assertIn("(replaces r1)", out)
        old, new = self.entry("r1"), self.entry("r2")
        self.assertEqual((old["status"], old["replaced_by"], old["ended"]), ("replaced", "r2", "2026-12-04"))
        self.assertEqual((new["status"], new["replaces"]), ("active", "r1"))

    def test_replaces_unknown_entry(self):
        self.assertEqual(self.cli("add", "--text", "x", "--replaces", "r9")[1], "No entry r9.")

    def test_bad_until_and_block_are_refused(self):
        self.assertIn("YYYY-MM-DD", str(self.cli("add", "--text", "x", "--until", "date:soon")[1]))
        self.assertIn("--block must look like", str(self.cli("add", "--text", "x", "--block", "rm -rf")[1]))
        self.assertFalse(os.path.exists(self.mem_file()))

    def test_merged_rule_on_a_missing_branch_is_not_marked_seen(self):
        self.cli("add", "--text", "x", "--until", "merged:later")
        self.assertEqual(self.entry("r1")["until"], {"type": "merged", "value": "later"})

    def test_rule_without_block_has_no_enforcement_fields(self):
        self.cli("add", "--text", "x")
        e = self.entry("r1")
        for key in ("block", "enforce", "violations", "until"):
            self.assertNotIn(key, e)


class TestCliOther(Base):
    def test_list(self):
        self.assertEqual(self.cli("list")[0], "Nothing remembered yet.\n")
        self.seed({"text": "live"}, {"text": "old", "status": "replaced"}, {"text": "moved", "status": "stale"})
        out = self.cli("list")[0]
        self.assertIn("- [r1] live", out)
        self.assertIn("[r3] moved (Ann, 2026-12-01)  [stale]", out)
        self.assertNotIn("old", out)
        self.assertIn("[r2] old (Ann, 2026-12-01)  [replaced]", self.cli("list", "--all")[0])

    def test_retire(self):
        self.seed({"text": "x"})
        out, code = self.cli("retire", "r1", "--reason", "redesign shipped")
        self.assertEqual(code, 0)
        self.assertIn("Retired [r1] x", out)
        e = self.entry("r1")
        self.assertEqual((e["status"], e["ended"], e["ended_reason"]), ("retired", "2026-12-04", "redesign shipped"))
        self.cli("retire", "r1")
        self.assertEqual(self.entry("r1")["ended_reason"], "retired")
        self.assertEqual(self.cli("retire", "r7")[1], "No entry r7.")

    def test_path(self):
        self.assertEqual(self.cli("path")[0].strip(), self.mem_file())

    def test_broken_memory_file_gives_a_message_and_is_left_alone(self):
        self.write(".claude/nsit/memory.json", "{oops")
        for args in (["list"], ["add", "--text", "x"], ["retire", "r1"]):
            with self.subTest(args=args):
                out, code = self.cli(*args)
                self.assertIn("cannot read the memory file", str(code))
        with open(self.mem_file()) as f:
            self.assertEqual(f.read(), "{oops")

    def test_usage_errors(self):
        for args in ([], ["frobnicate"], ["add"], ["add", "--text", "x", "--kind", "wish"], ["retire"]):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[1], 2)

    def test_hook_dispatch(self):
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"session_id": "s1"}))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(nsit.main(["hook", "session-start"]), 0)
        self.assertIn("Project memory", out.getvalue())


class TestListShowsReplacement(Base):
    """list --all says which entry took the place of a replaced one (found by the e2e run)."""

    def test_replaced_entry_points_to_its_successor(self):
        self.cli("add", "--text", "Always use single quotes in shell scripts")
        self.cli("add", "--text", "Double quotes are fine in shell scripts", "--replaces", "r1")
        out = self.cli("list", "--all")[0]
        line = [l for l in out.splitlines() if l.startswith("- [r1]")][0]
        self.assertTrue(line.endswith("[replaced] → [r2]"), line)
        self.assertNotIn("→", [l for l in out.splitlines() if l.startswith("- [r2]")][0])

    def test_other_statuses_and_old_entries_without_a_pointer(self):
        self.seed({"text": "gone", "status": "retired"}, {"text": "old", "status": "replaced"})
        out = self.cli("list", "--all")[0]
        self.assertIn("[r1] gone (Ann, 2026-12-01)  [retired]\n", out)
        self.assertIn("[r2] old (Ann, 2026-12-01)  [replaced]\n", out)     # hand-made entry: no pointer
        self.assertNotIn("→", out)


class TestRephraseIsADuplicate(Base):
    """A rephrase is refused like a repeat, but rules that differ in one real word are not (found by the e2e run)."""

    STORED = "Always use single quotes (not double quotes) in shell scripts."

    def test_shorter_rephrase_is_refused(self):
        self.cli("add", "--text", self.STORED)
        out, code = self.cli("add", "--text", "Use single quotes in shell scripts.")
        self.assertIn("Not saved: it repeats [r1]", str(code))
        self.assertIn("--replaces r1", str(code))
        self.assertEqual(len(self.memory()["entries"]), 1)

    def test_longer_rephrase_is_refused(self):
        self.cli("add", "--text", "Use single quotes in shell scripts.")
        self.assertIn("repeats [r1]", str(self.cli("add", "--text", self.STORED)[1]))

    def test_force_and_replaces_still_work(self):
        self.cli("add", "--text", self.STORED)
        self.assertEqual(self.cli("add", "--text", "Use single quotes in shell scripts.", "--force")[1], 0)
        self.assertEqual(self.cli("add", "--text", "Single quotes in shell scripts, except heredocs",
                                  "--replaces", "r1")[1], 0)

    def test_a_short_rule_inside_a_long_one_is_saved(self):
        # Found by code review: the word-set check refused real new rules.
        self.cli("add", "--text", "Run make lint before committing and run make test before every push to main")
        self.assertEqual(self.cli("add", "--text", "Run make test")[1], 0)
        self.assertEqual(len(self.memory()["entries"]), 2)

    def test_the_same_words_in_another_order_are_not_a_repeat(self):
        self.cli("add", "--text", "Use yarn not npm")
        self.assertEqual(self.cli("add", "--text", "Use npm not yarn", "--replaces", "r1")[1], 0)
        self.assertFalse(nsit.same_topic("Use yarn not npm for installs", "Use npm not yarn for installs"))
        self.assertFalse(nsit.same_topic("Deploy staging before production releases",
                                         "Deploy production releases before staging"))

    def test_same_topic(self):
        same = nsit.same_topic
        self.assertTrue(same(self.STORED, "use single quotes in shell scripts"))
        self.assertTrue(same("Run pytest from the repo root", "Always run pytest from the repo root, never from tests/"))
        # a real word differs, or too few content words to judge: separate rules
        self.assertFalse(same("Never edit generated protobuf files by hand",
                              "Regenerate protobuf files with make proto, never by hand"))
        self.assertFalse(same("Run pytest with the slow marker in CI", "Run pytest from the repo root in CI"))
        self.assertFalse(same("Run the tests", "Run the tests before every release"))
        self.assertFalse(same("Double quotes are fine in shell scripts", self.STORED))
        self.assertFalse(same("Use tabs in Makefiles", "Use spaces in Python files"))


# ================================================================================ wiring

class TestHooksJson(unittest.TestCase):
    """hooks.json only calls hook names the script knows, on the events the docs list."""

    def test_every_hook_command_is_handled(self):
        with open(os.path.join(os.path.dirname(HERE), "hooks", "hooks.json")) as f:
            config = json.load(f)
        seen = set()
        for event, groups in config["hooks"].items():
            self.assertIn(event, ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                  "PostToolUseFailure", "Stop", "SessionEnd", "SubagentStart"))
            for group in groups:
                for h in group["hooks"]:
                    m = re.search(r'nsit\.py" hook (\S+)$', h["command"])
                    self.assertIsNotNone(m, h["command"])
                    self.assertIn(m.group(1), nsit.HOOKS)
                    self.assertIn("${CLAUDE_PLUGIN_ROOT}", h["command"])
                    seen.add(m.group(1))
        self.assertEqual(seen, set(nsit.HOOKS))

    def test_tool_matchers_cover_the_tools_the_script_handles(self):
        with open(os.path.join(os.path.dirname(HERE), "hooks", "hooks.json")) as f:
            config = json.load(f)
        for event in ("PreToolUse", "PostToolUse"):
            tools = set(config["hooks"][event][0]["matcher"].split("|"))
            self.assertTrue(set(nsit.WRITE_TOOLS + nsit.SEARCH_TOOLS + ("Bash", "Read")) <= tools, event)


class TestScratchFilesEndWithTheSession(Base):
    """Only memory.json outlives a session (found in the edge-case review)."""

    def test_session_end_removes_the_sessions_file(self):
        nsit.save_state("s1", {"shown": [], "pending": {}, "failures": [{"cmd": "x", "err": "y"}]})
        nsit.save_state("s2", {"shown": [], "pending": {}, "failures": []})
        self.hook("session-end", {"session_id": "s1", "reason": "exit"})
        self.assertFalse(os.path.exists(nsit.state_path("s1")))
        self.assertTrue(os.path.exists(nsit.state_path("s2")))                # other sessions untouched
        self.hook("session-end", {"session_id": "s1"})                       # already gone: fine

    def test_session_end_keeps_only_the_shown_list_for_a_resume(self):
        nsit.save_state("s1", {"shown": ["r1"], "pending": {"t1": ["r2"]}, "decision_turn": True,
                               "failures": [{"cmd": "curl -u [redacted] x", "err": "Exit code 7"}]})
        self.hook("session-end", {"session_id": "s1", "reason": "prompt_input_exit"})
        with open(nsit.state_path("s1")) as f:
            self.assertEqual(json.load(f), {"shown": ["r1"]})
        self.seed({"text": "Legacy is frozen", "scope": ["legacy/**"]})
        out = self.hook("pre-tool", {"tool_name": "Read", "session_id": "s1",       # claude --resume: not repeated
                                     "tool_input": {"file_path": os.path.join(self.project, "legacy/a.py")}})
        self.assertIsNone(out)

    def test_session_start_prunes_old_files_of_crashed_sessions(self):
        for sid in ("old", "recent", "me"):
            nsit.save_state(sid, {"shown": [], "pending": {}, "failures": []})
        old = time.time() - nsit.STATE_MAX_AGE - 60
        os.utime(nsit.state_path("old"), (old, old))
        os.utime(nsit.state_path("me"), (old, old))
        with open(os.path.join(self.state_dir, "notes.txt"), "w") as f:
            f.write("not ours")
        os.utime(os.path.join(self.state_dir, "notes.txt"), (old, old))
        self.hook("session-start", {"session_id": "me", "source": "resume"})
        self.assertEqual(sorted(os.listdir(self.state_dir)), ["me.json", "notes.txt", "recent.json"])


class TestCorrectionsAndTheStopSafetyNet(Base):
    """Corrections are nudged too, and a nudged decision that wasn't recorded gets one more ask at Stop."""

    def stop(self, sid="s1", active=False, last="Done: I switched the install script to pnpm."):
        out, err = io.StringIO(), io.StringIO()
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        payload = {"session_id": sid, "stop_hook_active": active, "cwd": self.project, "last_assistant_message": last}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(nsit.run_hook("stop"), 0)
        text = out.getvalue().strip()
        return json.loads(text) if text else None

    def prompt(self, text, sid="s1"):
        return self.context("prompt", {"prompt": text, "session_id": sid})

    def test_corrections_get_the_nudge(self):
        for text in ("I told you to use pnpm", "No, that's wrong, tests go in test/", "you forgot the -q flag",
                     "please stop adding comments", "Actually, double quotes are fine", "use tabs instead",
                     "That's wrong", "no. use pnpm"):
            with self.subTest(text=text):
                self.assertIn("record it with the `remember` skill", self.prompt(text))

    def test_ordinary_prompts_dont(self):
        for text in ("What does this function do?", "Fix the failing test in cart.py", "Run the tests",
                     "Explain the wrong output", "No problem, continue", "now do the same for orders"):
            with self.subTest(text=text):
                self.assertEqual(self.prompt(text), "")
        self.assertEqual(os.listdir(self.state_dir), [])                     # nothing written for them

    def test_stop_asks_once_when_nothing_was_recorded(self):
        self.prompt("I told you to use pnpm")
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("nothing was recorded", out["reason"])
        self.assertIsNone(self.stop())                                       # once only

    def test_stop_stays_quiet_when_it_was_recorded_or_refused(self):
        self.prompt("I told you to use pnpm")
        self.hook("post-tool", {"tool_name": "Bash", "tool_use_id": "t1",
                                "tool_input": {"command": 'python3 "/p/nsit.py" add --text "Use pnpm"'}})
        self.assertIsNone(self.stop())
        self.prompt("we decided to keep tabs")
        self.hook("post-failure", {"tool_name": "Bash", "error": "Not saved: it repeats [r1]",
                                   "tool_input": {"command": 'python3 "/p/nsit.py" add --text "Keep tabs"'}})
        self.assertIsNone(self.stop())

    def test_stop_stays_quiet_after_an_ordinary_prompt_or_when_already_continuing(self):
        self.prompt("I told you to use pnpm")
        self.prompt("What does this function do?")                           # the flag covers the latest prompt
        self.assertIsNone(self.stop())
        self.prompt("I told you to use pnpm")
        self.assertIsNone(self.stop(active=True))                            # never loops
        self.assertIsNone(self.stop())
        self.prompt("/remember always use pnpm")                             # slash commands are left alone
        self.assertIsNone(self.stop())

    def test_stop_stays_quiet_when_claude_already_spoke_about_keeping_it(self):
        # e2e step 9: Claude declined to store a secret and said so; a second ask only added a redundant message.
        for last in ("I won't save that key to project memory.", "Noted for next time: [r4] Use pnpm.",
                     "I'll keep it in mind for this session only; nothing recorded.", "Not worth remembering."):
            with self.subTest(last=last):
                self.prompt("I told you to use pnpm")
                self.assertIsNone(self.stop(last=last))
                self.assertIsNone(self.stop())                               # and the flag is gone
        self.prompt("I told you to use pnpm")
        self.assertEqual(self.stop(last="")["decision"], "block")            # nothing said: ask

    def test_recorded(self):
        self.assertTrue(nsit.recorded('python3 "/x/nsit.py" add --text "a"'))
        self.assertTrue(nsit.recorded('python3 "/x/nsit.py" retire r1 --reason "b"'))
        self.assertFalse(nsit.recorded('python3 "/x/nsit.py" list'))
        self.assertFalse(nsit.recorded("git add ."))
        self.assertFalse(nsit.recorded(""))


class TestStaleInstructionLines(Base):
    """CLAUDE.md lines naming files that are gone are reported at session start (found in the edge-case review)."""

    def start(self):
        return self.context("session-start", {"source": "startup"})

    def test_a_line_naming_a_moved_script_is_reported(self):
        self.write("scripts/make.sh")
        self.write("CLAUDE.md", "# Project\n\n- Build with `./scripts/build.sh` before committing.\n- Use pnpm.\n")
        ctx = self.start()
        self.assertIn("These instruction lines may be stale", ctx)
        self.assertIn('CLAUDE.md:3 names `scripts/build.sh`, which no longer exists: "- Build with', ctx)
        self.assertNotIn("CLAUDE.md:4", ctx)
        self.assertFalse(os.path.exists(self.mem_file()))                    # reporting writes nothing

    def test_other_instruction_files_too_and_at_most_five(self):
        self.write("src/app.py")
        self.write(os.path.join(".claude", "CLAUDE.md"), "Entry point: src/main.py\n")
        self.write("CLAUDE.local.md", "".join("- see src/gone%d.py\n" % i for i in range(8)))
        ctx = self.start()
        self.assertIn(".claude/CLAUDE.md:1 names `src/main.py`", ctx)
        self.assertEqual(ctx.count("which no longer exists"), 5)

    def test_existing_example_and_command_text_is_left_alone(self):
        self.write("scripts/build.sh")
        self.write("CLAUDE.md", "\n".join((
            "- Build with `./scripts/build.sh`.",                 # exists
            "- Docs would live in docs/guide.md",                  # docs/ isn't a folder here: an example
            "- Run `npm install`, then `pytest -q`",               # commands, not paths
            "- Install with /plugin install x@y and see https://example.com/a/b",
            "- Output goes to node_modules/.cache/x and .claude/nsit/memory.json",
            "- Clone it to ~/projects/app or /tmp/app",
            "- Name files like <name>/index.ts or src/*.py", "")))
        self.assertNotIn("may be stale", self.start())

    def test_no_instruction_files(self):
        self.assertNotIn("may be stale", self.start())

    def test_missing_paths(self):
        self.write("scripts/a.sh")
        self.assertEqual(nsit.missing_paths(self.project, "run `scripts/b.sh` or ./tools/x.py"),
                         ["scripts/b.sh", "tools/x.py"])
        self.assertEqual(nsit.missing_paths(self.project, "run scripts/a.sh, see lib/x.py"), [])


class TestRelatedLinesAfterAdd(Base):
    """After add, entries and CLAUDE.md lines on the same topic are shown, so none is left contradicting."""

    def test_a_contradicting_claude_md_line_and_entry_are_shown(self):
        self.write("CLAUDE.md", "# Project\n\n- Install dependencies with npm install, never yarn.\n- Use tabs.\n")
        self.cli("add", "--text", "Install dependencies only from the lockfile")
        out, code = self.cli("add", "--text", "Install dependencies with pnpm, never npm")
        self.assertEqual(code, 0)
        self.assertIn("Related, check that none says otherwise:", out)
        self.assertIn("- [r1] Install dependencies only from the lockfile", out)
        self.assertIn("- CLAUDE.md:3: - Install dependencies with npm install, never yarn.", out)
        self.assertNotIn("Use tabs", out)
        self.assertIn('retire ID --reason "replaced by r2"', out)
        self.assertIn("propose an edit to that line", out)

    def test_nothing_related_prints_nothing_extra(self):
        self.write("CLAUDE.md", "- Use tabs in Makefiles.\n")
        out = self.cli("add", "--text", "Deploy only on Tuesdays")[0]
        self.assertNotIn("Related", out)

    def test_the_replaced_entry_is_not_shown_as_related(self):
        self.cli("add", "--text", "Install dependencies with npm")
        out = self.cli("add", "--text", "Install dependencies with pnpm", "--replaces", "r1")[0]
        self.assertNotIn("Related", out)

    def test_related_limits(self):
        for i in range(5):
            self.cli("add", "--text", "Deploy service %d to staging cluster first" % i, "--force")
        self.write("CLAUDE.md", "".join("- deploy the staging cluster step %d\n" % i for i in range(5)))
        near = nsit.related(self.project, "Deploy to the staging cluster", set())
        self.assertEqual((sum(1 for l in near if l.startswith("- [r")), sum(1 for l in near if "CLAUDE.md" in l)), (3, 3))
        self.assertEqual(nsit.related(self.project, "x", set()), [])


class TestContentBlocks(Base):
    """--block "Content:<regex>": rules about what is written, not where (group D)."""

    def edit(self, rel, new, tid="t1", tool="Edit", sid="s1"):
        ti = {"file_path": os.path.join(self.project, rel)}
        ti.update({"Edit": {"old_string": "x", "new_string": new}, "Write": {"content": new},
                   "MultiEdit": {"edits": [{"old_string": "a", "new_string": "ok"}, {"old_string": "b", "new_string": new}]},
                   "NotebookEdit": {"new_source": new}}[tool])
        return self.hook("pre-tool", {"tool_name": tool, "tool_input": ti, "tool_use_id": tid, "session_id": sid})

    def test_add_accepts_and_checks_content_rules(self):
        self.assertEqual(self.cli("add", "--text", "Never use moment.js", "--block", "Content:from ['\"]moment")[1], 0)
        self.assertEqual(self.entry("r1")["block"], {"tool": "Content", "pattern": "from ['\"]moment"})
        self.assertIn("does not compile", str(self.cli("add", "--text", "x y z", "--block", "Content:(")[1]))

    def test_warn_warn_then_block(self):
        self.seed({"text": "No console.log in src", "block": {"tool": "Content", "pattern": r"console\.log\("},
                   "enforce": "warn", "violations": 0})
        for n, tid in ((1, "e1"), (2, "e2")):
            out = self.edit("src/a.js", "console.log(x)", tid=tid)
            self.assertIn("breaks a project rule: [r1] No console.log in src", out["additionalContext"])
            self.hook("post-tool", {"tool_name": "Edit", "tool_use_id": tid})
            self.assertEqual(self.entry("r1")["violations"], n)
        self.assertEqual(self.edit("src/b.js", "console.log(y)", tid="e3")["permissionDecision"], "deny")

    def test_only_matching_content_and_only_edit_tools(self):
        self.seed({"text": "No console.log", "block": {"tool": "Content", "pattern": r"console\.log\("},
                   "enforce": "block"})
        self.assertIsNone(self.edit("src/a.js", "logger.info(x)"))
        for tool in ("Write", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertEqual(self.edit("src/a.js", "console.log(1)", tool=tool)["permissionDecision"], "deny")
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "echo console.log("}}))
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Read", "tool_input": {
            "file_path": os.path.join(self.project, "src/a.js")}}))

    def test_scope_limits_a_content_rule(self):
        self.seed({"text": "No print in the library", "scope": ["lib/**"],
                   "block": {"tool": "Content", "pattern": r"\bprint\("}, "enforce": "block"})
        self.assertEqual(self.edit("lib/a.py", "print(1)")["permissionDecision"], "deny")
        self.assertIsNone(self.edit("scripts/a.py", "print(1)"))

    def test_tool_content(self):
        self.assertEqual(nsit.tool_content({"tool_input": {"new_string": "a"}}), "a")
        self.assertEqual(nsit.tool_content({"tool_input": {"edits": [{"new_string": "a"}, "junk", {"new_string": "b"}]}}),
                         "a\nb")
        self.assertEqual(nsit.tool_content({}), "")


class TestShellCommandsAndPathBlocks(Base):
    """Edit:/Read: rules also catch shell commands that write into, or read, the area (group D)."""

    def bash(self, cmd, tid="t1"):
        return self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": cmd}, "tool_use_id": tid})

    def test_writes_into_an_edit_blocked_area_are_caught(self):
        self.seed({"text": "Leave legacy alone", "block": {"tool": "Edit", "pattern": "legacy/**"}, "enforce": "block"})
        for cmd in ("echo x > legacy/a.txt", "echo x >> legacy/a.txt", "rm -rf legacy/old", "sed -i 's/a/b/' legacy/a.py",
                    "mv legacy/a.py app/a.py", "cp app/a.py legacy/a.py", "touch legacy/new", "git checkout -- legacy/a.py",
                    "python3 gen.py | tee legacy/out.txt", "cat <<EOF > legacy/x.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd)["permissionDecision"], "deny")

    def test_reading_or_writing_elsewhere_is_not_an_edit(self):
        self.seed({"text": "Leave legacy alone", "block": {"tool": "Edit", "pattern": "legacy/**"}, "enforce": "block"})
        for cmd in ("cat legacy/a.py", "ls legacy", "grep -r foo legacy", "diff legacy/a app/a", "cp legacy/a.py app/a.py",
                    "sed 's/a/b/' legacy/a.py > out.txt", "git status legacy", "make build > /dev/null 2>&1"):
            with self.subTest(cmd=cmd):
                out = self.bash(cmd)
                self.assertTrue(out is None or "permissionDecision" not in out, cmd)

    def test_a_shell_read_counts_for_a_read_rule_and_warns_first(self):
        self.seed({"text": "Don't read private notes", "block": {"tool": "Read", "pattern": "private/**"},
                   "enforce": "warn", "violations": 0})
        out = self.bash("cat private/notes.txt", tid="b1")
        self.assertIn("breaks a project rule", out["additionalContext"])
        self.hook("post-tool", {"tool_name": "Bash", "tool_use_id": "b1", "tool_input": {"command": "cat private/notes.txt"}})
        self.assertEqual(self.entry("r1")["violations"], 1)
        self.assertIsNone(self.bash("cat public/notes.txt"))

    def test_bash_write_targets(self):
        self.assertEqual(nsit.bash_write_targets("sed -i.bak -e 's/a/b/' x/a.py"), ["x/a.py"])
        self.assertEqual(nsit.bash_write_targets("perl -pi -e 's/a/b/' x/a.pl"), ["x/a.pl"])
        self.assertEqual(nsit.bash_write_targets("tee x/log < in"), ["x/log"])
        self.assertEqual(nsit.bash_write_targets("FOO=1 sudo rm x/y"), ["x/y"])
        self.assertEqual(nsit.bash_write_targets("npm test 2>&1 | grep fail"), [])


class TestSubagents(Base):
    """Subagents get the rules, and don't use up the main conversation's reminders (group D)."""

    def read(self, rel, agent=None, sid="s1"):
        payload = {"tool_name": "Read", "tool_input": {"file_path": os.path.join(self.project, rel)}, "session_id": sid}
        if agent:
            payload.update(agent_id=agent, agent_type="Explore")
        return self.hook("pre-tool", payload)

    def test_a_subagents_reminder_doesnt_hide_it_from_the_main_conversation(self):
        self.seed({"text": "Legacy is frozen", "scope": ["legacy/**"]})
        self.assertIn("Legacy is frozen", self.read("legacy/a.py", agent="a1")["additionalContext"])
        self.assertIsNone(self.read("legacy/b.py", agent="a1"))                  # once per subagent
        self.assertIn("Legacy is frozen", self.read("legacy/a.py", agent="a2")["additionalContext"])
        self.assertIn("Legacy is frozen", self.read("legacy/a.py")["additionalContext"])   # main still gets it
        self.assertIsNone(self.read("legacy/b.py"))

    def test_subagent_start_gives_the_rules_and_lessons(self):
        self.seed({"text": "Use pnpm"}, {"text": "Tests live in test/", "kind": "lesson"},
                  {"text": "Legacy is frozen", "scope": ["legacy/**"]}, {"text": "old", "status": "retired"})
        ctx = self.context("subagent-start", {"agent_id": "a1", "agent_type": "Explore"})
        self.assertIn("[r1] Use pnpm", ctx)
        self.assertIn("[r2] Tests live in test/", ctx)
        self.assertIn("1 more rule(s) apply only to specific paths", ctx)
        self.assertNotIn("old", ctx)

    def test_subagent_start_says_nothing_without_a_memory(self):
        self.assertEqual(self.context("subagent-start", {"agent_id": "a1"}), "")
        self.seed({"text": "gone", "status": "retired"})
        self.assertEqual(self.context("subagent-start", {"agent_id": "a1"}), "")


class TestBriefStaysUnderTheHookLimit(Base):
    """Claude Code moves hook context over 10,000 characters out of sight: the brief is capped (group D)."""

    def test_a_long_memory_is_cut_with_a_pointer_to_list(self):
        self.seed(*[{"text": "Rule number %d about something specific in this project, said once" % i,
                     "when": "2026-11-%02d" % (i % 28 + 1), "kind": "lesson" if i % 5 == 0 else "rule"}
                    for i in range(300)])
        for event, payload in (("session-start", {"source": "startup"}), ("subagent-start", {"agent_id": "a1"})):
            with self.subTest(event=event):
                ctx = self.context(event, payload)
                self.assertLess(len(ctx), 10000)
                self.assertRegex(ctx, r"\d+ more entries didn't fit here: run `.*nsit\.py\" list` to see them\.")
                self.assertIn("Lessons learned", ctx)                            # lessons go first
                self.assertIn("Keeping the memory", ctx)

    def test_a_short_memory_is_whole(self):
        self.seed({"text": "Use pnpm"}, {"text": "Tests live in test/", "kind": "lesson"})
        ctx = self.context("session-start", {"source": "startup"})
        self.assertNotIn("didn't fit", ctx)
        self.assertLess(ctx.index("[r1] Use pnpm"), ctx.index("[r2] Tests live in test/"))  # rules, then lessons


class TestTaskRules(Base):
    """--when: a rule for a task or moment, shown when it comes up and left out everywhere else (job 3)."""

    def prompt(self, text, sid="s1"):
        return self.hook("prompt", {"prompt": text, "session_id": sid})

    def test_add_stores_and_checks_the_trigger(self):
        self.assertEqual(self.cli("add", "--text", "Bump CHANGELOG.md before a release", "--why", "users read it",
                                  "--when", "release|publish")[1], 0)
        self.assertEqual(self.entry("r1")["triggers"], "release|publish")
        self.assertIn("--when regex does not compile", str(self.cli("add", "--text", "x y z", "--when", "(")[1]))

    def test_left_out_of_session_start(self):
        self.seed({"text": "Use pnpm"}, {"text": "Bump CHANGELOG.md before a release", "triggers": "release"})
        ctx = self.context("session-start", {"source": "startup"})
        self.assertIn("Use pnpm", ctx)
        self.assertNotIn("CHANGELOG", ctx)
        self.assertIn("1 more rule(s) apply only to certain tasks", ctx)
        self.assertNotIn("CHANGELOG", self.context("subagent-start", {"agent_id": "a1"}))

    def test_shown_when_the_task_comes_up_once_per_session(self):
        self.seed({"text": "Bump CHANGELOG.md before a release", "triggers": "release|publish"})
        self.assertIsNone(self.prompt("Fix the login bug"))
        out = self.prompt("Let's cut the Release now")
        self.assertIn("Project rule for this task: [r1] Bump CHANGELOG.md", out["additionalContext"])
        self.assertIsNone(self.prompt("ok, publish it"))                            # once per session
        self.assertIn("CHANGELOG", self.prompt("release", sid="s2")["additionalContext"])

    def test_a_shell_command_brings_it_up_too(self):
        self.seed({"text": "Run the smoke tests before deploying", "triggers": r"\bdeploy"})
        out = self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "npm run deploy"}})
        self.assertIn("Project rule for this task", out["additionalContext"])
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "npm test"}}))

    def test_a_file_touched_brings_it_up_too(self):
        self.seed({"text": "Regenerate the lockfile after editing dependencies", "triggers": r"package\.json"})
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Read", "tool_input": {
            "file_path": os.path.join(self.project, "src/a.js")}}))
        out = self.hook("pre-tool", {"tool_name": "Edit", "tool_input": {
            "file_path": os.path.join(self.project, "package.json"), "old_string": "a", "new_string": "b"}})
        self.assertIn("Project rule for this task", out["additionalContext"])

    def test_task_note_and_decision_nudge_together(self):
        self.seed({"text": "Bump CHANGELOG.md before a release", "triggers": "release"})
        ctx = self.prompt("From now on we always release on Mondays")["additionalContext"]
        self.assertIn("Project rule for this task", ctx)
        self.assertIn("--when", ctx)

    def test_retired_task_rules_stay_quiet_and_list_shows_the_trigger(self):
        self.seed({"text": "Bump CHANGELOG.md", "triggers": "release", "status": "retired"},
                  {"text": "Tag the commit", "triggers": "release"})
        ctx = self.prompt("release please")["additionalContext"]
        self.assertNotIn("CHANGELOG", ctx)
        self.assertIn("for tasks matching release", self.cli("list")[0])


class TestPruneEndedEntries(Base):
    """Ended entries don't pile up in memory.json (job 5). TODAY is 2026-12-04."""

    def seed_mix(self):
        self.seed({"text": "old retired", "status": "retired", "ended": "2026-10-01"},
                  {"text": "recent retired", "status": "retired", "ended": "2026-11-30"},
                  {"text": "old replaced", "status": "replaced", "ended": "2026-09-01", "replaced_by": "r4"},
                  {"text": "live"},
                  {"text": "old expired", "status": "expired", "ended": "2026-01-01"},
                  {"text": "stale but live", "status": "stale", "ended": "2026-01-01"})

    def test_session_start_drops_entries_ended_over_30_days_ago(self):
        self.seed_mix()
        self.context("session-start", {"source": "startup"})
        self.assertEqual([e["id"] for e in self.memory()["entries"]], ["r2", "r4", "r6"])
        self.assertEqual(self.memory()["next_id"], 7)                             # ids are never reused

    def test_prune_command(self):
        self.seed_mix()
        out, code = self.cli("prune")
        self.assertEqual(code, 0)
        self.assertIn("Removed 3 ended entries: r1, r3, r5", out)
        out, _ = self.cli("prune", "--days", "0")
        self.assertIn("Removed 1 ended entry: r2", out)
        self.assertEqual([e["id"] for e in self.memory()["entries"]], ["r4", "r6"])

    def test_prune_without_a_memory(self):
        self.assertIn("Nothing remembered yet", self.cli("prune")[0])
        self.assertFalse(os.path.exists(self.mem_file()))


class TestCountTheBreachThatWasJustCorrected(Base):
    """--broken: a rule from CLAUDE.md that Claude just broke is recorded with that breach counted (job 6)."""

    def test_broken_counts_one_breach(self):
        self.assertEqual(self.cli("add", "--text", "Never edit generated/", "--block", "Edit:generated/**",
                                  "--broken")[1], 0)
        e = self.entry("r1")
        self.assertEqual((e["violations"], e["enforce"], e["last_violation"]), (1, "warn", "2026-12-04"))
        tool = {"tool_name": "Write", "tool_input": {"file_path": os.path.join(self.project, "generated/a.py")}}
        out = self.hook("pre-tool", dict(tool, tool_use_id="w1"))
        self.assertIn("It has now been broken 2 time(s); the next attempt will be blocked", out["additionalContext"])
        self.hook("post-tool", {"tool_name": "Write", "tool_use_id": "w1"})
        self.assertEqual(self.hook("pre-tool", dict(tool, tool_use_id="w2"))["permissionDecision"], "deny")

    def test_broken_needs_a_block(self):
        self.assertIn("--broken needs --block", str(self.cli("add", "--text", "x y z", "--broken")[1]))

    def test_the_correction_nudge_mentions_it(self):
        ctx = self.context("prompt", {"prompt": "I told you not to touch generated/, it's in CLAUDE.md"})
        self.assertIn("--block and --broken", ctx)


class TestDocsAndHarnessAgree(unittest.TestCase):
    """What the README and the e2e harness say about the plugin matches what it does (found by code review)."""

    ROOT = os.path.dirname(os.path.dirname(HERE))

    def test_readme_says_when_blocking_starts(self):
        with open(os.path.join(self.ROOT, "README.md")) as f:
            readme = f.read()
        self.assertEqual(nsit.BLOCK_AFTER, 2)   # the README's wording assumes two warned breaches
        self.assertIn("Once a rule has been broken twice", readme)
        self.assertIn("from the 3rd attempt on", readme)
        self.assertNotIn("2nd breach on", readme)

    def test_e2e_harness_asks_the_plugins_own_duplicate_check(self):
        path = os.path.join(self.ROOT, "tests", "e2e", "run_e2e.py")
        if not os.path.exists(path):
            self.skipTest("no e2e harness next to the plugin")
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_e2e_for_test", path)
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)        # defines things only; nothing runs on import
        self.assertIs(harness.nsit_module(), nsit)
        with open(path) as f:
            src = f.read()
        step7 = src[src.index("def step7"):src.index("def step8")]
        self.assertIn("same_topic(", step7)
        self.assertNotIn("SequenceMatcher", step7)
        # and the guide's wording is a repeat of how step 7's stored rule is usually phrased
        self.assertTrue(nsit.same_topic("Always use single quotes (not double quotes) in shell scripts.",
                                        "Use single quotes in shell scripts."))


if __name__ == "__main__":
    unittest.main()
