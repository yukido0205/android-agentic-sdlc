#!/usr/bin/env bash
# install.sh — 1-click installer for android-agentic-sdlc (Antigravity, Gemini CLI, Claude Code)
#
# Usage:
#   ./install.sh --project /path/to/android-app [--target agy|claude|all] [--copy] [--with-root-scripts]
#   ./install.sh --global [--target agy|claude|all] [--copy]

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="all"
MODE="symlink"
SCOPE=""
PROJECT_DIR=""
WITH_ROOT_SCRIPTS="false"

usage() {
  cat <<EOF
Usage:
  ./install.sh --project <path-to-android-repo> [--target agy|claude|all] [--copy] [--with-root-scripts]
  ./install.sh --global [--target agy|claude|all] [--copy]

Options:
  --project <dir>       Install into a specific Android project workspace (.agents/ and/or .claude/)
  --global              Install globally (~/.gemini/config/ and/or ~/.claude/)
  --target <name>       Platform: 'agy' (Antigravity & Gemini CLI), 'claude' (Claude Code), or 'all' (default: all)
  --copy                Copy files instead of creating symlinks (default: symlink so 'git pull' auto-updates)
  --with-root-scripts   Also symlink/copy helper scripts into <project>/scripts/ (opt-in to keep git status clean)
  -h, --help            Show this help message
EOF
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project)
      SCOPE="project"
      PROJECT_DIR="${2:-}"
      shift 2
      ;;
    --global)
      SCOPE="global"
      shift
      ;;
    --target)
      TARGET="${2:-all}"
      shift 2
      ;;
    --copy)
      MODE="copy"
      shift
      ;;
    --with-root-scripts)
      WITH_ROOT_SCRIPTS="true"
      shift
      ;;
    -h|--help)
      usage
      ;;
    *)
      echo "Unknown option: $1"
      usage
      ;;
  esac
done

if [[ -z "$SCOPE" ]]; then
  usage
fi

link_or_copy() {
  local src="$1"
  local dst="$2"
  rm -rf "$dst"
  if [[ "$MODE" == "copy" ]]; then
    cp -R "$src" "$dst"
    if [[ -d "$dst" ]]; then
      find "$dst" -type d -name "__pycache__" -prune -exec rm -rf {} +
      find "$dst" -type f \( -name "*.pyc" -o -name "*.pyo" -o -name "*.pyd" \) -delete
    fi
  else
    ln -s "$src" "$dst"
  fi
}

install_into_dir() {
  local base_dir="$1"
  local include_hooks_json="$2"
  local platform="$3"

  mkdir -p "$base_dir/skills" "$base_dir/agents" "$base_dir/rules" "$base_dir/hooks/scripts" "$base_dir/scripts"

  for skill_path in "$REPO_DIR"/skills/*; do
    [[ -d "$skill_path" ]] || continue
    skill_name="$(basename "$skill_path")"
    link_or_copy "$skill_path" "$base_dir/skills/$skill_name"
  done

  if [[ -d "$REPO_DIR/agents" ]]; then
    for agent_path in "$REPO_DIR"/agents/*.md; do
      [[ -f "$agent_path" ]] || continue
      agent_name="$(basename "$agent_path")"
      if [[ "$platform" == "claude" ]]; then
        rm -rf "$base_dir/agents/$agent_name"
        python3 "$REPO_DIR/scripts/render_claude_agent.py" "$agent_path" "$base_dir/agents/$agent_name"
      else
        link_or_copy "$agent_path" "$base_dir/agents/$agent_name"
      fi
    done
  fi

  link_or_copy "$REPO_DIR/rules/code-hygiene.md" "$base_dir/rules/code-hygiene.md"
  link_or_copy "$REPO_DIR/hooks/scripts/pre-tool-guard.py" "$base_dir/hooks/scripts/pre-tool-guard.py"

  if [[ -f "$REPO_DIR/scripts/init-worktree.sh" ]]; then
    link_or_copy "$REPO_DIR/scripts/init-worktree.sh" "$base_dir/scripts/init-worktree.sh"
    link_or_copy "$REPO_DIR/scripts/init_worktree.py" "$base_dir/scripts/init_worktree.py"
  fi
  if [[ -f "$REPO_DIR/scripts/gradle-build.py" ]]; then
    link_or_copy "$REPO_DIR/scripts/gradle-build.py" "$base_dir/scripts/gradle-build.py"
  fi
  if [[ -f "$REPO_DIR/scripts/maestro-mcp-wrapper.py" ]]; then
    link_or_copy "$REPO_DIR/scripts/maestro-mcp-wrapper.py" "$base_dir/scripts/maestro-mcp-wrapper.py"
  fi
  for watcher_entry in watch-daemon.py watch-jira.py watch-mr.py watchers; do
    if [[ -e "$REPO_DIR/scripts/$watcher_entry" ]]; then
      link_or_copy "$REPO_DIR/scripts/$watcher_entry" "$base_dir/scripts/$watcher_entry"
    fi
  done

  if [[ "$include_hooks_json" == "true" ]]; then
    link_or_copy "$REPO_DIR/hooks/hooks.json" "$base_dir/hooks.json"
  fi
}

register_claude_pretool_hook() {
  local settings_file="$1"
  python3 - "$settings_file" <<'PY'
import json
import os
import sys

settings_path = sys.argv[1]
hook_cmd = (
    'python3 -c \'import os,runpy; '
    'p=next((x for x in [".claude/hooks/scripts/pre-tool-guard.py",'
    'os.path.expanduser("~/.claude/hooks/scripts/pre-tool-guard.py")] '
    'if os.path.exists(x)), None); '
    'p and runpy.run_path(p, run_name="__main__")\''
)
hook_entry = {
    "matcher": "Write|Edit|MultiEdit|Bash",
    "hooks": [
        {
            "type": "command",
            "command": hook_cmd,
            "timeout": 5,
        }
    ],
}

data = {}
if os.path.exists(settings_path):
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            print(f"⚠️  Skipped PreToolUse hook registration: {settings_path} is not a JSON object.")
            sys.exit(0)
        data = loaded
    except Exception as exc:
        print(f"⚠️  Skipped PreToolUse hook registration: could not parse {settings_path} ({exc}).")
        sys.exit(0)

hooks = data.setdefault("hooks", {})
if not isinstance(hooks, dict):
    print(f"⚠️  Skipped PreToolUse hook registration: 'hooks' in {settings_path} is not a JSON object.")
    sys.exit(0)

pre_tool = hooks.setdefault("PreToolUse", [])
if not isinstance(pre_tool, list):
    print(f"⚠️  Skipped PreToolUse hook registration: 'hooks.PreToolUse' in {settings_path} is not a list.")
    sys.exit(0)

already_registered = any(
    isinstance(entry, dict)
    and any(
        isinstance(h, dict) and "pre-tool-guard.py" in str(h.get("command", ""))
        for h in (entry.get("hooks") or [])
    )
    for entry in pre_tool
)

if already_registered:
    print(f"ℹ️  Claude Code PreToolUse hook already registered -> {settings_path}")
    sys.exit(0)

pre_tool.append(hook_entry)
os.makedirs(os.path.dirname(settings_path), exist_ok=True)
with open(settings_path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
print(f"✅ Registered Claude Code PreToolUse hook -> {settings_path}")
PY
}

if [[ "$SCOPE" == "project" ]]; then
  if [[ -z "$PROJECT_DIR" || ! -d "$PROJECT_DIR" ]]; then
    echo "Error: Project directory '$PROJECT_DIR' does not exist."
    exit 1
  fi
  PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"

  if [[ "$TARGET" == "agy" || "$TARGET" == "all" ]]; then
    install_into_dir "$PROJECT_DIR/.agents" "true" "agy"
    echo "✅ Installed for Antigravity & Gemini CLI -> $PROJECT_DIR/.agents/ ($MODE)"
  fi

  if [[ "$TARGET" == "claude" || "$TARGET" == "all" ]]; then
    install_into_dir "$PROJECT_DIR/.claude" "false" "claude"
    echo "✅ Installed for Claude Code              -> $PROJECT_DIR/.claude/ ($MODE)"
    register_claude_pretool_hook "$PROJECT_DIR/.claude/settings.local.json"
  fi

  if [[ "$WITH_ROOT_SCRIPTS" == "true" ]]; then
    mkdir -p "$PROJECT_DIR/scripts"
    link_or_copy "$REPO_DIR/scripts/init-worktree.sh" "$PROJECT_DIR/scripts/init-worktree.sh"
    link_or_copy "$REPO_DIR/scripts/init_worktree.py" "$PROJECT_DIR/scripts/init_worktree.py"
    link_or_copy "$REPO_DIR/scripts/gradle-build.py" "$PROJECT_DIR/scripts/gradle-build.py"
    link_or_copy "$REPO_DIR/scripts/maestro-mcp-wrapper.py" "$PROJECT_DIR/scripts/maestro-mcp-wrapper.py"
    for watcher_entry in watch-daemon.py watch-jira.py watch-mr.py watchers; do
      if [[ -e "$REPO_DIR/scripts/$watcher_entry" ]]; then
        link_or_copy "$REPO_DIR/scripts/$watcher_entry" "$PROJECT_DIR/scripts/$watcher_entry"
      fi
    done
    echo "✅ Installed Worktree, Build, Watcher & MCP Wrapper Scripts -> $PROJECT_DIR/scripts/ ($MODE)"
  fi
elif [[ "$SCOPE" == "global" ]]; then
  if [[ "$TARGET" == "agy" || "$TARGET" == "all" ]]; then
    install_into_dir "$HOME/.gemini/config" "true" "agy"
    echo "✅ Installed globally for Antigravity & Gemini CLI -> $HOME/.gemini/config/ ($MODE)"
  fi

  if [[ "$TARGET" == "claude" || "$TARGET" == "all" ]]; then
    install_into_dir "$HOME/.claude" "false" "claude"
    echo "✅ Installed globally for Claude Code              -> $HOME/.claude/ ($MODE)"
    register_claude_pretool_hook "$HOME/.claude/settings.json"
  fi
fi

print_mcp_wrapper_hint() {
  local wrapper_path="$1"
  echo ""
  echo "💡 Recommended — Maestro MCP Token Filter & Circuit Breaker:"
  echo "   Point your MCP client's 'maestro' server to:"
  echo "   { \"command\": \"python3\", \"args\": [\"$wrapper_path\"] }"
  echo "   (Cuts inspect_screen tokens 75–92% and enforces default 20-call session cap via MAESTRO_WRAPPER_MAX_INSPECTS.)"
}

if [[ "$SCOPE" == "project" ]]; then
  if [[ "$WITH_ROOT_SCRIPTS" == "true" ]]; then
    print_mcp_wrapper_hint "$PROJECT_DIR/scripts/maestro-mcp-wrapper.py"
  elif [[ "$TARGET" == "claude" ]]; then
    print_mcp_wrapper_hint "$PROJECT_DIR/.claude/scripts/maestro-mcp-wrapper.py"
  else
    print_mcp_wrapper_hint "$PROJECT_DIR/.agents/scripts/maestro-mcp-wrapper.py"
  fi
elif [[ "$SCOPE" == "global" ]]; then
  if [[ "$TARGET" == "claude" ]]; then
    print_mcp_wrapper_hint "$HOME/.claude/scripts/maestro-mcp-wrapper.py"
  else
    print_mcp_wrapper_hint "$HOME/.gemini/config/scripts/maestro-mcp-wrapper.py"
  fi
fi
