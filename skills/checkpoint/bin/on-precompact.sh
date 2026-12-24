#!/bin/sh
# Pre-compaction guard, run as a synchronous PreCompact hook. Compaction can land
# mid-turn, after conclusions were reached but before any checkpoint saved them,
# and the idle hook never fires then. Claude Code uses this hook's stdout as
# instructions for the summary, so this asks the summarizer to carry those
# unsaved conclusions in checkpoint shape. The PostCompact hook then wakes Claude
# to write them. It must never block or fail compaction, so it always exits 0.
set -u

ROOT="${AI_MEMORY_ROOT:-$HOME/.ai-memory}"
STATE="$ROOT/.state"

# Prints the sanitized session_id from the hook JSON on stdin (empty on error).
read_session_id() {
  /usr/bin/python3 -I -c '
import sys, json, re
try:
    print(re.sub(r"[^A-Za-z0-9_-]", "", str(json.load(sys.stdin).get("session_id", ""))))
except Exception:
    pass' 2>/dev/null
}

# Succeeds when the value is a safe single path component.
safe_name() {
  case "$1" in ''|*/*|.|..|.*) return 1;; esac
}

# Prints the newest milestone id of the topic (ids sort by UTC time), or nothing.
newest_milestone() {
  ls "$ROOT/$1/milestones/$2/m" 2>/dev/null | sed -n 's/^\(M-[0-9TZ]*-[0-9a-f]*\)\.md$/\1/p' | sort | tail -n 1
}

# Prints the summary instructions. The heading is fixed because the post-compact
# wake message tells Claude to look for it by name.
instructions() {
  if [ -n "$3" ]; then
    since="after checkpoint $3 (saved at UTC $(printf '%s' "$3" | sed 's/^M-\([0-9]*\)T\([0-9][0-9]\)\([0-9][0-9]\)Z.*/\1 \2:\3/'))"
  else
    since="in this conversation (nothing has been checkpointed yet)"
  fi
  cat <<EOF
ai-memory autosave is on for $1/$2. Add a section to the summary headed exactly "## Unsaved conclusions for $2". In it, list every finding and decision reached $since, one per bullet. Leave out anything a checkpoint already saved.
- finding: cause, effect, conclusion; plus ruled-out alternatives (and why), unresolved branches and the next action when there are any.
- decision: if, then, because. Quote the user's own words in "because".
- For each, the evidence it rests on: repo-relative file path with line range, ticket id, URL, or the search that was run. Don't paraphrase a source as evidence.
If there are none, write "none" under the heading. Keep everything else in the summary as usual.
EOF
}

main() {
  sid="$(read_session_id)"
  [ -n "$sid" ] || return 0
  [ -f "$STATE/mode.$sid" ] || return 0
  [ -f "$STATE/topic.$sid" ] || return 0
  project="$(head -n 1 "$STATE/topic.$sid" | cut -f1)"
  topic="$(head -n 1 "$STATE/topic.$sid" | cut -f2)"
  safe_name "$project" && safe_name "$topic" || return 0

  instructions "$project" "$topic" "$(newest_milestone "$project" "$topic")"
  # Tells the PostCompact hook the summary may hold conclusions to save.
  date +%s > "$STATE/.precompact.$sid.$$" && mv -f "$STATE/.precompact.$sid.$$" "$STATE/precompact.$sid"
}

main 2>/dev/null
exit 0
