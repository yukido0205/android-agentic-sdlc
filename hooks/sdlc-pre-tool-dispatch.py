#!/usr/bin/env python3
"""hooks/sdlc-pre-tool-dispatch.py — Single-Process (<20ms) `plugins.d` PreToolUse Guard Host.

Solves global/project hook collision across independently installed & updated SDLC kits:
- Each kit (`agentic-sdlc-core`, `android-agentic-sdlc`, `ios-agentic-sdlc`) registers ONLY its own
  descriptor `<hooks_dir>/plugins.d/<kit>.json` and ensures `<hooks_dir>/sdlc-pre-tool-dispatch.py` exists.
- `hooks.json` (Antigravity/Gemini CLI) and `settings.json` (Claude Code) remain physical JSON files
  with a SINGLE `PreToolUse` entry invoking this dispatcher — ZERO duplicate Python startups!
- In a single `<20ms` Python process:
  1. Runs `core.json` guard first (if `agentic-sdlc-core` is installed).
  2. Iterates all remaining `plugins.d/*.json` (`android.json`, `ios.json`, ...) in deterministic order.
  3. Aggregates decisions cleanly: any `deny` short-circuits immediately; `force_ask`/`ask` escalates over `allow`.
  4. If a plugin's guard file is temporarily missing/broken during an independent repo update, fails open
     for that broken plugin rather than bricking the developer's IDE.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
from typing import Any

DECISION_PRIORITY = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}


def detect_protocol(data: dict[str, Any]) -> str:
    if "toolCall" in data:
        return "antigravity"
    if "tool_name" in data or "tool_input" in data or data.get("hook_event_name") == "PreToolUse":
        return "claude"
    return "antigravity"


def format_reply(decision: str, reason: str = "", protocol: str = "antigravity") -> dict[str, Any]:
    if protocol == "claude":
        cmap = {"allow": "allow", "deny": "deny", "force_ask": "ask", "ask": "ask"}
        out: dict[str, Any] = {
            "hookEventName": "PreToolUse",
            "permissionDecision": cmap.get(decision, "allow"),
        }
        if reason:
            out["permissionDecisionReason"] = reason
        return {"hookSpecificOutput": out}
    payload: dict[str, Any] = {"decision": decision}
    if reason:
        payload["reason"] = reason
    return payload


def _discover_plugins_d_dirs(anchor_file: Path) -> list[Path]:
    candidates: list[Path] = []
    env_pd = os.environ.get("AGENTIC_SDLC_PLUGINS_D", "").strip()
    if env_pd:
        candidates.append(Path(env_pd).expanduser().resolve())
        return [d for d in candidates if d.is_dir()]

    candidates.append(anchor_file.resolve().parent / "plugins.d")
    cwd = Path.cwd().resolve()
    candidates.extend(
        [
            cwd / ".agents" / "hooks" / "plugins.d",
            cwd / ".claude" / "hooks" / "plugins.d",
            Path.home() / ".gemini" / "config" / "hooks" / "plugins.d",
            Path.home() / ".claude" / "hooks" / "plugins.d",
        ]
    )
    out: list[Path] = []
    seen: set[Path] = set()
    for d in candidates:
        if d not in seen and d.is_dir():
            seen.add(d)
            out.append(d)
    return out


def _collect_guard_descriptors(plugins_d_dirs: list[Path]) -> list[tuple[str, Path]]:
    by_kit: dict[str, Path] = {}
    for pd_dir in plugins_d_dirs:
        for jf in sorted(pd_dir.glob("*.json")):
            try:
                desc = json.loads(jf.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(desc, dict) or desc.get("enabled", True) is False:
                continue
            kit_id = str(desc.get("kit_id") or jf.stem).strip().lower()
            guard_str = str(desc.get("guard_path") or "").strip()
            repo_str = str(desc.get("repo_root") or "").strip()
            guard_rel = str(desc.get("guard_module") or "").strip()

            cand: Path | None = None
            if guard_str:
                cand = Path(guard_str).expanduser()
            elif repo_str and guard_rel:
                cand = Path(repo_str).expanduser() / guard_rel
            if cand is not None and cand.is_file() and kit_id not in by_kit:
                by_kit[kit_id] = cand.resolve()

    ordered_keys = (["core"] if "core" in by_kit else []) + sorted(k for k in by_kit if k != "core")
    return [(k, by_kit[k]) for k in ordered_keys]


def _invoke_guard_module(kit_id: str, guard_path: Path, tool_name: str, tool_input: dict[str, Any], hook_data: dict[str, Any]) -> tuple[str, str]:
    mod_name = f"_sdlc_dispatch_guard_{kit_id}"
    spec = importlib.util.spec_from_file_location(mod_name, guard_path)
    if spec is None or spec.loader is None:
        return ("allow", "")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)

    eval_fn = getattr(mod, "evaluate", None)
    if callable(eval_fn):
        res = eval_fn(tool_name, tool_input, hook_data)
        if isinstance(res, tuple) and len(res) == 2:
            return str(res[0] or "allow"), str(res[1] or "")
        if isinstance(res, dict):
            return str(res.get("decision") or "allow"), str(res.get("reason") or "")
    return ("allow", "")


def dispatch_hook_payload(
    data: dict[str, Any],
    *,
    plugins_d_dirs: list[Path] | None = None,
    anchor_file: Path | None = None,
) -> dict[str, Any]:
    anchor = anchor_file or Path(__file__)
    protocol = detect_protocol(data)
    tool_call = data.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or data.get("tool_name") or "")
    tool_input = tool_call.get("args") or data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}

    pd_dirs = plugins_d_dirs if plugins_d_dirs is not None else _discover_plugins_d_dirs(anchor)
    guards = _collect_guard_descriptors(pd_dirs)

    top_decision = "allow"
    top_reason = ""
    for kit_id, guard_path in guards:
        try:
            dec, reason = _invoke_guard_module(kit_id, guard_path, tool_name, tool_input, data)
        except Exception:
            continue
        if dec == "deny":
            return format_reply("deny", reason, protocol)
        if DECISION_PRIORITY.get(dec, 0) > DECISION_PRIORITY.get(top_decision, 0):
            top_decision = dec
            top_reason = reason

    return format_reply(top_decision, top_reason, protocol)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return
    if not isinstance(data, dict):
        print(json.dumps({"decision": "allow"}))
        return
    print(json.dumps(dispatch_hook_payload(data)))


if __name__ == "__main__":
    main()
