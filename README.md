# chain-link

These are two Claude Code skills that keep a session's conclusions across idle time, compaction and new sessions.

- **`/checkpoint`** saves the session's findings and decisions, with their sources, as a milestone in `~/.ai-memory/<project>/milestones/<topic>/`. Later sessions run `/checkpoint resume` to reuse those conclusions instead of re-reading the sources. `/checkpoint stale` flags any conclusion whose cited files, searches or tickets have changed since it was written.
- **`/autosave`** turns on automatic checkpoints for a session. After about 4.5 minutes of inactivity it runs `/checkpoint`. On every compaction, whether `/compact` or automatic, it has the summary keep any unsaved conclusions, then saves them as a checkpoint and resumes.

## Requirements

- Claude Code
- macOS (the hooks use BSD `stat -f`)
- `/usr/bin/python3` 3.9 or newer (standard library only)
- `git`

## Install

```sh
git clone git@github.com:mkbrx/chain-link.git ~/src/chain-link
~/src/chain-link/install.sh
```

`install.sh` does two things, and is safe to rerun:

1. It links `skills/checkpoint` and `skills/autosave` into `~/.claude/skills`. The skills look for their scripts under `~/.claude/skills/checkpoint`. A symlink that points at another checkout is repointed; a real directory in the way stops the install.
2. It wires the `SessionStart`, `PreCompact` and `PostCompact` hooks into `~/.claude/settings.json`, keeping every other setting and hook. The previous file is saved as `settings.json.bak`.

Restart Claude Code to pick up the skills and hooks. If you already ran `/autosave` in a session that predates this installer, restart that session too, or its old copy of the compaction hooks runs alongside the new one.

`install.sh --uninstall` removes the hooks and the links. Set `CLAUDE_CONFIG_DIR` to install into a config dir other than `~/.claude`.

## Usage

| Command | What it does |
|---|---|
| `/checkpoint [topic]` | Save the conclusions reached since the last milestone |
| `/checkpoint resume [topic]` | Load a topic's latest checkpoint and check it for staleness |
| `/checkpoint stale [topic]` | List the conclusions whose evidence has changed |
| `/checkpoint head [topic]` | Print the topic's index without changing anything |
| `/autosave [topic]` | Turn on idle and compaction autosave for this session |
| `/autosave off` / `status` | Turn autosave off, or show its state |

The default topic is the current branch. On `main`, or outside git, the skill asks you for one.

## Hooks

The autosave hooks do nothing while autosave is off.

| Event | Registered by | Script | What it does |
|---|---|---|---|
| `UserPromptSubmit` | `/autosave` | `on-prompt.sh` | Records when you last sent a prompt |
| `Stop` (async rewake) | `/autosave` | `on-stop.sh` | After 270s with no activity, wakes Claude to run `/checkpoint` |
| `PreCompact` | `install.sh` | `on-precompact.sh` | Has the compaction summary keep a section listing any unsaved conclusions |
| `PostCompact` (async rewake) | `install.sh` | `on-compact.sh` | Wakes Claude to save that section as a checkpoint, then run `/checkpoint resume` |
| `SessionStart` | `install.sh` | `session-start.sh` | Loads the topic's saved index into each new session |

The hooks that `/autosave` registers come from its frontmatter. They last from the first `/autosave` in a session until `/clear` or `/resume`. The ones `install.sh` wires live in `settings.json`, so they are present in every session. That matters for compaction: autosave stays on across `/resume`, and a compaction there must still checkpoint. The two compaction hooks have no matcher, so they fire for `/compact` and for auto-compaction alike.

`/autosave status` shows whether the compaction hooks are wired. `~/.claude/skills/checkpoint/bin/wire-hooks status` checks the same thing from a shell.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `AI_MEMORY_ROOT` | `~/.ai-memory` | Store location |
| `AI_MEMORY_IDLE_SECONDS` | `270` | Idle time before an autosave |
| `AI_MEMORY_MAX_WAKES` | `2` | Most idle wakes per prompt that never got a checkpoint |

## Tests

```sh
cd skills/checkpoint
/usr/bin/python3 -m unittest discover -s tests -t . -v && sh tests/test_hooks.sh && sh tests/test_install.sh
```

`test_install.sh` runs `install.sh` against temporary config dirs and never touches `~/.claude`.

`skills/checkpoint/CONTRACT.md` documents the on-disk format and how the hooks behave.
