#!/bin/sh
# Exercises install.sh and bin/wire-hooks against temp config dirs, so the
# symlinks and the settings.json hook wiring are checked without touching ~/.claude.
REPO="$(cd -P "$(dirname "$0")/../../.." && pwd -P)"
WIRE="$REPO/skills/checkpoint/bin/wire-hooks"
TMP="$(cd -P "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT
PASS=0
FAIL=0

# check <name> <expected> <actual>: records a pass or a failure line.
check() {
  if [ "$2" = "$3" ]; then PASS=$((PASS + 1)); else
    FAIL=$((FAIL + 1)); echo "FAIL: $1 (expected '$2', got '$3')"; fi
}
# check_contains <name> <needle> <haystack>
check_contains() {
  case "$3" in *"$2"*) PASS=$((PASS + 1));; *)
    FAIL=$((FAIL + 1)); echo "FAIL: $1 (missing '$2' in '$3')";; esac
}
# run_install <config dir> [args]: runs install.sh for that config dir, sets RC and OUT.
run_install() {
  cfg="$1"; shift
  OUT="$(CLAUDE_CONFIG_DIR="$cfg" sh "$REPO/install.sh" "$@" 2>&1)"
  RC=$?
}
# q <settings file> <python expression over d>: prints the expression's value.
q() {
  /usr/bin/python3 -I -c '
import sys, json
d = json.load(open(sys.argv[1]))
print(eval(sys.argv[2]))' "$1" "$2" 2>&1
}
# ours <settings file> <event> <script>: prints how many entries of the event run the script.
ours() {
  q "$1" "sum('/skills/checkpoint/bin/$3' in h['command'] for g in d.get('hooks', {}).get('$2', []) for h in g['hooks'])"
}

# --- fresh install: no config dir yet
C="$TMP/c1"
run_install "$C"
check "fresh rc" 0 $RC
for s in checkpoint autosave; do
  check "fresh link $s" "$REPO/skills/$s" "$(cd -P "$C/skills/$s" 2>/dev/null && pwd -P)"
done
S="$C/settings.json"
check "fresh SessionStart" 1 "$(ours "$S" SessionStart session-start.sh)"
check "fresh PreCompact" 1 "$(ours "$S" PreCompact on-precompact.sh)"
check "fresh PostCompact" 1 "$(ours "$S" PostCompact on-compact.sh)"
check "fresh PreCompact entry" "{'type': 'command', 'command': '$C/skills/checkpoint/bin/on-precompact.sh', 'timeout': 5}" \
  "$(q "$S" "d['hooks']['PreCompact'][0]['hooks'][0]")"
check "fresh PostCompact entry" "{'type': 'command', 'command': '$C/skills/checkpoint/bin/on-compact.sh', 'asyncRewake': True, 'timeout': 10}" \
  "$(q "$S" "d['hooks']['PostCompact'][0]['hooks'][0]")"
# no matcher, so both manual and auto compaction fire the hooks
check "fresh compaction hooks unmatched" "False False" \
  "$(q "$S" "' '.join(str('matcher' in d['hooks'][e][0]) for e in ('PreCompact', 'PostCompact'))")"
test -x "$(q "$S" "d['hooks']['PreCompact'][0]['hooks'][0]['command']")"; check "fresh PreCompact command runs" 0 $?
test -x "$(q "$S" "d['hooks']['PostCompact'][0]['hooks'][0]['command']")"; check "fresh PostCompact command runs" 0 $?
check "status wired" "wired" "$(CLAUDE_CONFIG_DIR="$C" "$WIRE" status)"

# --- rerun changes nothing
before="$(cat "$S")"
run_install "$C"
check "rerun rc" 0 $RC
check "rerun identical" "$before" "$(cat "$S")"
check_contains "rerun says linked" "skill autosave: already linked" "$OUT"
check_contains "rerun says wired" "hooks: already wired" "$OUT"

# --- the wired hooks work end to end from the installed path
ST="$TMP/store/.state"; mkdir -p "$ST"
: > "$ST/mode.e1"; printf 'eproj\tetopic\t/r\n' > "$ST/topic.e1"
pre="$(q "$S" "d['hooks']['PreCompact'][0]['hooks'][0]['command']")"
post="$(q "$S" "d['hooks']['PostCompact'][0]['hooks'][0]['command']")"
for trig in manual auto; do
  out="$(printf '{"session_id":"e1","hook_event_name":"PreCompact","trigger":"%s","custom_instructions":null}' $trig |
    AI_MEMORY_ROOT="$TMP/store" sh -c "$pre" 2>/dev/null)"
  check_contains "wired precompact $trig asks for section" '"## Unsaved conclusions for etopic"' "$out"
  err="$(printf '{"session_id":"e1","hook_event_name":"PostCompact","trigger":"%s","compact_summary":"s"}' $trig |
    AI_MEMORY_ROOT="$TMP/store" sh -c "$post" 2>&1 >/dev/null)"
  check "wired postcompact $trig wakes rc" 2 $?
  check_contains "wired postcompact $trig asks for checkpoint" "save them now with /checkpoint etopic (trigger: compact)" "$err"
done

# --- existing settings and foreign hooks survive; a stale copy of ours is replaced, not duplicated
C="$TMP/c2"; S="$C/settings.json"; mkdir -p "$C"
cat > "$S" <<'J'
{
  "model": "opus",
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "/old/place/skills/checkpoint/bin/session-start.sh", "timeout": 3}]},
      {"matcher": "startup", "hooks": [{"type": "command", "command": "echo hi"}]}
    ],
    "PreCompact": [{"matcher": "manual", "hooks": [{"type": "command", "command": "echo mine"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]
  }
}
J
run_install "$C"
check "merge rc" 0 $RC
check "merge keeps other keys" opus "$(q "$S" "d['model']")"
check "merge keeps Stop" "echo stop" "$(q "$S" "d['hooks']['Stop'][0]['hooks'][0]['command']")"
check "merge keeps foreign SessionStart" 1 "$(q "$S" "sum(h['command'] == 'echo hi' for g in d['hooks']['SessionStart'] for h in g['hooks'])")"
check "merge keeps foreign PreCompact" "manual" "$(q "$S" "d['hooks']['PreCompact'][0]['matcher']")"
check "merge one SessionStart of ours" 1 "$(ours "$S" SessionStart session-start.sh)"
check "merge drops stale path" 0 "$(grep -c /old/place "$S")"
check "merge adds PostCompact" 1 "$(ours "$S" PostCompact on-compact.sh)"
check "merge backup holds the old file" 1 "$(grep -c /old/place "$S.bak")"

# --- uninstall removes only what install added
run_install "$C" --uninstall
check "uninstall rc" 0 $RC
check "uninstall SessionStart left" "['echo hi']" "$(q "$S" "[h['command'] for g in d['hooks']['SessionStart'] for h in g['hooks']]")"
check "uninstall PreCompact left" "['echo mine']" "$(q "$S" "[h['command'] for g in d['hooks']['PreCompact'] for h in g['hooks']]")"
check "uninstall PostCompact gone" False "$(q "$S" "'PostCompact' in d['hooks']")"
check "uninstall keeps other keys" opus "$(q "$S" "d['model']")"
test -e "$C/skills/checkpoint"; check "uninstall unlinks checkpoint" 1 $?
test -e "$C/skills/autosave"; check "uninstall unlinks autosave" 1 $?
check "status missing" "MISSING SessionStart, PreCompact, PostCompact" "$(CLAUDE_CONFIG_DIR="$C" "$WIRE" status)"
CLAUDE_CONFIG_DIR="$C" "$WIRE" status >/dev/null; check "status missing rc" 1 $?

run_install "$TMP/c1" --uninstall
check "uninstall to empty hooks" False "$(q "$TMP/c1/settings.json" "'hooks' in d")"

# --- a symlink to another checkout is repointed; a foreign symlink survives uninstall
C="$TMP/c3"; mkdir -p "$C/skills" "$TMP/elsewhere"
ln -s "$TMP/elsewhere" "$C/skills/autosave"
run_install "$C"
check "relink rc" 0 $RC
check_contains "relink reported" "skill autosave: relinking (was -> $TMP/elsewhere)" "$OUT"
check "relink target" "$REPO/skills/autosave" "$(cd -P "$C/skills/autosave" && pwd -P)"
rm "$C/skills/autosave"; ln -s "$TMP/elsewhere" "$C/skills/autosave"
run_install "$C" --uninstall
test -L "$C/skills/autosave"; check "uninstall leaves foreign link" 0 $?

# --- a real directory in the way stops the install before anything changes
C="$TMP/c4"; mkdir -p "$C/skills/autosave"; : > "$C/skills/autosave/keep"
run_install "$C"
check "blocked rc" 1 $RC
check_contains "blocked message" "exists and is not a symlink" "$OUT"
test -f "$C/skills/autosave/keep"; check "blocked keeps directory" 0 $?
test -e "$C/skills/checkpoint"; check "blocked links nothing" 1 $?
test -e "$C/settings.json"; check "blocked wires nothing" 1 $?

# --- invalid settings.json is reported and left untouched
C="$TMP/c5"; mkdir -p "$C"; printf '{"hooks": ' > "$C/settings.json"
run_install "$C"
check "invalid json rc" 2 $RC
check_contains "invalid json message" "is not valid JSON" "$OUT"
check "invalid json untouched" '{"hooks": ' "$(cat "$C/settings.json")"
printf '{"hooks": {"PreCompact": "x"}}' > "$C/settings.json"
run_install "$C"
check "bad shape rc" 2 $RC
check "bad shape untouched" '{"hooks": {"PreCompact": "x"}}' "$(cat "$C/settings.json")"

# --- a symlinked settings.json stays a symlink, and its file mode is kept
C="$TMP/c6"; mkdir -p "$C" "$TMP/dotfiles"
echo '{}' > "$TMP/dotfiles/settings.json"; chmod 640 "$TMP/dotfiles/settings.json"
ln -s "$TMP/dotfiles/settings.json" "$C/settings.json"
run_install "$C"
test -L "$C/settings.json"; check "symlinked settings stays a link" 0 $?
check "symlinked settings written through" 1 "$(ours "$TMP/dotfiles/settings.json" PostCompact on-compact.sh)"
check "settings mode kept" 640 "$(stat -f '%Lp' "$TMP/dotfiles/settings.json")"

# --- the default config dir gets $HOME-relative commands, matching a hand-written entry
H="$TMP/home"; mkdir -p "$H/.claude"
cat > "$H/.claude/settings.json" <<'J'
{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "$HOME/.claude/skills/checkpoint/bin/session-start.sh", "timeout": 10}]}]}}
J
OUT="$(env -u CLAUDE_CONFIG_DIR HOME="$H" sh "$REPO/install.sh" 2>&1)"
check "home rc" 0 $?
S="$H/.claude/settings.json"
check "home keeps hand-written SessionStart" 1 "$(ours "$S" SessionStart session-start.sh)"
check "home PreCompact command" '$HOME/.claude/skills/checkpoint/bin/on-precompact.sh' \
  "$(q "$S" "d['hooks']['PreCompact'][0]['hooks'][0]['command']")"
check_contains "home reports only new events" "hooks: wired PreCompact, PostCompact in" "$OUT"

# --- the autosave skill no longer registers the compaction hooks itself (they would fire twice)
FM="$(sed -n '2,/^---$/p' "$REPO/skills/autosave/SKILL.md")"
check "frontmatter has no compaction hooks" 0 "$(printf '%s\n' "$FM" | grep -c 'Compact')"
check "frontmatter keeps idle hooks" 2 "$(printf '%s\n' "$FM" | grep -c 'on-prompt.sh\|on-stop.sh')"

echo "passed: $PASS failed: $FAIL"
[ "$FAIL" -eq 0 ]
