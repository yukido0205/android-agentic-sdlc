#!/usr/bin/env python3
"""Atomic multi-session state, deduplication, circuit breaker & PID/TTL claim leases."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Iterator

from .config import find_repo_root

LOCAL_EXCLUDE_ENTRIES = (
    ".agents/watcher-state.json",
    ".agents/watcher-state.lock",
    ".agents/watcher-results/",
    "plans/_overnight/",
)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def ensure_local_git_excludes(repo_root: Path) -> None:
    """Register watcher transient files in `.git/info/exclude` without dirtying `.gitignore`."""
    res = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    common_dir = Path(res.stdout.strip())
    if not common_dir.is_absolute():
        common_dir = (repo_root / common_dir).resolve()
    exclude_file = common_dir / "info" / "exclude"
    try:
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
        missing = [e for e in LOCAL_EXCLUDE_ENTRIES if e not in existing]
        if missing:
            suffix = "\n" if existing and not existing.endswith("\n") else ""
            block = suffix + "# android-agentic-sdlc local watcher state\n" + "\n".join(missing) + "\n"
            with open(exclude_file, "a", encoding="utf-8") as fh:
                fh.write(block)
    except OSError:
        pass


def _default_state() -> dict:
    return {
        "version": 1,
        "claims": {},
        "jira_seen": {},
        "mr_comments_seen": {},
        "tracked_mrs": {},
        "overnight_digest_notified_date": "",
    }


class WatcherStateStore:
    """Process-safe JSON state store backed by `fcntl.flock`."""

    def __init__(self, repo_root: Path | None = None, state_path: Path | None = None) -> None:
        self.repo_root = find_repo_root(repo_root)
        self.state_path = (
            Path(state_path).resolve()
            if state_path
            else self.repo_root / ".agents" / "watcher-state.json"
        )
        self.lock_path = self.state_path.with_suffix(".lock")
        ensure_local_git_excludes(self.repo_root)

    def _read_unlocked(self) -> dict:
        if not self.state_path.is_file():
            return _default_state()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return _default_state()
            base = _default_state()
            base.update(data)
            return base
        except (OSError, json.JSONDecodeError):
            return _default_state()

    def _write_unlocked(self, data: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_suffix(f".tmp.{os.getpid()}")
        tmp_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp_path, self.state_path)

    @contextmanager
    def transaction(self, write: bool = True) -> Iterator[dict]:
        """Acquire exclusive lock across read-modify-write."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._read_unlocked()
            yield data
            if write:
                self._write_unlocked(data)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def snapshot(self) -> dict:
        with self.transaction(write=False) as data:
            return json.loads(json.dumps(data))

    def try_claim(
        self,
        item_key: str,
        owner: str,
        *,
        ttl_seconds: int = 1800,
        pid: int | None = None,
        now: float | None = None,
    ) -> bool:
        """Acquire a multi-session lease on `item_key` (`jira:APP-1` or `mr:42:disc-9`)."""
        cur_ts = now if now is not None else time.time()
        cur_pid = pid if pid is not None else os.getpid()
        with self.transaction(write=True) as data:
            claims = data.setdefault("claims", {})
            existing = claims.get(item_key)
            if isinstance(existing, dict):
                exp = float(existing.get("expires_at") or 0)
                ex_pid = int(existing.get("pid") or 0)
                same_owner = existing.get("owner") == owner and ex_pid == cur_pid
                if not same_owner and cur_ts < exp and _is_pid_alive(ex_pid):
                    return False
            claims[item_key] = {
                "owner": owner,
                "pid": cur_pid,
                "leased_at": cur_ts,
                "expires_at": cur_ts + max(10, ttl_seconds),
            }
            return True

    def release_claim(self, item_key: str, owner: str | None = None) -> None:
        with self.transaction(write=True) as data:
            claims = data.get("claims") or {}
            existing = claims.get(item_key)
            if not existing:
                return
            if owner is None or existing.get("owner") == owner:
                claims.pop(item_key, None)

    def should_process_jira(self, ticket: str, updated: str, *, max_attempts: int = 2) -> bool:
        """Check dedupe and per-revision retry circuit breaker for a Jira issue."""
        key = ticket.strip().upper()
        with self.transaction(write=False) as data:
            entry = (data.get("jira_seen") or {}).get(key)
            if not isinstance(entry, dict):
                return True
            prev_updated = str(entry.get("updated") or "")
            status = str(entry.get("status") or "")
            attempts = int(entry.get("attempts") or 0)
            if prev_updated != str(updated or ""):
                return True
            if status in ("triaged", "draft_mr", "reassigned", "reassigned_draft", "skipped_manual"):
                return False
            return attempts < max(1, max_attempts)

    def record_jira_result(
        self,
        ticket: str,
        updated: str,
        status: str,
        *,
        mode: str = "",
        mr_url: str = "",
        detail_path: str = "",
        increment_attempt: bool = True,
    ) -> None:
        key = ticket.strip().upper()
        with self.transaction(write=True) as data:
            seen = data.setdefault("jira_seen", {})
            prev = seen.get(key) if isinstance(seen.get(key), dict) else {}
            same_rev = str(prev.get("updated") or "") == str(updated or "")
            prev_attempts = int(prev.get("attempts") or 0) if same_rev else 0
            seen[key] = {
                "updated": str(updated or ""),
                "status": status,
                "attempts": prev_attempts + (1 if increment_attempt else 0),
                "mode": mode or prev.get("mode", ""),
                "mr_url": mr_url or prev.get("mr_url", ""),
                "detail_path": detail_path or prev.get("detail_path", ""),
                "recorded_at": time.time(),
            }

    def should_process_mr_comment(
        self,
        comment_uid: str,
        *,
        note_updated: str = "",
        max_attempts: int = 2,
    ) -> bool:
        """Check dedupe and circuit breaker for an MR discussion's latest note."""
        with self.transaction(write=False) as data:
            entry = (data.get("mr_comments_seen") or {}).get(comment_uid)
            if not isinstance(entry, dict):
                return True
            prev_updated = str(entry.get("note_updated") or "")
            if note_updated and prev_updated and prev_updated != note_updated:
                return True
            status = str(entry.get("status") or "")
            attempts = int(entry.get("attempts") or 0)
            if status in ("fixed", "replied", "replied_draft", "triaged", "ignored"):
                return False
            return attempts < max(1, max_attempts)

    def record_mr_comment_result(
        self,
        comment_uid: str,
        *,
        mr_id: str,
        discussion_id: str,
        severity: str,
        status: str,
        note_updated: str = "",
        commit: str = "",
        increment_attempt: bool = True,
    ) -> None:
        with self.transaction(write=True) as data:
            seen = data.setdefault("mr_comments_seen", {})
            prev = seen.get(comment_uid) if isinstance(seen.get(comment_uid), dict) else {}
            prev_attempts = int(prev.get("attempts") or 0)
            seen[comment_uid] = {
                "mr_id": str(mr_id),
                "discussion_id": str(discussion_id),
                "severity": severity,
                "status": status,
                "note_updated": note_updated or prev.get("note_updated", ""),
                "commit": commit or prev.get("commit", ""),
                "attempts": prev_attempts + (1 if increment_attempt else 0),
                "recorded_at": time.time(),
            }

    def register_tracked_mr(
        self,
        mr_id: str,
        *,
        ticket: str,
        branch: str,
        url: str = "",
        draft: bool = True,
    ) -> None:
        with self.transaction(write=True) as data:
            tracked = data.setdefault("tracked_mrs", {})
            tracked[str(mr_id)] = {
                "ticket": ticket.strip().upper() if ticket else "",
                "branch": branch,
                "url": url,
                "draft": draft,
                "registered_at": time.time(),
            }

    def mark_digest_notified(self, date_str: str) -> None:
        with self.transaction(write=True) as data:
            data["overnight_digest_notified_date"] = date_str

    def was_digest_notified(self, date_str: str) -> bool:
        with self.transaction(write=False) as data:
            return data.get("overnight_digest_notified_date") == date_str


def is_active_in_workspace(repo_root: Path, ticket: str, branch: str = "") -> tuple[bool, str]:
    """Detect if the user is actively editing `ticket` or `branch` in the root workspace."""
    root = find_repo_root(repo_root)
    t_upper = ticket.strip().upper()

    if t_upper:
        root_plan_dir = root / "plans" / t_upper
        for fname in ("flow-bug.md", "flow-task.md"):
            if (root_plan_dir / fname).is_file():
                return True, f"Active state file exists in root workspace: plans/{t_upper}/{fname}"

    res = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        cur_wt_path: Path | None = None
        for line in res.stdout.splitlines():
            if line.startswith("worktree "):
                cur_wt_path = Path(line.split(" ", 1)[1].strip()).resolve()
            elif line.startswith("branch ") and cur_wt_path == root:
                ref = line.split(" ", 1)[1].strip()
                short_branch = ref.removeprefix("refs/heads/")
                if branch and short_branch == branch:
                    return True, f"Branch '{branch}' is currently checked out in main workspace"
                if t_upper and t_upper in short_branch.upper():
                    return True, f"Ticket branch '{short_branch}' is checked out in main workspace"
    return False, ""
