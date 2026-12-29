#!/usr/bin/env python3
"""Unified Jira + MR Watcher Daemon for the '1 Pinned Coordinator Session' workflow.

Supports 3 execution styles:
1. `--wait-for-event` (0-token background wait for a pinned Agent session):
   - During `work-hours`: polls Jira + MR silently in Python (0 LLM tokens); as soon as actionable
     events arrive (or an un-notified overnight Morning Digest is ready), prints a compact JSON/summary
     payload and EXITS 0 to natively wake up the Coordinator session.
   - During `after-hours`: automatically switches to the Parallel Headless Worker Pool (`max_concurrent_runs`)
     without waking the empty chat, writing results into `plans/_overnight/YYYY-MM-DD/INDEX.md` + per-item files.
2. `--once`: single unified poll (ideal for `/schedule`, cron, or quick manual check).
3. `--daemon`: 24/7 standalone terminal daemon outside any chat session.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys
import time

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from watchers.config import VALID_MODES, WatcherConfig, find_repo_root, load_config, resolve_mode
from watchers.digest import find_latest_digest_index
from watchers.dispatcher import format_work_hours_wake_payload, notify_macos, run_after_hours_pool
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


def run_unified_cycle(
    cfg: WatcherConfig,
    store: WatcherStateStore,
    *,
    mode_override: str = "auto",
    dry_run: bool = False,
    wait_for_event: bool = False,
    jira_client=None,
    mr_client=None,
    runner_fn=None,
) -> tuple[bool, dict]:
    """Execute one unified Jira + MR poll cycle.

    Returns `(should_exit_to_wake_session, cycle_payload)`.
    """
    mode = resolve_mode(cfg=cfg, override=mode_override)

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
                    "digest_date": digest_day,
                    "index_path": str(latest_idx),
                    "index_markdown": latest_idx.read_text(encoding="utf-8"),
                }
                if wait_for_event:
                    return True, payload

    jira_items, jira_note = _watch_jira.poll_jira_events(cfg, store, client=jira_client)
    mr_items, mr_note = _watch_mr.poll_mr_events(cfg, store, client=mr_client)
    notes = [n for n in (jira_note, mr_note) if n]

    if mode == "work-hours":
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
            **format_work_hours_wake_payload(jira_summaries, mr_summaries),
            "notes": notes,
            "dry_run": dry_run,
        }
        has_events = bool(jira_items or mr_items)
        if has_events and not dry_run:
            notify_macos(
                "SDLC Watcher",
                f"{len(jira_items)} Jira ticket(s), {len(mr_items)} MR(s) need attention",
            )
        return (wait_for_event and has_events), payload

    # after-hours: dispatch directly to Parallel Headless Worker Pool without exiting `--wait-for-event`
    all_items = [*jira_items, *mr_items]
    pool_kwargs = {"dry_run": dry_run}
    if runner_fn is not None:
        pool_kwargs["runner_fn"] = runner_fn
    results = run_after_hours_pool(all_items, cfg, store, **pool_kwargs)
    return False, {
        "event": "AFTER_HOURS_POOL_CYCLE",
        "mode": mode,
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
    if ev == "MORNING_DIGEST_READY":
        print(f"🌅 [MORNING_DIGEST_READY] {payload['index_path']}\n")
        print(payload.get("index_markdown", ""))
        return
    if ev == "WATCHER_WORK_HOURS_EVENTS":
        j_cnt, m_cnt = payload.get("jira_count", 0), payload.get("mr_count", 0)
        print(f"🔔 [WATCHER_WORK_HOURS_EVENTS] Jira: {j_cnt} | MR: {m_cnt}")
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
    print(f"🌙 [AFTER_HOURS_POOL_CYCLE] Processed: {payload.get('processed_count', 0)}")
    for n in payload.get("notes") or []:
        print(f"   ℹ️  {n}")
    for r in payload.get("results") or []:
        print(f"   • {r.get('kind', '?').upper()} {r.get('id', '?')} -> {r.get('status', '?')}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Unified Jira + MR Watcher Daemon (`--wait-for-event` / `--once` / `--daemon`)"
    )
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--wait-for-event",
        action="store_true",
        help="0-token long-poll for a pinned Agent session (exits 0 on work-hours event or morning digest)",
    )
    mode_grp.add_argument("--once", action="store_true", help="Run a single unified Jira + MR check and exit")
    mode_grp.add_argument("--daemon", action="store_true", help="Run 24/7 in a standalone terminal window")
    mode_grp.add_argument("--digest", action="store_true", help="Print latest overnight Morning Digest INDEX.md")

    parser.add_argument("--interval", type=int, default=0, help="Poll interval in seconds (default from config: 180)")
    parser.add_argument("--max-polls", type=int, default=0, help="Optional cap on poll iterations (0 = unlimited)")
    parser.add_argument("--mode", choices=VALID_MODES, default="auto", help="Mode override")
    parser.add_argument("--dry-run", action="store_true", help="Preview without mutating state or running workers")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    parser.add_argument("--config", default="", help="Explicit path to watcher-config.json")
    args = parser.parse_args()

    repo_root = find_repo_root()
    cfg = load_config(repo_root, Path(args.config) if args.config else None)
    store = WatcherStateStore(repo_root)

    if args.digest:
        idx = find_latest_digest_index(repo_root)
        print(idx.read_text(encoding="utf-8") if idx else "ℹ️  No Morning Digest found under plans/_overnight/.")
        return

    interval = args.interval or cfg.schedule.poll_interval_seconds
    is_once = args.once or not (args.wait_for_event or args.daemon)
    polls = 0

    while True:
        polls += 1
        should_wake, payload = run_unified_cycle(
            cfg,
            store,
            mode_override=args.mode,
            dry_run=args.dry_run,
            wait_for_event=args.wait_for_event,
        )

        if is_once or should_wake:
            _print_payload(payload, args.json)
            break

        if args.daemon and (payload.get("jira_count") or payload.get("mr_count") or payload.get("processed_count")):
            _print_payload(payload, args.json)

        if args.max_polls > 0 and polls >= args.max_polls:
            _print_payload(payload, args.json)
            break

        time.sleep(max(5, interval))


if __name__ == "__main__":
    main()
