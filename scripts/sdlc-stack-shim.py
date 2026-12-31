#!/usr/bin/env python3
"""Auto-detecting Stack Shim for global/project `scripts/{init_worktree.py,watch-daemon.py,watch-jira.py,watch-mr.py}`."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def detect_project_stack(cwd: Path) -> str:
    cur = cwd.resolve()
    for d in (cur, *cur.parents):
        if (d / "gradlew").is_file() or (d / "settings.gradle").is_file() or (d / "settings.gradle.kts").is_file():
            return "android"
        if any(d.glob("*.xcworkspace")) or any(d.glob("*.xcodeproj")) or (d / "Package.swift").is_file():
            return "ios"
        if (d / ".git").exists():
            break
    return ""


def resolve_target_script(scripts_dir: Path, entry_name: str, cwd: Path) -> Path | None:
    if entry_name in ("watch-daemon.py", "sdlc-daemon.py"):
        for base in (cwd, *cwd.parents):
            if (base / ".agents" / "workflow-profile.json").is_file() or (base / ".claude" / "workflow-profile.json").is_file():
                core_daemon = scripts_dir / "core" / "sdlc-daemon.py"
                if core_daemon.is_file():
                    return core_daemon
            if (base / ".git").exists():
                break

    stack = detect_project_stack(cwd)
    search_order: list[str] = []
    if stack:
        search_order.append(stack)
    for fallback in ("android", "ios", "core"):
        if fallback not in search_order:
            search_order.append(fallback)

    for ns in search_order:
        cand = scripts_dir / ns / entry_name
        if cand.is_file():
            return cand
        if ns == "core" and entry_name == "watch-daemon.py":
            core_cand = scripts_dir / "core" / "sdlc-daemon.py"
            if core_cand.is_file():
                return core_cand
    return None


def main() -> int:
    invoked = Path(sys.argv[0])
    scripts_dir = invoked.resolve().parent if invoked.name == "sdlc-stack-shim.py" else invoked.parent.resolve()
    entry_name = os.environ.get("SDLC_SHIM_ENTRY") or invoked.name
    if entry_name == "sdlc-stack-shim.py" and len(sys.argv) >= 2:
        entry_name = sys.argv[1]
        forward_args = sys.argv[2:]
    else:
        forward_args = sys.argv[1:]

    target = resolve_target_script(scripts_dir, entry_name, Path.cwd())
    if target is None:
        sys.stderr.write(f"❌ [sdlc-shim] No installed handler found for '{entry_name}' under {scripts_dir}/{{core,android,ios}}/\n")
        return 127

    if target.suffix == ".sh":
        os.execvp("bash", ["bash", str(target), *forward_args])
    os.execvp(sys.executable, [sys.executable, str(target), *forward_args])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
