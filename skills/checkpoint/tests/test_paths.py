"""Tests for aimem.paths: refs follow the checkout in use, not the one they were written in."""
import os
import subprocess
import tempfile
import unittest

from aimem import paths


def _repo(parent, name):
    d = os.path.join(parent, name)
    os.makedirs(os.path.join(d, "src"))
    subprocess.run(["git", "init", "-q", d], check=True)
    return os.path.realpath(d)


class PathsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.r1 = _repo(os.path.join(self.tmp, "a"), "repo")
        self.r2 = _repo(os.path.join(self.tmp, "b"), "repo")

    def test_tracked_file_stored_relative(self):
        self.assertEqual(paths.to_stored_ref(os.path.join(self.r1, "src", "x.py"), self.r1), "src/x.py")

    def test_relative_ref_with_dot_cwd(self):
        old = os.getcwd()
        os.chdir(os.path.join(self.r1, "src"))
        try:
            self.assertEqual(paths.to_stored_ref("x.py", "."), "src/x.py")
        finally:
            os.chdir(old)

    def test_external_file_stays_absolute(self):
        ext = os.path.join(self.tmp, "outside.txt")
        self.assertEqual(paths.to_stored_ref(ext, self.r1), os.path.realpath(ext))

    def test_outside_git_absolute(self):
        self.assertTrue(os.path.isabs(paths.to_stored_ref("f.txt", self.tmp)))

    def test_resolve_uses_current_checkout(self):
        self.assertEqual(paths.resolve_ref("src/x.py", self.r2), os.path.join(self.r2, "src/x.py"))

    def test_resolve_absolute_unchanged_and_no_repo_none(self):
        self.assertEqual(paths.resolve_ref("/abs/f", self.r2), "/abs/f")
        self.assertIsNone(paths.resolve_ref("src/x.py", self.tmp))


if __name__ == "__main__":
    unittest.main()
