#!/usr/bin/env python3
"""
pre-tool-guard.py — Fast (<20ms) PreToolUse mechanical guardrails for Mobile Agent Skills.

Enforces 6 hard rules before a tool executes:
1. [domain-purity-guard] Blocks `import android.*` / `import androidx.*` inside `/domain/` Kotlin files.
2. [maestro-static-gate] Blocks invalid Maestro YAML filenames, coordinate taps (`point:`), and missing assertions.
3. [command-safety-guard] Blocks raw `maestro test` CLI calls (enforces `suite-runner.py`) and prompts on destructive git commands.
4. [multi-device-guard] Blocks un-isolated `./gradlew ... install...` (or `gradle-build.py ... install...`) when 2+ emulators/devices are active without ANDROID_SERIAL.
5. [worktree-build-guard] Enforces `gradle-build.py` in worktree contexts and blocks `--stop` while a build slot is locked.
6. [protected-branch-push-guard] Blocks direct `git push` to protected branches (`main`, `master`, `develop`, `release/*`).
"""

from __future__ import annotations

import fcntl
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

_SHARED_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "skills" / "test-runner" / "scripts"
if _SHARED_SCRIPTS_DIR.is_dir() and str(_SHARED_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS_DIR))

try:
    import session_transcript
except ImportError:
    session_transcript = None  # type: ignore[assignment]

# --- Regex patterns aligned with skills/test-author/scripts/validate-flow.py ---
ANDROID_IMPORT_RE = re.compile(r"^\s*import\s+android(x)?\.", re.MULTILINE)
MAESTRO_FILE_RE = re.compile(r"^(ac-\d{2}-[a-z0-9-]+\.yaml|_.*\.yaml)$")
COORD_TAP_RE = re.compile(r"point:\s*[\"']?\s*\d+\s*,\s*\d+", re.IGNORECASE)
ASSERTION_RE = re.compile(r"^\s*-\s*(assertVisible|assertTrue|assertNotVisible):", re.MULTILINE)

RAW_MAESTRO_TEST_RE = re.compile(r"(^|[;&|]\s*)maestro\s+test\b")
HEADLESS_RUNNER_RE = re.compile(r"suite-runner\.py\b.*(?:\s|^)(--headless|--no-terminal)\b")
DRY_RUN_RE = re.compile(r"(?:\s|^)--dry-run\b")
USER_HEADLESS_INTENT_RE = re.compile(r"(--headless|--no-terminal|\bheadless\b|\bno[- ]terminal\b)", re.IGNORECASE)
DESTRUCTIVE_CMD_RE = re.compile(
    r"\b(git\s+reset\s+--hard|git\s+push\s+(-f|--force)|git\s+clean\s+-[a-z]*f|adb\s+uninstall)\b"
)
GRADLE_INSTALL_RE = re.compile(
    r"(?:^|[;&|\s])(?:(?:\./)?gradlew\b|python3?\s+\S*gradle-build\.py\b)[^;&|]*?\binstall[A-Za-z0-9_:]*",
    re.IGNORECASE,
)
ANDROID_SERIAL_IN_CMD_RE = re.compile(r"\bANDROID_SERIAL=\S+")
RAW_GRADLEW_SEG_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:(?:bash|sh)\s+)?(?:\S*/)?(?:\./)?gradlew\b(.*)$")
GRADLE_STOP_SEG_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:(?:bash|sh)\s+)?(?:(?:\S*/)?(?:\./)?gradlew|python3?\s+\S*gradle-build\.py)\b.*\s--stop(?:\s|$)"
)
GRADLE_READ_ONLY_FLAGS = {"--version", "-v", "--help", "-h", "--status"}
GRADLE_LOCK_DIR = pathlib.Path("/tmp/android_gradle_locks")
PROTECTED_EXACT_BRANCHES = {"main", "master", "develop"}
GIT_GLOBAL_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
GIT_PUSH_OPTS_WITH_VALUE = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def _is_protected_branch_name(branch: str) -> bool:
    b = branch.strip()
    if b.startswith("refs/heads/"):
        b = b[len("refs/heads/") :]
    return b in PROTECTED_EXACT_BRANCHES or b.startswith("release/")


def _current_git_branch(cwd: pathlib.Path, extra_git_args: tuple[str, ...] = ()) -> str:
    """Resolve currently checked-out local branch name in `cwd`, or '' on detached HEAD / non-repo."""
    try:
        res = subprocess.run(
            ["git", "-C", str(cwd), *extra_git_args, "symbolic-ref", "--quiet", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def _first_local_protected_branch(cwd: pathlib.Path, extra_git_args: tuple[str, ...] = ()) -> str | None:
    """Return first local protected branch name present in `cwd` (for `git push --all` / `--mirror` / `:`)."""
    cur = _current_git_branch(cwd, extra_git_args)
    if cur and _is_protected_branch_name(cur):
        return cur
    try:
        res = subprocess.run(
            ["git", "-C", str(cwd), *extra_git_args, "for-each-ref", "--format=%(refname:short)", "refs/heads/"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if _is_protected_branch_name(line):
                    return line.strip()
    except Exception:
        pass
    return None


def _resolve_dir_arg(raw_dir: str, base_cwd: pathlib.Path) -> pathlib.Path:
    cand = pathlib.Path(os.path.expanduser(raw_dir))
    return (cand if cand.is_absolute() else (base_cwd / cand)).resolve()


def _strip_subshell_parens(seg: str) -> tuple[str, int, int]:
    """Strip outer subshell/group delimiters `(` / `)` around a command segment, returning `(clean, opens, closes)`."""
    s = seg.strip()
    opens = 0
    closes = 0
    while s.startswith("("):
        opens += 1
        s = s[1:].lstrip()
    while s.endswith(")"):
        closes += 1
        s = s[:-1].rstrip()
    return s, opens, closes


def _detect_protected_branch_push(cmd: str) -> str | None:
    """Return protected branch name if command pushes directly to main/master/develop/release/*."""
    seg_cwd = pathlib.Path.cwd().resolve()
    cwd_stack: list[pathlib.Path] = []
    segments = [seg.strip() for seg in re.split(r"(?:&&|\|\||[;\n|])", cmd) if seg.strip()]
    for raw_seg in segments:
        seg, opens, closes = _strip_subshell_parens(raw_seg)
        for _ in range(opens):
            cwd_stack.append(seg_cwd)

        try:
            try:
                tokens = shlex.split(seg)
            except ValueError:
                tokens = seg.split()
            # Strip leading env assignments (e.g. GIT_SSH_COMMAND=... git push ...)
            while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
                tokens.pop(0)
            if not tokens:
                continue

            if tokens[0] == "cd":
                cd_args = tokens[1:]
                while cd_args and cd_args[0].startswith("-") and cd_args[0] != "-":
                    flag = cd_args.pop(0)
                    if flag == "--":
                        break
                if not cd_args:
                    seg_cwd = pathlib.Path.home().resolve()
                elif cd_args[0] != "-":
                    seg_cwd = _resolve_dir_arg(cd_args[0], seg_cwd)
                continue

            if os.path.basename(tokens[0]) != "git":
                continue

            git_cwd = seg_cwd
            extra_git_args: list[str] = []
            idx = 1
            while idx < len(tokens):
                tok = tokens[idx]
                if tok in GIT_GLOBAL_OPTS_WITH_VALUE:
                    if idx + 1 < len(tokens):
                        val = tokens[idx + 1]
                        if tok == "-C":
                            git_cwd = _resolve_dir_arg(val, git_cwd)
                        elif tok in ("--git-dir", "--work-tree"):
                            extra_git_args.extend([tok, str(_resolve_dir_arg(val, git_cwd))])
                    idx += 2
                    continue
                if tok.startswith("-C") and len(tok) > 2:
                    git_cwd = _resolve_dir_arg(tok[2:], git_cwd)
                    idx += 1
                    continue
                if tok.startswith("--git-dir="):
                    extra_git_args.extend(["--git-dir", str(_resolve_dir_arg(tok.split("=", 1)[1], git_cwd))])
                    idx += 1
                    continue
                if tok.startswith("--work-tree="):
                    extra_git_args.extend(["--work-tree", str(_resolve_dir_arg(tok.split("=", 1)[1], git_cwd))])
                    idx += 1
                    continue
                if tok.startswith("-"):
                    idx += 1
                    continue
                break

            if idx >= len(tokens) or tokens[idx] != "push":
                continue

            extra_tuple = tuple(extra_git_args)
            push_tokens = tokens[idx + 1 :]
            is_dry_run = False
            is_tags_only = False
            is_all_or_mirror = False
            positionals: list[str] = []
            j = 0
            while j < len(push_tokens):
                tok = push_tokens[j]
                if tok == "--":
                    positionals.extend(push_tokens[j + 1 :])
                    break
                if tok in ("--dry-run", "-n"):
                    is_dry_run = True
                    j += 1
                    continue
                if tok == "--tags":
                    is_tags_only = True
                    j += 1
                    continue
                if tok in ("--all", "--branches", "--mirror"):
                    is_all_or_mirror = True
                    j += 1
                    continue
                if tok in GIT_PUSH_OPTS_WITH_VALUE:
                    j += 2
                    continue
                if any(tok.startswith(opt + "=") for opt in GIT_PUSH_OPTS_WITH_VALUE) or (
                    tok.startswith("-o") and len(tok) > 2
                ):
                    j += 1
                    continue
                if tok.startswith("-"):
                    j += 1
                    continue
                positionals.append(tok)
                j += 1

            if is_dry_run:
                continue

            if is_all_or_mirror:
                prot = _first_local_protected_branch(git_cwd, extra_tuple)
                if prot:
                    return prot

            if len(positionals) >= 2:
                # positionals[0] is the remote (e.g. origin); positionals[1:] are refspecs
                for refspec in positionals[1:]:
                    if ":" in refspec:
                        raw_src, raw_dst = refspec.split(":", 1)
                        src = raw_src.lstrip("+").strip()
                        dst = raw_dst.lstrip("+").strip()
                        if not src and not dst:
                            # `:` or `+:` pushes all matching branches
                            prot = _first_local_protected_branch(git_cwd, extra_tuple)
                            if prot:
                                return prot
                            continue
                        target_ref = dst if dst else src
                    else:
                        target_ref = refspec.lstrip("+").strip()

                    if target_ref.startswith("refs/tags/"):
                        continue
                    if target_ref in ("HEAD", "@"):
                        cur = _current_git_branch(git_cwd, extra_tuple)
                        if cur and _is_protected_branch_name(cur):
                            return cur
                        continue
                    if _is_protected_branch_name(target_ref):
                        return target_ref[len("refs/heads/") :] if target_ref.startswith("refs/heads/") else target_ref
            else:
                # Implicit branch push: `git push`, `git push origin`, `git push -u origin`
                if is_tags_only:
                    continue
                cur = _current_git_branch(git_cwd, extra_tuple)
                if cur and _is_protected_branch_name(cur):
                    return cur
        finally:
            for _ in range(closes):
                if cwd_stack:
                    seg_cwd = cwd_stack.pop()
    return None


_PROTOCOL = "antigravity"
_CLAUDE_DECISION_MAP = {
    "allow": "allow",
    "deny": "deny",
    "force_ask": "ask",
    "ask": "ask",
}


def detect_protocol(data: dict) -> str:
    """Detect whether the incoming hook payload follows Antigravity or Claude Code format."""
    if "toolCall" in data:
        return "antigravity"
    if "tool_name" in data or "tool_input" in data or data.get("hook_event_name") == "PreToolUse":
        return "claude"
    return "antigravity"


def format_reply(decision: str, reason: str = "", protocol: str | None = None) -> dict:
    """Build the JSON response payload for Antigravity or Claude Code PreToolUse."""
    proto = protocol or _PROTOCOL
    if proto == "claude":
        hook_out = {
            "hookEventName": "PreToolUse",
            "permissionDecision": _CLAUDE_DECISION_MAP.get(decision, "allow"),
        }
        if reason:
            hook_out["permissionDecisionReason"] = reason
        return {"hookSpecificOutput": hook_out}

    payload = {"decision": decision}
    if reason:
        payload["reason"] = reason
    return payload


def reply(decision: str, reason: str = "") -> None:
    print(json.dumps(format_reply(decision, reason)))
    sys.exit(0)


FULL_WRITE_TOOLS = {"write_file", "write_to_file", "Write"}
FILE_MOD_TOOLS = FULL_WRITE_TOOLS | {
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "Edit",
    "MultiEdit",
}


def _extract_new_text(args: dict) -> str:
    """Collect all new/replacement text across single-write, single-edit, and multi-edit tool schemas."""
    parts: list[str] = []
    for key in ("Content", "CodeContent", "Replacement", "ReplacementContent", "content", "new_string"):
        val = args.get(key)
        if isinstance(val, str) and val:
            parts.append(val)

    # Claude Code `MultiEdit`: `edits: [{"old_string": ..., "new_string": ...}]`
    edits = args.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                val = item.get("new_string")
                if isinstance(val, str) and val:
                    parts.append(val)

    # Antigravity `edit_file` batch mode: `Edits: [{"Target": ..., "Replacement": ...}]`
    agy_edits = args.get("Edits")
    if isinstance(agy_edits, list):
        for item in agy_edits:
            if isinstance(item, dict):
                val = item.get("Replacement")
                if isinstance(val, str) and val:
                    parts.append(val)

    # Legacy Antigravity `multi_replace_file_content`: `ReplacementChunks: [{"ReplacementContent": ...}]`
    chunks = args.get("ReplacementChunks")
    if isinstance(chunks, list):
        for item in chunks:
            if isinstance(item, dict):
                val = item.get("ReplacementContent")
                if isinstance(val, str) and val:
                    parts.append(val)

    return "\n".join(parts)


def check_file_modification(tool_name: str, args: dict) -> None:
    raw_path = args.get("Path") or args.get("TargetFile") or args.get("file_path") or ""
    if not raw_path:
        reply("allow")

    norm_path = raw_path.replace("\\", "/")
    new_text = _extract_new_text(args)

    # 1. Domain Purity Guard (for `code-domain` skill)
    if norm_path.endswith(".kt") and "/domain/" in norm_path:
        if ANDROID_IMPORT_RE.search(new_text):
            reply(
                "deny",
                "[domain-purity-guard] Prohibited `import android.*` or `import androidx.*` detected in "
                f"'{raw_path}'. Files inside `/domain/` must remain 100% pure Kotlin.",
            )

    # 2. Maestro Static Gate (for `test-author` skill)
    if "/.maestro/" in norm_path or norm_path.startswith(".maestro/"):
        if norm_path.endswith((".yaml", ".yml")):
            filename = pathlib.PurePosixPath(norm_path).name
            is_helper = filename.startswith("_")

            # 2a. Enforce naming convention on creation/edit
            if not MAESTRO_FILE_RE.match(filename):
                reply(
                    "deny",
                    f"[maestro-static-gate] Invalid Maestro filename '{filename}'. "
                    "Test flows must match 'ac-NN-<slug>.yaml' (e.g. 'ac-01-apply-discount.yaml') "
                    "and reusable helpers must start with '_' (e.g. '_login.yaml').",
                )

            # 2b. Prohibit hardcoded coordinate taps (`point: x, y`)
            if COORD_TAP_RE.search(new_text):
                reply(
                    "deny",
                    f"[maestro-static-gate] Hardcoded coordinate tap (`point:`) detected in '{filename}'. "
                    "Use semantic selectors (`id:` or `text:`) instead.",
                )

            # 2c. On full file write (not append), require at least 1 assertion in non-helper flows
            is_append = bool(args.get("Append") or args.get("append"))
            if tool_name in FULL_WRITE_TOOLS and not is_append and not is_helper and new_text.strip():
                if not ASSERTION_RE.search(new_text):
                    reply(
                        "deny",
                        f"[maestro-static-gate] Missing assertion in '{filename}'. "
                        "Every non-helper Maestro flow must include at least one "
                        "`assertVisible`, `assertTrue`, or `assertNotVisible`.",
                    )

    reply("allow")


def _user_requested_headless(hook_data: dict) -> bool | None:
    """Returns True if the user's latest prompt explicitly requested --headless / --no-terminal,
    False if the user prompt did not request it, or None if transcript could not be read."""
    if os.environ.get("SUITE_RUNNER_ALLOW_HEADLESS") == "1":
        return True
    if session_transcript is None:
        return None
    return session_transcript.user_requested_headless(
        USER_HEADLESS_INTENT_RE,
        explicit_path=hook_data.get("transcript_path"),
    )


def _count_active_devices() -> int:
    """Returns number of online Android devices/emulators via adb devices. Fast (<15ms)."""
    adb_bin = shutil.which("adb")
    if not adb_bin:
        sdk_root = (
            os.environ.get("ANDROID_HOME")
            or os.environ.get("ANDROID_SDK_ROOT")
            or os.path.expanduser("~/Library/Android/sdk" if sys.platform == "darwin" else "~/Android/Sdk")
        )
        cand = os.path.join(sdk_root, "platform-tools", "adb")
        if os.path.isfile(cand):
            adb_bin = cand
    if not adb_bin:
        return 0

    try:
        res = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=1.0)
        if res.returncode != 0:
            return 0
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip() and not line.startswith("List of devices")]
        devices = [line.split()[0] for line in lines if "\tdevice" in line]
        return len(devices)
    except Exception:
        return 0


def _active_gradle_locks() -> list[str]:
    """Return labels of currently locked Gradle build slots (<1ms non-blocking flock probe)."""
    if not GRADLE_LOCK_DIR.is_dir():
        return []
    active: list[str] = []
    for slot_path in sorted(GRADLE_LOCK_DIR.glob("slot-*.lock")):
        try:
            fd = os.open(slot_path, os.O_RDONLY)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raw = os.read(fd, 1024).decode("utf-8", errors="replace").strip()
                ticket = "active-build"
                if raw:
                    try:
                        data = json.loads(raw)
                        ticket = f"{data.get('ticket', '?')}(pid:{data.get('pid', '?')})"
                    except json.JSONDecodeError:
                        pass
                active.append(ticket)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    return active


def _is_worktree_build_context(cmd: str) -> bool:
    """True if cwd/command is inside .worktrees/ or >=2 worktrees exist in the repo."""
    cwd = pathlib.Path.cwd().resolve()
    if ".worktrees" in cwd.parts or ".worktrees/" in cmd or ".worktrees\\" in cmd:
        return True
    for parent in (cwd, *cwd.parents):
        wt_dir = parent / ".worktrees"
        if wt_dir.is_dir():
            try:
                wt_count = sum(1 for d in wt_dir.iterdir() if d.is_dir())
                if wt_count >= 2:
                    return True
            except OSError:
                pass
        if (parent / ".git").exists():
            break
    return False


def _find_gradle_build_wrapper() -> str:
    """Return best runnable path to gradle-build.py for user-facing guidance."""
    cwd = pathlib.Path.cwd().resolve()
    rel_cands = (
        "scripts/gradle-build.py",
        ".agents/scripts/gradle-build.py",
        ".claude/scripts/gradle-build.py",
    )
    for rel in rel_cands:
        if (cwd / rel).is_file():
            return rel
    for cand in (
        pathlib.Path.home() / ".gemini" / "config" / "scripts" / "gradle-build.py",
        pathlib.Path.home() / ".claude" / "scripts" / "gradle-build.py",
    ):
        if cand.is_file():
            return str(cand)
    return "scripts/gradle-build.py"


def check_run_command(args: dict, hook_data: dict) -> None:
    cmd = args.get("CommandLine") or args.get("command") or ""
    if not cmd:
        reply("allow")

    # 3a. Block raw `maestro test` to prevent context/token bleed (enforce `test-runner`)
    if RAW_MAESTRO_TEST_RE.search(cmd) and "suite-runner.py" not in cmd:
        reply(
            "deny",
            "[command-safety-guard] Do not run raw `maestro test` directly in the shell — it floods "
            "the context window with verbose logs. Use `suite-runner.py` from `test-runner` instead "
            "(e.g., `python3 skills/test-runner/scripts/suite-runner.py <target> -m step`).",
        )

    # 3b. Block unrequested `--headless` / `--no-terminal` on `suite-runner.py` (allow when user requested it)
    if HEADLESS_RUNNER_RE.search(cmd) and not DRY_RUN_RE.search(cmd) and "--_terminal-child" not in cmd:
        user_asked = _user_requested_headless(hook_data)
        if user_asked is False:
            reply(
                "deny",
                "[command-safety-guard] Do not pass `--headless` or `--no-terminal` to `suite-runner.py` "
                "unless the user explicitly requested headless execution in their prompt. "
                "Re-run `suite-runner.py` without `--headless` so the live monitoring Terminal window opens.",
            )
        elif user_asked is None:
            reply(
                "force_ask",
                "[command-safety-guard] `--headless` / `--no-terminal` suppresses the live monitoring Terminal window. "
                "Requires explicit user confirmation unless requested in prompt.",
            )

    # 3c. Block direct `git push` to protected branches (`main`, `master`, `develop`, `release/*`)
    protected_dst = _detect_protected_branch_push(cmd)
    if protected_dst:
        reply(
            "deny",
            f"[protected-branch-push-guard] Direct push to protected branch '{protected_dst}' is blocked. "
            "Push to a scoped feature/bugfix branch (e.g. `git push -u origin bugfix/TICKET-slug`) and open a Merge Request.",
        )

    # 3d. Force user confirmation on destructive git / adb commands
    match = DESTRUCTIVE_CMD_RE.search(cmd)
    if match:
        reply(
            "force_ask",
            f"[command-safety-guard] Destructive command detected (`{match.group(1)}`). "
            "Requires explicit user confirmation before executing.",
        )

    # 3d. Block un-isolated `./gradlew ... install...` when 2+ emulators/devices are active without ANDROID_SERIAL
    if GRADLE_INSTALL_RE.search(cmd):
        has_serial = bool(ANDROID_SERIAL_IN_CMD_RE.search(cmd)) or bool(os.environ.get("ANDROID_SERIAL", "").strip())
        if not has_serial:
            active_devices = _count_active_devices()
            if active_devices >= 2:
                reply(
                    "deny",
                    f"[multi-device-guard] Blocked: Detected {active_devices} active emulators/devices without ANDROID_SERIAL.\n"
                    "Running './gradlew ... install...' without device binding deploys simultaneously to ALL emulators, "
                    "corrupting parallel agent sessions.\n"
                    "Resolution:\n"
                    "1. (Recommended) Decouple Build & Install: Build with 'python3 scripts/gradle-build.py assembleDebug' "
                    "(or './gradlew assembleDebug' in single-repo mode), then pass '--install' to suite-runner.py "
                    "(which locks an idle emulator and installs safely via mutex lock).\n"
                    "2. Or specify target device explicitly: 'ANDROID_SERIAL=<device_id> ...'",
                )

    # 3e. Worktree Gradle Build Lock & Daemon Safety Guard
    segments = [seg.strip() for seg in re.split(r"(?:&&|\|\||[;\n|])", cmd) if seg.strip()]
    for seg in segments:
        if GRADLE_STOP_SEG_RE.match(seg):
            active_locks = _active_gradle_locks()
            if active_locks:
                reply(
                    "deny",
                    f"[worktree-build-guard] Blocked '--stop' while Gradle build slot(s) are active ({', '.join(active_locks)}). "
                    "Stopping the shared Gradle Daemon would abort builds in other worktrees.",
                )

        m_raw = RAW_GRADLEW_SEG_RE.match(seg)
        if m_raw:
            tail_tokens = m_raw.group(1).strip().split()
            if tail_tokens and all(tok in GRADLE_READ_ONLY_FLAGS for tok in tail_tokens):
                continue
            if _is_worktree_build_context(cmd):
                wrapper = _find_gradle_build_wrapper()
                tail_str = f" {m_raw.group(1).strip()}" if m_raw.group(1).strip() else " assembleDebug"
                reply(
                    "deny",
                    "[worktree-build-guard] Direct './gradlew' is blocked in worktree/multi-worktree contexts to prevent "
                    "concurrent Gradle Daemon RAM exhaustion.\n"
                    f"Run through the OS-flock build wrapper instead:\n  python3 {wrapper}{tail_str}",
                )

    reply("allow")


def main() -> None:
    global _PROTOCOL
    _PROTOCOL = "antigravity"
    try:
        data = json.load(sys.stdin)
    except Exception:
        # Fail-open if stdin is malformed so we never deadlock the agent loop
        reply("allow")

    if not isinstance(data, dict):
        reply("allow")

    _PROTOCOL = detect_protocol(data)

    # Support both Antigravity/Gemini (`toolCall`) and Claude Code (`tool_name` / `tool_input`) payloads
    tool_call = data.get("toolCall") or {}
    tool_name = tool_call.get("name") or data.get("tool_name") or ""
    args = tool_call.get("args") or data.get("tool_input") or {}

    if tool_name in FILE_MOD_TOOLS:
        check_file_modification(tool_name, args)
    elif tool_name in ("run_command", "Bash"):
        check_run_command(args, data)
    else:
        reply("allow")


if __name__ == "__main__":
    main()
