"""Repository-relative file references, shared by the writer (bin/aimem) and freshness.

A conclusion about a tracked file is a claim about the repository, not about one
checkout's absolute path. Storing tracked files relative to the repo root and
resolving them against the *current* checkout means a second clone or worktree
fingerprints its own copy instead of silently validating the original one.
Files outside any repository stay absolute: they have no checkout to move with.
"""
from __future__ import annotations

import os
import subprocess
from typing import Optional


def repo_root(cwd: str) -> Optional[str]:
    """Real path of the current checkout's root, so refs follow the worktree in use; None outside git."""
    try:
        r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    top = r.stdout.strip() if r.returncode == 0 else ""
    return os.path.realpath(top) if top else None


def _real(path: str) -> str:
    """Resolve symlinked directories (macOS /var -> /private/var) but keep the file's own name,
    so a path compares equal to git's realpath'd toplevel."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def to_stored_ref(ref: str, cwd: str) -> str:
    """Form a file ref is persisted in: repo-relative inside the cwd's repo, absolute otherwise.

    A relative `ref` is taken relative to `cwd` (made absolute first, so `--cwd .` is safe).
    """
    path = _real(os.path.normpath(ref if os.path.isabs(ref) else os.path.join(os.path.abspath(cwd), ref)))
    root = repo_root(cwd)
    if root:
        rel = os.path.relpath(path, root)
        if rel != "." and not rel.startswith(".." + os.sep) and rel != "..":
            return rel
    return path


def resolve_ref(ref: str, cwd: str) -> Optional[str]:
    """Absolute path to fingerprint for a stored ref; None when a repo-relative ref has no repo to resolve in."""
    if os.path.isabs(ref):
        return ref
    root = repo_root(cwd)
    return os.path.join(root, ref) if root else None
