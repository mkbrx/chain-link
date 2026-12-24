#!/bin/sh
# Post-compaction trigger, run as an async-rewake PostCompact hook.
# Compaction swaps the conversation for a lossy summary, so the conclusions
# saved before it are the reliable record. When autosave is on, this exits 2 so
# Claude is woken to save what the PreCompact hook asked the summary to carry,
# then reload the topic's checkpoint and check it for staleness.
set -u

ROOT="${AI_MEMORY_ROOT:-$HOME/.ai-memory}"
STATE="$ROOT/.state"

# Parses stdin JSON into two lines: sanitized session id and trigger (manual|auto).
parse_input() {
  /usr/bin/python3 -I -c '
import sys, json, re
d = json.load(sys.stdin)
print(re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("session_id", ""))))
print(re.sub(r"[^a-z]", "", str(d.get("trigger") or "")))' 2>/dev/null
}

# Succeeds when the value is a safe single path component.
safe_name() {
  case "$1" in ''|*/*|.|..|.*) return 1;; esac
}

# Succeeds when the topic has at least one milestone, since resume refuses an empty topic.
has_milestone() {
  for f in "$ROOT/$1/milestones/$2/m"/*.md; do
    [ -f "$f" ] && return 0
  done
  return 1
}

# Prints the wake message. When PreCompact ran ($3 = 1) the summary may hold
# unsaved conclusions, so saving them comes before the resume that reloads HEAD.
wake_message() {
  if [ "$3" = 1 ]; then
    echo "AUTOSAVE: context compacted ($1). If the summary's \"Unsaved conclusions for $2\" section lists any, save them now with /checkpoint $2 (trigger: compact). Then run /checkpoint resume $2."
  else
    echo "AUTOSAVE: context compacted ($1). Run /checkpoint resume $2 now."
  fi
}

main() {
  parsed="$(parse_input)" || return 0
  sid="$(printf '%s\n' "$parsed" | sed -n 1p)"
  trigger="$(printf '%s\n' "$parsed" | sed -n 2p)"
  [ -n "$sid" ] || return 0
  [ -f "$STATE/mode.$sid" ] || return 0
  [ -f "$STATE/topic.$sid" ] || return 0

  project="$(head -n 1 "$STATE/topic.$sid" | cut -f1)"
  topic="$(head -n 1 "$STATE/topic.$sid" | cut -f2)"
  safe_name "$project" && safe_name "$topic" || return 0
  has_milestone "$project" "$topic" && saved=1 || saved=0
  # Consume the marker so a later compaction without PreCompact output doesn't ask to save.
  asked=0
  if [ -f "$STATE/precompact.$sid" ]; then asked=1; rm -f "$STATE/precompact.$sid"; fi
  [ "$saved" = 1 ] || [ "$asked" = 1 ] || return 0

  wake_message "${trigger:-unknown}" "$topic" "$asked" >&2
  return 2
}

main
rc=$?
[ "$rc" -eq 2 ] && exit 2
exit 0
