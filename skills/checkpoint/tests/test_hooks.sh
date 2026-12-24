#!/bin/sh
# Exercises the trigger hooks with fake hook JSON against a temp store,
# so the idle-checkpoint and post-compact wiring is checked without a live Claude session.
SKILL="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export AI_MEMORY_ROOT="$TMP/store"
export AI_MEMORY_IDLE_SECONDS=1
export AI_MEMORY_SETTLE_SECONDS=0
ST="$AI_MEMORY_ROOT/.state"
mkdir -p "$ST"
PASS=0
FAIL=0

# Fake topic resolver: prints $FAKE_TOPIC_OUT, exits with $FAKE_TOPIC_RC.
cat > "$TMP/fake_aimem" <<'F'
#!/bin/sh
if [ "${FAKE_TOPIC_RC:-0}" = 3 ]; then printf 'ASK\tproj\n'; exit 3; fi
printf '%s\n' "${FAKE_TOPIC_OUT:-proj	main-topic}"
F
chmod +x "$TMP/fake_aimem"
export AI_MEMORY_AIMEM="$TMP/fake_aimem"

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

# stop_json <sid> <transcript> [active]: hook stdin for on-stop.
stop_json() {
  printf '{"session_id":"%s","transcript_path":"%s","stop_hook_active":%s,"cwd":"/x"}' \
    "$1" "$2" "${3:-false}"
}
# run_stop <sid> <transcript> [active]: runs on-stop in the foreground, sets RC and ERR.
run_stop() {
  ERR="$(stop_json "$1" "$2" "${3:-false}" | sh "$SKILL/bin/on-stop.sh" 2>&1 >/dev/null)"
  RC=$?
}
# arm <sid>: mode on, topic known, a prompt stamp, and a transcript file.
arm() {
  : > "$ST/mode.$1"
  printf 'proj\tmain-topic' > "$ST/topic.$1"
  rm -f "$ST/checkpointed.$1" "$ST/gen.$1"
  echo 100 > "$ST/prompt.$1"
  : > "$TMP/t.$1"
}

# --- on-prompt
printf '{"session_id":"p1","transcript_path":"/t","cwd":"/x","prompt":"secret words"}' |
  sh "$SKILL/bin/on-prompt.sh" > "$TMP/out" 2>&1
check "on-prompt rc" 0 $?
check "on-prompt silent" "" "$(cat "$TMP/out")"
v="$(cat "$ST/prompt.p1" 2>/dev/null)"
case "$v" in ''|*[!0-9]*) check "on-prompt stamp numeric" numeric "$v";; *) check "on-prompt stamp" ok ok;; esac
check "on-prompt no prompt text" "" "$(grep -rl 'secret words' "$AI_MEMORY_ROOT" 2>/dev/null)"
echo '{bad' | sh "$SKILL/bin/on-prompt.sh"; check "on-prompt garbage rc" 0 $?

# --- on-stop
rm -f "$ST/mode.s0"; : > "$TMP/t.s0"
run_stop s0 "$TMP/t.s0"
check "stop mode off rc" 0 $RC

arm s1; run_stop s1 "$TMP/t.s1"
check "stop wake rc" 2 $RC
check_contains "stop wake msg" "AUTOSAVE: idle 1s. Run /checkpoint main-topic now (trigger: idle), then stop." "$ERR"
test -f "$ST/checkpointed.s1"; check "stop does not write checkpointed" 1 $?
check "stop pending written" "100 1" "$(cat "$ST/pending.s1")"

run_stop s1 "$TMP/t.s1"
check "stop second idle wakes again rc" 2 $RC
check "stop pending attempt 2" "100 2" "$(cat "$ST/pending.s1")"
run_stop s1 "$TMP/t.s1"
check "stop third idle capped rc" 0 $RC

# a saved checkpoint (store write) ends the wakes
arm s1b; run_stop s1b "$TMP/t.s1b"
echo 100 > "$ST/checkpointed.s1b"; rm -f "$ST/pending.s1b"
run_stop s1b "$TMP/t.s1b"
check "stop quiet after checkpoint rc" 0 $RC

# a new prompt stamp resets the attempt count
arm s1c; run_stop s1c "$TMP/t.s1c"; run_stop s1c "$TMP/t.s1c"
echo 200 > "$ST/prompt.s1c"; run_stop s1c "$TMP/t.s1c"
check "stop new prompt resets attempts rc" 2 $RC
check "stop new prompt pending" "200 1" "$(cat "$ST/pending.s1c")"

arm s2
stop_json s2 "$TMP/t.s2" | sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1 &
pid=$!
sleep 0.3; echo more >> "$TMP/t.s2"
wait $pid; check "stop transcript changed rc" 0 $?

arm s3
stop_json s3 "$TMP/t.s3" | sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1 &
pid=$!
sleep 0.3
stop_json s3 "$TMP/t.s3" | sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1 &
pid2=$!
wait $pid; check "stop superseded generation rc" 0 $?
wait $pid2; check "stop latest generation rc" 2 $?

arm s4; run_stop s4 "$TMP/t.s4" true
check "stop_hook_active rc" 0 $RC

arm s5; rm -f "$ST/prompt.s5"; run_stop s5 "$TMP/t.s5"
check "stop missing prompt rc" 0 $RC

# a prompt arriving during the wait cancels it
arm s6
stop_json s6 "$TMP/t.s6" | AI_MEMORY_IDLE_SECONDS=2 sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1 &
pid=$!
sleep 1; echo $(( $(date +%s) + 5 )) > "$ST/prompt.s6"
wait $pid; check "stop prompt during wait rc" 0 $?

# transcript writes inside the settle window do not defeat the wake
arm s7
stop_json s7 "$TMP/t.s7" | AI_MEMORY_SETTLE_SECONDS=1 AI_MEMORY_IDLE_SECONDS=3 sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1 &
pid=$!
sleep 0.3; echo late >> "$TMP/t.s7"
wait $pid; check "stop settle window rc" 2 $?

echo garbage | sh "$SKILL/bin/on-stop.sh" >/dev/null 2>&1
check "stop garbage rc" 0 $?

# --- on-compact
# compact <sid> [trigger]: runs on-compact, sets RC and ERR.
compact() {
  ERR="$(printf '{"session_id":"%s","transcript_path":"/t","cwd":"/x","hook_event_name":"PostCompact","trigger":"%s","compact_summary":"s"}' \
    "$1" "${2:-auto}" | sh "$SKILL/bin/on-compact.sh" 2>&1 >/dev/null)"
  RC=$?
}
MDIR="$AI_MEMORY_ROOT/cproj/milestones/ctopic/m"
rm -f "$ST/mode.c1"; printf 'cproj\tctopic\t/r\n' > "$ST/topic.c1"
compact c1; check "compact mode off rc" 0 $RC
: > "$ST/mode.c1"
compact c1; check "compact no milestone rc" 0 $RC
mkdir -p "$MDIR"; : > "$MDIR/M-x.md"
compact c1 auto; check "compact auto wake rc" 2 $RC
check "compact auto msg" "AUTOSAVE: context compacted (auto). Run /checkpoint resume ctopic now." "$ERR"
compact c1 manual; check "compact manual wake rc" 2 $RC
check_contains "compact manual msg" "(manual)" "$ERR"
: > "$ST/mode.c2"; rm -f "$ST/topic.c2"
compact c2; check "compact no topic rc" 0 $RC
: > "$ST/mode.c3"; printf '..\tctopic\n' > "$ST/topic.c3"
compact c3; check "compact unsafe project rc" 0 $RC
echo garbage | sh "$SKILL/bin/on-compact.sh" >/dev/null 2>&1
check "compact garbage rc" 0 $?

# --- on-precompact
# precompact <sid>: runs on-precompact, sets RC and OUT (stdout only).
precompact() {
  OUT="$(printf '{"session_id":"%s","transcript_path":"/t","cwd":"/x","hook_event_name":"PreCompact","trigger":"auto","custom_instructions":""}' \
    "$1" | sh "$SKILL/bin/on-precompact.sh" 2>/dev/null)"
  RC=$?
}
rm -f "$ST/mode.pc1"; printf 'pproj\tptopic\t/r\n' > "$ST/topic.pc1"
precompact pc1; check "precompact mode off rc" 0 $RC
check "precompact mode off silent" "" "$OUT"
test -f "$ST/precompact.pc1"; check "precompact mode off no marker" 1 $?
: > "$ST/mode.pc1"
precompact pc1; check "precompact on rc" 0 $RC
check_contains "precompact heading" '"## Unsaved conclusions for ptopic"' "$OUT"
check_contains "precompact no checkpoint yet" "nothing has been checkpointed yet" "$OUT"
test -f "$ST/precompact.pc1"; check "precompact marker written" 0 $?
PM="$AI_MEMORY_ROOT/pproj/milestones/ptopic/m"; mkdir -p "$PM"
: > "$PM/M-20261222T0100Z-00000000.md"; : > "$PM/M-20261223T0258Z-8267d21a.md"
precompact pc1
check_contains "precompact since newest" "after checkpoint M-20261223T0258Z-8267d21a (saved at UTC 20261223 02:58)" "$OUT"
: > "$ST/mode.pc2"; rm -f "$ST/topic.pc2"
precompact pc2; check "precompact no topic silent" "" "$OUT"
echo garbage | sh "$SKILL/bin/on-precompact.sh" >/dev/null 2>&1
check "precompact garbage rc" 0 $?

# on-compact after precompact: wakes to save even with no milestone, and consumes the marker
: > "$ST/mode.pc3"; printf 'qproj\tqtopic\t/r\n' > "$ST/topic.pc3"
precompact pc3; compact pc3 auto
check "compact after precompact rc" 2 $RC
check "compact after precompact msg" 'AUTOSAVE: context compacted (auto). If the summary'"'"'s "Unsaved conclusions for qtopic" section lists any, save them now with /checkpoint qtopic (trigger: compact). Then run /checkpoint resume qtopic.' "$ERR"
test -f "$ST/precompact.pc3"; check "compact consumes marker" 1 $?
compact pc3 auto; check "compact without marker or milestone rc" 0 $RC
# --- session-start
ss() { printf '%s' "$1" | sh "$SKILL/bin/session-start.sh" 2>/dev/null; }
mkdir -p "$TMP/work/proj"
IN="{\"session_id\":\"ss1\",\"cwd\":\"$TMP/work/proj\",\"source\":\"startup\"}"

out="$(ss "$IN")"; check "start empty store" "" "$out"
check "start empty rc" 0 $?

mkdir -p "$AI_MEMORY_ROOT/proj/milestones/other"
echo "# proj/other" > "$AI_MEMORY_ROOT/proj/milestones/other/HEAD.md"
out="$(ss "$IN")"
check_contains "start topic list has other" "other" "$out"
check_contains "start topic list names project" "proj" "$out"

mkdir -p "$AI_MEMORY_ROOT/proj/milestones/main-topic"
printf '# proj/main-topic\n- C-1a2b3c4d [finding] "quoted" title\n' > "$AI_MEMORY_ROOT/proj/milestones/main-topic/HEAD.md"
out="$(ss "$IN")"
parsed="$(printf '%s' "$out" | /usr/bin/python3 -I -c '
import sys, json
d = json.load(sys.stdin)["hookSpecificOutput"]
c = d["additionalContext"]
print(d["hookEventName"], c.splitlines()[0], "C-1a2b3c4d" in c)')"
check "start JSON with HEAD" "SessionStart ai-memory HEAD for proj/main-topic; run /checkpoint stale main-topic before relying on it True" "$parsed"

FAKE_TOPIC_OUT="proj	other" out="$(FAKE_TOPIC_OUT="proj	other" ss "$IN")"
check_contains "start uses resolver topic" "proj/other" "$out"

FAKE_TOPIC_RC=3 out="$(FAKE_TOPIC_RC=3 ss "$IN")"
check_contains "start ASK falls back to topic list" "other" "$out"

big="$(/usr/bin/python3 -I -c 'print("x"*20000)')"
echo "$big" > "$AI_MEMORY_ROOT/proj/milestones/main-topic/HEAD.md"
len="$(ss "$IN" | /usr/bin/python3 -I -c 'import sys,json;print(len(json.load(sys.stdin)["hookSpecificOutput"]["additionalContext"]) <= 9500)')"
check "start caps context" True "$len"

out="$(echo garbage | sh "$SKILL/bin/session-start.sh" 2>&1)"
check "start garbage rc" 0 $?
check "start garbage silent" "" "$out"

# --- documented CLI and real resolver (no fake override)
unset AI_MEMORY_AIMEM
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
mkrepo() { # mkrepo <dir> <branch>
  mkdir -p "$1" && git -C "$1" init -q -b "$2" && echo one > "$1/f.txt" &&
    git -C "$1" add f.txt && git -C "$1" commit -qm i
}
cli="$(grep '^The CLI is' "$SKILL/SKILL.md" | sed -n 's/^The CLI is `\([^`]*\)`.*/\1/p')"
cli="$(printf '%s' "$cli" | sed "s|^~|$HOME|")"
mkrepo "$TMP/smoke" x
for sh_ in bash zsh; do
  $sh_ -c "$cli topic --cwd '$TMP/smoke' --arg smoke" >/dev/null 2>&1
  check "documented CLI under $sh_" 0 $?
done

R="$TMP/realrepo"; mkrepo "$R" feat
S=real1
"$SKILL/bin/aimem" topic --cwd "$R" --arg ticket --session-id $S --record >/dev/null 2>&1
: > "$TMP/empty.jsonl"
cat > "$TMP/in.json" <<'J'
{"summary":"s","keywords":["f"],"conclusions":[{"kind":"finding","title":"f says one","body":{"cause":"c","effect":"e","conclusion":"f.txt holds one"},"sources":[{"kind":"file","ref":"f.txt","loc":"1-1"}],"keywords":["f"]}]}
J
"$SKILL/bin/aimem" write --cwd "$R" --topic ticket --trigger manual --session-id $S --transcript "$TMP/empty.jsonl" < "$TMP/in.json" >"$TMP/w.out" 2>&1
echo two > "$R/f.txt"
out="$(ss "{\"session_id\":\"$S\",\"cwd\":\"$R\",\"source\":\"compact\"}")"
t="$(printf '%s' "$out" | sed -n 's/.*run \/checkpoint stale \([A-Za-z0-9_-]*\) before.*/\1/p' | head -n 1)"
check "real resolver topic named" ticket "$t"
st="$("$SKILL/bin/aimem" stale --cwd "$R" --topic "$t" 2>&1)"
check_contains "real resolver stale reports STALE" STALE "$st"

echo "passed: $PASS failed: $FAIL"
[ "$FAIL" -eq 0 ]
