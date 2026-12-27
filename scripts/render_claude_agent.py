#!/usr/bin/env python3
"""Translate an Antigravity agent markdown file into Claude Code subagent format.

Reads canonical `agents/<name>.md` (Antigravity frontmatter) and writes a Claude Code
compatible `.claude/agents/<name>.md` with mapped `tools` / `disallowedTools`,
preserving the exact markdown body.
"""

from __future__ import annotations

import pathlib
import sys

AGY_TO_CLAUDE_TOOLS: dict[str, list[str]] = {
    "read_file": ["Read", "Glob", "Grep"],
    "edit_file": ["Edit", "MultiEdit"],
    "write_file": ["Write"],
    "run_command": ["Bash"],
    "search_web": ["WebSearch", "WebFetch"],
}

AGENT_EXTRA_MCP_TOOLS: dict[str, list[str]] = {
    "qc-tester": [
        "mcp__maestro__list_devices",
        "mcp__maestro__inspect_screen",
        "mcp__maestro__run",
        "mcp__maestro__cheat_sheet",
    ],
}

# Claude-only model overrides so canonical `agents/*.md` stays provider-agnostic
# for Antigravity, Gemini CLI, and other agent runtimes.
AGENT_CLAUDE_MODEL: dict[str, str] = {
    "qc-tester": "sonnet",
}


def parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text

    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, object] = {}
    current_list_key: str | None = None
    for raw in lines[1:end_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            meta.setdefault(current_list_key, [])
            assert isinstance(meta[current_list_key], list)
            meta[current_list_key].append(stripped[2:].strip().strip('"').strip("'"))
            continue
        if ":" in stripped:
            key, val = stripped.split(":", 1)
            key = key.strip()
            val = val.strip()
            if val == "":
                meta[key] = []
                current_list_key = key
            elif val.startswith("[") and val.endswith("]"):
                items = [x.strip().strip('"').strip("'") for x in val[1:-1].split(",") if x.strip()]
                meta[key] = items
                current_list_key = None
            else:
                meta[key] = val.strip('"').strip("'")
                current_list_key = None

    body = "".join(lines[end_idx + 1 :])
    return meta, body


def render_claude_agent(text: str) -> str:
    meta, body = parse_frontmatter(text)
    if not meta:
        return text

    name = str(meta.get("name", "")).strip()
    description = str(meta.get("description", "")).strip()
    model = str(meta.get("model", "")).strip() or AGENT_CLAUDE_MODEL.get(name, "")
    raw_tools = meta.get("tools", [])
    agy_tools = raw_tools if isinstance(raw_tools, list) else []

    claude_tools: list[str] = []
    for tool in agy_tools:
        for mapped in AGY_TO_CLAUDE_TOOLS.get(str(tool), []):
            if mapped not in claude_tools:
                claude_tools.append(mapped)

    for mcp_tool in AGENT_EXTRA_MCP_TOOLS.get(name, []):
        if mcp_tool not in claude_tools:
            claude_tools.append(mcp_tool)

    has_write = any(t in ("write_file", "edit_file") for t in agy_tools)
    fm_lines = ["---"]
    if name:
        fm_lines.append(f"name: {name}")
    if description:
        escaped_desc = description.replace('"', '\\"')
        fm_lines.append(f'description: "{escaped_desc}"')
    if model:
        fm_lines.append(f"model: {model}")
    if claude_tools:
        fm_lines.append(f"tools: {', '.join(claude_tools)}")
    if agy_tools and not has_write:
        fm_lines.append("disallowedTools: Write, Edit, MultiEdit")
    fm_lines.append("---")

    return "\n".join(fm_lines) + "\n" + body


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: render_claude_agent.py <src_agent.md> <dst_agent.md>", file=sys.stderr)
        return 1
    src = pathlib.Path(sys.argv[1])
    dst = pathlib.Path(sys.argv[2])
    dst.parent.mkdir(parents=True, exist_ok=True)
    rendered = render_claude_agent(src.read_text(encoding="utf-8"))
    dst.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
