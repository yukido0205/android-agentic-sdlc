#!/usr/bin/env python3
"""Jira Assigned-Issue Watcher CLI (`work-hours` interactive vs `after-hours` autonomous Draft MR)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from watchers.author_blame import analyze_ownership, extract_file_hints_from_text
from watchers.config import VALID_MODES, WatcherConfig, detect_my_identities, find_repo_root, load_config, resolve_mode
from watchers.digest import find_latest_digest_index
from watchers.dispatcher import format_work_hours_wake_payload, notify_macos, run_after_hours_pool
from watchers.providers import JiraClient, ProviderError
from watchers.state import WatcherStateStore


def poll_jira_events(
    cfg: WatcherConfig,
    store: WatcherStateStore,
    *,
    ticket_filter: str = "",
    client: JiraClient | None = None,
) -> tuple[list[dict], str]:
    """Fetch assigned Jira tickets, filter out already-handled revisions, and run 0-token Stage-1 blame."""
    jira = client or JiraClient.from_config(cfg)
    if jira is None:
        return (
            [],
            f"Jira credentials not configured (set {cfg.jira.base_url_env} and {cfg.jira.token_env}).",
        )

    try:
        if ticket_filter:
            issues = [jira.get_issue(ticket_filter.strip().upper())]
        else:
            issues = jira.fetch_assigned_issues(cfg.jira.jql, max_results=cfg.jira.max_results)
    except ProviderError as exc:
        return [], f"Jira poll error: {exc}"

    identities = detect_my_identities(cfg.repo_root, cfg)
    actionable: list[dict] = []
    for issue in issues:
        key = issue.get("key", "")
        if not key:
            continue
        if not ticket_filter and not store.should_process_jira(
            key,
            issue.get("updated", ""),
            max_attempts=cfg.after_hours.max_attempts_per_item,
        ):
            continue

        combined_text = f"{issue.get('summary', '')}\n{issue.get('description', '')}"
        hints = extract_file_hints_from_text(combined_text, cfg.repo_root)
        blame = (
            analyze_ownership(hints, cfg.repo_root, identities)
            if hints
            else {
                "analyzed_targets": [],
                "total_blamed_lines": 0,
                "primary_author_name": "",
                "primary_author_email": "",
                "is_current_user": False,
                "confidence": "LOW",
                "recommendation": "NEEDS_STAGE2_HUNTER",
                "suspect_commit": None,
            }
        )
        actionable.append(
            {
                "kind": "jira",
                "issue": issue,
                "file_hints": hints,
                "blame": blame,
            }
        )
    return actionable, ""


def _extract_comment_from_digest_md(md_path: Path) -> str:
    text = md_path.read_text(encoding="utf-8")
    m = re.search(r"## 3\. Ready-to-Run Re-assign Draft.*?```markdown\n(.*?)\n```", text, re.DOTALL)
    return m.group(1).strip() if m else ""


def _render_human_summary(items: list[dict], mode: str, note: str, dry_run: bool) -> str:
    tag = " [DRY-RUN]" if dry_run else ""
    lines = [f"🔎 Jira Watcher ({mode}){tag} — {len(items)} actionable ticket(s)"]
    if note:
        lines.append(f"   ℹ️  {note}")
    for it in items:
        iss = it["issue"]
        bl = it["blame"]
        rec = bl.get("recommendation", "?")
        conf = bl.get("confidence", "LOW")
        author = bl.get("primary_author_name") or "-"
        lines.append(
            f"   • {iss['key']} [{iss.get('issue_type', 'Task')}] {iss.get('summary', '')[:70]} "
            f"-> Blame: {rec} ({conf}, author={author})"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Jira Assigned-Issue Watcher (`work-hours` & `after-hours`)")
    parser.add_argument("--once", action="store_true", help="Poll Jira once and exit")
    parser.add_argument("--watch", action="store_true", help="Continuously poll Jira")
    parser.add_argument("--interval", type=int, default=0, help="Poll interval in seconds (overrides config)")
    parser.add_argument("--mode", choices=VALID_MODES, default="auto", help="Operating mode override")
    parser.add_argument("--ticket", default="", help="Inspect/process a single Jira ticket key")
    parser.add_argument("--dry-run", action="store_true", help="Preview without mutating state or spawning workers")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--digest", action="store_true", help="Print latest overnight Morning Digest INDEX.md")
    parser.add_argument("--config", default="", help="Explicit path to watcher-config.json")

    # 1-command morning apply action
    parser.add_argument("--apply-reassign", metavar="TICKET", default="", help="Post comment and re-assign Jira issue")
    parser.add_argument("--assignee", default="", help="Target Jira accountId (Cloud) or username (Server)")
    parser.add_argument("--comment", default="", help="Jira comment text to post before re-assigning")
    parser.add_argument("--comment-from-digest", default="", help="Extract draft comment from jira-<TICKET>.md")
    args = parser.parse_args()

    repo_root = find_repo_root()
    cfg = load_config(repo_root, Path(args.config) if args.config else None)
    store = WatcherStateStore(repo_root)

    if args.digest:
        idx = find_latest_digest_index(repo_root)
        print(idx.read_text(encoding="utf-8") if idx else "ℹ️  No Morning Digest found under plans/_overnight/.")
        return

    if args.apply_reassign:
        ticket = args.apply_reassign.strip().upper()
        if not args.assignee:
            sys.exit("❌ --assignee is required with --apply-reassign.")
        comment_body = args.comment.strip()
        if not comment_body and args.comment_from_digest:
            comment_body = _extract_comment_from_digest_md(Path(args.comment_from_digest))
        if args.dry_run:
            print(f"[DRY-RUN] Would comment on {ticket} and reassign to '{args.assignee}':\n{comment_body}")
            return
        jira = JiraClient.from_config(cfg)
        if not jira:
            sys.exit(f"❌ Missing Jira credentials ({cfg.jira.base_url_env}, {cfg.jira.token_env}).")
        if comment_body:
            jira.add_comment(ticket, comment_body)
        jira.reassign_issue(ticket, args.assignee.strip())
        issue = jira.get_issue(ticket)
        store.record_jira_result(ticket, issue.get("updated", ""), "reassigned", mode="manual", increment_attempt=False)
        print(f"✅ Reassigned {ticket} to '{args.assignee}'.")
        return

    interval = args.interval or cfg.schedule.poll_interval_seconds
    run_loop = args.watch and not args.once

    while True:
        mode = resolve_mode(cfg=cfg, override=args.mode)
        items, note = poll_jira_events(cfg, store, ticket_filter=args.ticket)

        if mode == "work-hours":
            jira_Summaries = [
                {
                    "key": it["issue"]["key"],
                    "summary": it["issue"].get("summary", ""),
                    "issue_type": it["issue"].get("issue_type", ""),
                    "url": it["issue"].get("url", ""),
                    "file_hints": it["file_hints"],
                    "blame": it["blame"],
                }
                for it in items
            ]
            payload = format_work_hours_wake_payload(jira_Summaries, [])
            if items and not args.dry_run:
                notify_macos("Jira Watcher", f"{len(items)} new ticket(s): {', '.join(x['key'] for x in jira_Summaries)}")
            if args.json:
                print(json.dumps({**payload, "note": note, "dry_run": args.dry_run}, indent=2))
            else:
                print(_render_human_summary(items, mode, note, args.dry_run))
                for cmd in payload["recommended_commands"]:
                    print(f"   👉 Run in chat: {cmd}")
        else:
            results = run_after_hours_pool(items, cfg, store, dry_run=args.dry_run)
            if args.json:
                print(json.dumps({"mode": mode, "note": note, "results": results}, indent=2))
            else:
                print(_render_human_summary(items, mode, note, args.dry_run))
                for r in results:
                    print(f"   🌙 [{r['id']}] -> {r['status']} {r.get('detail', '')}")

        if not run_loop:
            break
        time.sleep(max(10, interval))


if __name__ == "__main__":
    main()
