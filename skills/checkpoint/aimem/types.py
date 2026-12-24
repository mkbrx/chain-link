"""Shared types and constants for the ai-memory checkpoint store.

Every module imports from here so that the on-disk format is defined once.
Owned by the orchestrator; implementers treat this file as read-only.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

# Root of the store. Overridable so tests never touch the real home directory.
AI_MEMORY_ROOT = Path(os.environ.get("AI_MEMORY_ROOT", str(Path.home() / ".ai-memory")))

# Runtime state for the idle trigger (mode flag, last-prompt stamps, generations).
STATE_ROOT = AI_MEMORY_ROOT / ".state"

# Conclusions expire after this many days unless re-verified (Copilot-style TTL).
EXPIRY_DAYS = 90

# SessionStart additionalContext is capped at 10,000 chars; leave headroom.
HEAD_MAX_CHARS = 9000

# Cap per line of HEAD's "where we left off" block, so a long next_action can't
# crowd the conclusion index out of the SessionStart payload.
RESUME_ITEM_CHARS = 400

# Idle wait before the checkpoint fires: just inside the 5-minute prompt cache
# and just before idleCompaction can compact an idle session.
IDLE_SECONDS = 270

# Branch names that never become a topic on their own; the skill asks instead.
TRUNK_BRANCHES = ("main", "master")

# Effort levels in ascending strength. A conclusion is re-verified only when the
# current model/effort is stronger than the one that produced it.
EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")

# Model families in ascending strength; matched as substrings of the model id.
MODEL_ORDER = ("haiku", "sonnet", "opus", "fable", "mythos")


@dataclass
class Source:
    """One thing a conclusion was drawn from, plus a cheap change fingerprint.

    kind: "file" | "linear" | "web" | "chat" | "query" | "other"
    ref:  path (absolute), ticket id, URL, "session:<id>#<msg-uuid>", or query text
    fp:   "git:<blob-sha>" | "sha256:<hex>" | "updated:<iso8601>" |
          "etag:<value>" | "lastmod:<http-date>" | "snapshot:<iso8601>" | "none"
    loc:  optional line range like "40-58"
    """

    kind: str
    ref: str
    fp: str = "none"
    loc: Optional[str] = None


@dataclass
class Producer:
    """Who produced a conclusion. Model ids come from transcripts, never self-report."""

    served: str = "unknown"      # message.model from the transcript
    requested: str = "unknown"   # requestedModel from the transcript
    effort: str = "unknown"      # .effort from the transcript
    agent: str = "main"          # "main" or the subagent type/id


@dataclass
class Conclusion:
    """The unit that can go stale. Written once; later changes supersede it."""

    id: str                       # "C-" + 8 hex chars, see store.new_id()
    title: str
    kind: str                     # "finding" (cause/effect/conclusion) | "decision" (if/then)
    body: Dict[str, str]          # finding: cause, effect, conclusion; decision: if, then, because
    sources: List[Source]
    producer: Producer
    keywords: List[str] = field(default_factory=list)
    depends_on: List[str] = field(default_factory=list)
    supersedes: List[str] = field(default_factory=list)
    created: str = ""             # ISO-8601 UTC
    verified: str = ""            # ISO-8601 UTC; renews expiry
    verified_by: Optional[Producer] = None


@dataclass
class Milestone:
    """One immutable node in the per-topic chain. prev links make the chain a tree."""

    id: str                       # "M-<YYYYMMDDTHHMMZ>-<8 hex>"
    prev: Optional[str]
    topic: str
    project: str
    trigger: str                  # "idle" | "manual" | "decision" | "compact"
    session: Dict[str, str]       # id, cwd, branch, head (git sha or "")
    producer: Producer
    keywords: List[str]
    summary: str
    conclusions: List[Conclusion]
    created: str = ""
