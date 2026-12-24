"""File-based milestone store: slugs, ids, milestone files, HEAD index, transcript producers.

Files are canonical and plain Markdown so `rg` is the search engine; nothing here
needs more than the standard library.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import paths
from . import types as T
from .types import Conclusion, Milestone, Producer, Source

_ISO = "%Y-%m-%dT%H:%M:%SZ"
_HEADING = re.compile(r"^## (C-[0-9a-f]{8}) (.*)$")


def _root() -> Path:
    """Resolve the store root at call time so tests and hooks can redirect it per process."""
    env = os.environ.get("AI_MEMORY_ROOT")
    return Path(env) if env else T.AI_MEMORY_ROOT


def now_iso(now: Optional[datetime] = None) -> str:
    """Single timestamp format for every created/verified field, so strings sort chronologically."""
    return (now or datetime.now(timezone.utc)).strftime(_ISO)


def _parse_iso(s: str) -> Optional[datetime]:
    """Tolerate hand-edited or minute-resolution stamps; None means unparseable (treated as expired)."""
    for fmt in (_ISO, "%Y-%m-%dT%H:%MZ"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def _git(cwd: str, *args: str) -> str:
    """Run git quietly; any failure (not a repo, no git) is an empty string so callers can fall back."""
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def slugify(text: str) -> str:
    """Keep paths and rg patterns predictable by restricting names to [a-z0-9-]."""
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")


def project_slug(cwd: str) -> str:
    """Name the project after the main worktree so linked worktrees in differently named dirs share one store."""
    common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("/")
    base = ""
    if common:
        if os.path.basename(common) == ".git":
            base = os.path.basename(os.path.dirname(common))
        else:
            name = os.path.basename(common)
            base = name[:-4] if name.endswith(".git") else name
    if not base:
        top = _git(cwd, "rev-parse", "--show-toplevel")
        base = os.path.basename(top or os.path.abspath(cwd).rstrip("/"))
    return slugify(base) or "unknown"


def _sid(session_id: Optional[str]) -> str:
    """State file names embed the session id, so strip anything that could escape the state dir."""
    return re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")


def state_dir() -> Path:
    """Per-session hook state lives beside the store, resolved at call time like the root."""
    return _root() / ".state"


def _atomic_write(path: Path, text: str) -> None:
    """Readers (hooks) must never see a half-written state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def current_root(cwd: str) -> str:
    """Identify the checkout so a topic saved in one clone is not applied in another of the same name."""
    return paths.repo_root(cwd) or os.path.realpath(cwd)


def session_topic(cwd: str, session_id: Optional[str]) -> Optional[str]:
    """Topic recorded for this session, honoured only for the same project and checkout."""
    sid = _sid(session_id)
    if not sid:
        return None
    try:
        text = (state_dir() / ("topic." + sid)).read_text(encoding="utf-8")
    except OSError:
        return None
    cols = text.rstrip("\n").split("\t")
    if len(cols) < 2 or cols[0] != project_slug(cwd) or not slugify(cols[1]):
        return None
    if len(cols) >= 3 and cols[2] != current_root(cwd):
        return None
    return slugify(cols[1])


def record_topic(cwd: str, session_id: str, topic: str) -> None:
    """Persist the resolved choice so later no-arg lookups in this session agree with it."""
    sid = _sid(session_id)
    if not sid:
        raise ValueError("--record needs a non-empty --session-id")
    _atomic_write(state_dir() / ("topic." + sid),
                  "%s\t%s\t%s\n" % (project_slug(cwd), topic, current_root(cwd)))


def mark_checkpointed(session_id: str) -> None:
    """Tell the idle hook this session saved, and clear any pending wake so it stops nagging."""
    sid = _sid(session_id)
    if not sid:
        return
    _atomic_write(state_dir() / ("checkpointed." + sid), "%d\n" % int(datetime.now(timezone.utc).timestamp()))
    try:
        (state_dir() / ("pending." + sid)).unlink()
    except OSError:
        pass


def resolve_topic(cwd: str, arg: Optional[str], session_id: Optional[str] = None) -> Optional[str]:
    """Explicit topic, then validated session state, then branch; None on trunk/detached/no-git so the user is asked."""
    if arg and slugify(arg):
        return slugify(arg)
    saved = session_topic(cwd, session_id)
    if saved:
        return saved
    branch = _git(cwd, "branch", "--show-current")
    if not branch or branch in T.TRUNK_BRANCHES:
        return None
    return slugify(branch) or None


def topic_dir(project: str, topic: str) -> Path:
    """Single place that knows the on-disk layout."""
    return _root() / project / "milestones" / topic


def new_id(prefix: str) -> str:
    """Random suffix instead of a counter so concurrent sessions cannot collide."""
    h = secrets.token_hex(4)
    if prefix == "M":
        return "M-%s-%s" % (datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ"), h)
    return "%s-%s" % (prefix, h)


# ---------------------------------------------------------------- serialisation

def _one_line(s: str) -> str:
    """Headings and bullets must stay on one line or the file stops parsing."""
    return " ".join(str(s).split())


def _dumps(obj) -> str:
    """JSON on one line, with '-->' defused so it cannot close the surrounding HTML comment."""
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": ")).replace("-->", "--\\u003e")


def _src_text(s: Source) -> str:
    """Human/rg-friendly source reference mirroring the contract's bullet format."""
    ref = "%s:%s" % (s.kind, s.ref)
    if s.loc:
        ref += ":" + s.loc
    return "%s (%s)" % (ref, s.fp)


def _conclusion_block(c: Conclusion) -> str:
    """Render one conclusion: machine JSON line for reads, bullets for people and rg."""
    d = asdict(c)
    d.pop("id")
    d.pop("title")
    b = c.body
    if c.kind == "decision":
        pairs = [("if", b.get("if", "")), ("then", b.get("then", "")), ("because", b.get("because", ""))]
        lines = ["- if: %s" % _one_line(pairs[0][1]), "- then: %s | because: %s" % (_one_line(pairs[1][1]), _one_line(pairs[2][1]))]
    else:
        lines = [
            "- cause: %s" % _one_line(b.get("cause", "")),
            "- effect: %s" % _one_line(b.get("effect", "")),
            "- conclusion: %s" % _one_line(b.get("conclusion", "")),
        ]
    lines.append("- sources: %s" % ", ".join(_src_text(s) for s in c.sources))
    lines.append("- keywords: %s" % ", ".join(c.keywords))
    return "## %s %s\n<!-- %s -->\n%s\n" % (c.id, _one_line(c.title), _dumps(d), "\n".join(lines))


def render_milestone(m: Milestone) -> str:
    """Serialise a milestone to its file text (frontmatter JSON line + body)."""
    fm = asdict(m)
    fm.pop("conclusions")
    parts = ["---\n%s\n---\n# %s\n" % (_dumps(fm), _one_line(m.summary))]
    parts.extend(_conclusion_block(c) for c in m.conclusions)
    return "".join(parts)


def _producer(d: Optional[dict]) -> Optional[Producer]:
    """Rebuild a Producer from JSON, ignoring unknown keys for forward compatibility."""
    if d is None:
        return None
    return Producer(**{k: v for k, v in d.items() if k in Producer.__dataclass_fields__})


def _conclusion(cid: str, title: str, d: dict) -> Conclusion:
    """Rebuild a Conclusion from its heading and JSON comment."""
    return Conclusion(
        id=cid, title=title, kind=d["kind"], body=d.get("body", {}),
        sources=[Source(**{k: v for k, v in s.items() if k in Source.__dataclass_fields__}) for s in d.get("sources", [])],
        producer=_producer(d.get("producer")) or Producer(),
        keywords=d.get("keywords", []), depends_on=d.get("depends_on", []),
        supersedes=d.get("supersedes", []), created=d.get("created", ""),
        verified=d.get("verified", ""), verified_by=_producer(d.get("verified_by")),
    )


def parse_milestone(text: str) -> Milestone:
    """Inverse of render_milestone; raises ValueError/KeyError/TypeError on malformed input."""
    lines = text.split("\n")
    if len(lines) < 4 or lines[0] != "---" or lines[2] != "---":
        raise ValueError("missing frontmatter")
    fm = json.loads(lines[1])
    concl: List[Conclusion] = []
    i = 3
    while i < len(lines):
        mt = _HEADING.match(lines[i])
        if mt and i + 1 < len(lines) and lines[i + 1].startswith("<!-- ") and lines[i + 1].endswith(" -->"):
            concl.append(_conclusion(mt.group(1), mt.group(2), json.loads(lines[i + 1][5:-4])))
            i += 2
        else:
            i += 1
    return Milestone(
        id=fm["id"], prev=fm.get("prev"), topic=fm["topic"], project=fm["project"],
        trigger=fm.get("trigger", "manual"), session=fm.get("session", {}),
        producer=_producer(fm.get("producer")) or Producer(), keywords=fm.get("keywords", []),
        summary=fm.get("summary", ""), conclusions=concl, created=fm.get("created", ""),
    )


# ---------------------------------------------------------------- reads

def load_milestones(project: str, topic: str) -> List[Milestone]:
    """Parse every milestone oldest-first; one bad file must not hide the rest of the topic."""
    mdir = topic_dir(project, topic) / "m"
    found: List[Tuple[str, int, str, Milestone]] = []
    if mdir.is_dir():
        for p in sorted(mdir.glob("*.md")):
            try:
                m = parse_milestone(p.read_text(encoding="utf-8"))
                found.append((m.created, p.stat().st_mtime_ns, m.id, m))
            except Exception as e:  # noqa: BLE001 - any parse failure means skip and report
                print("aimem: skipping malformed milestone %s: %s" % (p, e), file=sys.stderr)
    found.sort(key=lambda t: t[:3])
    return [t[3] for t in found]


def latest_milestone_id(project: str, topic: str) -> Optional[str]:
    """Newest milestone becomes the parent of the next write."""
    ms = load_milestones(project, topic)
    return ms[-1].id if ms else None


def _is_expired(c: Conclusion, m: Milestone, now: datetime) -> bool:
    """Expiry runs from the last verification, never from mere reads."""
    ts = _parse_iso(c.verified or c.created or m.created)
    return ts is None or now - ts >= timedelta(days=T.EXPIRY_DAYS)


def live_conclusions(project: str, topic: str, now: Optional[datetime] = None) -> List[Tuple[Conclusion, Milestone]]:
    """Computed over every file, not one chain, so forks keep both sides alive."""
    now = now or datetime.now(timezone.utc)
    ms = load_milestones(project, topic)
    dead = {s for m in ms for c in m.conclusions for s in c.supersedes}
    out = [(c, m) for m in ms for c in m.conclusions if c.id not in dead and not _is_expired(c, m, now)]
    out.sort(key=lambda cm: (cm[0].created or cm[1].created, cm[1].id, cm[0].id), reverse=True)
    return out


# ---------------------------------------------------------------- HEAD.md

def _head_line(c: Conclusion, m: Milestone) -> str:
    """One index line per live conclusion, short enough to scan at session start."""
    b = c.body
    text = b.get("conclusion") or b.get("then") or next(iter(b.values()), "")
    return "- %s [%s] %s — %s · m/%s.md · %s/%s" % (
        c.id, c.kind, _one_line(c.title), _one_line(text)[:140], m.id, c.producer.served, c.producer.effort)


def _flat(v) -> str:
    """Investigation keys may hold a string or a list; HEAD needs one line either way."""
    if isinstance(v, (list, tuple)):
        return "; ".join(_one_line(x) for x in v if str(x).strip())
    return _one_line(v) if v else ""


def _resume_block(newest: Optional[Milestone], live_ids: set) -> List[str]:
    """Lines telling a new session where the last one stopped.

    The index lines carry only each conclusion's result, so without this block a
    resumed session sees what was found but not the task state, the next step or
    what was left open. Only the newest milestone counts: older next steps were
    either done or carried forward, and superseded conclusions are skipped.
    """
    if newest is None:
        return []
    out = []
    if newest.summary.strip():
        out.append("- state: %s" % _one_line(newest.summary)[:T.RESUME_ITEM_CHARS])
    for c in newest.conclusions:
        if c.id not in live_ids:
            continue
        for key, label in (("next_action", "next"), ("open_branches", "open")):
            text = _flat(c.body.get(key))
            if text:
                out.append("- %s (%s): %s" % (label, c.id, text[:T.RESUME_ITEM_CHARS]))
    if not out:
        return []
    return ["## Where we left off (%s)" % newest.id] + out + ["## Live conclusions"]


def _fit(header: str, lines: List[str], tdir: Path, limit: int) -> str:
    """Cut at the last whole line so the SessionStart payload stays under the cap, with a tail pointing at rg."""
    full = header + "\n" + "".join(l + "\n" for l in lines)
    if len(full) <= limit:
        return full
    for keep in range(len(lines), -1, -1):
        tail = "… %d more: rg -n '^## C-' %s/m\n" % (len(lines) - keep, tdir)
        text = header + "\n" + "".join(l + "\n" for l in lines[:keep]) + tail
        if len(text) <= limit:
            return text
    return header[:limit]


def rebuild_head(project: str, topic: str) -> Path:
    """Atomic replace so a concurrent SessionStart never reads a half-written index."""
    tdir = topic_dir(project, topic)
    tdir.mkdir(parents=True, exist_ok=True)
    live = live_conclusions(project, topic)
    ms = load_milestones(project, topic)
    header = "# %s/%s · %d live · head %s · rebuilt %s" % (
        project, topic, len(live), ms[-1].id if ms else "none", now_iso())
    resume = _resume_block(ms[-1] if ms else None, {c.id for c, _ in live})
    if resume:
        header = "\n".join([header] + resume)
    text = _fit(header, [_head_line(c, m) for c, m in live], tdir, T.HEAD_MAX_CHARS)
    fd, tmp = tempfile.mkstemp(dir=str(tdir), prefix=".HEAD.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, str(tdir / "HEAD.md"))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return tdir / "HEAD.md"


# ---------------------------------------------------------------- writes

def write_milestone(m: Milestone) -> Path:
    """O_EXCL keeps milestones immutable; prev defaults to the current newest so the chain links itself."""
    if m.prev is None:
        m.prev = latest_milestone_id(m.project, m.topic)
    mdir = topic_dir(m.project, m.topic) / "m"
    mdir.mkdir(parents=True, exist_ok=True)
    path = mdir / ("%s.md" % m.id)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(render_milestone(m))
    rebuild_head(m.project, m.topic)
    return path


# ---------------------------------------------------------------- transcripts

def producer_from_transcript(path: str, agent: str = "main") -> Producer:
    """The transcript is the only trustworthy record of the served model and effort."""
    p = Producer(agent=agent)
    last = None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                msg = d.get("message")
                msg = msg if isinstance(msg, dict) else {}
                if d.get("type") == "assistant" or msg.get("role") == "assistant":
                    last = (d, msg)
    except OSError:
        return p
    if last:
        d, msg = last
        p.served = str(msg.get("model") or p.served)
        p.requested = str(d.get("requestedModel") or p.requested)
        p.effort = str(d.get("effort") or p.effort)
    return p
