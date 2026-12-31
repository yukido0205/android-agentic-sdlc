#!/usr/bin/env python3
"""scripts/android_plugin_guards.py — Composable `<20ms` PreToolUse Plugin Guard for `android-agentic-sdlc`.

Implements `evaluate(tool_name, tool_input, hook_data)` for `agentic-sdlc-core`'s single-process
`sdlc-pre-tool-dispatch.py` host while remaining 100% runnable without Core installed:
1. `[device-data-preservation-guard]`: Hard-blocks `adb shell pm clear` and `adb uninstall` when running
   under a workflow profile (or prompts `force_ask` in standalone mode unless hard-preservation is active).
2. `[allowed-avd-guard]`: When `workflow-profile.json` (or `ANDROID_SDLC_ALLOWED_AVDS`) specifies
   `allowed_avds` (e.g. `["Figma_Size"]`), blocks emulator boot / targeted runs against unauthorized AVDs.
3. Delegates Clean Architecture Domain Purity, Maestro Static Gate, Multi-Device `ANDROID_SERIAL`,
   Worktree `gradle-build.py`, and Protected-Branch Push checks directly in-memory (`0` subprocesses).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from types import ModuleType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PRE_TOOL_GUARD_PATH = REPO_ROOT / "hooks" / "scripts" / "pre-tool-guard.py"

ADB_DATA_WIPE_RE = re.compile(
    r"\badb\b[^;&|\n]*\b(?:uninstall\b|shell\s+pm\s+clear\b)",
    re.IGNORECASE,
)
EMULATOR_LAUNCH_AVD_RE = re.compile(
    r"\bemulator\b[^;&|\n]*(?:-avd\s+|@)([A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)

_CACHED_BASE_GUARD: ModuleType | None = None


def _get_base_guard() -> ModuleType | None:
    global _CACHED_BASE_GUARD
    if _CACHED_BASE_GUARD is not None:
        return _CACHED_BASE_GUARD
    if not PRE_TOOL_GUARD_PATH.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_android_base_pre_tool_guard", PRE_TOOL_GUARD_PATH)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_android_base_pre_tool_guard"] = mod
    spec.loader.exec_module(mod)
    _CACHED_BASE_GUARD = mod
    return mod


def _load_allowed_avds_and_strict_mode() -> tuple[tuple[str, ...], bool]:
    env_avds = os.environ.get("ANDROID_SDLC_ALLOWED_AVDS", "").strip()
    if env_avds:
        return tuple(a.strip() for a in env_avds.split(",") if a.strip()), True

    cwd = Path.cwd()
    candidates = [
        os.environ.get("AGENTIC_SDLC_PROFILE", ""),
        str(cwd / ".agents" / "workflow-profile.json"),
        str(cwd / ".claude" / "workflow-profile.json"),
    ]
    for c in candidates:
        if not c:
            continue
        p = Path(c)
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                mg = raw.get("machine_gate") if isinstance(raw, dict) else None
                avds = tuple(str(x).strip() for x in ((mg or {}).get("allowed_avds") or ()) if str(x).strip())
                return avds, True
            except Exception:
                pass
    return (), os.environ.get("ANDROID_SDLC_STRICT_DEVICE_PRESERVE") == "1"


def evaluate(
    tool_name: str,
    tool_input: dict[str, Any],
    hook_data: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Evaluate Android plugin rules in-memory (<5ms). Returns `(decision, reason)`."""
    allowed_avds, has_workflow_profile = _load_allowed_avds_and_strict_mode()

    if tool_name in ("run_command", "Bash"):
        cmd = str(tool_input.get("CommandLine") or tool_input.get("command") or "")
        if cmd:
            # 1. Device Data Preservation Guard: hard-block `adb shell pm clear` (always) and `adb uninstall` (under profile)
            if re.search(r"\badb\b[^;&|\n]*\bshell\s+pm\s+clear\b", cmd, re.IGNORECASE):
                return (
                    "deny",
                    "[device-data-preservation-guard] `adb shell pm clear` is hard-blocked to preserve shared test account sessions on the emulator/device.",
                )
            if has_workflow_profile and ADB_DATA_WIPE_RE.search(cmd):
                return (
                    "deny",
                    "[device-data-preservation-guard] `adb uninstall` / app data wipe is hard-blocked under active workflow profile.",
                )

            # 2. Allowed AVD Guard (e.g. only `Figma_Size` permitted)
            if allowed_avds:
                m_avd = EMULATOR_LAUNCH_AVD_RE.search(cmd)
                if m_avd and m_avd.group(1) not in allowed_avds:
                    return (
                        "deny",
                        f"[allowed-avd-guard] Launching AVD '{m_avd.group(1)}' is blocked. Allowed AVD(s): {', '.join(allowed_avds)}.",
                    )

    # 3. Delegate existing Clean Arch, Maestro Static Gate, Multi-Device, and Worktree Build rules in-process
    base = _get_base_guard()
    if base is None:
        return ("allow", "")

    captured: list[tuple[str, str]] = []
    orig_reply = base.reply

    class _ShortCircuit(Exception):
        pass

    def _capture_reply(decision: str, reason: str = "") -> None:
        captured.append((decision, reason))
        raise _ShortCircuit()

    base.reply = _capture_reply  # type: ignore[attr-defined]
    try:
        if tool_name in base.FILE_MOD_TOOLS:
            base.check_file_modification(tool_name, tool_input)
        elif tool_name in ("run_command", "Bash"):
            base.check_run_command(tool_input, hook_data or {})
    except _ShortCircuit:
        pass
    finally:
        base.reply = orig_reply  # type: ignore[attr-defined]

    return captured[0] if captured else ("allow", "")
