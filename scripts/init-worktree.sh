#!/usr/bin/env bash
# scripts/init-worktree.sh — Native Android Worktree Initializer
#
# Creates an isolated git worktree for parallel agent sessions (.worktrees/<TICKET>),
# symlinks vital Android/Agent gitignored files (local.properties, keystore.properties,
# google-services.json, .agents/, .claude/), without mutating gradle.properties.
#
# Usage:
#   ./scripts/init-worktree.sh <TICKET> [--branch <name>] [--from <ref>]
#

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [[ -z "$REPO_ROOT" ]]; then
  echo "❌ Error: Must be executed inside a git repository."
  exit 1
fi

# If inside an existing worktree, resolve canonical main repository root
COMMON_DIR="$(git rev-parse --git-common-dir 2>/dev/null || true)"
if [[ -n "$COMMON_DIR" && "$COMMON_DIR" != ".git" ]]; then
  REPO_ROOT="$(cd "$COMMON_DIR/.." && pwd)"
fi

TICKET=""
BRANCH=""
TICKET_TYPE=""
SLUG=""
BASE_REF="HEAD"
WORKERS=""
CUSTOM_DIR=""

usage() {
  local code="${1:-0}"
  cat <<EOF
Native Android Worktree Initializer for Parallel Agent Sessions

Usage:
  ./scripts/init-worktree.sh <TICKET> [options]

Arguments:
  <TICKET>               Ticket/feature identifier (e.g. PAY-101, PROJ-123, BUG-404)

Options:
  -b, --branch <name>    Custom branch name (default: feat/<TICKET>[-<slug>] or bugfix/<TICKET>[-<slug>])
  -t, --type <kind>      Ticket classification: bug|bugfix|fix|task|feat|feature|slice
  --slug <slug>          Optional short kebab-case slug appended to branch name
  --from <ref>           Base branch or commit reference (default: HEAD)
  --workers <N>          Deprecated: gradle.properties is left untouched; use scripts/gradle-build.py --max-workers
  --dir <path>           Custom worktree destination directory
  -h, --help             Show this help message
EOF
  exit "$code"
}

if [[ $# -eq 0 ]]; then
  usage 1
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage 0
      ;;
    -b|--branch)
      BRANCH="${2:-}"
      shift 2
      ;;
    -t|--type)
      TICKET_TYPE="${2:-}"
      shift 2
      ;;
    --slug)
      SLUG="${2:-}"
      shift 2
      ;;
    --from|--from-ref)
      BASE_REF="${2:-HEAD}"
      shift 2
      ;;
    --workers)
      WORKERS="${2:-2}"
      shift 2
      ;;
    --dir)
      CUSTOM_DIR="${2:-}"
      shift 2
      ;;
    -*)
      echo "Unknown option: $1"
      usage
      ;;
    *)
      if [[ -z "$TICKET" ]]; then
        TICKET="$1"
        shift
      else
        echo "Unexpected argument: $1"
        usage
      fi
      ;;
  esac
done

if [[ -z "$TICKET" ]]; then
  echo "❌ Error: Missing ticket identifier."
  usage
fi

# Normalize branch name if not explicitly provided (aligned with flow-bug bugfix/ and flow-task feat/)
if [[ -z "$BRANCH" ]]; then
  TYPE_LOWER="$(echo "$TICKET_TYPE" | tr '[:upper:]' '[:lower:]')"
  TICKET_UPPER="$(echo "$TICKET" | tr '[:lower:]' '[:upper:]')"
  if [[ "$TYPE_LOWER" =~ ^(bug|bugfix|fix|hotfix)$ ]]; then
    PREFIX="bugfix"
  elif [[ -n "$TYPE_LOWER" ]]; then
    PREFIX="feat"
  elif [[ "$TICKET_UPPER" =~ ^(BUG|FIX|HOTFIX) ]]; then
    PREFIX="bugfix"
  else
    PREFIX="feat"
  fi

  CLEAN_SLUG="$(echo "$SLUG" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//')"
  if [[ -n "$CLEAN_SLUG" ]]; then
    BRANCH="$PREFIX/$TICKET-$CLEAN_SLUG"
  else
    BRANCH="$PREFIX/$TICKET"
  fi
fi

WORKTREE_DIR="${CUSTOM_DIR:-$REPO_ROOT/.worktrees/$TICKET}"

echo "======================================================================"
echo "🚀 Initializing Android Worktree for [$TICKET]..."
echo "======================================================================"

# 1. Ensure .worktrees/ is in .gitignore
GITIGNORE="$REPO_ROOT/.gitignore"
if [[ -f "$GITIGNORE" ]]; then
  if ! grep -q "^\.worktrees" "$GITIGNORE"; then
    echo -e "\n# Git worktrees for parallel agent sessions\n.worktrees/" >> "$GITIGNORE"
    echo "📝 Added .worktrees/ to .gitignore"
  fi
else
  echo -e "# Git worktrees for parallel agent sessions\n.worktrees/" > "$GITIGNORE"
  echo "📝 Created .gitignore with .worktrees/"
fi

# 2. Create git worktree
if [[ -d "$WORKTREE_DIR" ]]; then
  echo "ℹ️  Worktree folder already exists at: $WORKTREE_DIR"
else
  mkdir -p "$(dirname "$WORKTREE_DIR")"
  if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
    echo "🌿 Checking out existing local branch '$BRANCH'..."
    git worktree add "$WORKTREE_DIR" "$BRANCH"
  elif git show-ref --verify --quiet "refs/remotes/origin/$BRANCH"; then
    echo "🌿 Checking out remote branch 'origin/$BRANCH'..."
    git worktree add "$WORKTREE_DIR" -b "$BRANCH" "origin/$BRANCH"
  else
    echo "🌿 Creating new branch '$BRANCH' from '$BASE_REF'..."
    git worktree add "$WORKTREE_DIR" -b "$BRANCH" "$BASE_REF"
  fi
fi

# 3. Symlink essential Android & Agent configs
link_item() {
  local src="$1"
  local dst="$2"
  if [[ -e "$src" || -L "$src" ]]; then
    mkdir -p "$(dirname "$dst")"
    rm -rf "$dst"
    ln -s "$src" "$dst"
    local rel_dst="${dst#$REPO_ROOT/}"
    echo "   🔗 Symlinked: $(basename "$src") -> $rel_dst"
  fi
}

echo ""
echo "🔗 Symlinking vital Android and Agent configs..."
# Android vital configuration
link_item "$REPO_ROOT/local.properties" "$WORKTREE_DIR/local.properties"
link_item "$REPO_ROOT/keystore.properties" "$WORKTREE_DIR/keystore.properties"
link_item "$REPO_ROOT/secrets.properties" "$WORKTREE_DIR/secrets.properties"
link_item "$REPO_ROOT/local.defaults.properties" "$WORKTREE_DIR/local.defaults.properties"

# Google Services JSON configs (root and any module-level)
link_item "$REPO_ROOT/google-services.json" "$WORKTREE_DIR/google-services.json"
while IFS= read -r -d '' gs_file; do
  rel_path="${gs_file#$REPO_ROOT/}"
  if [[ "$rel_path" != .worktrees/* && "$rel_path" != */build/* && "$rel_path" != "google-services.json" ]]; then
    link_item "$gs_file" "$WORKTREE_DIR/$rel_path"
  fi
done < <(find "$REPO_ROOT" -name "google-services.json" -not -path "*/.worktrees/*" -not -path "*/build/*" -print0 2>/dev/null)

# Agent SDLC skills, rules & pre-tool guard hooks
link_item "$REPO_ROOT/.agents" "$WORKTREE_DIR/.agents"
link_item "$REPO_ROOT/.claude" "$WORKTREE_DIR/.claude"

# Symlink gradle-build.py only if present in repo root, absent in worktree, and gitignored
if [[ -f "$REPO_ROOT/scripts/gradle-build.py" && ! -e "$WORKTREE_DIR/scripts/gradle-build.py" && ! -L "$WORKTREE_DIR/scripts/gradle-build.py" ]]; then
  if git -C "$REPO_ROOT" check-ignore -q "scripts/gradle-build.py" 2>/dev/null; then
    link_item "$REPO_ROOT/scripts/gradle-build.py" "$WORKTREE_DIR/scripts/gradle-build.py"
  fi
fi

if [[ -n "$WORKERS" ]]; then
  echo ""
  echo "ℹ️  Note: --workers is deprecated; gradle.properties is kept untouched to keep git clean and share 1 Gradle Daemon."
fi

echo ""
echo "======================================================================"
echo "✅ ANDROID WORKTREE READY: $WORKTREE_DIR"
echo "   • Ticket:         $TICKET"
echo "   • Branch:         $BRANCH"
echo "   • Build Wrapper:  scripts/gradle-build.py (OS flock + --max-workers=2)"
echo "   • Native init completed in <0.2s"
echo "======================================================================"
echo "👉 To begin work in this isolated workspace:"
echo "   cd \"$WORKTREE_DIR\""
echo "======================================================================"
