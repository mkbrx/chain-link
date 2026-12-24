#!/bin/sh
# Idle detector, run as an async-rewake Stop hook. After each turn it waits out
# the idle window; if the session stayed quiet and there is something new to
# save, it exits 2 so Claude is woken with an instruction to checkpoint.
# Debouncing (generation counter + transcript mtime/size) cancels stale waiters,
# and the prompt-vs-checkpoint check plus a capped wake count stop the checkpoint
# turn from re-triggering; only a saved checkpoint (written by the store) ends the wakes.
set -u

STATE="${AI_MEMORY_ROOT:-$HOME/.ai-memory}/.state"
IDLE="${AI_MEMORY_IDLE_SECONDS:-270}"
SETTLE="${AI_MEMORY_SETTLE_SECONDS:-10}"

# Parses stdin JSON into three lines: session id, stop_hook_active (0/1), transcript path.
parse_input() {
  /usr/bin/python3 -I -c '
import sys, json, re
d = json.load(sys.stdin)
print(re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("session_id", ""))))
print("1" if d.get("stop_hook_active") is True else "0")
print(str(d.get("transcript_path") or "").replace("\n", ""))' 2>/dev/null
}

# Prints "<mtime> <size>" for a file, or "none" when it cannot be read.
fingerprint() {
  [ -f "$1" ] && stat -f '%m %z' "$1" 2>/dev/null || echo none
}

# Prints the file's first line as an integer, or 0 when absent or not numeric.
read_int() {
  v="$(cat "$1" 2>/dev/null)"
  case "$v" in ''|*[!0-9]*) echo 0;; *) echo "$v";; esac
}

# Atomically bumps gen.<sid> and prints the new value.
bump_gen() {
  n=$(( $(read_int "$STATE/gen.$1") + 1 ))
  echo "$n" > "$STATE/.gen.$1.$$" && mv -f "$STATE/.gen.$1.$$" "$STATE/gen.$1"
  echo "$n"
}

# Succeeds only when a prompt exists that is newer than the last checkpoint.
has_new_prompt() {
  [ -f "$STATE/prompt.$1" ] || return 1
  [ "$(read_int "$STATE/prompt.$1")" -gt "$(read_int "$STATE/checkpointed.$1")" ]
}

# Records "<prompt stamp> <attempts>" in pending.<sid>; the store clears it on a saved checkpoint.
write_pending() {
  echo "$2 $3" > "$STATE/.pend.$1.$$" && mv -f "$STATE/.pend.$1.$$" "$STATE/pending.$1"
}

# Prints the wake attempts already made for the current prompt stamp ($2), 0 when stale or absent.
wake_attempts() {
  read -r stamp attempts < "$STATE/pending.$1" 2>/dev/null || { echo 0; return; }
  case "$attempts" in ''|*[!0-9]*) echo 0; return;; esac
  [ "$stamp" = "$2" ] && echo "$attempts" || echo 0
}

# Prints the wake message, naming the topic when topic.<sid> has one.
wake_message() {
  topic=""
  [ -f "$STATE/topic.$1" ] && topic="$(cut -f2 "$STATE/topic.$1" | head -n 1)"
  if [ -n "$topic" ]; then t=" $topic"; else t=""; fi
  echo "AUTOSAVE: idle ${IDLE}s. Run /checkpoint${t} now (trigger: idle), then stop."
}

# Prints the idle seconds left after the settle window (at least 1).
remaining_wait() {
  r=$((IDLE - SETTLE))
  [ "$r" -ge 1 ] && echo "$r" || echo 1
}

main() {
  parsed="$(parse_input)" || return 0
  sid="$(printf '%s\n' "$parsed" | sed -n 1p)"
  active="$(printf '%s\n' "$parsed" | sed -n 2p)"
  transcript="$(printf '%s\n' "$parsed" | sed -n 3p)"
  [ -n "$sid" ] || return 0
  [ -f "$STATE/mode.$sid" ] || return 0
  [ "$active" = "0" ] || return 0

  t0="$(date +%s)"
  gen="$(bump_gen "$sid")"
  # The harness may append transcript lines just after Stop fires; let them land first.
  sleep "$SETTLE"
  before="$(fingerprint "$transcript")"
  sleep "$(remaining_wait)"

  [ -f "$STATE/mode.$sid" ] || return 0
  [ "$(read_int "$STATE/gen.$sid")" = "$gen" ] || return 0
  [ "$(read_int "$STATE/prompt.$sid")" -le "$t0" ] || return 0
  [ "$(fingerprint "$transcript")" = "$before" ] || return 0
  has_new_prompt "$sid" || return 0

  stamp="$(read_int "$STATE/prompt.$sid")"
  attempts="$(wake_attempts "$sid" "$stamp")"
  [ "$attempts" -lt "${AI_MEMORY_MAX_WAKES:-2}" ] || return 0
  write_pending "$sid" "$stamp" $((attempts + 1))
  wake_message "$sid" >&2
  return 2
}

mkdir -p "$STATE" 2>/dev/null || exit 0
main
rc=$?
[ "$rc" -eq 2 ] && exit 2
exit 0
