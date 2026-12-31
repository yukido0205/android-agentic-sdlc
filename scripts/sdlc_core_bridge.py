"""Optional Loose-Coupled Bridge to `agentic-sdlc-core` (`machine_gate` & `sdlc-daemon`).

Guarantees 100% standalone operation when `agentic-sdlc-core` is absent:
- Discovers `agentic-sdlc-core` via `AGENTIC_SDLC_CORE_DIR`, installed `hooks/plugins.d/core.json`,
  or sibling `../agentic-sdlc-core`.
- Provides `optional_machine_gate(...)` context manager (no-op when Core is absent or disabled).
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
from typing import Any, Iterator

KIT_ROOT = Path(__file__).resolve().parents[1]


def discover_core_root() -> Path | None:
    if os.environ.get("AGENTIC_SDLC_DISABLE_CORE") == "1":
        return None
    env_dir = os.environ.get("AGENTIC_SDLC_CORE_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        return p if (p / "sdlc_core" / "machine_gate.py").is_file() else None

    cwd = Path.cwd().resolve()
    pd_candidates = (
        cwd / ".agents" / "hooks" / "plugins.d" / "core.json",
        cwd / ".claude" / "hooks" / "plugins.d" / "core.json",
        Path.home() / ".gemini" / "config" / "hooks" / "plugins.d" / "core.json",
        Path.home() / ".claude" / "hooks" / "plugins.d" / "core.json",
    )
    for pd in pd_candidates:
        if pd.is_file():
            try:
                desc = json.loads(pd.read_text(encoding="utf-8"))
                repo_str = str((desc or {}).get("repo_root") or "").strip()
                if repo_str:
                    p = Path(repo_str).expanduser().resolve()
                    if (p / "sdlc_core" / "machine_gate.py").is_file():
                        return p
            except Exception:
                pass

    sibling = (KIT_ROOT.parent / "agentic-sdlc-core").resolve()
    if (sibling / "sdlc_core" / "machine_gate.py").is_file():
        return sibling
    return None


def load_core_machine_gate() -> Any | None:
    core_root = discover_core_root()
    if core_root is None:
        return None
    if str(core_root) not in sys.path:
        sys.path.insert(0, str(core_root))
    try:
        from sdlc_core import machine_gate as mg_mod

        return mg_mod
    except Exception:
        return None


def has_active_workflow_profile(cwd: Path | None = None) -> Path | None:
    env_p = os.environ.get("AGENTIC_SDLC_PROFILE", "").strip()
    if env_p and Path(env_p).is_file():
        return Path(env_p).resolve()
    base = (cwd or Path.cwd()).resolve()
    for d in (base, *base.parents):
        for rel in (".agents/workflow-profile.json", ".claude/workflow-profile.json"):
            cand = d / rel
            if cand.is_file():
                return cand.resolve()
        if (d / ".git").exists():
            break
    return None


@contextmanager
def optional_machine_gate(
    stack: str,
    *,
    label: str = "",
    wait_timeout_seconds: float = 240.0,
) -> Iterator[Path | None]:
    """Acquire Core cross-stack `machine_gate` when Core is present; otherwise yield `None` immediately."""
    mg_mod = load_core_machine_gate()
    if mg_mod is None:
        yield None
        return

    lock_dir = Path(os.environ.get("AGENTIC_SDLC_MACHINE_LOCK_DIR", str(mg_mod.DEFAULT_LOCK_DIR)))
    slots = int(os.environ.get("AGENTIC_SDLC_MACHINE_SLOTS", "1"))
    dual_dates: tuple[str, ...] = ()

    prof_path = has_active_workflow_profile()
    if prof_path is not None:
        try:
            raw = json.loads(prof_path.read_text(encoding="utf-8"))
            mg_cfg = raw.get("machine_gate") if isinstance(raw, dict) else None
            if isinstance(mg_cfg, dict):
                if mg_cfg.get("lock_dir"):
                    lock_dir = Path(str(mg_cfg["lock_dir"]))
                if mg_cfg.get("default_slots"):
                    slots = int(mg_cfg["default_slots"])
                dual_dates = tuple(str(x) for x in (mg_cfg.get("dual_slot_override_dates") or ()))
        except Exception:
            pass

    with mg_mod.machine_gate(
        stack,
        label=label,
        lock_dir=lock_dir,
        slots=slots,
        dual_slot_override_dates=dual_dates,
        wait_timeout_seconds=wait_timeout_seconds,
    ) as slot_path:
        yield slot_path
