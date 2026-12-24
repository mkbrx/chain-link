---
name: autosave
description: Turn on autosave for this session. After about 4.5 minutes of inactivity, Claude is woken to run /checkpoint, and after any compaction (auto or /compact) it is woken to save what the summary carried and run /checkpoint resume. Running /autosave again while it is on runs /checkpoint; /autosave off turns it off. Use only when the user runs /autosave.
argument-hint: "[topic] | off | status"
disable-model-invocation: true
hooks:
  UserPromptSubmit:
    - hooks:
        - type: command
          command: $HOME/.claude/skills/checkpoint/bin/on-prompt.sh
          timeout: 5
  Stop:
    - hooks:
        - type: command
          command: $HOME/.claude/skills/checkpoint/bin/on-stop.sh
          asyncRewake: true
          timeout: 330
  PreCompact:
    - hooks:
        - type: command
          command: $HOME/.claude/skills/checkpoint/bin/on-precompact.sh
          timeout: 5
  PostCompact:
    - hooks:
        - type: command
          command: $HOME/.claude/skills/checkpoint/bin/on-compact.sh
          asyncRewake: true
          timeout: 10
---

# Autosave

This mode saves conclusions when the session goes idle, before idle compaction or a forgotten checkpoint can lose them. Write conclusions with /checkpoint as soon as you reach them. The idle run catches anything missed and rebuilds the index.

Compaction can land mid-turn, when the idle hook can't fire. Two hooks cover it:
- **PreCompact** (synchronous) asks the summarizer to add an `## Unsaved conclusions for <topic>` section listing every finding and decision since the last checkpoint, with their evidence. Its output can only shape the summary; it can't wake Claude.
- **PostCompact** (async rewake) then wakes Claude to save that section with `/checkpoint <topic>` (trigger `compact`) and run `/checkpoint resume <topic>`, so the saved checkpoint replaces what the summary lost. It stays quiet when the topic has no milestone and PreCompact didn't run.

The mode flag is the file `~/.ai-memory/.state/mode.${CLAUDE_SESSION_ID}`. Its hooks are registered when this skill is first invoked and stay registered until /clear or /resume. With the flag absent they do nothing, which is how `off` works.

Current state: !`test -f ~/.ai-memory/.state/mode.${CLAUDE_SESSION_ID} && echo ON || echo OFF`

Arguments: `$ARGUMENTS`

- **`off`:** run `rm -f ~/.ai-memory/.state/mode.${CLAUDE_SESSION_ID}`, reply "autosave off", and stop.
- **`status`:** reply with the current state and the topic recorded in `~/.ai-memory/.state/topic.${CLAUDE_SESSION_ID}`, if any, then stop.
- **State is ON:** invoke the `checkpoint` skill with `$ARGUMENTS` as its arguments.
- **State is OFF:**
  1. Resolve and record the topic exactly as step 1 of the `checkpoint` skill does, with `--record`, including asking the user on main.
  2. Run `mkdir -p ~/.ai-memory/.state && date +%s > ~/.ai-memory/.state/mode.${CLAUDE_SESSION_ID} && date +%s > ~/.ai-memory/.state/prompt.${CLAUDE_SESSION_ID}`.
  3. Reply with one line: "autosave on for <project>/<topic>: checkpoint after 270s idle".
