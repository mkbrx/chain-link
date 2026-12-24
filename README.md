# chain-link

These are two Claude Code skills that keep a session's conclusions across idle time, compaction and new sessions.

- **`/checkpoint`** saves the session's findings and decisions, with their sources, as a milestone in `~/.ai-memory/<project>/milestones/<topic>/`. Later sessions run `/checkpoint resume` to reuse those conclusions instead of re-reading the sources. `/checkpoint stale` flags any conclusion whose cited files, searches or tickets have changed since it was written.
- **`/autosave`** turns on automatic checkpoints for a session. After about 4.5 minutes of inactivity it runs `/checkpoint`. Before a compaction it has the summary keep any unsaved conclusions, and after the compaction it saves them and resumes.

## Requirements

- Claude Code
- macOS (the hooks use BSD `stat -f`)
- `/usr/bin/python3` 3.9 or newer (standard library only)
- `git`

## Install

```sh
git clone git@github.com:mkbrx/chain-link.git ~/src/chain-link
mkdir -p ~/.claude/skills
ln -s ~/src/chain-link/skills/checkpoint ~/.claude/skills/checkpoint
ln -s ~/src/chain-link/skills/autosave   ~/.claude/skills/autosave
```

The skills look for their scripts under `~/.claude/skills/checkpoint`, so keep that path, whether as a symlink or a copy.

Optionally, add the session-start hook to `~/.claude/settings.json`. With it, each new session loads the saved index for the current branch or topic:

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [{ "type": "command", "command": "$HOME/.claude/skills/checkpoint/bin/session-start.sh", "timeout": 10 }] }
    ]
  }
}
```

Restart Claude Code to pick up the skills.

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

`/autosave` registers these hooks for its session when you first run it. They do nothing while autosave is off.

| Event | Script | What it does |
|---|---|---|
| `UserPromptSubmit` | `on-prompt.sh` | Records when you last sent a prompt |
| `Stop` (async rewake) | `on-stop.sh` | After 270s with no activity, wakes Claude to run `/checkpoint` |
| `PreCompact` | `on-precompact.sh` | Has the compaction summary keep a section listing any unsaved conclusions |
| `PostCompact` (async rewake) | `on-compact.sh` | Wakes Claude to save that section, then run `/checkpoint resume` |
| `SessionStart` (optional, in `settings.json`) | `session-start.sh` | Loads the topic's saved index into each new session |

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `AI_MEMORY_ROOT` | `~/.ai-memory` | Store location |
| `AI_MEMORY_IDLE_SECONDS` | `270` | Idle time before an autosave |
| `AI_MEMORY_MAX_WAKES` | `2` | Most idle wakes per prompt that never got a checkpoint |

## Tests

```sh
cd skills/checkpoint
/usr/bin/python3 -m unittest discover -s tests -t . -v && sh tests/test_hooks.sh
```

`skills/checkpoint/CONTRACT.md` documents the on-disk format and how the hooks behave.
