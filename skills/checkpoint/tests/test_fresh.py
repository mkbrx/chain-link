"""Tests for aimem.fresh: change detection that never reads source content."""
import hashlib
import os
import tempfile
import unittest
from unittest import mock

from aimem import fresh
from aimem.types import Conclusion, Milestone, Producer, Source


def P(served="claude-opus-4", effort="medium", requested="unknown"):
    return Producer(served=served, requested=requested, effort=effort)


def C(cid, sources=None, deps=None, producer=None, verified_by=None):
    return Conclusion(
        id=cid, title="t", kind="finding", body={}, sources=sources or [],
        producer=producer or P(), depends_on=deps or [], verified_by=verified_by,
    )


def M():
    return Milestone(id="M-1", prev=None, topic="t", project="p", trigger="manual",
                     session={}, producer=P(), keywords=[], summary="s", conclusions=[])


def run_report(concs, current=None, history=None):
    live = [(c, M()) for c in concs]
    m = M()
    m.conclusions = list(history or []) + list(concs)
    with mock.patch("aimem.store.live_conclusions", return_value=live), mock.patch(
        "aimem.store.load_milestones", return_value=[m]
    ):
        return fresh.report("p", "t", "/tmp", current)


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, "a.txt")
        with open(self.path, "w") as f:
            f.write("one")

    def test_git_changes_with_content(self):
        s = Source("file", self.path)
        a = fresh.fingerprint(s, self.d)
        self.assertTrue(a.startswith("git:"))
        with open(self.path, "w") as f:
            f.write("two")
        self.assertNotEqual(a, fresh.fingerprint(s, self.d))

    def test_missing(self):
        os.remove(self.path)
        self.assertEqual(fresh.fingerprint(Source("file", self.path), self.d), "missing")

    def test_sha256_mode(self):
        s = Source("file", self.path, fp="sha256:abc")
        want = "sha256:" + hashlib.sha256(b"one").hexdigest()
        self.assertEqual(fresh.fingerprint(s, self.d), want)

    def test_web_unknown_on_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertEqual(fresh.fingerprint(Source("web", "http://x"), self.d), "unknown")

    def test_web_prefers_etag_then_lastmod(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.headers = {"ETag": '"v1"', "Last-Modified": "Mon"}
        with mock.patch("urllib.request.urlopen", return_value=resp):
            self.assertEqual(fresh.fingerprint(Source("web", "http://x"), self.d), 'etag:"v1"')
        resp.headers = {"Last-Modified": "Mon"}
        with mock.patch("urllib.request.urlopen", return_value=resp):
            self.assertEqual(fresh.fingerprint(Source("web", "http://x"), self.d), "lastmod:Mon")

    def test_passthrough_kinds(self):
        for k in ("linear", "chat", "other"):
            self.assertEqual(fresh.fingerprint(Source(k, "r", fp="updated:z"), self.d), "updated:z")


class IsStrongerTests(unittest.TestCase):
    def test_higher_family(self):
        self.assertTrue(fresh.is_stronger(P("claude-opus-4", "low"), P("claude-sonnet-4", "high")) )

    def test_same_family_higher_effort(self):
        self.assertTrue(fresh.is_stronger(P("claude-opus-4", "high"), P("claude-opus-4", "medium")))

    def test_same_family_same_effort(self):
        self.assertFalse(fresh.is_stronger(P("claude-opus-4", "high"), P("claude-opus-4", "high")))

    def test_lower_family_higher_effort(self):
        self.assertFalse(fresh.is_stronger(P("claude-sonnet-4", "max"), P("claude-opus-4", "low")))

    def test_unknown_either_side(self):
        self.assertFalse(fresh.is_stronger(P("gpt-x", "high"), P("claude-opus-4", "low")))
        self.assertFalse(fresh.is_stronger(P("claude-opus-4", "high"), P("gpt-x", "low")))
        self.assertFalse(fresh.is_stronger(P("claude-opus-4", "unknown"), P("claude-opus-4", "low")))
        self.assertFalse(fresh.is_stronger(P("claude-opus-4", "high"), P("claude-opus-4", "unknown")))

    def test_requested_fallback(self):
        cur = P("unknown", "low", requested="claude-opus-4")
        self.assertTrue(fresh.is_stronger(cur, P("claude-sonnet-4", "low")))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, "a.txt")
        with open(self.path, "w") as f:
            f.write("one")
        self.fp = fresh.fingerprint(Source("file", self.path), self.d)

    def test_clean(self):
        c = C("C-1", [Source("file", self.path, self.fp)])
        self.assertEqual(run_report([c]), ["OK 1 live, 0 need attention"])

    def test_stale_and_missing(self):
        a = C("C-a", [Source("file", self.path, "git:old")])
        b = C("C-b", [Source("file", self.path + ".gone", "git:x")])
        out = run_report([b, a])
        self.assertEqual(out[0], "STALE C-a file:%s (git:old -> %s)" % (self.path, self.fp))
        self.assertEqual(out[1], "MISSING C-b file:%s.gone" % self.path)
        self.assertEqual(out[-1], "OK 2 live, 2 need attention")

    def test_unknown_web_not_stale(self):
        c = C("C-1", [Source("web", "http://x", "etag:a")])
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            out = run_report([c])
        self.assertEqual(out, ["UNKNOWN C-1 web:http://x (no validator)",
                               "OK 1 live, 1 need attention"])

    def test_remote_and_chat(self):
        c = C("C-1", [Source("linear", "LIN-1", "updated:2026-12-14T09:12Z"),
                      Source("chat", "session:s#m", "none")])
        out = run_report([c])
        self.assertEqual(out[0], "REMOTE C-1 linear:LIN-1 since updated:2026-12-14T09:12Z")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[1], "OK 1 live, 1 need attention")

    def test_upgrade(self):
        c = C("C-1", producer=P("claude-sonnet-4", "low"))
        out = run_report([c], current=P("claude-opus-4", "high"))
        self.assertEqual(out[0], "UPGRADE C-1 was claude-sonnet-4/low now claude-opus-4/high")
        self.assertEqual(run_report([c], current=None), ["OK 1 live, 0 need attention"])

    def test_dep_transitive(self):
        a = C("C-a", [Source("file", self.path, "git:old")])
        b = C("C-b", deps=["C-a"])
        c = C("C-c", deps=["C-b"])
        out = run_report([c, b, a])
        self.assertIn("DEP C-b depends on stale C-a", out)
        self.assertIn("DEP C-c depends on stale C-b", out)
        self.assertEqual(out[-1], "OK 3 live, 3 need attention")

    def test_dep_cycle_terminates_and_keeps_all_lines(self):
        a = C("C-a", [Source("file", self.path, "git:old")], deps=["C-b"])
        b = C("C-b", deps=["C-a"])
        out = run_report([a, b])
        self.assertEqual(out[0][:5], "STALE")
        self.assertIn("DEP C-a depends on stale C-b", out)
        self.assertIn("DEP C-b depends on stale C-a", out)
        self.assertEqual(out[-1], "OK 2 live, 2 need attention")

    def test_dep_cycle_without_stale(self):
        a = C("C-a", deps=["C-b"])
        b = C("C-b", deps=["C-a"])
        self.assertEqual(run_report([a, b]), ["OK 2 live, 0 need attention"])


class SupersededDepTests(unittest.TestCase):
    def _c(self, cid, body, deps=None, sup=None):
        c = C(cid, deps=deps)
        c.body = body
        c.supersedes = sup or []
        return c

    def test_corrected_predecessor(self):
        old = self._c("C-old", {"conclusion": "a"})
        new = self._c("C-new", {"conclusion": "b"}, sup=["C-old"])
        dep = self._c("C-dep", {}, deps=["C-old"])
        out = run_report([new, dep], history=[old])
        self.assertIn("DEP C-dep depends on superseded C-old (now C-new)", out)
        self.assertEqual(out[-1], "OK 2 live, 1 need attention")

    def test_verified_predecessor_silent(self):
        old = self._c("C-old", {"conclusion": "a"})
        new = self._c("C-new", {"conclusion": "a"}, sup=["C-old"])
        dep = self._c("C-dep", {}, deps=["C-old"])
        self.assertEqual(run_report([new, dep], history=[old]), ["OK 2 live, 0 need attention"])

    def test_chain_compares_final(self):
        c1 = self._c("C-1", {"x": "a"})
        c2 = self._c("C-2", {"x": "a"}, sup=["C-1"])
        c3 = self._c("C-3", {"x": "b"}, sup=["C-2"])
        dep = self._c("C-dep", {}, deps=["C-1"])
        out = run_report([c3, dep], history=[c1, c2])
        self.assertIn("DEP C-dep depends on superseded C-1 (now C-3)", out)

    def test_unknown_id(self):
        dep = self._c("C-dep", {}, deps=["C-gone"])
        out = run_report([dep])
        self.assertIn("DEP C-dep depends on unavailable C-gone", out)
        self.assertEqual(out[-1], "OK 1 live, 1 need attention")


class UnknownSourceTests(unittest.TestCase):
    def test_reasons(self):
        cases = [
            (Source("file", "rel.txt", "git:x"), "file:rel.txt (no repository)"),
            (Source("file", "/tmp/x", "none"), None),
            (Source("query", "grep:x", "snapshot:2026-01-01"), "query:grep:x (unsupported query)"),
            (Source("other", "thing", "none"), "other:thing (unchecked source)"),
        ]
        for src, want in cases:
            with mock.patch("aimem.paths.repo_root", return_value=None):
                out = run_report([C("C-1", [src])])
            if want:
                self.assertEqual(out[0], "UNKNOWN C-1 " + want)
                self.assertEqual(out[-1], "OK 1 live, 1 need attention")

    def test_fp_none_is_not_fingerprinted(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "a")
        open(p, "w").write("x")
        out = run_report([C("C-1", [Source("file", p, "none")])])
        self.assertEqual(out[0], "UNKNOWN C-1 file:%s (not fingerprinted)" % p)

    def test_git_hash_failure_unknown(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "a")
        open(p, "w").write("x")
        with mock.patch("subprocess.run", side_effect=OSError):
            out = run_report([C("C-1", [Source("file", p, "git:x")])])
        self.assertEqual(out[0], "UNKNOWN C-1 file:%s (hash failed)" % p)

    def test_unknown_propagates(self):
        a = C("C-a", [Source("other", "t")])
        b = C("C-b", deps=["C-a"])
        out = run_report([a, b])
        self.assertIn("DEP C-b depends on stale C-a", out)

    def test_elsewhere(self):
        m = M()
        m.session = {"root": "/old/repo"}
        c = C("C-1", [Source("file", "/old/repo/a.py", "git:x")])
        with mock.patch("aimem.store.live_conclusions", return_value=[(c, m)]), mock.patch(
            "aimem.store.load_milestones", return_value=[]
        ), mock.patch("aimem.paths.repo_root", return_value="/new/repo"):
            out = fresh.report("p", "t", "/new/repo", None)
        self.assertEqual(out[0], "ELSEWHERE C-1 file:/old/repo/a.py "
                                 "(recorded in /old/repo, current checkout /new/repo)")


class QueryFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        for name, text in (("a.py", "foo = 1"), ("b.py", "bar = 2")):
            with open(os.path.join(self.d, name), "w") as f:
                f.write(text)

    def test_matches_set_changes(self):
        s = Source("query", "grep:foo")
        a = fresh.fingerprint(s, self.d)
        self.assertTrue(a.startswith("sha256:"))
        with open(os.path.join(self.d, "b.py"), "w") as f:
            f.write("foo")
        self.assertNotEqual(a, fresh.fingerprint(s, self.d))

    def test_unsupported(self):
        self.assertEqual(fresh.fingerprint(Source("query", "grep:("), self.d), "unknown")
        self.assertEqual(fresh.fingerprint(Source("query", "ls"), self.d), "unknown")
        self.assertEqual(fresh.fingerprint(Source("query", "grep:x", "snapshot:z"), self.d), "unknown")

    def test_stale_line(self):
        s = Source("query", "grep:foo")
        fp = fresh.fingerprint(s, self.d)
        s.fp = fp
        c = C("C-1", [s])
        with mock.patch("aimem.store.live_conclusions", return_value=[(c, M())]):
            self.assertEqual(fresh.report("p", "t", self.d, None)[-1], "OK 1 live, 0 need attention")
            with open(os.path.join(self.d, "b.py"), "w") as f:
                f.write("foo")
            out = fresh.report("p", "t", self.d, None)
        self.assertTrue(out[0].startswith("STALE C-1 query:grep:foo (%s -> sha256:" % fp))


class AliasDepTests(unittest.TestCase):
    def test_alias_propagates_through_chain(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "a")
        open(p, "w").write("x")
        a = C("C-A")
        a.body = {"k": "v"}
        a2 = C("C-A2", [Source("file", p, "git:old")])
        a2.body = {"k": "v"}
        a2.supersedes = ["C-A"]
        b = C("C-B", deps=["C-A"])
        c = C("C-C", deps=["C-B"])
        out = run_report([a2, b, c], history=[a])
        self.assertIn("DEP C-B depends on stale C-A2 (via C-A)", out)
        self.assertIn("DEP C-C depends on stale C-B", out)
        self.assertEqual(out[-1], "OK 3 live, 3 need attention")

    def test_ambiguous_and_unavailable(self):
        a = C("C-A")
        x = C("C-X")
        x.supersedes = ["C-A"]
        y = C("C-Y")
        y.supersedes = ["C-A"]
        b = C("C-B", deps=["C-A"])
        out = run_report([x, y, b], history=[a])
        self.assertIn("DEP C-B depends on ambiguous C-A (now C-X, C-Y)", out)


if __name__ == "__main__":
    unittest.main()
