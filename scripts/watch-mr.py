#!/usr/bin/env python3
"""Merge Request / Pull Request Watcher & Draft MR Creator CLI (`BLOCK` / `WARNING` / `INFO`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from watchers.comment_classifier import filter_and_classify_threads
from watchers.config import VALID_MODES, WatcherConfig, detect_my_identities, find_repo_root, load_config, resolve_mode
from watchers.digest import find_latest_digest_index
from watchers.dispatcher import (
    extract_ticket_id,
    format_work_hours_wake_payload,
    notify_macos,
    run_after_hours_pool,
)
from watchers.providers import GitHubClient, GitLabClient, ProviderError, build_git_host_client
from watchers.state import WatcherStateStore


def _current_git_branch(repo_root: Path) -> str:
    res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip() if res.returncode == 0 else ""


def poll_mr_events(
    cfg: WatcherConfig,
    store: WatcherStateStore,
    *,
    mr_filter: str = "",
    client: GitLabClient | GitHubClient | None = None,
) -> tuple[list[dict], str]:
    """Poll open MRs authored by current user and classify unseen unresolved feedback threads."""
    host_client = client or build_git_host_client(cfg)
    if host_client is None:
        return [], "Could not detect GitLab/GitHub remote from `git remote get-url origin`."

    try:
        me = host_client.get_current_user()
        open_mrs = host_client.list_my_open_mrs()
    except ProviderError as exc:
        return [], f"MR host poll error: {exc}"

    if mr_filter:
        open_mrs = [m for m in open_mrs if str(m.get("mr_id")) == str(mr_filter).strip()]

    identities = detect_my_identities(cfg.repo_root, cfg)
    if me:
        identities.add(me.lower())
    ignore_bots = set(cfg.git_host.ignore_bots)

    actionable: list[dict] = []
    for mr in open_mrs:
        mr_id = str(mr.get("mr_id") or "")
        if not mr_id:
            continue
        try:
            raw_threads = host_client.fetch_discussions(mr_id)
        except ProviderError:
            continue

        classified = filter_and_classify_threads(
            raw_threads,
            current_users=identities,
            ignore_bots=ignore_bots,
        )
        unseen = [
            c
            for c in classified
            if mr_filter
            or store.should_process_mr_comment(
                f"{mr_id}:{c['comment_uid']}",
                note_updated=c.get("updated_at", ""),
                max_attempts=cfg.after_hours.max_attempts_per_item,
            )
        ]
        for c in unseen:
            c["comment_uid"] = f"{mr_id}:{c['comment_uid']}"
        if unseen:
            actionable.append({"kind": "mr", "mr": mr, "comments": unseen})
    return actionable, ""


def _render_human_summary(items: list[dict], mode: str, note: str, dry_run: bool) -> str:
    tag = " [DRY-RUN]" if dry_run else ""
    total_comments = sum(len(x["comments"]) for x in items)
    lines = [f"🔎 MR Watcher ({mode}){tag} — {len(items)} MR(s) with {total_comments} actionable comment(s)"]
    if note:
        lines.append(f"   ℹ️  {note}")
    for it in items:
        mr = it["mr"]
        counts = {"BLOCK": 0, "WARNING": 0, "INFO": 0}
        for c in it["comments"]:
            counts[c["severity"]] = counts.get(c["severity"], 0) + 1
        lines.append(
            f"   • !{mr['mr_id']} ({mr.get('source_branch', '')}) {mr.get('title', '')[:55]} "
            f"-> 🔴 BLOCK:{counts['BLOCK']} | 🟡 WARN:{counts['WARNING']} | 🔵 INFO:{counts['INFO']}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Merge Request / Pull Request Watcher & Draft MR Creator (`BLOCK` / `WARNING` / `INFO`)"
    )
    parser.add_argument("--once", action="store_true", help="Poll open MRs once and exit")
    parser.add_argument("--watch", action="store_true", help="Continuously poll open MRs")
    parser.add_argument("--interval", type=int, default=0, help="Poll interval in seconds")
    parser.add_argument("--mode", choices=VALID_MODES, default="auto", help="Operating mode override")
    parser.add_argument("--mr", default="", help="Inspect/process a single MR/PR number")
    parser.add_argument("--dry-run", action="store_true", help="Preview without mutating state or posting")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--digest", action="store_true", help="Print latest overnight Morning Digest INDEX.md")
    parser.add_argument("--config", default="", help="Explicit path to watcher-config.json")

    # Auto-create Draft MR (integrates with /ship-mr)
    parser.add_argument("--create-mr", action="store_true", help="Create an MR/PR and register it in watcher state")
    parser.add_argument("--ticket", default="", help="Jira ticket ID associated with the MR")
    parser.add_argument("--source-branch", default="", help="Source branch (defaults to current git branch)")
    parser.add_argument("--target-branch", default="", help="Target branch (defaults to config target_branch)")
    parser.add_argument("--title", default="", help="MR/PR title")
    parser.add_argument("--body", default="", help="MR/PR description markdown")
    parser.add_argument("--body-file", default="", help="Path to MR/PR description markdown file")
    parser.add_argument(
        "--ready",
        action="store_true",
        help="Create as ready (non-draft) MR; defaults to Draft MR for safety",
    )

    # Reply helper
    parser.add_argument("--post-reply", action="store_true", help="Post a reply to an MR discussion thread")
    parser.add_argument("--discussion", default="", help="Discussion/thread identifier")
    parser.add_argument("--message", default="", help="Reply body text")
    args = parser.parse_args()

    repo_root = find_repo_root()
    cfg = load_config(repo_root, Path(args.config) if args.config else None)
    store = WatcherStateStore(repo_root)

    if args.digest:
        idx = find_latest_digest_index(repo_root)
        print(idx.read_text(encoding="utf-8") if idx else "ℹ️  No Morning Digest found under plans/_overnight/.")
        return

    if args.create_mr:
        src = args.source_branch.strip() or _current_git_branch(Path.cwd())
        tgt = args.target_branch.strip() or cfg.git_host.target_branch
        if not src or src in ("HEAD", tgt):
            sys.exit(f"❌ Invalid source branch '{src}' (target='{tgt}').")
        if not args.title.strip():
            sys.exit("❌ --title is required with --create-mr.")
        body = args.body
        if not body and args.body_file:
            body = Path(args.body_file).read_text(encoding="utf-8")
        is_draft = not args.ready
        ticket = args.ticket.strip().upper() or extract_ticket_id(src, args.title)

        if args.dry_run:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "action": "create_mr",
                        "ticket": ticket,
                        "source_branch": src,
                        "target_branch": tgt,
                        "title": args.title.strip(),
                        "draft": is_draft,
                    },
                    indent=2,
                )
            )
            return

        client = build_git_host_client(cfg)
        if not client:
            sys.exit("❌ Could not detect GitLab/GitHub origin remote.")
        created = client.create_mr(
            source_branch=src,
            target_branch=tgt,
            title=args.title.strip(),
            description=body,
            draft=is_draft,
        )
        if created.get("mr_id"):
            store.register_tracked_mr(
                created["mr_id"],
                ticket=ticket,
                branch=src,
                url=created.get("url", ""),
                draft=is_draft,
            )
        print(json.dumps(created, indent=2) if args.json else f"✅ Created {'Draft ' if is_draft else ''}MR !{created.get('mr_id')}: {created.get('url')}")
        return

    if args.post_reply:
        if not args.mr or not args.discussion:
            sys.exit("❌ --mr and --discussion are required with --post-reply.")
        msg = args.message
        if not msg and args.body_file:
            msg = Path(args.body_file).read_text(encoding="utf-8")
        if not msg.strip():
            sys.exit("❌ Reply message cannot be empty (--message or --body-file).")
        if args.dry_run:
            print(f"[DRY-RUN] Would reply to MR !{args.mr} discussion {args.discussion}:\n{msg}")
            return
        client = build_git_host_client(cfg)
        if not client:
            sys.exit("❌ Could not detect GitLab/GitHub origin remote.")
        client.reply_to_discussion(args.mr.strip(), args.discussion.strip(), msg.strip())
        store.record_mr_comment_result(
            f"{args.mr.strip()}:{args.discussion.strip()}",
            mr_id=args.mr.strip(),
            discussion_id=args.discussion.strip(),
            severity="INFO",
            status="replied",
            increment_attempt=False,
        )
        print(f"✅ Posted reply to MR !{args.mr} ({args.discussion}).")
        return

    interval = args.interval or cfg.schedule.poll_interval_seconds
    run_loop = args.watch and not args.once

    while True:
        mode = resolve_mode(cfg=cfg, override=args.mode)
        items, note = poll_mr_events(cfg, store, mr_filter=args.mr)

        if mode == "work-hours":
            mr_summaries = [
                {
                    "mr_id": it["mr"]["mr_id"],
                    "title": it["mr"].get("title", ""),
                    "source_branch": it["mr"].get("source_branch", ""),
                    "url": it["mr"].get("url", ""),
                    "comments": it["comments"],
                }
                for it in items
            ]
            payload = format_work_hours_wake_payload([], mr_summaries)
            if items and not args.dry_run:
                notify_macos("MR Watcher", f"{len(items)} MR(s) have new review feedback")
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
                    print(f"   🌙 [MR !{r['id']}] -> {r['status']} {r.get('detail', '')}")

        if not run_loop:
            break
        time.sleep(max(10, interval))


if __name__ == "__main__":
    main()
