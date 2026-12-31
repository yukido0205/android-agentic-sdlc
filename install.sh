#!/usr/bin/env bash
# install.sh — 1-click installer for android-agentic-sdlc (Antigravity, Gemini CLI, Claude Code)
#
# Loose-Coupled Coexistence Guarantees (symmetric 1-1 with ios-agentic-sdlc & agentic-sdlc-core):
#   - Registers hooks/plugins.d/android.json + single-process hooks/sdlc-pre-tool-dispatch.py (<20ms)
#   - Keeps hooks.json as a physical JSON file (never overwrites iOS or Core hook registrations)
#   - Namespaces scripts under scripts/android/* with non-destructive auto-detect shims at scripts/*
#   - Supports --stealth (<kit>/work/<repo>/ + android-sdlc-workdir.md + ~/.gitignore_global), --uninstall, --with-core
#
# Usage:
#   ./install.sh --project /path/to/android-app [--target agy|claude|all] [--copy] [--with-root-scripts] [--stealth] [--with-core]
#   ./install.sh --global [--target agy|claude|all] [--copy] [--with-core]
#   ./install.sh (--project <dir> | --global) --uninstall

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="all"
MODE="symlink"
SCOPE=""
PROJECT_DIR=""
WITH_ROOT_SCRIPTS="false"
STEALTH="false"
WITH_CORE="false"
ACTION="install"

GLOBAL_IGNORE_BEGIN="# >>> android-agentic-sdlc >>>"
GLOBAL_IGNORE_END="# <<< android-agentic-sdlc <<<"
GLOBAL_IGNORE_PATTERNS=(
  ".claude/rules/code-hygiene.md"
  ".claude/rules/android-*"
  ".claude/hooks/scripts/pre-tool-guard.py"
  ".claude/agents/code-reviewer.md"
  ".claude/agents/qc-tester.md"
  ".claude/scripts/*"
)

usage() {
  cat <<EOF
Usage:
  ./install.sh --project <path-to-android-repo> [--target agy|claude|all] [--copy] [--with-root-scripts] [--stealth] [--with-core]
  ./install.sh --global [--target agy|claude|all] [--copy] [--with-core]
  ./install.sh (--project <dir> | --global) --uninstall

Options:
  --project <dir>       Install into a specific Android project workspace (.agents/ and/or .claude/)
  --global              Install globally (~/.gemini/config/ and/or ~/.claude/)
  --target <name>       Platform: 'agy' (Antigravity & Gemini CLI), 'claude' (Claude Code), or 'all' (default: all)
  --copy                Copy files instead of creating symlinks (default: symlink so 'git pull' auto-updates)
  --with-root-scripts   Also symlink/copy helper scripts into <project>/scripts/ (opt-in to keep git status clean)
  --stealth             Store generated plans/ & .maestro/ outside the project under <kit>/work/<repo>/ and update ~/.gitignore_global
  --with-core           Also run sibling ../agentic-sdlc-core/install.sh if present
  --uninstall           Remove android-agentic-sdlc files and hook registrations while preserving iOS/Core plugins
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
    --stealth)
      STEALTH="true"
      shift
      ;;
    --with-core)
      WITH_CORE="true"
      shift
      ;;
    --uninstall)
      ACTION="uninstall"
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

ensure_physical_dispatcher() {
  local base_dir="$1"
  mkdir -p "$base_dir/hooks/plugins.d"
  cp "$REPO_DIR/hooks/sdlc-pre-tool-dispatch.py" "$base_dir/hooks/sdlc-pre-tool-dispatch.py"
  chmod +x "$base_dir/hooks/sdlc-pre-tool-dispatch.py"
}

update_agy_hooks_json() {
  local base_dir="$1"
  local hooks_file="$base_dir/hooks.json"
  if [[ -L "$hooks_file" ]]; then
    local tmp_content=""
    if [[ -f "$hooks_file" ]]; then
      tmp_content="$(cat "$hooks_file")"
    fi
    rm -f "$hooks_file"
    if [[ -n "$tmp_content" ]]; then
      printf '%s\n' "$tmp_content" > "$hooks_file"
    fi
  fi

  python3 - "$hooks_file" "$base_dir/hooks/plugins.d" <<'PY'
import json, pathlib, sys

hooks_path = pathlib.Path(sys.argv[1])
plugins_d = pathlib.Path(sys.argv[2])
active_plugins = sorted(plugins_d.glob("*.json")) if plugins_d.is_dir() else []

data = {}
if hooks_path.is_file():
    try:
        loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}

for legacy_key in ("mobile-skills-guard", "ios-sdlc-guard", "agentic-sdlc-guard"):
    data.pop(legacy_key, None)

if active_plugins:
    cmd = (
        "python3 -c 'import os,runpy; "
        "p=next((x for x in [\"./hooks/sdlc-pre-tool-dispatch.py\",\".agents/hooks/sdlc-pre-tool-dispatch.py\","
        "\".claude/hooks/sdlc-pre-tool-dispatch.py\",os.path.expanduser(\"~/.gemini/config/hooks/sdlc-pre-tool-dispatch.py\"),"
        "os.path.expanduser(\"~/.claude/hooks/sdlc-pre-tool-dispatch.py\")] if os.path.exists(x)), None); "
        "p and runpy.run_path(p, run_name=\"__main__\")'"
    )
    data["agentic-sdlc-guard"] = {
        "enabled": True,
        "PreToolUse": [
            {
                "matcher": "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|run_command|Write|Edit|MultiEdit|Bash",
                "hooks": [{"type": "command", "command": cmd, "timeout": 5}],
            }
        ],
    }

if data:
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
elif hooks_path.exists():
    hooks_path.unlink()
PY
}

manage_claude_pretool_hook() {
  local settings_file="$1"
  local plugins_d_dir="$2"
  python3 - "$settings_file" "$plugins_d_dir" <<'PY'
import json, pathlib, sys

settings_path = pathlib.Path(sys.argv[1])
plugins_d = pathlib.Path(sys.argv[2])
active_plugins = sorted(plugins_d.glob("*.json")) if plugins_d.is_dir() else []

if not settings_path.is_file() and not active_plugins:
    sys.exit(0)

data = {}
if settings_path.is_file():
    try:
        loaded = json.loads(settings_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        sys.exit(0)

hooks = data.get("hooks")
if isinstance(hooks, dict) and isinstance(hooks.get("PreToolUse"), list):
    hooks["PreToolUse"] = [
        e for e in hooks["PreToolUse"]
        if not (
            isinstance(e, dict)
            and any(
                any(tok in str(h.get("command", "")) for tok in ("pre-tool-guard.py", "ios-guard.py", "sdlc-pre-tool-dispatch.py"))
                for h in (e.get("hooks") or [])
                if isinstance(h, dict)
            )
        )
    ]

if active_plugins:
    hooks = data.setdefault("hooks", {})
    pre = hooks.setdefault("PreToolUse", [])
    cmd = (
        "python3 -c 'import os,runpy; "
        "p=next((x for x in [\".claude/hooks/sdlc-pre-tool-dispatch.py\","
        "os.path.expanduser(\"~/.claude/hooks/sdlc-pre-tool-dispatch.py\")] "
        "if os.path.exists(x)), None); "
        "p and runpy.run_path(p, run_name=\"__main__\")'"
    )
    pre.append(
        {
            "matcher": "Write|Edit|MultiEdit|Bash",
            "hooks": [{"type": "command", "command": cmd, "timeout": 5}],
        }
    )
else:
    if isinstance(hooks, dict):
        if not hooks.get("PreToolUse"):
            hooks.pop("PreToolUse", None)
        if not hooks:
            data.pop("hooks", None)

if data:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
elif settings_path.is_file():
    settings_path.write_text("{}\n", encoding="utf-8")
PY
}

install_shims() {
  local scripts_dir="$1"
  mkdir -p "$scripts_dir"
  cp "$REPO_DIR/scripts/sdlc-stack-shim.py" "$scripts_dir/sdlc-stack-shim.py"
  chmod +x "$scripts_dir/sdlc-stack-shim.py"
  for shared_entry in init-worktree.sh init_worktree.py watch-daemon.py watch-jira.py watch-mr.py; do
    rm -rf "$scripts_dir/$shared_entry"
    ln -s "sdlc-stack-shim.py" "$scripts_dir/$shared_entry"
  done
}

cleanup_shims_if_empty() {
  local scripts_dir="$1"
  [[ -d "$scripts_dir" ]] || return 0
  if [[ ! -d "$scripts_dir/core" && ! -d "$scripts_dir/android" && ! -d "$scripts_dir/ios" ]]; then
    for entry in sdlc-stack-shim.py sdlc-daemon.py prove.py machine-gate.py watch-daemon.py watch-jira.py watch-mr.py init_worktree.py init-worktree.sh; do
      rm -f "$scripts_dir/$entry"
    done
  fi
}

install_into_dir() {
  local base_dir="$1"
  local include_hooks_json="$2"
  local platform="$3"

  mkdir -p "$base_dir/skills" "$base_dir/agents" "$base_dir/rules" "$base_dir/hooks/scripts" "$base_dir/hooks/plugins.d" "$base_dir/scripts/android"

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

  # Namespaced Android scripts (zero collision with ios-agentic-sdlc or agentic-sdlc-core)
  for entry in init-worktree.sh init_worktree.py gradle-build.py maestro-mcp-wrapper.py android_plugin_guards.py sdlc_core_bridge.py watch-daemon.py watch-jira.py watch-mr.py watchers; do
    if [[ -e "$REPO_DIR/scripts/$entry" ]]; then
      link_or_copy "$REPO_DIR/scripts/$entry" "$base_dir/scripts/android/$entry"
    fi
  done

  # Top-level non-colliding Android scripts + stack-aware shims for shared names
  link_or_copy "$REPO_DIR/scripts/gradle-build.py" "$base_dir/scripts/gradle-build.py"
  if [[ ! -e "$base_dir/scripts/maestro-mcp-wrapper.py" ]]; then
    link_or_copy "$REPO_DIR/scripts/maestro-mcp-wrapper.py" "$base_dir/scripts/maestro-mcp-wrapper.py"
  fi
  if [[ ! -d "$base_dir/scripts/ios" ]]; then
    link_or_copy "$REPO_DIR/scripts/watchers" "$base_dir/scripts/watchers"
  fi
  install_shims "$base_dir/scripts"

  ensure_physical_dispatcher "$base_dir"
  cat > "$base_dir/hooks/plugins.d/android.json" <<EOF
{
  "plugin_api_version": 1,
  "kit_id": "android",
  "repo_root": "$REPO_DIR",
  "manifest_path": "$REPO_DIR/stack-plugin.json",
  "guard_module": "scripts/android_plugin_guards.py"
}
EOF

  if [[ "$include_hooks_json" == "true" ]]; then
    update_agy_hooks_json "$base_dir"
  fi
}

uninstall_from_dir() {
  local base_dir="$1"
  local include_hooks_json="$2"
  [[ -d "$base_dir" ]] || return 0

  for skill_path in "$REPO_DIR"/skills/*; do
    [[ -d "$skill_path" ]] || continue
    rm -rf "$base_dir/skills/$(basename "$skill_path")"
  done
  for agent_path in "$REPO_DIR"/agents/*.md; do
    [[ -f "$agent_path" ]] || continue
    rm -f "$base_dir/agents/$(basename "$agent_path")"
  done
  rm -f "$base_dir/rules/code-hygiene.md" "$base_dir/rules/android-sdlc-workdir.md"
  rm -f "$base_dir/hooks/scripts/pre-tool-guard.py" "$base_dir/hooks/plugins.d/android.json"
  rm -rf "$base_dir/scripts/android" "$base_dir/scripts/gradle-build.py"
  if [[ -L "$base_dir/scripts/watchers" && "$(readlink "$base_dir/scripts/watchers")" == "$REPO_DIR/"* ]]; then
    rm -f "$base_dir/scripts/watchers"
    if [[ -e "$base_dir/scripts/ios/watchers" ]]; then
      ln -s "ios/watchers" "$base_dir/scripts/watchers"
    fi
  elif [[ ! -d "$base_dir/scripts/ios" ]]; then
    rm -rf "$base_dir/scripts/watchers"
  fi
  if [[ -L "$base_dir/scripts/maestro-mcp-wrapper.py" && "$(readlink "$base_dir/scripts/maestro-mcp-wrapper.py")" == "$REPO_DIR/"* ]]; then
    rm -f "$base_dir/scripts/maestro-mcp-wrapper.py"
  fi

  cleanup_shims_if_empty "$base_dir/scripts"

  if [[ "$include_hooks_json" == "true" ]]; then
    update_agy_hooks_json "$base_dir"
  fi
  if [[ -d "$base_dir/hooks/plugins.d" ]] && [[ -z "$(ls -A "$base_dir/hooks/plugins.d" 2>/dev/null)" ]]; then
    rm -f "$base_dir/hooks/sdlc-pre-tool-dispatch.py"
    rmdir "$base_dir/hooks/plugins.d" 2>/dev/null || true
  fi
}

global_ignore_file() {
  local f
  f="$(git config --global core.excludesfile || true)"
  [[ -n "$f" ]] || { f="$HOME/.gitignore_global"; git config --global core.excludesfile "$f"; }
  echo "${f/#\~/$HOME}"
}

remove_global_ignore_block() {
  local f="$1"
  [[ -f "$f" ]] || return 0
  grep -qF "$GLOBAL_IGNORE_BEGIN" "$f" 2>/dev/null || return 0
  awk -v b="$GLOBAL_IGNORE_BEGIN" -v e="$GLOBAL_IGNORE_END" \
    '$0==b{skip=1;next} $0==e{skip=0;next} !skip' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
}

add_global_ignore_block() {
  local f="$1"
  remove_global_ignore_block "$f"
  {
    echo "$GLOBAL_IGNORE_BEGIN"
    printf '%s\n' "${GLOBAL_IGNORE_PATTERNS[@]}"
    echo "$GLOBAL_IGNORE_END"
  } >> "$f"
}

setup_stealth_workdir() {
  local repo_name common_dir dir
  common_dir="$(git -C "$PROJECT_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [[ -n "$common_dir" ]]; then
    repo_name="$(basename "$(dirname "$common_dir")")"
  else
    repo_name="$(basename "$PROJECT_DIR")"
  fi
  dir="$REPO_DIR/work/$repo_name"
  mkdir -p "$dir/plans" "$dir/.maestro"
  cat > "$dir/android-sdlc-workdir.md" <<EOF
---
name: android-sdlc-workdir
description: External work folder path (<work>) for Android SDLC skills in $repo_name.
trigger: always_on
---

# Android SDLC Work Folder (Stealth Mode)

\`<work>\` in every Android SDLC skill resolves to: \`$dir\`

- Plans and state files: \`<work>/plans/<EPIC|TICKET>/\` (\`PLAN.md\`, \`CONTRACT.md\`, \`flow-bug.md\`, \`flow-task.md\`, \`regression-plan.md\`, \`qc-checklist.md\`).
- Maestro flows: \`<work>/.maestro/<EPIC|TICKET>/\`; E2E runs and digests are written alongside them.
- Never create \`plans/\` or \`.maestro/\` inside the git repository while Stealth Mode is active.
EOF
  if [[ "$TARGET" == "agy" || "$TARGET" == "all" ]]; then
    mkdir -p "$PROJECT_DIR/.agents/rules"
    ln -sfn "$dir/android-sdlc-workdir.md" "$PROJECT_DIR/.agents/rules/android-sdlc-workdir.md"
  fi
  if [[ "$TARGET" == "claude" || "$TARGET" == "all" ]]; then
    mkdir -p "$PROJECT_DIR/.claude/rules"
    ln -sfn "$dir/android-sdlc-workdir.md" "$PROJECT_DIR/.claude/rules/android-sdlc-workdir.md"
  fi
  add_global_ignore_block "$(global_ignore_file)"
  echo "🕵️  Stealth work folder configured -> $dir"
}

if [[ "$SCOPE" == "project" ]]; then
  if [[ -z "$PROJECT_DIR" || ! -d "$PROJECT_DIR" ]]; then
    echo "Error: Project directory '$PROJECT_DIR' does not exist."
    exit 1
  fi
  PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"

  if [[ "$ACTION" == "uninstall" ]]; then
    uninstall_from_dir "$PROJECT_DIR/.agents" "true"
    uninstall_from_dir "$PROJECT_DIR/.claude" "false"
    manage_claude_pretool_hook "$PROJECT_DIR/.claude/settings.local.json" "$PROJECT_DIR/.claude/hooks/plugins.d"
    if [[ "$STEALTH" == "true" ]]; then
      remove_global_ignore_block "$(git config --global core.excludesfile 2>/dev/null || echo "$HOME/.gitignore_global")"
    fi
    echo "✅ Uninstalled android-agentic-sdlc from $PROJECT_DIR"
    exit 0
  fi

  if [[ "$TARGET" == "agy" || "$TARGET" == "all" ]]; then
    install_into_dir "$PROJECT_DIR/.agents" "true" "agy"
    echo "✅ Installed for Antigravity & Gemini CLI -> $PROJECT_DIR/.agents/ ($MODE)"
  fi

  if [[ "$TARGET" == "claude" || "$TARGET" == "all" ]]; then
    install_into_dir "$PROJECT_DIR/.claude" "false" "claude"
    manage_claude_pretool_hook "$PROJECT_DIR/.claude/settings.local.json" "$PROJECT_DIR/.claude/hooks/plugins.d"
    echo "✅ Installed for Claude Code              -> $PROJECT_DIR/.claude/ ($MODE)"
  fi

  if [[ "$WITH_ROOT_SCRIPTS" == "true" ]]; then
    mkdir -p "$PROJECT_DIR/scripts"
    for script_name in init-worktree.sh init_worktree.py gradle-build.py maestro-mcp-wrapper.py sdlc_core_bridge.py watch-daemon.py watch-jira.py watch-mr.py watchers; do
      if [[ -e "$REPO_DIR/scripts/$script_name" ]]; then
        link_or_copy "$REPO_DIR/scripts/$script_name" "$PROJECT_DIR/scripts/$script_name"
      fi
    done
    echo "✅ Installed Worktree, Build, Watcher & MCP Wrapper Scripts -> $PROJECT_DIR/scripts/ ($MODE)"
  fi

  if [[ "$STEALTH" == "true" ]]; then
    setup_stealth_workdir
  fi

  if [[ "$WITH_CORE" == "true" && -x "$REPO_DIR/../agentic-sdlc-core/install.sh" ]]; then
    "$REPO_DIR/../agentic-sdlc-core/install.sh" --project "$PROJECT_DIR" --target "$TARGET" $([[ "$MODE" == "copy" ]] && echo "--copy" || true)
  fi
elif [[ "$SCOPE" == "global" ]]; then
  if [[ "$ACTION" == "uninstall" ]]; then
    uninstall_from_dir "$HOME/.gemini/config" "true"
    uninstall_from_dir "$HOME/.claude" "false"
    manage_claude_pretool_hook "$HOME/.claude/settings.json" "$HOME/.claude/hooks/plugins.d"
    echo "✅ Uninstalled android-agentic-sdlc globally"
    exit 0
  fi

  if [[ "$TARGET" == "agy" || "$TARGET" == "all" ]]; then
    install_into_dir "$HOME/.gemini/config" "true" "agy"
    echo "✅ Installed globally for Antigravity & Gemini CLI -> $HOME/.gemini/config/ ($MODE)"
  fi

  if [[ "$TARGET" == "claude" || "$TARGET" == "all" ]]; then
    install_into_dir "$HOME/.claude" "false" "claude"
    manage_claude_pretool_hook "$HOME/.claude/settings.json" "$HOME/.claude/hooks/plugins.d"
    echo "✅ Installed globally for Claude Code              -> $HOME/.claude/ ($MODE)"
  fi

  if [[ "$WITH_CORE" == "true" && -x "$REPO_DIR/../agentic-sdlc-core/install.sh" ]]; then
    "$REPO_DIR/../agentic-sdlc-core/install.sh" --global --target "$TARGET" $([[ "$MODE" == "copy" ]] && echo "--copy" || true)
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
