#!/bin/sh
# Installs the chain-link skills for Claude Code: links skills/checkpoint and
# skills/autosave into the config dir's skills folder, then wires the
# session-start and compaction hooks into its settings.json. The compaction
# hooks live in settings.json, not in the autosave skill's frontmatter, because
# frontmatter hooks are dropped on exit, /clear and /resume while the autosave
# flag stays on. Safe to rerun. `--uninstall` reverses both steps.
set -eu

REPO="$(cd -P "$(dirname "$0")" && pwd -P)"
CONFIG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
SKILLS="checkpoint autosave"

# Prints the command-line help.
usage() {
  cat <<EOF
usage: install.sh [--uninstall]

Links the checkpoint and autosave skills into $CONFIG/skills and wires their
SessionStart, PreCompact and PostCompact hooks into $CONFIG/settings.json.
Set CLAUDE_CONFIG_DIR to install into another config dir.
EOF
}

# Prints the physical path a link or directory resolves to, or nothing.
resolved() {
  (cd -P "$1" 2>/dev/null && pwd -P) || true
}

# Succeeds when the skill's destination is free, or is a symlink that can be repointed.
check_destination() {
  dst="$CONFIG/skills/$1"
  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    echo "install.sh: $dst exists and is not a symlink; move it away and rerun" >&2
    return 1
  fi
}

# Links one skill into the config dir, repointing a symlink that leads elsewhere.
link_skill() {
  src="$REPO/skills/$1"
  dst="$CONFIG/skills/$1"
  if [ -L "$dst" ]; then
    if [ "$(resolved "$dst")" = "$src" ]; then
      echo "skill $1: already linked"
      return 0
    fi
    echo "skill $1: relinking (was -> $(readlink "$dst"))"
    rm "$dst"
  else
    echo "skill $1: linked"
  fi
  ln -s "$src" "$dst"
}

# Removes one skill's symlink, but only when it points into this checkout.
unlink_skill() {
  dst="$CONFIG/skills/$1"
  if [ -L "$dst" ] && [ "$(resolved "$dst")" = "$REPO/skills/$1" ]; then
    rm "$dst"
    echo "skill $1: unlinked"
  else
    echo "skill $1: not linked to this checkout, left alone"
  fi
}

# Runs the settings.json editor that ships with the checkpoint skill.
wire_hooks() {
  /usr/bin/python3 -I "$REPO/skills/checkpoint/bin/wire-hooks" "$1" --config-dir "$CONFIG"
}

# Links both skills and wires the hooks; nothing is changed if a destination is blocked.
install() {
  for s in $SKILLS; do check_destination "$s"; done
  mkdir -p "$CONFIG/skills"
  for s in $SKILLS; do link_skill "$s"; done
  wire_hooks install
  echo "done: restart Claude Code to pick up the skills and hooks"
}

# Removes the hooks first, so no hook is left pointing at an unlinked skill.
uninstall() {
  wire_hooks uninstall
  for s in $SKILLS; do unlink_skill "$s"; done
}

case "${1:-}" in
  '') install;;
  --uninstall) uninstall;;
  -h|--help) usage;;
  *) usage >&2; exit 2;;
esac
