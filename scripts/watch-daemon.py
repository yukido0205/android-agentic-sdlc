#!/usr/bin/env python3
"""Unified Jira + MR Watcher Daemon for Claude Code & Antigravity (Day + Overnight).

Supports 3 execution styles across BOTH Claude Code and Antigravity:
1. `--wait-for-event` (0-token background wait for a pinned Agent Coordinator session):
   - During `work-hours`: polls Jira + MR silently in Python (0 LLM tokens); as soon as actionable
     events arrive (or an un-notified overnight Morning Digest is ready), prints a compact JSON/summary
     payload (optionally pre-spawning Phase-1 sessions if `--auto-spawn` is set) and EXITS 0 to wake the session.
   - During `after-hours`: automatically switches to the Parallel Worker Pool (`max_concurrent_runs`),
     spawning fresh Claude Code (`claude -p --output-format json --allowedTools ...`) or Antigravity
     (`ConversationService/CreateConversation`) sessions and writing `plans/_overnight/YYYY-MM-DD/INDEX.md`.
2. `--daemon` (24/7 standalone terminal / tmux daemon — recommended for overnight Mac setups):
   - Automatically attaches macOS `caffeinate -i -w <pid>` so the Mac & emulators never sleep overnight.
   - With `--auto-spawn`, automatically creates pre-warmed Phase-1 Gate-1 sessions during `work-hours`
     (`claude --resume <id>` / `conversation://<id>`) and full Draft-MR sessions during `after-hours`.
3. `--once`: single unified poll (ideal for Claude Code `/loop 3m`, Antigravity `/schedule`, or cron).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from watchers.config import VALID_DRIVERS, VALID_MODES, WatcherConfig, find_repo_root, load_config, resolve_mode
from watchers.digest import find_latest_digest_index
from watchers.dispatcher import (
    format_work_hours_wake_payload,
    notify_macos,
    resolve_session_driver,
    run_after_hours_pool,
    spawn_work_hours_sessions,
)
from watchers.state import WatcherStateStore


def _load_sibling_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {filename}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_watch_jira = _load_sibling_module("watch_jira_mod", "watch-jira.py")
_watch_mr = _load_sibling_module("watch_mr_mod", "watch-mr.py")


def start_macos_caffeinate_guard(enabled: bool = True) -> subprocess.Popen | None:
    """Attach `caffeinate -i -w <pid>` on macOS so idle sleep never suspends overnight runs.

    Because `-w <pid>` binds directly to this Python process's PID in the kernel, `caffeinate`
    terminates automatically even if `watch-daemon.py` is killed with SIGKILL.
    """
    if not enabled or sys.platform != "darwin":
        return None
    caff = shutil.which("caffeinate") or "/usr/bin/caffeinate"
    if not Path(caff).is_file():
        return None
    try:
        return subprocess.Popen(
            [caff, "-i", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None


def run_unified_cycle(
    cfg: WatcherConfig,
    store: WatcherStateStore,
    *,
    mode_override: str = "auto",
    dry_run: bool = False,
    wait_for_event: bool = False,
    auto_spawn_work_hours: bool | None = None,
    jira_client=None,
    mr_client=None,
    runner_fn=None,
    work_hours_spawner_fn=None,
) -> tuple[bool, dict]:
    """Execute one unified Jira + MR poll cycle.

    Returns `(should_exit_to_wake_session, cycle_payload)`.
    """
    mode = resolve_mode(cfg=cfg, override=mode_override)
    active_driver = resolve_session_driver(cfg)

    # 1. Morning wakeup check: surface overnight digest once when entering work-hours
    if mode == "work-hours":
        latest_idx = find_latest_digest_index(cfg.repo_root)
        if latest_idx is not None:
            digest_day = latest_idx.parent.name
            if not store.was_digest_notified(digest_day):
                if not dry_run:
                    store.mark_digest_notified(digest_day)
                    notify_macos("Morning Digest Ready", f"Overnight report ready: {digest_day}")
                payload = {
                    "event": "MORNING_DIGEST_READY",
                    "mode": mode,
                    "driver": active_driver,
                    "digest_date": digest_day,
                    "index_path": str(latest_idx),
                    "index_markdown": latest_idx.read_text(encoding="utf-8"),
                }
                if wait_for_event:
                    return True, payload

    jira_items, jira_note = _watch_jira.poll_jira_events(cfg, store, client=jira_client)
    mr_items, mr_note = _watch_mr.poll_mr_events(cfg, store, client=mr_client)
    notes = [n for n in (jira_note, mr_note) if n]
    all_items = [*jira_items, *mr_items]

    if mode == "work-hours":
        should_spawn_p1 = (
            cfg.schedule.auto_spawn_work_hours
            if auto_spawn_work_hours is None
            else bool(auto_spawn_work_hours)
        )
        spawned_sessions: list[dict] = []
        if should_spawn_p1 and all_items:
            sp_kwargs = {"dry_run": dry_run}
            if work_hours_spawner_fn is not None:
                sp_kwargs["spawner_fn"] = work_hours_spawner_fn
            spawned_sessions = spawn_work_hours_sessions(all_items, cfg, store, **sp_kwargs)

        jira_summaries = [
            {
                "key": it["issue"]["key"],
                "summary": it["issue"].get("summary", ""),
                "issue_type": it["issue"].get("issue_type", ""),
                "url": it["issue"].get("url", ""),
                "file_hints": it["file_hints"],
                "blame": it["blame"],
            }
            for it in jira_items
        ]
        mr_summaries = [
            {
                "mr_id": it["mr"]["mr_id"],
                "title": it["mr"].get("title", ""),
                "source_branch": it["mr"].get("source_branch", ""),
                "url": it["mr"].get("url", ""),
                "comments": it["comments"],
            }
            for it in mr_items
        ]
        payload = {
            **format_work_hours_wake_payload(jira_summaries, mr_summaries, spawned_sessions),
            "driver": active_driver,
            "notes": notes,
            "dry_run": dry_run,
        }
        has_events = bool(all_items)
        if has_events and not dry_run:
            msg = (
                f"{len(spawned_sessions)} Gate-1 session(s) ready!"
                if spawned_sessions
                else f"{len(jira_items)} Jira ticket(s), {len(mr_items)} MR(s) need attention"
            )
            notify_macos("SDLC Watcher", msg)
        return (wait_for_event and has_events), payload

    # after-hours: dispatch directly to Parallel Worker Pool (Claude Code or Antigravity)
    pool_kwargs = {"dry_run": dry_run}
    if runner_fn is not None:
        pool_kwargs["runner_fn"] = runner_fn
    results = run_after_hours_pool(all_items, cfg, store, **pool_kwargs)
    return False, {
        "event": "AFTER_HOURS_POOL_CYCLE",
        "mode": mode,
        "driver": active_driver,
        "processed_count": len(results),
        "results": results,
        "notes": notes,
        "dry_run": dry_run,
    }


def _print_payload(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    ev = payload.get("event", "")
    drv = payload.get("driver", "auto")
    if ev == "MORNING_DIGEST_READY":
        print(f"🌅 [MORNING_DIGEST_READY] ({drv}) {payload['index_path']}\n")
        print(payload.get("index_markdown", ""))
        return
    if ev == "WATCHER_WORK_HOURS_EVENTS":
        j_cnt, m_cnt = payload.get("jira_count", 0), payload.get("mr_count", 0)
        print(f"🔔 [WATCHER_WORK_HOURS_EVENTS] (driver={drv}) Jira: {j_cnt} | MR: {m_cnt}")
        for n in payload.get("notes") or []:
            print(f"   ℹ️  {n}")
        for j in payload.get("jira_events") or []:
            bl = j.get("blame") or {}
            print(f"   • Jira {j['key']}: {j.get('summary', '')[:65]} (blame={bl.get('recommendation', '?')})")
        for m in payload.get("mr_events") or []:
            print(f"   • MR !{m['mr_id']} ({m.get('source_branch', '')}): {len(m.get('comments', []))} comment(s)")
        for cmd in payload.get("recommended_commands") or []:
            print(f"   👉 {cmd}")
        return
    print(f"🌙 [AFTER_HOURS_POOL_CYCLE] (driver={drv}) Processed: {payload.get('processed_count', 0)}")
    for n in payload.get("notes") or []:
        print(f"   ℹ️  {n}")
    for r in payload.get("results") or []:
        ref = f" ({r['session_ref']})" if r.get("session_ref") else ""
        print(f"   • {r.get('kind', '?').upper()} {r.get('id', '?')} -> {r.get('status', '?')}{ref}")


def _maybe_delegate_to_sdlc_core(argv: list[str]) -> int | None:
    """Delegate to `agentic-sdlc-core/scripts/sdlc-daemon.py` when Core + v2 `workflow-profile.json` are active."""
    try:
        import sdlc_core_bridge as _scb
    except ImportError:
        return None
    if "--doctor" in argv or _scb.has_active_workflow_profile() is not None:
        core_root = _scb.discover_core_root()
        if core_root is not None:
            core_daemon = core_root / "scripts" / "sdlc-daemon.py"
            if core_daemon.is_file():
                supported = {"--doctor", "--once", "--daemon", "--wait-for-event", "--digest", "--dry-run", "--json", "--no-caffeinate"}
                if all(a in supported or not a.startswith("-") or a in ("--mode", "--interval", "--max-polls") for a in argv):
                    return subprocess.run([sys.executable, str(core_daemon), *argv], check=False).returncode
    return None


def main() -> None:
    delegated_rc = _maybe_delegate_to_sdlc_core(sys.argv[1:])
    if delegated_rc is not None:
        sys.exit(delegated_rc)

    parser = argparse.ArgumentParser(
        description="Unified Jira + MR Watcher Daemon for Claude Code & Antigravity"
    )
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--wait-for-event",
        action="store_true",
        help="0-token long-poll for a pinned Agent session (exits 0 on work-hours event or morning digest)",
    )
    mode_grp.add_argument("--once", action="store_true", help="Run a single unified Jira + MR check and exit")
    mode_grp.add_argument("--daemon", action="store_true", help="Run 24/7 in a standalone terminal / tmux window")
    mode_grp.add_argument("--digest", action="store_true", help="Print latest overnight Morning Digest INDEX.md")

    parser.add_argument("--interval", type=int, default=0, help="Poll interval in seconds (default from config: 180)")
    parser.add_argument("--max-polls", type=int, default=0, help="Optional cap on poll iterations (0 = unlimited)")
    parser.add_argument("--mode", choices=VALID_MODES, default="auto", help="Operating mode override")
    parser.add_argument("--driver", choices=VALID_DRIVERS, default="", help="Session spawner override (auto|claude|antigravity|custom)")
    parser.add_argument(
        "--auto-spawn",
        action="store_true",
        help="Automatically spawn pre-warmed Phase-1 sessions (stopping at Gate 1) during work-hours",
    )
    parser.add_argument("--no-caffeinate", action="store_true", help="Disable automatic macOS caffeinate sleep guard")
    parser.add_argument("--dry-run", action="store_true", help="Preview without mutating state or running workers")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    parser.add_argument("--config", default="", help="Explicit path to watcher-config.json")
    args = parser.parse_args()

    repo_root = find_repo_root()
    cfg = load_config(repo_root, Path(args.config) if args.config else None)
    if args.driver:
        cfg.after_hours.session_driver = args.driver
    store = WatcherStateStore(repo_root)

    if args.digest:
        idx = find_latest_digest_index(repo_root)
        print(idx.read_text(encoding="utf-8") if idx else "ℹ️  No Morning Digest found under plans/_overnight/.")
        return

    interval = args.interval or cfg.schedule.poll_interval_seconds
    is_once = args.once or not (args.wait_for_event or args.daemon)
    caff_proc = None
    if not is_once:
        caff_proc = start_macos_caffeinate_guard(
            enabled=cfg.schedule.caffeinate_macos and not args.no_caffeinate
        )

    polls = 0
    try:
        while True:
            polls += 1
            should_wake, payload = run_unified_cycle(
                cfg,
                store,
                mode_override=args.mode,
                dry_run=args.dry_run,
                wait_for_event=args.wait_for_event,
                auto_spawn_work_hours=True if args.auto_spawn else None,
            )

            if is_once or should_wake:
                _print_payload(payload, args.json)
                break

            if args.daemon and (
                payload.get("jira_count") or payload.get("mr_count") or payload.get("processed_count")
            ):
                _print_payload(payload, args.json)

            if args.max_polls > 0 and polls >= args.max_polls:
                _print_payload(payload, args.json)
                break

            time.sleep(max(5, interval))
    finally:
        if caff_proc is not None:
            caff_proc.terminate()


if __name__ == "__main__":
    main()
