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

import datetime as dt
import fcntl
import glob
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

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
GIT_PUSH_OPTS_WITH_VALUE = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def _detect_protected_branch_push(cmd: str) -> str | None:
    """Return protected branch name if command pushes directly to main/master/develop/release/*."""
    segments = [seg.strip() for seg in re.split(r"(?:&&|\|\||[;\n|])", cmd) if seg.strip()]
    for seg in segments:
        tokens = seg.split()
        # Strip leading env assignments (e.g. GIT_SSH_COMMAND=... git push ...)
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens.pop(0)
        if len(tokens) < 3 or tokens[0] != "git" or tokens[1] != "push":
            continue
        if "--dry-run" in tokens or "-n" in tokens:
            continue

        positionals: list[str] = []
        i = 2
        while i < len(tokens):
            tok = tokens[i]
            if tok in GIT_PUSH_OPTS_WITH_VALUE:
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            positionals.append(tok)
            i += 1

        # positionals[0] is the remote (e.g. origin); positionals[1:] are refspecs
        for refspec in positionals[1:]:
            dst = refspec.split(":")[-1].lstrip("+").strip()
            if dst.startswith("refs/heads/"):
                dst = dst[len("refs/heads/") :]
            if dst in PROTECTED_EXACT_BRANCHES or dst.startswith("release/"):
                return dst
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


def check_file_modification(tool_name: str, args: dict) -> None:
    raw_path = args.get("Path") or args.get("TargetFile") or args.get("file_path") or ""
    if not raw_path:
        reply("allow")

    norm_path = raw_path.replace("\\", "/")
    new_text = (
        args.get("Content")
        or args.get("Replacement")
        or args.get("content")
        or args.get("new_string")
        or ""
    )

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

            # 2c. On full file write (`write_file` / `Write`), require at least 1 assertion in non-helper flows
            if tool_name in ("write_file", "Write") and not is_helper and new_text.strip():
                if not ASSERTION_RE.search(new_text):
                    reply(
                        "deny",
                        f"[maestro-static-gate] Missing assertion in '{filename}'. "
                        "Every non-helper Maestro flow must include at least one "
                        "`assertVisible`, `assertTrue`, or `assertNotVisible`.",
                    )

    reply("allow")


def _detect_transcript_path(hook_data: dict) -> tuple[str | None, str]:
    """Locates the active session transcript for Claude Code or Antigravity."""
    t_path = hook_data.get("transcript_path") or os.environ.get("CLAUDE_TRANSCRIPT_PATH")
    if t_path and os.path.isfile(t_path):
        return t_path, "claude"

    if os.environ.get("CLAUDECODE") == "1":
        proj = os.path.expanduser("~/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()))
        for env_key in ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
            sid = os.environ.get(env_key)
            if sid:
                cand = os.path.join(proj, f"{sid}.jsonl")
                if os.path.isfile(cand):
                    return cand, "claude"
        files = glob.glob(proj + "/*.jsonl")
        if files:
            return max(files, key=os.path.getmtime), "claude"

    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", os.path.expanduser("~/.gemini/antigravity"))
    if conv_id and app_dir:
        cand = os.path.join(app_dir, "brain", conv_id, ".system_generated", "logs", "transcript.jsonl")
        if os.path.isfile(cand):
            return cand, "antigravity"

    brain_glob = glob.glob(os.path.expanduser("~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl"))
    if brain_glob:
        newest = max(brain_glob, key=os.path.getmtime)
        if (dt.datetime.now().timestamp() - os.path.getmtime(newest)) / 60.0 < 30:
            return newest, "antigravity"

    proj = os.path.expanduser("~/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()))
    files = glob.glob(proj + "/*.jsonl")
    if files:
        return max(files, key=os.path.getmtime), "claude"

    return None, "unknown"


def _user_requested_headless(hook_data: dict) -> bool | None:
    """Returns True if the user's latest prompt explicitly requested --headless / --no-terminal,
    False if the user prompt did not request it, or None if transcript could not be read."""
    if os.environ.get("SUITE_RUNNER_ALLOW_HEADLESS") == "1":
        return True

    path, fmt = _detect_transcript_path(hook_data)
    if not path or not os.path.isfile(path):
        return None

    latest_user_text = ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if fmt == "antigravity":
                    if o.get("type") == "USER_INPUT":
                        raw = o.get("content") or ""
                        m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw, re.DOTALL)
                        latest_user_text = m.group(1).strip() if m else raw.strip()
                else:
                    if o.get("type") != "user":
                        continue
                    msg = o.get("message") or {}
                    c = msg.get("content")
                    text = (
                        c
                        if isinstance(c, str)
                        else " ".join(
                            b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text"
                        )
                    ).strip()
                    if not text:
                        continue
                    if text.startswith("Base directory for this skill"):
                        m_arg = re.search(r"^ARGUMENTS:\s*(.+)$", text, re.MULTILINE)
                        if m_arg:
                            latest_user_text = f"{latest_user_text} {m_arg.group(1)}".strip()
                        continue
                    if not o.get("isMeta") and (
                        "<command-name>" in text or "<command-message>" in text or not text.startswith("<")
                    ):
                        latest_user_text = text
    except Exception:
        return None

    if not latest_user_text:
        return None
    return bool(USER_HEADLESS_INTENT_RE.search(latest_user_text))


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

    if tool_name in ("write_file", "edit_file", "Write", "Edit", "MultiEdit"):
        check_file_modification(tool_name, args)
    elif tool_name in ("run_command", "Bash"):
        check_run_command(args, data)
    else:
        reply("allow")


if __name__ == "__main__":
    main()
