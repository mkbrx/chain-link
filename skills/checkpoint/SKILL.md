---
name: checkpoint
description: Save this session's conclusions, with their sources, model and effort, as a milestone in ~/.ai-memory so later sessions reuse them instead of re-reading sources, and resume a topic's latest checkpoint in a new session. Use when the user runs /checkpoint, when an AUTOSAVE reminder asks for it, when a major decision has just been made, when the user wants to pick up or continue earlier work (resume), or before starting work that depends on earlier conclusions (to check what is stale).
argument-hint: "[topic] | resume [topic] | head [topic] | stale [topic] | verify C-id,..."
---

# Checkpoint

The context window should hold conclusions, not the sources they were drawn from. This skill writes conclusions to a searchable store so that no session re-derives them, and it flags any conclusion whose evidence has changed or can't be checked.

The CLI is `~/.claude/skills/checkpoint/bin/aimem`. It is an executable, so run it as written (it is called `aimem` below). Don't store it in a shell variable: zsh won't split the variable and bash won't expand the `~` inside it. The exact on-disk format is in `~/.claude/skills/checkpoint/CONTRACT.md`. You don't need to read it to use this skill.

## 1. Pick the topic
Run `aimem topic --cwd "$PWD" --session-id ${CLAUDE_SESSION_ID} [--arg "<topic argument>"] [--record]`.
- The topic argument is the first word of `$ARGUMENTS`, or the second word when the first is `resume`, `head` or `stale`. Leave `--arg` out when there is none.
- Add `--record` unless the first word is `resume`, `head` or `stale`. That saves the choice for the idle hook and the session start hook. Checking or reading another topic must not change the session's topic. `resume` records too, but only after it confirms the topic has milestones (step 2).

Without `--arg`, the topic is this session's recorded topic when it belongs to this checkout, and the branch otherwise.
- **Exit 0:** the output is `<project>\t<topic>`.
- **Exit 3** (output `ASK\t<project>`: on main/master, detached HEAD or outside git, with no argument and no recorded topic): ask the user for a topic and stop until they answer. Don't make one up.

## 2. Route on the arguments
- **`resume [topic]`:** pick up a topic's latest checkpoint and make it this session's topic.
  1. If step 1 exited 3, list the topics that have saved context with `ls ~/.ai-memory/<project>/milestones`, ask the user which one to resume, and stop until they answer.
  2. Check that `~/.ai-memory/<project>/milestones/<topic>/m` holds at least one `.md` file. If it doesn't, say there is no checkpoint for that topic, list the ones that exist, and stop. Don't run `head` on it, because `head` creates an empty topic.
  3. Rerun step 1 with `--record`, so autosave and later `/checkpoint` runs use this topic.
  4. Print HEAD.md with `aimem head --cwd "$PWD" --topic <topic>`. Its "Where we left off" block holds the last task state, the next step and the open branches.
  5. Run the `stale` route below on the topic. Then reply with the task state, the next step, and which conclusions were flagged and how you handled them. Don't start the next step until the user asks.
     - **After an `AUTOSAVE: context compacted` reminder:** the user didn't ask for this resume; compaction did. Keep the reply to one line (topic and flagged count). If the compaction summary shows a task still in progress, carry on with it, trusting the checkpoint over the summary where they disagree. Otherwise end the turn.
- **`stale [topic]`:** run `aimem stale --cwd "$PWD" --topic <topic> --current-model <served model> --current-effort "${CLAUDE_EFFORT}"`. The served model is the `message.model` of this session's last assistant line: `tail -n 50 <transcript> | jq -r 'select(.type=="assistant") | .message.model' | tail -1`. Then handle each line:
  - **`STALE` / `MISSING`:** re-read only that source and check the conclusion against it. For a `query` source, rerun the search and investigate what was added or removed.
  - **`UNKNOWN`:** the evidence couldn't be checked, so treat the conclusion as unverified. Re-establish it from the source, or say it's unverified when you use it.
  - **`ELSEWHERE`:** the conclusion cites a file in a different checkout. Re-read the file in this checkout before relying on it.
  - **`REMOTE`:** make one cheap metadata call, such as the Linear ticket's updatedAt. Re-read the source only if it's newer.
  - **`UPGRADE`:** you are a stronger model or effort than the author. Read the stored conclusion and its cited lines, and confirm or correct it.
  - **`DEP`:** handle the conclusions it depends on first.

  Record what still holds with `aimem verify --cwd "$PWD" --topic <topic> --ids <ids> --transcript <transcript>`. Write corrected conclusions as a new milestone whose `supersedes` lists the old ids. Then stop.
- **`verify C-..,C-..`:** run that verify command directly, then stop.
- **`head [topic]`:** print that topic's HEAD.md with `aimem head --cwd "$PWD" --topic <topic>` and stop. This only reads: it doesn't record the topic or check staleness. To continue work on the topic, use `resume`.
- **Anything else, or nothing:** write a milestone (step 3).

## 3. Write the milestone
When the trigger is `compact`, the conversation is gone. Take the conclusions from the summary's `## Unsaved conclusions for <topic>` section, and drop any that HEAD.md already holds. Before writing each one, re-read the lines or ticket it cites and check it still says what the conclusion claims, because fingerprints are taken at write time and would otherwise vouch for a paraphrase. Drop any whose evidence you can't find, and mention it in the report. If the section says `none` or is missing, run `ack` (below) instead of writing.
Collect only conclusions reached since this topic's last milestone. HEAD.md lists the live ones; `aimem head --cwd "$PWD" --topic <topic>` prints it. Write:
- one conclusion per finding or decision, using its own `kind` and `body` keys:
  - **finding:** `{cause, effect, conclusion}`. For an investigation, also add the optional keys so the next session can skip work already done:
    - `ruled_out`: each rejected alternative, why, and what change would reopen it.
    - `open_branches`: the paths you couldn't resolve.
    - `next_action`
  - **decision:** `{if, then, because}`. A user decision quotes the user's words exactly in `because`, since transcripts are deleted after about 30 days.
- `sources` for every conclusion. Each kind takes a different shape:
  - **file:** `{"kind":"file","ref":"src/x.py","loc":"40-58"}`. File paths are stored relative to the repo, so another checkout checks its own copy.
  - **linear:** `{"kind":"linear","ref":"LIN-123","fp":"updated:<iso>"}`
  - **chat:** `{"kind":"chat","ref":"session:<id>#<msg-uuid>"}`
  - **query:** `{"kind":"query","ref":"grep:<python regex>","loc":"<repo-relative dir>"}`

  File and query fingerprints are computed for you; remote ones need `fp` set from what you saw.

  A claim that a list is complete ("these are all the implementations") must cite a `query` source, so that a new match in a new file flags it. A chat quote can show what the user decided. It can't show the current state of a system, so cite the file, query or ticket for that.
- `keywords`: 3 to 8 terms someone would grep for later.
- `depends_on` and `supersedes` set to C-ids from HEAD.md, where they apply.
- `agent: "<subagent id>"` on any conclusion a subagent produced, so its model is read from that subagent's transcript. Never state a model yourself.
- `summary`: the task state in one line: the objective, what's done, and the next action.

Pipe the JSON to `aimem write --cwd "$PWD" --topic <topic> --trigger <idle|manual|decision|compact> --session-id ${CLAUDE_SESSION_ID} --transcript <this session's transcript path>`. Find the transcript with `ls ~/.claude/projects/*/${CLAUDE_SESSION_ID}.jsonl`; don't rebuild the path from the cwd. Use the trigger from the AUTOSAVE reminder if one arrived, otherwise `manual`. Use `decision` right after a major decision.

If nothing new has been concluded since the last milestone, don't write one. Run `aimem ack --cwd "$PWD" --session-id ${CLAUDE_SESSION_ID}` so the idle hook stops asking, and say so in one line.

## 4. Report
Reply with one line: the milestone path, the number of conclusions written, and the number of live conclusions in HEAD. When the trigger was `idle`, add nothing else and end the turn. When it was `compact`, go straight on to the `/checkpoint resume` the reminder asks for.

## Before re-reading a source
Before reading a file, ticket or page you may have concluded about earlier, run `rg -l '<repo-relative path or id>' ~/.ai-memory/<project>`. If a live conclusion cites it, run `stale` on that topic and reuse the conclusion when it isn't flagged.
