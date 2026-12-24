"""Tests for the store module and the aimem CLI."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AIMEM = ROOT / "bin" / "aimem"

from aimem import store  # noqa: E402
from aimem import types as T  # noqa: E402


def git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "mem"
        self._old = os.environ.get("AI_MEMORY_ROOT")
        os.environ["AI_MEMORY_ROOT"] = str(self.root)
        self.addCleanup(self._restore)

    def _restore(self):
        if self._old is None:
            os.environ.pop("AI_MEMORY_ROOT", None)
        else:
            os.environ["AI_MEMORY_ROOT"] = self._old

    def repo(self, name="My Repo_1", branch="feat/x"):
        d = self.tmp / name
        d.mkdir()
        git(d, "init", "-q")
        git(d, "checkout", "-q", "-b", branch)
        return d

    def concl(self, cid=None, created=None, **kw):
        c = T.Conclusion(
            id=cid or store.new_id("C"), title="t", kind="finding",
            body={"cause": "a", "effect": "b", "conclusion": "c"},
            sources=[T.Source("file", "/x", "git:abc", "1-2")],
            producer=T.Producer("claude-opus", "claude-opus", "high"),
            keywords=["k"], created=created or store.now_iso())
        for k, v in kw.items():
            setattr(c, k, v)
        return c

    def ms(self, concls, created=None, prev=None, mid=None):
        return T.Milestone(
            id=mid or store.new_id("M"), prev=prev, topic="tp", project="pj", trigger="manual",
            session={"id": "s"}, producer=T.Producer(), keywords=[], summary="sum",
            conclusions=concls, created=created or store.now_iso())


class TestSlugAndTopic(Base):
    def test_slug_in_git_uses_toplevel(self):
        d = self.repo()
        sub = d / "a" / "b"
        sub.mkdir(parents=True, exist_ok=True)
        self.assertEqual(store.project_slug(str(sub)), "my-repo-1")

    def test_slug_outside_git(self):
        d = self.tmp / "Plain Dir"
        d.mkdir()
        self.assertEqual(store.project_slug(str(d)), "plain-dir")

    def test_topic_arg_wins(self):
        self.assertEqual(store.resolve_topic(str(self.repo()), "My Topic!"), "my-topic")

    def test_topic_branch(self):
        self.assertEqual(store.resolve_topic(str(self.repo()), None), "feat-x")

    def test_topic_trunk_none(self):
        self.assertIsNone(store.resolve_topic(str(self.repo(branch="main")), None))
        self.assertIsNone(store.resolve_topic(str(self.repo("r2", branch="master")), None))

    def test_topic_detached_none(self):
        d = self.repo("r3")
        git(d, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "x")
        git(d, "checkout", "-q", "--detach")
        self.assertIsNone(store.resolve_topic(str(d), None))

    def test_topic_non_git_none(self):
        d = self.tmp / "ng"
        d.mkdir()
        self.assertIsNone(store.resolve_topic(str(d), None))

    def test_slug_linked_worktree_shares_project(self):
        d = self.repo("Main Repo")
        git(d, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "x")
        wt = self.tmp / "other-name"
        git(d, "worktree", "add", "-q", "-b", "wt", str(wt))
        self.assertEqual(store.project_slug(str(wt)), "main-repo")
        self.assertEqual(store.project_slug(str(d)), "main-repo")

    def test_session_state_precedence_and_root(self):
        d = self.repo()
        store.record_topic(str(d), "S1", "ticket")
        self.assertEqual(store.resolve_topic(str(d), None, "S1"), "ticket")
        self.assertEqual(store.resolve_topic(str(d), "arg", "S1"), "arg")
        other = self.tmp / "x" / "My Repo_1"
        other.mkdir(parents=True)
        git(other, "init", "-q")
        git(other, "checkout", "-q", "-b", "br")
        self.assertEqual(store.resolve_topic(str(other), None, "S1"), "br")

    def test_legacy_two_column_state(self):
        d = self.repo()
        sd = self.root / ".state"
        sd.mkdir(parents=True)
        (sd / "topic.S1").write_text("my-repo-1\told\n")
        self.assertEqual(store.resolve_topic(str(d), None, "S1"), "old")
        (sd / "topic.S1").write_text("other\told\n")
        self.assertEqual(store.resolve_topic(str(d), None, "S1"), "feat-x")

    def test_mark_checkpointed(self):
        sd = self.root / ".state"
        sd.mkdir(parents=True)
        (sd / "pending.S1").write_text("5 1")
        store.mark_checkpointed("S/1")
        self.assertFalse((sd / "pending.S1").exists())
        self.assertTrue((sd / "checkpointed.S1").read_text().strip().isdigit())
        store.mark_checkpointed("///")
        self.assertEqual(sorted(p.name for p in sd.iterdir()), ["checkpointed.S1"])

    def test_topic_dir_follows_env(self):
        self.assertEqual(store.topic_dir("p", "t"), self.root / "p" / "milestones" / "t")


class TestIds(Base):
    def test_formats_and_unique(self):
        import re
        ids = [store.new_id("C") for _ in range(1000)]
        self.assertEqual(len(set(ids)), 1000)
        self.assertTrue(all(re.fullmatch(r"C-[0-9a-f]{8}", i) for i in ids))
        self.assertRegex(store.new_id("M"), r"^M-\d{8}T\d{4}Z-[0-9a-f]{8}$")


class TestStore(Base):
    def test_roundtrip_and_prev(self):
        m1 = self.ms([self.concl()], created="2026-01-01T00:00:00Z")
        p = store.write_milestone(m1)
        self.assertTrue(p.exists())
        self.assertIsNone(m1.prev)
        m2 = self.ms([self.concl()], created="2026-01-02T00:00:00Z")
        store.write_milestone(m2)
        self.assertEqual(m2.prev, m1.id)
        self.assertEqual(store.latest_milestone_id("pj", "tp"), m2.id)
        loaded = store.load_milestones("pj", "tp")
        self.assertEqual(loaded[0].conclusions[0].sources[0].loc, "1-2")
        self.assertEqual(loaded[1].prev, m1.id)

    def test_never_overwrites(self):
        m = self.ms([self.concl()])
        store.write_milestone(m)
        with self.assertRaises(FileExistsError):
            store.write_milestone(m)

    def test_malformed_skipped_and_reported(self):
        store.write_milestone(self.ms([self.concl()]))
        (store.topic_dir("pj", "tp") / "m" / "bad.md").write_text("garbage")
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(len(store.load_milestones("pj", "tp")), 1)
        self.assertIn("bad.md", err.getvalue())

    def test_fork_both_live(self):
        base = self.ms([self.concl()], created="2026-12-01T00:00:00Z")
        store.write_milestone(base)
        a = self.concl(title="A")
        b = self.concl(title="B")
        store.write_milestone(self.ms([a], created="2026-12-02T00:00:00Z", prev=base.id))
        store.write_milestone(self.ms([b], created="2026-12-02T00:00:01Z", prev=base.id))
        ids = {c.id for c, _ in store.live_conclusions("pj", "tp", datetime(2026, 12, 10, tzinfo=timezone.utc))}
        self.assertTrue({a.id, b.id} <= ids)

    def test_supersedes(self):
        old = self.concl(created="2026-12-01T00:00:00Z")
        store.write_milestone(self.ms([old], created="2026-12-01T00:00:00Z"))
        new = self.concl(created="2026-12-02T00:00:00Z", supersedes=[old.id])
        store.write_milestone(self.ms([new], created="2026-12-02T00:00:00Z"))
        ids = [c.id for c, _ in store.live_conclusions("pj", "tp", datetime(2026, 12, 5, tzinfo=timezone.utc))]
        self.assertEqual(ids, [new.id])

    def test_expiry_and_verified_renews(self):
        c1 = self.concl(created="2026-01-01T00:00:00Z")
        c2 = self.concl(created="2026-01-01T00:00:00Z", verified="2026-03-01T00:00:00Z")
        store.write_milestone(self.ms([c1, c2], created="2026-01-01T00:00:00Z"))
        at = lambda d: {c.id for c, _ in store.live_conclusions("pj", "tp", d)}  # noqa: E731
        t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(at(t0 + timedelta(days=89)), {c1.id, c2.id})
        self.assertEqual(at(t0 + timedelta(days=91)), {c2.id})
        self.assertEqual(at(datetime(2026, 3, 1, tzinfo=timezone.utc) + timedelta(days=91)), set())

    def test_head_content(self):
        c = self.concl()
        store.write_milestone(self.ms([c]))
        text = (store.topic_dir("pj", "tp") / "HEAD.md").read_text()
        self.assertTrue(text.startswith("# pj/tp · 1 live · head M-"))
        self.assertIn("- %s [finding] t — c · m/M-" % c.id, text)
        self.assertIn("claude-opus/high", text)

    def test_head_resume_block(self):
        old = self.concl(body={"conclusion": "c0", "next_action": "stale step"})
        store.write_milestone(self.ms([old], created="2026-12-01T00:00:00Z"))
        gone = self.concl(body={"conclusion": "g", "next_action": "superseded step"})
        store.write_milestone(self.ms([gone], created="2026-12-02T00:00:00Z"))
        a = self.concl(body={"conclusion": "c1", "next_action": "push   the\nbranch",
                             "open_branches": ["gRPC trace", "DB tests"]})
        b = self.concl(supersedes=[gone.id])
        newest = self.ms([a, b], created="2026-12-03T00:00:00Z")
        newest.summary = "MR-0 built; not pushed"
        store.write_milestone(newest)
        text = (store.topic_dir("pj", "tp") / "HEAD.md").read_text()
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("# pj/tp · "))
        self.assertEqual(lines[1], "## Where we left off (%s)" % newest.id)
        self.assertEqual(lines[2], "- state: MR-0 built; not pushed")
        self.assertIn("- next (%s): push the branch" % a.id, text)
        self.assertIn("- open (%s): gRPC trace; DB tests" % a.id, text)
        self.assertNotIn("stale step", text)
        self.assertNotIn("superseded step", text)
        self.assertLess(text.index("## Live conclusions"), text.index("- %s [finding]" % a.id))

    def test_head_resume_block_capped(self):
        c = self.concl(body={"conclusion": "c", "next_action": "y" * 5000})
        m = self.ms([c])
        m.summary = "s" * 5000
        store.write_milestone(m)
        text = (store.topic_dir("pj", "tp") / "HEAD.md").read_text()
        for line in text.split("\n"):
            if line.startswith(("- state:", "- next ")):
                self.assertLessEqual(len(line), T.RESUME_ITEM_CHARS + 30)
        self.assertIn("- %s [finding]" % c.id, text)

    def test_head_truncation(self):
        cs = [self.concl(title="x" * 100) for _ in range(120)]
        store.write_milestone(self.ms(cs))
        text = (store.topic_dir("pj", "tp") / "HEAD.md").read_text()
        self.assertLessEqual(len(text), T.HEAD_MAX_CHARS)
        last = text.rstrip("\n").split("\n")[-1]
        self.assertRegex(last, r"^… \d+ more: rg -n '\^## C-' .*/m$")
        k = int(last.split()[1])
        self.assertEqual(text.count("\n- C-") + k, 120)

    def test_body_with_newlines_and_arrow_roundtrips(self):
        c = self.concl()
        c.title = "multi\nline"
        c.body = {"cause": "a\nb", "effect": "x --> y", "conclusion": "z"}
        store.write_milestone(self.ms([c]))
        got = store.load_milestones("pj", "tp")[0].conclusions[0]
        self.assertEqual(got.body["effect"], "x --> y")


class TestTranscript(Base):
    def write(self, lines):
        p = self.tmp / "t.jsonl"
        p.write_text("\n".join(lines) + "\n")
        return str(p)

    def test_last_assistant_line(self):
        p = self.write([
            json.dumps({"type": "assistant", "message": {"model": "old"}, "effort": "low"}),
            json.dumps({"type": "user", "message": {"content": "hi"}}),
            "not json {",
            json.dumps({"type": "assistant", "message": {"model": "claude-opus-5"},
                        "requestedModel": "opus", "effort": "high"}),
            json.dumps({"type": "user", "message": {"content": "later"}}),
        ])
        pr = store.producer_from_transcript(p)
        self.assertEqual((pr.served, pr.requested, pr.effort, pr.agent), ("claude-opus-5", "opus", "high", "main"))

    def test_missing_file_defaults(self):
        self.assertEqual(store.producer_from_transcript(str(self.tmp / "nope")), T.Producer())


class TestCLI(Base):
    def run_cli(self, *args, stdin=""):
        env = {"AI_MEMORY_ROOT": str(self.root), "PATH": os.environ["PATH"]}
        return subprocess.run(["/usr/bin/python3", "-I", str(AIMEM), *args], input=stdin,
                              capture_output=True, text=True, env=env)

    def transcript(self):
        p = self.tmp / "sess.jsonl"
        p.write_text(json.dumps({"type": "assistant", "message": {"model": "m1"}, "requestedModel": "r1", "effort": "high"}) + "\n")
        sub = self.tmp / "S1" / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "agent-ab12.jsonl").write_text(
            json.dumps({"type": "assistant", "message": {"model": "sub-m"}, "effort": "low"}) + "\n")
        return str(p)

    def fake_fresh(self):
        """Install a stand-in for aimem.fresh in sys.modules AND as the package attribute,
        because `from aimem import fresh` prefers the attribute once the real module was imported."""
        import types as pytypes
        import aimem
        mod = pytypes.ModuleType("aimem.fresh")
        had_mod = "aimem.fresh" in sys.modules
        old_mod = sys.modules.get("aimem.fresh")
        had_attr = hasattr(aimem, "fresh")
        old_attr = getattr(aimem, "fresh", None)

        def restore():
            if had_mod:
                sys.modules["aimem.fresh"] = old_mod
            else:
                sys.modules.pop("aimem.fresh", None)
            if had_attr:
                aimem.fresh = old_attr
            elif hasattr(aimem, "fresh"):
                del aimem.fresh

        self.addCleanup(restore)
        sys.modules["aimem.fresh"] = mod
        aimem.fresh = mod
        return mod

    PAYLOAD = {"summary": "s", "keywords": ["k"], "conclusions": [
        {"title": "T1", "kind": "finding", "body": {"cause": "c", "effect": "e", "conclusion": "z"},
         "sources": [{"kind": "file", "ref": "/nonexistent", "fp": "git:1"}], "keywords": ["a"],
         "depends_on": [], "supersedes": []},
        {"title": "T2", "kind": "decision", "body": {"if": "i", "then": "t", "because": "b"},
         "sources": [], "agent": "ab12"},
        {"title": "T3", "kind": "finding", "body": {"conclusion": "q"}, "producer": {"served": "given"}},
    ]}

    def write(self, topic="tp"):
        d = self.repo()
        r = self.run_cli("write", "--cwd", str(d), "--topic", topic, "--trigger", "idle",
                         "--session-id", "S1", "--transcript", self.transcript(),
                         stdin=json.dumps(self.PAYLOAD))
        return d, r

    def test_topic(self):
        d = self.repo()
        r = self.run_cli("topic", "--cwd", str(d))
        self.assertEqual((r.returncode, r.stdout), (0, "my-repo-1\tfeat-x\n"))
        r = self.run_cli("topic", "--cwd", str(d), "--arg", "Foo Bar")
        self.assertEqual(r.stdout, "my-repo-1\tfoo-bar\n")

    def test_topic_ask(self):
        r = self.run_cli("topic", "--cwd", str(self.repo("m", branch="main")))
        self.assertEqual((r.returncode, r.stdout.strip()), (3, "ASK\tm"))

    def test_topic_record_regression(self):
        d = self.repo()
        r = self.run_cli("topic", "--cwd", str(d), "--arg", "ticket", "--session-id", "S9", "--record")
        self.assertEqual(r.stdout, "my-repo-1\tticket\n")
        r = self.run_cli("topic", "--cwd", str(d), "--session-id", "S9")
        self.assertEqual(r.stdout, "my-repo-1\tticket\n")
        r = self.run_cli("topic", "--cwd", str(d), "--arg", "zzz", "--session-id", "S9")
        self.assertEqual(r.stdout, "my-repo-1\tzzz\n")
        self.assertIn("ticket", (self.root / ".state" / "topic.S9").read_text())
        self.assertEqual(self.run_cli("topic", "--cwd", str(d), "--record").returncode, 2)

    def test_ack_and_write_mark_checkpointed(self):
        d = self.repo()
        r = self.run_cli("ack", "--cwd", str(d), "--session-id", "A1")
        self.assertEqual((r.returncode, r.stdout), (0, "acked\n"))
        self.assertTrue((self.root / ".state" / "checkpointed.A1").exists())
        self.run_cli("write", "--cwd", str(d), "--topic", "tp", "--trigger", "idle", "--session-id", "S1",
                     "--transcript", self.transcript(), stdin=json.dumps(self.PAYLOAD))
        self.assertTrue((self.root / ".state" / "checkpointed.S1").exists())

    def test_cwd_dot_stores_relative_ref(self):
        d = self.repo()
        (d / "a.txt").write_text("x")
        payload = {"conclusions": [{"title": "T", "kind": "finding", "body": {"conclusion": "z"},
                                    "sources": [{"kind": "file", "ref": "a.txt", "fp": "git:1"},
                                                {"kind": "file", "ref": str(d / "a.txt"), "fp": "git:1"}]}]}
        env = {"AI_MEMORY_ROOT": str(self.root), "PATH": os.environ["PATH"]}
        r = subprocess.run(["/usr/bin/python3", "-I", str(AIMEM), "write", "--cwd", ".", "--topic", "tp",
                            "--trigger", "idle", "--session-id", "S1", "--transcript", "/nope"],
                           input=json.dumps(payload), capture_output=True, text=True, env=env, cwd=str(d))
        self.assertEqual(r.returncode, 0, r.stderr)
        srcs = store.load_milestones("my-repo-1", "tp")[0].conclusions[0].sources
        self.assertEqual([s.ref for s in srcs], ["a.txt", "a.txt"])

    def test_query_fp_computed_when_none(self):
        d = self.repo()
        mod = self.fake_fresh()
        mod.fingerprint = lambda src, cwd: "sha256:Q"
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("aimem_cli3", str(AIMEM))
        spec = importlib.util.spec_from_loader("aimem_cli3", loader)
        cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cli)
        out = cli._resolve_sources([T.Source("query", "grep:x", "none", "."), T.Source("web", "u", "none")], str(d))
        self.assertEqual((out[0].fp, out[1].fp), ("sha256:Q", "none"))

    def test_write_and_producers(self):
        d, r = self.write()
        self.assertEqual(r.returncode, 0, r.stderr)
        path = Path(r.stdout.strip())
        self.assertTrue(path.exists())
        m = store.load_milestones("my-repo-1", "tp")[0]
        self.assertEqual(m.producer.served, "m1")
        self.assertEqual(m.trigger, "idle")
        c = m.conclusions
        self.assertEqual((c[0].producer.served, c[0].producer.agent), ("m1", "main"))
        self.assertEqual((c[1].producer.served, c[1].producer.effort, c[1].producer.agent), ("sub-m", "low", "ab12"))
        self.assertEqual(c[2].producer.served, "given")
        self.assertTrue(all(x.id.startswith("C-") and x.created for x in c))
        r2 = self.run_cli("write", "--cwd", str(d), "--topic", "tp", "--trigger", "idle",
                          "--session-id", "S1", "--transcript", self.transcript(), stdin=json.dumps(self.PAYLOAD))
        self.assertEqual(store.load_milestones("my-repo-1", "tp")[1].prev, m.id, r2.stderr)

    def test_write_bad_json(self):
        d = self.repo()
        r = self.run_cli("write", "--cwd", str(d), "--topic", "tp", "--trigger", "idle",
                         "--session-id", "S", "--transcript", "/nope", stdin="{nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("JSON", r.stderr)

    def test_write_bad_shape(self):
        d = self.repo()
        r = self.run_cli("write", "--cwd", str(d), "--topic", "tp", "--trigger", "idle",
                         "--session-id", "S", "--transcript", "/nope", stdin='{"conclusions":[{"title":"x"}]}')
        self.assertEqual(r.returncode, 2)

    def test_head_rebuilds_when_missing(self):
        d, _ = self.write()
        head = store.topic_dir("my-repo-1", "tp") / "HEAD.md"
        head.unlink()
        r = self.run_cli("head", "--cwd", str(d), "--topic", "tp")
        self.assertEqual(r.returncode, 0)
        self.assertIn("3 live", r.stdout)
        self.assertTrue(head.exists())

    def test_stale_delegates_lazily(self):
        stub = self.tmp / "stub"
        (stub / "aimem").mkdir(parents=True)
        calls = []
        fake = "def report(project, topic, cwd, current):\n    return ['%s %s %s' % (project, topic, current and (current.served, current.effort)), 'OK 0 live, 0 need attention']\n"
        # Run main() in-process with a mocked fresh module.
        mod = self.fake_fresh()
        exec(fake, mod.__dict__)
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("aimem_cli", str(AIMEM))
        spec = importlib.util.spec_from_loader("aimem_cli", loader)
        cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cli)
        import contextlib
        import io
        out = io.StringIO()
        d = self.repo()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["stale", "--cwd", str(d), "--topic", "tp", "--current-model", "opus", "--current-effort", "high"])
        self.assertEqual(rc, 0)
        self.assertIn("my-repo-1 tp ('opus', 'high')", out.getvalue())
        self.assertIn("OK 0 live", out.getvalue())
        self.assertEqual(calls, [])

    def test_verify_in_process(self):
        d, _ = self.write()
        old = {c.title: c for c, _ in store.live_conclusions("my-repo-1", "tp")}
        mod = self.fake_fresh()
        mod.fingerprint = lambda src, cwd: "git:NEW"
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("aimem_cli2", str(AIMEM))
        spec = importlib.util.spec_from_loader("aimem_cli2", loader)
        cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cli)
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(["verify", "--cwd", str(d), "--topic", "tp", "--ids", old["T1"].id,
                           "--transcript", self.transcript()])
        self.assertEqual(rc, 0)
        live = {c.title: c for c, _ in store.live_conclusions("my-repo-1", "tp")}
        self.assertEqual(len(live), 3)
        self.assertNotEqual(live["T1"].id, old["T1"].id)
        self.assertEqual(live["T1"].sources[0].fp, "git:NEW")
        self.assertEqual(live["T1"].supersedes, [old["T1"].id])
        self.assertTrue(live["T1"].verified)
        self.assertEqual(live["T1"].verified_by.served, "m1")
        ms = store.load_milestones("my-repo-1", "tp")
        self.assertEqual(ms[-1].trigger, "manual")

    def test_write_fingerprints_files_and_stale_detects_edit(self):
        d = self.repo()
        f = d / "src.py"
        f.write_text("one\n")
        payload = {"summary": "s", "keywords": [], "conclusions": [
            {"title": "T", "kind": "finding", "body": {"conclusion": "z"},
             "sources": [{"kind": "file", "ref": "src.py"}, {"kind": "linear", "ref": "L-1", "fp": "updated:x"}]}]}
        r = self.run_cli("write", "--cwd", str(d), "--topic", "tp", "--trigger", "idle",
                         "--session-id", "S1", "--transcript", self.transcript(), stdin=json.dumps(payload))
        self.assertEqual(r.returncode, 0, r.stderr)
        srcs = store.load_milestones("my-repo-1", "tp")[0].conclusions[0].sources
        self.assertEqual(srcs[0].ref, "src.py")
        self.assertTrue(srcs[0].fp.startswith("git:"), srcs[0].fp)
        self.assertEqual(srcs[1].fp, "updated:x")
        f.write_text("two\n")
        r = self.run_cli("stale", "--cwd", str(d), "--topic", "tp")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any(l.startswith("STALE C-") for l in r.stdout.splitlines()), r.stdout)

    def test_verify_unknown_id_exit2(self):
        d, _ = self.write()
        r = self.run_cli("verify", "--cwd", str(d), "--topic", "tp", "--ids", "C-deadbeef",
                         "--transcript", self.transcript())
        self.assertEqual(r.returncode, 2)
        self.assertIn("C-deadbeef", r.stderr)

    def test_missing_args_exit2(self):
        self.assertEqual(self.run_cli("head").returncode, 2)


if __name__ == "__main__":
    unittest.main()
