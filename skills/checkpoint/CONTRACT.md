# ai-memory contract

Two skills. `/autosave` turns the idle mode on, or runs a checkpoint when the mode is already on. `/checkpoint` writes a milestone. The store is plain Markdown under `~/.ai-memory/`, and Claude searches it with `rg`.

## Fixed constraints
- **Python and imports:** `/usr/bin/python3` (3.9.6), standard library only. PyYAML is not installed. Run scripts as `/usr/bin/python3 -I <script>`. Because `-I` drops the script's directory from the import path, each `bin/` script adds the skill root to `sys.path` itself.
- **Store root:** the store lives at `AI_MEMORY_ROOT` (in `aimem/types.py`). Tests must set `AI_MEMORY_ROOT` to a temp directory.
- **Frontmatter:** written as JSON on one line (`---\n{json}\n---`). JSON is valid YAML, `yq` reads it, `json` parses it, and `rg` still matches words inside it.
- **IDs:** `C-` plus 8 hex characters for conclusions, `M-<UTC YYYYMMDDTHHMMZ>-<8 hex>` for milestones. The hex part comes from `secrets.token_hex(4)`, so two sessions writing at once can't collide.
- **Paths:** hooks run without `CLAUDE_SKILL_DIR`, so every hook command uses an absolute path.

## Layout
```
~/.ai-memory/<project-slug>/milestones/<topic>/
  HEAD.md                                   # index: one line per live conclusion, rebuilt every write
  m/<milestone-id>.md                       # immutable once written
~/.ai-memory/.state/
  mode.<session_id>                         # exists => autosave mode on
  prompt.<session_id>                       # epoch seconds of the last user prompt
  gen.<session_id>                          # generation counter (debounce)
  checkpointed.<session_id>                 # epoch seconds of the last checkpoint
  topic.<session_id>                        # "<project-slug>\t<topic>" for this session
```
- **Project slug:** the basename of the git toplevel. Outside git, the basename of the cwd. Lowercased, with every run of characters outside `[a-z0-9-]` replaced by `-`.
- **Topic:** the slugged `<topic>` argument. If there's no argument, the slugged branch name (`feat/x` becomes `feat-x`). If neither gives a topic (a trunk branch, a detached HEAD, or no git), `resolve_topic` returns None and the skill asks the user.

## Milestone file
The file is frontmatter JSON holding the `Milestone` fields except `conclusions`, followed by a body:
```
# <summary>
## C-1a2b3c4d <title>
<!-- {json of Conclusion minus id/title} -->
- cause: … | if: …
- effect: … | then: …
- conclusion: … | because: …
- sources: file:/abs/path:40-58 (git:9a1c…), linear:LIN-123 (updated:2026-12-14T09:12Z)
- keywords: a, b
```
The `<!-- json -->` line carries the full fields for machine reads. The bullets are for people and for `rg`.

## HEAD.md
```
# <project>/<topic> · <N> live · head <milestone-id> · rebuilt <iso>
## Where we left off (<newest milestone-id>)
- state: <newest milestone's summary ≤RESUME_ITEM_CHARS>
- next (C-1a2b3c4d): <next_action ≤RESUME_ITEM_CHARS>
- open (C-1a2b3c4d): <open_branches joined with "; " ≤RESUME_ITEM_CHARS>
## Live conclusions
- C-1a2b3c4d [finding] <title> — <conclusion ≤140 chars> · m/<file> · <served>/<effort>
```
- **Where we left off:** taken from the newest milestone only. `next` and `open` lines come from its live conclusions that set `next_action` or `open_branches`. The block and the `## Live conclusions` heading are left out when the newest milestone has none of these.
- **Live conclusions** are those not superseded by any milestone in this topic and not expired (`verified`, or `created` if never verified, is less than `EXPIRY_DAYS` old). Newest first.
- **Size:** if the file would exceed `HEAD_MAX_CHARS`, it is cut at the last whole line and ends with `… <k> more: rg -n '^## C-' <topic dir>/m`.
- **Forks:** when two milestones share a `prev`, both chains count. Live is computed over every milestone file, not by walking one chain.

## Modules and ownership
| Module | Owner | Files |
|---|---|---|
| store | implementer A | `aimem/store.py`, `bin/aimem`, `tests/test_store.py` |
| freshness | implementer B | `aimem/fresh.py`, `tests/test_fresh.py` |
| trigger | implementer C | `bin/on-prompt.sh`, `bin/on-stop.sh`, `bin/session-start.sh`, `tests/test_hooks.sh` |
| skills | orchestrator | `SKILL.md`, `../autosave/SKILL.md`, `~/.claude/settings.json` |
| types | orchestrator | `aimem/types.py`, `CONTRACT.md` |

### store (`aimem/store.py`)
- `project_slug(cwd: str) -> str`
- `resolve_topic(cwd: str, arg: Optional[str]) -> Optional[str]`
- `topic_dir(project: str, topic: str) -> Path`
- `new_id(prefix: str) -> str`: `prefix` is `"C"` or `"M"`.
- `write_milestone(m: Milestone) -> Path`: writes `m/<id>.md` with O_EXCL (never overwrites), then calls `rebuild_head`.
- `load_milestones(project, topic) -> List[Milestone]`: parses every file. A malformed file is skipped and reported on stderr.
- `live_conclusions(project, topic, now: Optional[datetime]=None) -> List[Tuple[Conclusion, Milestone]]`
- `rebuild_head(project, topic) -> Path`: writes to a temp file and then renames it into place.
- `latest_milestone_id(project, topic) -> Optional[str]`: the newest by `created`, used as `prev`.
- `producer_from_transcript(path: str) -> Producer`: reads the last assistant line's `message.model`, `requestedModel` and `effort`.

### `bin/aimem` CLI
Each subcommand exits 0 on success and 2 on bad input. The stderr message on bad input names the problem.
- `topic --cwd D [--arg T]`: prints `<project>\t<topic>`, or prints `ASK` and exits 3 when no topic can be resolved.
- `write --cwd D --topic T --trigger X --session-id S --transcript P < milestone.json`: reads stdin JSON shaped `{summary, keywords, conclusions:[{title, kind, body, sources, keywords, depends_on, supersedes, agent?, producer?}]}`.
  - **Producer of the milestone:** `producer_from_transcript(P)`.
  - **Producer of each conclusion:** the given `producer` if present. Otherwise, when `agent` names a subagent id, it reads `<transcript dir>/<session>/subagents/agent-<agent>.jsonl`. Otherwise it uses the milestone's producer.
  - Sets the ids, `prev` and the timestamps, then prints the path of the new milestone file.
- `head --cwd D --topic T`: prints HEAD.md, rebuilding it first if it's missing.
- `stale --cwd D --topic T [--current-model M --current-effort E]`: delegates to `fresh.report` and prints its lines.
- `verify --cwd D --topic T --ids C-..,C-.. --transcript P`: writes a `trigger:"manual"` milestone that re-issues each conclusion with refreshed fingerprints and `verified`/`verified_by` set, superseding the old one.

### freshness (`aimem/fresh.py`)
- `fingerprint(src: Source, cwd: str) -> str`
  - **Local file:** `git:<sha>` from `git hash-object` (this works outside a repo too), or `missing` if the file is gone.
  - **Web:** `etag:` or `lastmod:` from a 5-second HEAD request. On any network error it returns `unknown`.
  - **linear, chat, query, other:** returns the stored `fp` unchanged. These are checked by the model; see `report`.
- `is_stronger(cur: Producer, old: Producer) -> bool`: compares the model family first, then effort. Both use the orders in `types.py`. When either side is unknown it returns False.
- `report(project, topic, cwd, current: Optional[Producer]) -> List[str]`: one line per live conclusion that needs attention, sorted by id. The formats:
  - `STALE C-… file:/p (git:old -> git:new)`
  - `MISSING C-… file:/p`
  - `REMOTE C-… linear:LIN-1 since updated:<iso>`: the model checks the ticket's updated time with one cheap call.
  - `UPGRADE C-… was <served>/<effort> now <served>/<effort>`
  - `DEP C-… depends on stale C-…`: transitive through `depends_on`.
  - `OK <n> live, <k> need attention` as the final line.
  - Source content is never printed.

### trigger (shell, POSIX `sh`; no `jq`: it may be installed by a version manager that is not on the hooks' PATH. Parse hook JSON with `/usr/bin/python3 -I -c` reading stdin; `stat -f %m`/`%z` for mtime/size on macOS.)
- **`on-prompt.sh`** (UserPromptSubmit, synchronous): reads the hook JSON from stdin, writes `date +%s` to `prompt.<sid>`, exits 0, and prints nothing.
- **`on-stop.sh`** (Stop, `asyncRewake: true`, `timeout: 330`):
  1. Exits 0 unless `mode.<sid>` exists. Also exits 0 at once if `stop_hook_active` is true.
  2. Records `t0`, increments `gen.<sid>` and remembers the value as G.
  3. Sleeps `${AI_MEMORY_SETTLE_SECONDS:-10}` so the harness's late transcript writes settle, then records the transcript's mtime and size.
  4. Sleeps the rest of `${AI_MEMORY_IDLE_SECONDS:-270}`.
  5. After waking, exits 0 if any of these hold: the mode is off; `gen` is no longer G; the transcript's mtime or size changed; `prompt.<sid>` is newer than `t0` (a turn may still be running); or `prompt.<sid>` is not newer than `checkpointed.<sid>` (nothing new since the last checkpoint, which stops self-triggering).
  6. Otherwise writes `date +%s` to `checkpointed.<sid>`, prints the wake message on stderr, and exits 2. The message is `AUTOSAVE: idle <N>s. Run /checkpoint <topic from topic.<sid>> now (trigger: idle), then stop.`
- **`session-start.sh`** (SessionStart, every source):
  - Reads the cwd from the hook JSON and resolves the project.
  - Topic: the one in `topic.<sid>` if present, else the branch topic.
  - If that topic's HEAD.md exists, prints `{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"<HEAD.md contents, prefixed with one line: ai-memory HEAD for <project>/<topic>; check /checkpoint stale before relying on it>"}}`.
  - Otherwise, if the project dir has HEAD files for any topics, it prints a one-line list of them, pointing at `/checkpoint resume <topic>`.
  - Otherwise it prints nothing.
  - It always exits 0 and must never fail the session.

## Review fixes (2026-12-17)
These changes come from a design review. Where they conflict with the sections above, they override them. A module's owner updates that module's tests.

### Ownership for this round
| Module | Files |
|---|---|
| freshness | `aimem/fresh.py`, `tests/test_fresh.py` |
| store and CLI | `aimem/store.py`, `bin/aimem`, `tests/test_store.py` |
| hooks | `bin/on-stop.sh`, `bin/session-start.sh`, `bin/on-prompt.sh`, `tests/test_hooks.sh` |
| orchestrator (read-only for implementers) | `aimem/paths.py`, `tests/test_paths.py`, `aimem/types.py`, `CONTRACT.md`, `SKILL.md`, `../autosave/SKILL.md` |

### paths (`aimem/paths.py`, written already)
- `repo_root(cwd) -> Optional[str]`: the realpath of `git rev-parse --show-toplevel`, or None.
- `to_stored_ref(ref, cwd) -> str`: a file inside the cwd's repo is stored relative to the repo root. Any other file is stored as an absolute path. A relative `ref` resolves against `abspath(cwd)`.
- `resolve_ref(ref, cwd) -> Optional[str]`: returns an absolute ref unchanged. A relative ref is joined onto the **current** checkout's root, or None outside git.

### R1. Topic resolution is shared, and session state is checked against the checkout (store and CLI)
- `topic --cwd D [--arg T] [--session-id S] [--record]`:
  - Precedence: the slugged `--arg`, then the session state, then the branch.
  - **Session state** is `.state/topic.<sid>`, holding `<project>\t<topic>\t<root>`, where `<root>` is `paths.repo_root(D)` or `realpath(D)`. It is used only when its project equals `project_slug(D)` and its root equals the current root. A legacy two-column file is accepted when only the project matches.
  - `--record` (requires `--session-id`) atomically writes the resolved choice back to `topic.<sid>`. Without `--record`, the command writes nothing.
  - Exit 0 prints `<project>\t<topic>`. Exit 3 prints `ASK\t<project>`, so callers no longer compute the project themselves.
  - Sanitize the sid with `[^A-Za-z0-9_-]` removed. The state dir is `<store root>/.state`, where the root comes from `_root()` at call time.
- `project_slug(cwd)`: the basename of the **main** worktree, which is the parent of `git rev-parse --path-format=absolute --git-common-dir` when that path ends in `/.git`. Otherwise it is the common dir's basename with any `.git` suffix stripped. Fall back to the toplevel basename, then the cwd basename. Linked worktrees share one project.
- `_session_info` also records `root` (`paths.repo_root(cwd)`, or "").

### R2. Repository-relative file refs (store and CLI, freshness)
- `write` stores file refs with `paths.to_stored_ref(ref, cwd)` and fingerprints them with `fresh.fingerprint`. `--cwd .` is therefore safe.
- `fresh` resolves file refs with `paths.resolve_ref(ref, cwd)`. When that returns None, the result is `UNKNOWN … (no repository)`.
- **Legacy absolute refs:** a ref under the milestone's recorded root (`m.session["root"]`, else the repo root of `m.session["cwd"]`, using string prefix checks only) that is **not** under the current repo root produces `ELSEWHERE C-… file:/abs (recorded in <old root>, current checkout <root>)`. No migration happens.

### R3. Every source ends fresh, stale or unknown (freshness)
- Unknown evidence is never silent. It produces `UNKNOWN C-… <kind>:<ref> (<reason>)`, which needs attention and propagates to dependents. The reasons are:
  - `hash failed`
  - `no validator` (a web request failed, or the response had no ETag or Last-Modified)
  - `not fingerprinted` (stored fp `none`)
  - `unsupported query`
  - `no repository`
  - `unchecked source` (kind `other`)
- `chat` sources are a historical record, so they are never flagged. `linear` sources keep `REMOTE`.
- **Query sources:** `{"kind":"query","ref":"grep:<python regex>","loc":"<repo-relative scope dir, default .>"}`.
  - The fingerprint is `sha256:` of the sorted, newline-joined repo-relative paths of files under the scope whose text matches the regex.
  - Files come from `git ls-files -z --cached --others --exclude-standard -- <scope>` run at the repo root. Outside git, walk the cwd, skipping dot-dirs.
  - Read files as UTF-8 with `errors="ignore"`. Skip files over 2 MB and files that can't be read.
  - An invalid regex, a ref that doesn't start with `grep:`, or a legacy `snapshot:` fp gives `unknown`.
  - When the fingerprints differ, the line is `STALE C-… query:grep:<re> (old -> new)`. No shell text from memory is ever executed.
- `write` and `verify` compute a query fp when it is `none`, the same way they do for file sources.

### R4. Dependencies follow live successors (freshness)
Each `depends_on` id resolves through the `supersedes` links, using every successor across all milestones:
- **Live:** the id itself.
- **Exactly one live descendant, with the same body as the original:** an alias. Propagation follows that descendant, producing `DEP X depends on stale <new> (via <old>)`.
- **Exactly one live descendant, with a different body:** `DEP X depends on superseded <old> (now <new>)`.
- **No live descendant (expired, or not found in history):** `DEP X depends on unavailable <old>`.
- **More than one live descendant:** `DEP X depends on ambiguous <old> (now <a>, <b>)`.

Every DEP line marks X as affected. Propagation is transitive and safe against cycles. A plain dependency on a flagged live id keeps the line `DEP X depends on stale Y`. Here "flagged" means STALE, MISSING, UPGRADE, UNKNOWN, ELSEWHERE or DEP.

### R5. Idle saves are acknowledged (store and CLI, hooks)
- **Store:** `store.mark_checkpointed(session_id)` atomically writes epoch seconds to `.state/checkpointed.<sid>` and removes `.state/pending.<sid>`. It does nothing when the sanitized sid is empty.
  - `write` calls it after a successful milestone write.
  - The new `ack --cwd D --session-id S` calls it alone, for an explicit "nothing new". It prints `acked`.
- **`on-stop.sh`:** no longer writes `checkpointed`. After the existing quiet checks, and when `prompt > checkpointed`, it reads `pending.<sid>`, which holds `<prompt stamp> <attempts>`.
  - The attempt count resets when the stamp differs from the current prompt stamp.
  - If attempts ≥ `${AI_MEMORY_MAX_WAKES:-2}`, it exits 0.
  - Otherwise it writes `<prompt stamp> <attempts+1>`, prints the wake message and exits 2.

### R6. The restore message names the topic (hooks)
- `session-start.sh` resolves the topic with `aimem topic --cwd D --session-id S`, without `--record`. Exit 3 output `ASK\t<project>` supplies the project, which replaces `fallback_project`. The hook keeps its `AI_MEMORY_AIMEM` override.
- The HEAD prefix line becomes `ai-memory HEAD for <project>/<topic>; run /checkpoint stale <topic> before relying on it`.
- **Documented-CLI test:** `test_hooks.sh` extracts the CLI path from the line that starts `The CLI is` in `SKILL.md` and runs `<cli> topic --cwd <tmp> --arg smoke` under `bash -c` and `zsh -c`. Both must exit 0 with an `AI_MEMORY_ROOT` temp dir.
- **Real-resolver regression:** in a temp git repo on branch `feat`, save the topic `ticket` with real `aimem topic --arg ticket --record` and `write`. Change the cited file, run session-start with no override and `"source":"compact"`, take the topic from the suggested `/checkpoint stale <topic>` command, and check that `aimem stale --topic <that>` prints `STALE`.

### R7. Resume after compaction (hooks, skills; 2026-12-23)
- **`on-compact.sh`** (PostCompact, registered by the autosave skill, `asyncRewake: true`, `timeout: 10`; fires for matcher `manual` and `auto`):
  - Exits 0 unless `mode.<sid>` exists and `topic.<sid>` names a safe project and topic whose `m/` dir holds at least one `.md` file.
  - Otherwise prints `AUTOSAVE: context compacted (<trigger>). Run /checkpoint resume <topic> now.` on stderr and exits 2, waking the session.
  - No debounce: a compaction is a one-off event, and resume writes no milestone, so it cannot re-trigger itself.
- The `resume` route, when started by that reminder, replies in one line and carries on with an in-progress task instead of waiting for the user.
- The SessionStart `compact` HEAD injection stays as it is; it is passive context, while this hook makes Claude act on it.

### R8. Save before compaction loses it (hooks, skills; 2026-12-23)
- **`on-precompact.sh`** (PreCompact, registered by the autosave skill, synchronous, `timeout: 5`):
  - Silent unless `mode.<sid>` exists and `topic.<sid>` names a safe project and topic.
  - Otherwise prints summary instructions on stdout (Claude Code uses PreCompact stdout as compaction instructions). They ask for a section headed exactly `## Unsaved conclusions for <topic>`, covering findings and decisions after the newest milestone id in `m/` (or the whole conversation when there is none), in checkpoint shape with evidence, or `none`.
  - Writes `precompact.<sid>` (epoch seconds) and always exits 0: it must never block compaction.
- **`on-compact.sh`** consumes `precompact.<sid>`. With the marker it wakes even when the topic has no milestone, and the message is `AUTOSAVE: context compacted (<trigger>). If the summary's "Unsaved conclusions for <topic>" section lists any, save them now with /checkpoint <topic> (trigger: compact). Then run /checkpoint resume <topic>.` Without it, R7 applies unchanged.
- **Trigger `compact`:** a milestone saved from the summary section. The CLI doesn't validate trigger values, so no CLI change. Before writing, Claude re-reads the cited lines, because fingerprints are taken at write time and must vouch for what the conclusion says.

### R9. Compaction hooks are wired by the installer (hooks, skills; 2026-12-24)
Overrides "registered by the autosave skill" in R7 and R8. The scripts and their behaviour are unchanged.
- **Why:** frontmatter hooks exist only after `/autosave` is invoked and are removed on exit, `/clear` and `/resume`, while `mode.<sid>` survives a resume. A compaction in a resumed session then checkpointed nothing. Hooks in the user settings are present in every session.
- **Not in both places:** Claude Code dedupes a handler repeated across settings files, but a skill's copy stays separate, so a hook present in both the frontmatter and the settings runs twice. `on-precompact.sh` and `on-compact.sh` are therefore absent from `../autosave/SKILL.md`. The idle hooks (`on-prompt.sh`, `on-stop.sh`) stay in the frontmatter.
- **`bin/wire-hooks <install|uninstall|status> [--config-dir D] [--settings F]`** (Python, standard library, `-I`): edits `<config dir>/settings.json`, where the config dir is `$CLAUDE_CONFIG_DIR` or `~/.claude`.
  - Managed entries, each `{"type":"command","command":…}` in a matcher group with no matcher, so manual and auto compaction both fire:

    | Event | Script | Extra fields |
    |---|---|---|
    | `SessionStart` | `session-start.sh` | `timeout: 10` |
    | `PreCompact` | `on-precompact.sh` | `timeout: 5` |
    | `PostCompact` | `on-compact.sh` | `asyncRewake: true`, `timeout: 10` |
  - The command is `$HOME/.claude/skills/checkpoint/bin/<script>` for the default config dir, and the shell-quoted absolute path otherwise.
  - An entry is "ours" when its command contains `/skills/checkpoint/bin/<script>`. `install` leaves an event alone when it holds exactly one of ours equal to the wanted entry; otherwise it removes ours and appends a fresh group. Other keys, events and hooks are kept.
  - `uninstall` removes ours and prunes groups, events and the `hooks` key that become empty.
  - `status` prints `wired` (exit 0) or `MISSING <events>` (exit 1).
  - Invalid JSON or an unexpected `hooks` shape: exit 2, file untouched. Writes are atomic, go through a symlinked settings file, keep its mode, and leave the previous file as `settings.json.bak`.
- **`install.sh`** (repo root, POSIX `sh`): symlinks `skills/checkpoint` and `skills/autosave` into `<config dir>/skills`, then runs `wire-hooks install`. A symlink to another checkout is repointed; a real file or directory at a destination aborts before anything changes. `--uninstall` runs `wire-hooks uninstall`, then removes only the symlinks that point into this checkout.
- **`../autosave/SKILL.md`** shows `wire-hooks status`. When it is not `wired`, turning autosave on says so and names `install.sh`.
- **Tests:** `tests/test_install.sh` runs `install.sh` against temp config dirs.

## Test command
```
cd ~/.claude/skills/checkpoint && /usr/bin/python3 -m unittest discover -s tests -t . -v && sh tests/test_hooks.sh && sh tests/test_install.sh
```
Tests run without `-I` because `-I` drops the working directory from `sys.path`, so `tests` and `aimem` can't be imported. Runtime entry points (`bin/aimem` and the hooks) still use `-I`.
`test_hooks.sh` sets `AI_MEMORY_IDLE_SECONDS=1` and a temp `AI_MEMORY_ROOT`, then feeds the hooks fake stdin JSON.

## Decided
- **Writes:** each conclusion is saved as it's reached; the idle run consolidates.
- **Idle wait:** 270 seconds.
- **Re-verify:** only when the current model or effort is stronger.
- **Expiry:** 90 days, renewed only by re-verification.
- **Store:** `~/.ai-memory`.
- **Session-start and compaction hooks:** in the global settings, wired by `install.sh` (R9).
- **Dependencies:** standard library only.
- **Writer:** the main agent writes the store. Subagents report their findings back.

## Ruled out
- **PyYAML:** not installed.
- **Built-in idle notification:** fixed at about 60 seconds and can't reach the model.
- **Scheduled prompts (CronCreate):** fixed cadence, not inactivity.
- **Vector DB or SQLite as the source of truth:** files are canonical.
- **Model from the hook's `model` field:** it holds the requested model, not the served one. Read the transcript.
