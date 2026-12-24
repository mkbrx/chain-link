#!/bin/sh
# Hands a new session the dense HEAD index of its topic so it need not re-read
# sources or old chats. With no HEAD for the topic it lists the topics that do
# have one; with an empty store it prints nothing. It must never fail a session.
set -u

ROOT="${AI_MEMORY_ROOT:-$HOME/.ai-memory}"
STATE="$ROOT/.state"
SKILL="$(cd "$(dirname "$0")/.." && pwd)"
MAX_CHARS=9500

# Parses stdin JSON into two lines: sanitized session id and cwd.
parse_input() {
  /usr/bin/python3 -I -c '
import sys, json, re
d = json.load(sys.stdin)
print(re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("session_id", ""))))
print(str(d.get("cwd") or "").replace("\n", ""))' 2>/dev/null
}

# Runs the topic resolver (overridable in tests) with session state, never recording;
# prints its stdout, keeps its exit code.
resolve() {
  if [ -n "${AI_MEMORY_AIMEM:-}" ]; then
    "$AI_MEMORY_AIMEM" topic --cwd "$1" --session-id "$2"
  else
    /usr/bin/python3 -I "$SKILL/bin/aimem" topic --cwd "$1" --session-id "$2"
  fi
}

# Succeeds when the value is a safe single path component.
safe_name() {
  case "$1" in ''|*/*|.|..|.*) return 1;; esac
}

# Emits the hook JSON for a HEAD file, capped to MAX_CHARS.
emit_head() {
  /usr/bin/python3 -I -c '
import sys, json
project, topic, path, cap = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
text = open(path, encoding="utf-8", errors="replace").read()
head = "ai-memory HEAD for %s/%s; run /checkpoint stale %s before relying on it\n" % (project, topic, topic)
ctx = (head + text)[:cap]
print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))' \
    "$1" "$2" "$3" "$MAX_CHARS"
}

# Prints a one-line list of topics under the project that have a HEAD.md.
emit_topic_list() {
  names=""
  for h in "$ROOT/$1/milestones"/*/HEAD.md; do
    [ -f "$h" ] || continue
    n="$(basename "$(dirname "$h")")"
    names="${names:+$names, }$n"
  done
  [ -n "$names" ] || return 0
  echo "ai-memory topics with saved context for $1: $names (use /checkpoint resume <topic> to continue one)"
}

main() {
  parsed="$(parse_input)" || return 0
  sid="$(printf '%s\n' "$parsed" | sed -n 1p)"
  cwd="$(printf '%s\n' "$parsed" | sed -n 2p)"
  [ -n "$cwd" ] || return 0

  project=""; topic=""
  out="$(resolve "$cwd" "$sid" 2>/dev/null)"; rc=$?
  line="$(printf '%s\n' "$out" | head -n 1)"
  if [ "$rc" -eq 0 ] && [ "$(printf '%s' "$line" | cut -f1)" != "ASK" ]; then
    project="$(printf '%s' "$line" | cut -f1)"
    topic="$(printf '%s' "$line" | cut -f2)"
  else
    project="$(printf '%s' "$line" | cut -f2)"
  fi
  safe_name "$project" || return 0

  head_file="$ROOT/$project/milestones/$topic/HEAD.md"
  if safe_name "$topic" && [ -f "$head_file" ]; then
    emit_head "$project" "$topic" "$head_file"
  else
    emit_topic_list "$project"
  fi
}

main 2>/dev/null
exit 0
