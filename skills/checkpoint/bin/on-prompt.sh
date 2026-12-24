#!/bin/sh
# Stamps the time of each user prompt so the idle Stop hook can tell whether
# anything new happened since the last checkpoint. It must stay fast and silent:
# it runs synchronously on every prompt and never stores the prompt text.
set -u

STATE="${AI_MEMORY_ROOT:-$HOME/.ai-memory}/.state"

# Prints the sanitized session_id from the hook JSON on stdin (empty on error).
read_session_id() {
  /usr/bin/python3 -I -c '
import sys, json, re
try:
    print(re.sub(r"[^A-Za-z0-9_-]", "", str(json.load(sys.stdin).get("session_id", ""))))
except Exception:
    pass' 2>/dev/null
}

# Writes the current epoch to prompt.<sid> atomically.
write_stamp() {
  mkdir -p "$STATE" || return 0
  date +%s > "$STATE/.prompt.$1.$$" && mv -f "$STATE/.prompt.$1.$$" "$STATE/prompt.$1"
}

main() {
  sid="$(read_session_id)"
  [ -n "$sid" ] || return 0
  write_stamp "$sid"
}

main >/dev/null 2>&1
exit 0
