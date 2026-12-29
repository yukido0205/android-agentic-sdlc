#!/usr/bin/env python3
"""2-Tier Repo-Root Morning Digest (`plans/_overnight/YYYY-MM-DD/INDEX.md` + per-item `.md`).

Parallel workers write atomically to their own `jira-<TICKET>.md` or `mr-<ID>.md` file (zero lock
contention), embedding a 1-line JSON `DIGEST_META` header, then regenerate `INDEX.md` (<50 lines)
under a sub-millisecond `fcntl.flock`.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re

from .config import find_repo_root

META_PREFIX = "<!-- DIGEST_META: "
META_SUFFIX = " -->"
META_LINE_RE = re.compile(r"^<!--\s*DIGEST_META:\s*(\{.*\})\s*-->$")


def get_digest_dir(repo_root: Path, date_str: str | None = None) -> Path:
    root = find_repo_root(repo_root)
    day = date_str or dt.date.today().isoformat()
    return root / "plans" / "_overnight" / day


def find_latest_digest_index(repo_root: Path) -> Path | None:
    base = find_repo_root(repo_root) / "plans" / "_overnight"
    if not base.is_dir():
        return None
    day_dirs = sorted((d for d in base.iterdir() if d.is_dir()), reverse=True)
    for d in day_dirs:
        idx = d / "INDEX.md"
        if idx.is_file():
            return idx
    return None


def _atomic_write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f"{target.suffix}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)


def _extract_meta(md_path: Path) -> dict | None:
    try:
        with open(md_path, "r", encoding="utf-8", errors="replace") as fh:
            first_line = fh.readline().strip()
        m = META_LINE_RE.match(first_line)
        if not m:
            return None
        parsed = json.loads(m.group(1))
        if isinstance(parsed, dict):
            parsed.setdefault("detail_file", md_path.name)
            return parsed
    except (OSError, json.JSONDecodeError):
        return None
    return None


def rebuild_index(digest_dir: Path) -> Path:
    """Deterministically regenerate `INDEX.md` from all `jira-*.md` and `mr-*.md` in `digest_dir`."""
    digest_dir.mkdir(parents=True, exist_ok=True)
    lock_file = digest_dir / ".index.lock"
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        items: list[dict] = []
        for p in sorted(digest_dir.glob("*.md")):
            if p.name == "INDEX.md":
                continue
            meta = _extract_meta(p)
            if meta:
                items.append(meta)

        day_label = digest_dir.name
        updated_ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        draft_mrs = sum(1 for x in items if x.get("mr_url"))
        needs_action = [x for x in items if x.get("morning_action")]

        lines = [
            f"# 🌅 Overnight Morning Digest — `{day_label}`",
            "",
            f"> **Updated:** {updated_ts} · **Processed:** `{len(items)}` · **Draft MRs:** `{draft_mrs}` · **Needs Decision:** `{len(needs_action)}`",
            "",
            "## 1. Executive Summary",
            "",
            "| Item | Kind | Outcome | Verification | Draft MR | Session | Morning Action | Detail |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        if not items:
            lines.append("| *(none)* | - | - | - | - | - | - | - |")
        for it in items:
            item_id = str(it.get("id") or "?")
            kind = str(it.get("kind") or "?").upper()
            outcome = str(it.get("outcome") or "-")
            verif = str(it.get("verification") or "-")
            mr_url = str(it.get("mr_url") or "")
            mr_cell = f"[Draft MR]({mr_url})" if mr_url else "-"
            sess_ref = str(it.get("session_ref") or "")
            if sess_ref.startswith("conversation://"):
                sess_cell = f"[Open Tab]({sess_ref})"
            elif sess_ref:
                sess_cell = f"`{sess_ref}`"
            else:
                sess_cell = "-"
            action = str(it.get("morning_action") or "Review only")
            fname = str(it.get("detail_file") or "")
            detail_cell = f"[{fname}](./{fname})" if fname else "-"
            lines.append(
                f"| `{item_id}` | {kind} | {outcome} | {verif} | {mr_cell} | {sess_cell} | {action} | {detail_cell} |"
            )

        if needs_action:
            lines.extend(["", "## 2. 5-Minute Morning Checklist", ""])
            for it in needs_action[:15]:
                fname = it.get("detail_file", "")
                lines.append(
                    f"- [ ] **`{it.get('id')}`**: {it.get('morning_action')} → see [{fname}](./{fname})"
                )

        index_path = digest_dir / "INDEX.md"
        _atomic_write(index_path, "\n".join(lines) + "\n")
        return index_path
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def write_jira_digest_entry(
    repo_root: Path,
    *,
    ticket: str,
    summary: str,
    outcome: str,
    root_cause: str = "",
    blame_report: dict | None = None,
    best_option: str = "",
    alternatives_rejected: list[str] | None = None,
    assumptions: list[str] | None = None,
    verification: str = "-",
    mr_url: str = "",
    reassign_draft_comment: str = "",
    suggested_assignee: str = "",
    morning_action: str = "Review Draft MR & un-draft if approved",
    session_ref: str = "",
    resume_cmd: str = "",
    date_str: str | None = None,
) -> tuple[Path, Path]:
    """Write atomic `jira-<TICKET>.md` and rebuild `INDEX.md`."""
    t_key = ticket.strip().upper()
    digest_dir = get_digest_dir(repo_root, date_str)
    detail_name = f"jira-{t_key}.md"
    meta = {
        "kind": "jira",
        "id": t_key,
        "summary": summary[:120],
        "outcome": outcome,
        "verification": verification,
        "mr_url": mr_url,
        "session_ref": session_ref,
        "morning_action": morning_action,
        "detail_file": detail_name,
    }

    lines = [
        f"{META_PREFIX}{json.dumps(meta, ensure_ascii=False)}{META_SUFFIX}",
        f"# Jira Overnight Report — `{t_key}`",
        "",
        f"- **Summary:** {summary}",
        f"- **Outcome:** `{outcome}`",
        f"- **Verification:** `{verification}`",
        f"- **Draft MR:** {mr_url or '*(not created)*'}",
        f"- **Session:** {session_ref or '*(n/a)*'}",
        f"- **Resume Command:** `{resume_cmd}`" if resume_cmd else "- **Resume Command:** *(n/a)*",
        f"- **Morning Action:** {morning_action}",
        "",
        "## 1. Root Cause & Author Blame",
        "",
        root_cause.strip() or "*(Pending or not applicable)*",
        "",
    ]

    if blame_report:
        sc = blame_report.get("suspect_commit") or {}
        lines.extend(
            [
                f"- **Primary Author:** `{blame_report.get('primary_author_name', '?')}` (`<{blame_report.get('primary_author_email', '')}>`)",
                f"- **Weighted Ownership:** `{float(blame_report.get('weighted_share', 0)) * 100:.1f}%` · **Confidence:** `{blame_report.get('confidence', 'LOW')}`",
                f"- **Recommendation:** `{blame_report.get('recommendation', 'FIX_MYSELF')}`",
            ]
        )
        if sc:
            lines.append(
                f"- **Suspect Commit:** `{sc.get('short_sha', '')}` ({sc.get('date', '')}) — {sc.get('subject', '')}"
            )
        lines.append("")

    if best_option or alternatives_rejected or assumptions:
        lines.extend(["## 2. Best Option & Assumptions", ""])
        if best_option:
            lines.append(f"- **Chosen Approach:** {best_option}")
        if alternatives_rejected:
            lines.append("- **Rejected Alternatives:**")
            for alt in alternatives_rejected:
                lines.append(f"  - {alt}")
        if assumptions:
            lines.append("- **Assumptions Made:**")
            for asm in assumptions:
                lines.append(f"  - {asm}")
        lines.append("")

    if reassign_draft_comment or suggested_assignee:
        lines.extend(
            [
                "## 3. Ready-to-Run Re-assign Draft",
                "",
                f"- **Suggested Assignee:** `{suggested_assignee or '(fill Jira user/accountId)'}`",
                "",
                "```markdown",
                reassign_draft_comment.strip() or "(No draft comment generated)",
                "```",
                "",
                "**1-Command Morning Apply:**",
                "```bash",
                f'python3 scripts/watch-jira.py --apply-reassign {t_key} --assignee "{suggested_assignee or "<ACCOUNT_ID>"}" --comment-from-digest "{digest_dir / detail_name}"',
                "```",
                "",
            ]
        )

    detail_path = digest_dir / detail_name
    _atomic_write(detail_path, "\n".join(lines).rstrip() + "\n")
    index_path = rebuild_index(digest_dir)
    return detail_path, index_path


def write_mr_digest_entry(
    repo_root: Path,
    *,
    mr_id: str,
    title: str,
    branch: str,
    mr_url: str = "",
    outcome: str,
    verification: str = "-",
    comments_triaged: list[dict] | None = None,
    morning_action: str = "Review commits & post drafted replies",
    session_ref: str = "",
    resume_cmd: str = "",
    date_str: str | None = None,
) -> tuple[Path, Path]:
    """Write atomic `mr-<MR_ID>.md` and rebuild `INDEX.md`."""
    clean_id = str(mr_id).strip()
    digest_dir = get_digest_dir(repo_root, date_str)
    detail_name = f"mr-{clean_id}.md"
    meta = {
        "kind": "mr",
        "id": f"MR-{clean_id}",
        "summary": title[:120],
        "outcome": outcome,
        "verification": verification,
        "mr_url": mr_url,
        "session_ref": session_ref,
        "morning_action": morning_action,
        "detail_file": detail_name,
    }

    items = comments_triaged or []
    lines = [
        f"{META_PREFIX}{json.dumps(meta, ensure_ascii=False)}{META_SUFFIX}",
        f"# Merge Request Overnight Feedback Report — `MR !{clean_id}`",
        "",
        f"- **Title:** {title}",
        f"- **Branch:** `{branch}`",
        f"- **MR Link:** {mr_url or '-'}",
        f"- **Outcome:** `{outcome}`",
        f"- **Verification:** `{verification}`",
        f"- **Session:** {session_ref or '*(n/a)*'}",
        f"- **Resume Command:** `{resume_cmd}`" if resume_cmd else "- **Resume Command:** *(n/a)*",
        f"- **Morning Action:** {morning_action}",
        "",
        "## 1. Comment Triage Table (`BLOCK` / `WARNING` / `INFO`)",
        "",
        "| Discussion | Severity | Reviewer | Location | Claim Check | Resolution / Commit |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    if not items:
        lines.append("| *(none)* | - | - | - | - | - |")

    for c in items:
        loc = f"`{c.get('file_path')}:{c.get('line')}`" if c.get("file_path") else "General"
        lines.append(
            f"| `{c.get('discussion_id', '-')}` | **{c.get('severity', 'INFO')}** | "
            f"`@{c.get('author', '?')}` | {loc} | `{c.get('claim_verdict', 'PENDING')}` | "
            f"{c.get('resolution', '-')} |"
        )

    lines.extend(["", "## 2. Draft Replies Ready to Post", ""])
    for c in items:
        disc_id = c.get("discussion_id", "")
        draft_reply = str(c.get("draft_reply") or "").strip()
        lines.extend(
            [
                f"### Discussion `{disc_id}` (`{c.get('severity', 'INFO')}` by `@{c.get('author', '?')}`)",
                "",
                f"> {str(c.get('body') or '').strip()[:300]}",
                "",
                "**Draft Reply:**",
                "```markdown",
                draft_reply or "(Pending reply draft)",
                "```",
                "",
                "**Post Command:**",
                "```bash",
                f'python3 scripts/watch-mr.py --post-reply --mr {clean_id} --discussion "{disc_id}" --message "{draft_reply.replace(chr(34), chr(39))[:200]}"',
                "```",
                "",
            ]
        )

    detail_path = digest_dir / detail_name
    _atomic_write(detail_path, "\n".join(lines).rstrip() + "\n")
    index_path = rebuild_index(digest_dir)
    return detail_path, index_path
