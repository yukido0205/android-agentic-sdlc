#!/usr/bin/env python3
"""0-Token MR Discussion Pre-Classifier (`BLOCK` / `WARNING` / `INFO`) & Anti-Self-Reply Filter."""

from __future__ import annotations

import re

SEVERITY_RANK = {"BLOCK": 0, "WARNING": 1, "INFO": 2}

EXPLICIT_BLOCK_RE = re.compile(
    r"(\[(?:block|blocker|critical|bug|must[- ]fix)\]|🔴|\bblocker\s*:|\bmust\s+fix\b|\bdo\s+not\s+merge\b|\bcannot\s+merge\b)",
    re.IGNORECASE,
)
EXPLICIT_INFO_RE = re.compile(
    r"(\[(?:info|nit|nitpick|fyi|question|optional)\]|🔵|(?:^|\s)(?:nit|nitpick|fyi|question|optional)\s*:)",
    re.IGNORECASE,
)
EXPLICIT_WARN_RE = re.compile(
    r"(\[(?:warn|warning|suggestion|minor)\]|🟡|\bwarning\s*:|\bsuggestion\s*:)",
    re.IGNORECASE,
)

BLOCK_KEYWORDS_RE = re.compile(
    r"\b("
    r"crash(?:es|ing|ed)?|npe|nullpointer(?:exception)?|anr|memory\s+leak|leaking\s+context|"
    r"race\s+condition|deadlock|data\s+loss|security|vulnerab(?:le|ility)|token\s+leak|"
    r"sql\s*injection|broken|breaks\s+(?:the|existing)|wrong\s+(?:logic|result|calculation|state)|"
    r"infinite\s+loop|import\s+androidx?\.|violates?\s+(?:clean\s+arch|allowlist|contract)|"
    r"missing\s+requirement"
    r")\b",
    re.IGNORECASE,
)

WARN_KEYWORDS_RE = re.compile(
    r"\b("
    r"edge\s+case|null\s+check|empty\s+state|fallback|timeout|retry|"
    r"performance|main\s+thread|recomposition|refactor|extract|duplicat(?:e|ed|ion)|"
    r"unit\s+test|missing\s+test|test\s+coverage|magic\s+number|naming|readability|"
    r"should\s+(?:we|be|use|handle|add)|consider\s+(?:using|adding|extracting)|recommend(?:ed)?"
    r")\b",
    re.IGNORECASE,
)

INFO_PRAISE_OR_QUESTION_RE = re.compile(
    r"\b(lgtm|looks\s+good(?:\s+to\s+me)?|nice\s+work|great\s+catch|thanks|thank\s+you|curious)\b",
    re.IGNORECASE,
)


def classify_comment(
    body: str,
    *,
    is_blocking_thread: bool = False,
    review_state: str = "",
    has_diff_position: bool = False,
) -> dict:
    """Classify a review note into BLOCK / WARNING / INFO with rationale & action hint."""
    text = (body or "").strip()
    norm_review = (review_state or "").strip().upper()

    # 1. Explicit author markers take top priority (except [nit]/[info] overrides generic thread state)
    if EXPLICIT_BLOCK_RE.search(text):
        severity, reason, needs_llm = "BLOCK", "Explicit blocker marker in comment", False
    elif EXPLICIT_INFO_RE.search(text) and not BLOCK_KEYWORDS_RE.search(text):
        severity, reason, needs_llm = "INFO", "Explicit nit/FYI/question marker", False
    elif EXPLICIT_WARN_RE.search(text) and not BLOCK_KEYWORDS_RE.search(text):
        severity, reason, needs_llm = "WARNING", "Explicit warning/suggestion marker", False
    elif BLOCK_KEYWORDS_RE.search(text):
        m = BLOCK_KEYWORDS_RE.search(text)
        kw = m.group(0) if m else "defect signal"
        severity, reason, needs_llm = "BLOCK", f"Defect/safety signal detected ('{kw}')", False
    elif norm_review == "CHANGES_REQUESTED" or is_blocking_thread:
        severity, reason, needs_llm = (
            "BLOCK",
            "Reviewer marked thread blocking / CHANGES_REQUESTED",
            True,
        )
    elif WARN_KEYWORDS_RE.search(text):
        m = WARN_KEYWORDS_RE.search(text)
        kw = m.group(0) if m else "quality signal"
        severity, reason, needs_llm = "WARNING", f"Code quality/edge-case suggestion ('{kw}')", False
    elif INFO_PRAISE_OR_QUESTION_RE.search(text):
        severity, reason, needs_llm = "INFO", "Non-blocking praise or question", False
    elif text.endswith("?") and len(text) < 240:
        severity, reason, needs_llm = "INFO", "Clarifying question", True
    elif has_diff_position:
        severity, reason, needs_llm = "WARNING", "Inline diff comment (verify intent against code)", True
    else:
        severity, reason, needs_llm = "INFO", "General MR note", True

    if severity == "BLOCK":
        action_hint = "VERIFY_CODE_AND_FIX_OR_REBUT"
    elif severity == "WARNING":
        action_hint = "EVALUATE_SCOPE_FIX_IF_LOW_RISK_ELSE_REPLY"
    else:
        action_hint = "DRAFT_REPLY_ONLY"

    return {
        "severity": severity,
        "reason": reason,
        "requires_claim_check": severity in ("BLOCK", "WARNING"),
        "needs_llm_refinement": needs_llm,
        "action_hint": action_hint,
    }


def _norm_user(value: str) -> str:
    v = (value or "").strip().lower()
    if "@" in v:
        return v.split("@", 1)[0]
    return v


def _is_bot_author(author: str, ignore_bots: set[str]) -> bool:
    raw = (author or "").strip().lower()
    if not raw:
        return False
    if raw.endswith("[bot]") or raw in ignore_bots or _norm_user(raw) in ignore_bots:
        return True
    return False


def filter_and_classify_threads(
    threads: list[dict],
    *,
    current_users: set[str],
    ignore_bots: set[str] | None = None,
) -> list[dict]:
    """Filter unresolved MR threads, prevent self-reply loops, and classify actionable items.

    Expected normalized `thread` schema from `providers.py`:
    {
        "discussion_id": str,
        "resolved": bool,
        "is_blocking": bool,
        "review_state": str,
        "file_path": str,
        "line": int | None,
        "notes": [
            {"id": str, "author": str, "author_email": str, "body": str, "updated_at": str, "system": bool}
        ]
    }
    """
    my_norms = {_norm_user(u) for u in current_users if u.strip()} | {
        u.strip().lower() for u in current_users if u.strip()
    }
    bots = {b.strip().lower() for b in (ignore_bots or set()) if b.strip()}

    actionable: list[dict] = []
    for th in threads:
        if th.get("resolved", False):
            continue
        notes = [
            n
            for n in (th.get("notes") or [])
            if isinstance(n, dict) and not n.get("system", False) and str(n.get("body") or "").strip()
        ]
        if not notes:
            continue

        latest = notes[-1]
        author = str(latest.get("author") or "").strip()
        author_email = str(latest.get("author_email") or "").strip()

        if _is_bot_author(author, bots) or _is_bot_author(author_email, bots):
            continue

        # Anti-Self-Reply Loop: if the MR author already wrote the latest note, wait for reviewer
        author_candidates = {
            author.lower(),
            _norm_user(author),
            author_email.lower(),
            _norm_user(author_email),
        } - {""}
        if author_candidates & my_norms:
            continue

        file_path = str(th.get("file_path") or "")
        line_no = th.get("line")
        cls = classify_comment(
            str(latest.get("body") or ""),
            is_blocking_thread=bool(th.get("is_blocking", False)),
            review_state=str(th.get("review_state") or ""),
            has_diff_position=bool(file_path),
        )
        disc_id = str(th.get("discussion_id") or latest.get("id") or "")
        note_id = str(latest.get("id") or disc_id)

        actionable.append(
            {
                "discussion_id": disc_id,
                "note_id": note_id,
                "comment_uid": f"{disc_id}:{note_id}",
                "author": author,
                "body": str(latest.get("body") or "").strip(),
                "updated_at": str(latest.get("updated_at") or ""),
                "file_path": file_path,
                "line": line_no,
                "thread_length": len(notes),
                **cls,
            }
        )

    actionable.sort(key=lambda item: (SEVERITY_RANK.get(item["severity"], 9), item["discussion_id"]))
    return actionable
