"""Freshness checks: detect stale conclusions from cheap fingerprints.

Nothing here reads or prints source content; only fingerprints and ids leave
this module, so a stale-check costs almost no context.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import urllib.request
from typing import Dict, List, Optional, Set, Tuple

from . import paths
from .types import EFFORT_ORDER, MODEL_ORDER, Conclusion, Milestone, Producer, Source

WEB_TIMEOUT_SECONDS = 5
MAX_QUERY_FILE_BYTES = 2 * 1024 * 1024


def _sha256_of(path: str) -> str:
    """Hash in chunks so large files never load fully into memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def _git_blob_sha(path: str) -> str:
    """git hash-object works outside a repo, so one mechanism covers every file."""
    try:
        out = subprocess.run(["git", "hash-object", path], capture_output=True,
                             text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    sha = out.stdout.strip()
    return "git:" + sha if sha else "unknown"


def _file_fingerprint(src: Source, cwd: str) -> str:
    """Honour the hash scheme the source was stored with so comparisons are like for like."""
    path = paths.resolve_ref(src.ref, cwd)
    if path is None:
        return "unknown"
    if not os.path.isfile(path):
        return "missing"
    if src.fp.startswith("sha256:"):
        try:
            return _sha256_of(path)
        except OSError:
            return "unknown"
    return _git_blob_sha(path)


def _web_fingerprint(src: Source) -> str:
    """A HEAD request avoids downloading the body; any failure is 'unknown', never stale."""
    try:
        req = urllib.request.Request(src.ref, method="HEAD")
        with urllib.request.urlopen(req, timeout=WEB_TIMEOUT_SECONDS) as resp:
            headers = resp.headers
            etag = headers.get("ETag")
            if etag:
                return "etag:" + etag
            last = headers.get("Last-Modified")
            if last:
                return "lastmod:" + last
    except Exception:
        pass
    return "unknown"


def _candidate_files(root: str, scope: str, in_git: bool) -> Optional[List[str]]:
    """Repo-relative paths under scope; git's view when in a repo so ignored files never count."""
    if in_git:
        try:
            r = subprocess.run(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", scope],
                cwd=root, capture_output=True, text=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError):
            return None
        return [p for p in r.stdout.split("\0") if p]
    out: List[str] = []
    base = os.path.join(root, scope)
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            out.append(os.path.relpath(os.path.join(dirpath, f), root))
    return out


def _query_fingerprint(src: Source, cwd: str) -> str:
    """Hash of the set of files matching a grep regex, so added or removed matches show as change."""
    scope = src.loc or "."
    if (not src.ref.startswith("grep:") or src.fp.startswith("snapshot:")
            or os.path.isabs(scope) or ".." in scope.split(os.sep)):
        return "unknown"
    try:
        rx = re.compile(src.ref[len("grep:"):])
    except re.error:
        return "unknown"
    root = paths.repo_root(cwd)
    files = _candidate_files(root or cwd, scope, root is not None)
    if files is None:
        return "unknown"
    hits = []
    for rel in files:
        full = os.path.join(root or cwd, rel)
        try:
            if os.path.getsize(full) > MAX_QUERY_FILE_BYTES:
                continue
            with open(full, encoding="utf-8", errors="ignore") as f:
                if rx.search(f.read()):
                    hits.append(rel)
        except OSError:
            continue
    return "sha256:" + hashlib.sha256("\n".join(sorted(hits)).encode("utf-8")).hexdigest()


def fingerprint(src: Source, cwd: str) -> str:
    """Current fingerprint of a source; kinds checked by the model return the stored fp."""
    if src.kind == "file":
        return _file_fingerprint(src, cwd)
    if src.kind == "web":
        return _web_fingerprint(src)
    if src.kind == "query":
        return _query_fingerprint(src, cwd)
    return src.fp


def _rank(p: Producer) -> Tuple[Optional[int], Optional[int]]:
    """Family and effort rank; served falls back to requested when the transcript lacked it."""
    model = p.served if p.served != "unknown" else p.requested
    fam = next((i for i, f in enumerate(MODEL_ORDER) if f in model), None)
    eff = EFFORT_ORDER.index(p.effort) if p.effort in EFFORT_ORDER else None
    return fam, eff


def is_stronger(cur: Producer, old: Producer) -> bool:
    """True only when re-verification is worth it: a higher family, or same family and higher effort."""
    cf, ce = _rank(cur)
    of, oe = _rank(old)
    if None in (cf, ce, of, oe):
        return False
    if cf != of:
        return cf > of
    return ce > oe


def _under(path: str, root: Optional[str]) -> bool:
    """String-prefix containment on a path boundary; no filesystem access."""
    if not root:
        return False
    root = root.rstrip(os.sep)
    return path == root or path.startswith(root + os.sep)


def _unknown_reason(src: Source, cwd: str) -> str:
    """Why a fingerprint could not be obtained, so the reader knows what to fix."""
    if src.kind == "file":
        return "no repository" if paths.resolve_ref(src.ref, cwd) is None else "hash failed"
    if src.kind == "web":
        return "no validator"
    return "unsupported query"


def _source_lines(c: Conclusion, cwd: str, old_root: Optional[str] = None,
                  cur_root: Optional[str] = None) -> List[str]:
    """STALE/MISSING/UNKNOWN/ELSEWHERE/REMOTE lines for one conclusion's sources."""
    lines = []
    for s in c.sources:
        tag = "%s:%s" % (s.kind, s.ref)
        if s.kind == "linear":
            lines.append("REMOTE %s linear:%s since %s" % (c.id, s.ref, s.fp))
        elif s.kind == "other":
            lines.append("UNKNOWN %s %s (unchecked source)" % (c.id, tag))
        elif s.kind in ("file", "web", "query"):
            if (s.kind == "file" and os.path.isabs(s.ref) and _under(s.ref, old_root)
                    and not _under(s.ref, cur_root)):
                lines.append("ELSEWHERE %s %s (recorded in %s, current checkout %s)"
                             % (c.id, tag, old_root, cur_root))
                continue
            cur = fingerprint(s, cwd)
            if cur == "missing":
                lines.append("MISSING %s %s" % (c.id, tag))
            elif cur == "unknown":
                lines.append("UNKNOWN %s %s (%s)" % (c.id, tag, _unknown_reason(s, cwd)))
            elif s.fp == "none":
                lines.append("UNKNOWN %s %s (not fingerprinted)" % (c.id, tag))
            elif cur != s.fp:
                lines.append("STALE %s %s (%s -> %s)" % (c.id, tag, s.fp, cur))
    return lines


def _upgrade_line(c: Conclusion, current: Optional[Producer]) -> Optional[str]:
    """Judge against the latest verifier, since that is who last vouched for the conclusion."""
    if current is None:
        return None
    old = c.verified_by or c.producer
    if not is_stronger(current, old):
        return None
    return "UPGRADE %s was %s/%s now %s/%s" % (
        c.id, old.served, old.effort, current.served, current.effort)


def _successors(milestones: List[Milestone]) -> Tuple[Dict[str, Conclusion], Dict[str, List[str]]]:
    """All conclusions by id and old id -> ids superseding it, across every milestone."""
    allc: Dict[str, Conclusion] = {}
    succ: Dict[str, List[str]] = {}
    for m in milestones:
        for c in m.conclusions:
            allc[c.id] = c
            for old in c.supersedes:
                succ.setdefault(old, []).append(c.id)
    return allc, succ


def _live_descendants(start: str, succ: Dict[str, List[str]], live_ids: Set[str]) -> List[str]:
    """Live conclusions reachable through supersedes links; the visited set stops cycles."""
    seen = {start}
    stack = [start]
    found: List[str] = []
    while stack:
        for n in succ.get(stack.pop(), []):
            if n in seen:
                continue
            seen.add(n)
            if n in live_ids:
                found.append(n)
            else:
                stack.append(n)
    return sorted(found)


def _dep_edges(live: List[Conclusion], project: str, topic: str,
               affected: Set[str]) -> Tuple[List[Tuple[str, str, Optional[str]]], List[str]]:
    """Resolve each dependency to a live target edge (X, target, via) or an immediate DEP line.

    A re-verification keeps the body so it aliases to the live successor; a
    correction, an expiry or a fork cannot be trusted and flags the dependent.
    """
    live_ids = {c.id for c in live}
    edges: List[Tuple[str, str, Optional[str]]] = []
    lines: List[str] = []
    allc: Dict[str, Conclusion] = {}
    succ: Dict[str, List[str]] = {}
    if any(d not in live_ids for c in live for d in c.depends_on):
        from . import store  # lazy, same as report()
        allc, succ = _successors(store.load_milestones(project, topic))
    for c in live:
        for d in c.depends_on:
            if d in live_ids:
                edges.append((c.id, d, None))
                continue
            desc = _live_descendants(d, succ, live_ids)
            if not desc:
                lines.append("DEP %s depends on unavailable %s" % (c.id, d))
            elif len(desc) > 1:
                lines.append("DEP %s depends on ambiguous %s (now %s)" % (c.id, d, ", ".join(desc)))
            elif d in allc and allc[d].body == allc[desc[0]].body:
                edges.append((c.id, desc[0], d))
                continue
            else:
                lines.append("DEP %s depends on superseded %s (now %s)" % (c.id, d, desc[0]))
            affected.add(c.id)
    return edges, lines


def _propagate(edges: List[Tuple[str, str, Optional[str]]], affected: Set[str]) -> List[str]:
    """Flag dependents of flagged targets to a fixed point; the seen set makes cycles terminate."""
    lines: List[str] = []
    seen: Set[Tuple[str, str]] = set()
    changed = True
    while changed:
        changed = False
        for x, target, via in edges:
            if target in affected and (x, target) not in seen:
                seen.add((x, target))
                lines.append("DEP %s depends on stale %s%s" % (x, target, " (via %s)" % via if via else ""))
                affected.add(x)
                changed = True
    return lines


def _roots_for(m: Milestone, cache: Dict[str, Optional[str]]) -> Optional[str]:
    """Checkout the milestone was written in: recorded root, else the root of its recorded cwd."""
    root = m.session.get("root")
    if root:
        return root
    cwd = m.session.get("cwd")
    if not cwd:
        return None
    if cwd not in cache:
        cache[cwd] = paths.repo_root(cwd)
    return cache[cwd]


FLAGGING = ("STALE", "MISSING", "UPGRADE", "UNKNOWN", "ELSEWHERE")


def report(project: str, topic: str, cwd: str, current: Optional[Producer]) -> List[str]:
    """One line per live conclusion needing attention, sorted by id, then an OK summary."""
    from . import store  # lazy: the store imports are not needed for fingerprints alone

    pairs = store.live_conclusions(project, topic)
    live = [c for c, _ in pairs]
    cur_root = paths.repo_root(cwd)
    root_cache: Dict[str, Optional[str]] = {}
    by_id: Dict[str, List[str]] = {}
    affected: Set[str] = set()
    for c, m in pairs:
        lines = _source_lines(c, cwd, _roots_for(m, root_cache), cur_root)
        up = _upgrade_line(c, current)
        if up:
            lines.append(up)
        if any(l.split(" ", 1)[0] in FLAGGING for l in lines):
            affected.add(c.id)
        if lines:
            by_id.setdefault(c.id, []).extend(lines)
    edges, dep_lines = _dep_edges(live, project, topic, affected)
    for line in dep_lines + _propagate(edges, affected):
        by_id.setdefault(line.split(" ")[1], []).append(line)
    out = [l for cid in sorted(by_id) for l in by_id[cid]]
    out.append("OK %d live, %d need attention" % (len(live), len(by_id)))
    return out
