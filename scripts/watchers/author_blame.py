#!/usr/bin/env python3
"""2-Stage 0-Token Git Blame & Commit Ownership Analyzer for Jira defect triage.

Stage 1: Extract suspected source files & line numbers from raw Jira stacktraces / descriptions.
Stage 2: Run `git blame --line-porcelain` (scoped to suspected line ranges) + `git log` to compute
         recency-weighted ownership, suspect regression commit, and REASSIGN_CANDIDATE vs FIX_MYSELF.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from watchers.config import detect_my_identities, find_repo_root, load_config
else:
    from .config import detect_my_identities, find_repo_root, load_config

STACK_FRAME_RE = re.compile(
    r"(?:at\s+([a-zA-Z0-9_.$]+)\.)?[A-Za-z0-9_$<>]+\((?P<file>[A-Za-z0-9_.-]+\.(?:kt|java|xml)):(?P<line>\d+)\)"
)
PATH_HINT_RE = re.compile(
    r"(?P<path>(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:kt|java|xml|kts))(?::(?P<start>\d+)(?:-(?P<end>\d+))?)?"
)


def _list_repo_files(repo_root: Path) -> list[str]:
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def _resolve_file_in_repo(
    candidate: str,
    repo_files: list[str],
    package_hint: str = "",
) -> str | None:
    cand_norm = candidate.strip().lstrip("./")
    if cand_norm in repo_files:
        return cand_norm

    basename = Path(cand_norm).name
    matches = [f for f in repo_files if f.endswith(f"/{cand_norm}") or Path(f).name == basename]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]

    if package_hint:
        pkg_parts = package_hint.split(".")
        if pkg_parts and pkg_parts[-1][:1].isupper():
            pkg_parts = pkg_parts[:-1]
        pkg_path = "/".join(pkg_parts)
        if pkg_path:
            pkg_matches = [f for f in matches if pkg_path in f]
            if pkg_matches:
                return pkg_matches[0]
    return matches[0]


def extract_file_hints_from_text(
    text: str,
    repo_root: Path | None = None,
    *,
    context_lines: int = 5,
    max_targets: int = 6,
) -> list[str]:
    """Extract repo-resolved `path:start-end` targets from stacktraces or ticket descriptions."""
    if not text:
        return []
    root = find_repo_root(repo_root) if repo_root else None
    repo_files = _list_repo_files(root) if root else []

    seen: list[str] = []

    def add_target(path_str: str, start: int | None = None, end: int | None = None) -> None:
        if len(seen) >= max_targets:
            return
        if start is not None and end is None:
            lo = max(1, start - context_lines)
            hi = start + context_lines
            spec = f"{path_str}:{lo}-{hi}"
        elif start is not None and end is not None:
            spec = f"{path_str}:{max(1, min(start, end))}-{max(start, end)}"
        else:
            spec = path_str
        if spec not in seen:
            seen.append(spec)

    for m in STACK_FRAME_RE.finditer(text):
        pkg_cls = m.group(1) or ""
        fname = m.group("file")
        line_no = int(m.group("line"))
        resolved = _resolve_file_in_repo(fname, repo_files, pkg_cls) if repo_files else fname
        if resolved:
            add_target(resolved, line_no, None)

    for m in PATH_HINT_RE.finditer(text):
        raw_path = m.group("path")
        start_s, end_s = m.group("start"), m.group("end")
        resolved = _resolve_file_in_repo(raw_path, repo_files) if repo_files else raw_path
        if not resolved:
            continue
        if start_s is None and any(s.startswith(f"{resolved}:") for s in seen):
            continue
        start_i = int(start_s) if start_s else None
        end_i = int(end_s) if end_s else None
        add_target(resolved, start_i, end_i)

    return seen


def parse_target_spec(spec: str, context_lines: int = 5) -> tuple[str, int | None, int | None]:
    """Parse `path/to/File.kt`, `path/to/File.kt:42`, or `path/to/File.kt:40-55`."""
    m = re.match(r"^(?P<path>.+?)(?::(?P<start>\d+)(?:-(?P<end>\d+))?)?$", spec.strip())
    if not m:
        return spec.strip(), None, None
    path_str = m.group("path").strip()
    s_raw, e_raw = m.group("start"), m.group("end")
    if not s_raw:
        return path_str, None, None
    s_val = max(1, int(s_raw))
    if not e_raw:
        return path_str, max(1, s_val - context_lines), s_val + context_lines
    e_val = max(s_val, int(e_raw))
    return path_str, s_val, e_val


def _recency_weight(age_days: float) -> float:
    if age_days <= 14:
        return 3.0
    if age_days <= 30:
        return 2.0
    if age_days <= 180:
        return 1.2
    return 1.0


def _matches_identity(author_name: str, author_email: str, identities: set[str]) -> bool:
    if not identities:
        return False
    candidates = set()
    for val in (author_name, author_email):
        norm = (val or "").strip().lower()
        if norm:
            candidates.add(norm)
            if "@" in norm:
                candidates.add(norm.split("@", 1)[0])
    return bool(candidates & identities)


def _count_file_lines(file_path: Path) -> int:
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def analyze_ownership(
    targets: list[str],
    repo_root: Path,
    my_identities: set[str] | None = None,
    *,
    now_ts: float | None = None,
) -> dict:
    """Run git blame & git log across targets to determine primary author & confidence."""
    root = find_repo_root(repo_root)
    identities = (
        {x.strip().lower() for x in my_identities if x.strip()}
        if my_identities is not None
        else detect_my_identities(root, load_config(root))
    )
    cur_ts = now_ts if now_ts is not None else time.time()

    author_stats: dict[str, dict] = {}
    commit_meta: dict[str, dict] = {}
    analyzed_targets: list[str] = []
    total_lines = 0
    total_weight = 0.0

    for raw_spec in targets:
        rel_path, start_line, end_line = parse_target_spec(raw_spec)
        abs_path = (root / rel_path).resolve()
        if not abs_path.is_file():
            continue
        max_line = _count_file_lines(abs_path)
        if max_line <= 0:
            continue

        cmd = ["git", "blame", "--line-porcelain"]
        if start_line is not None and end_line is not None:
            lo = min(start_line, max_line)
            hi = min(max(lo, end_line), max_line)
            cmd.extend(["-L", f"{lo},{hi}"])
            analyzed_targets.append(f"{rel_path}:{lo}-{hi}")
        else:
            analyzed_targets.append(rel_path)
        cmd.extend(["--", rel_path])

        res = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
        if res.returncode != 0:
            continue

        cur_sha = ""
        for line in res.stdout.splitlines():
            if re.match(r"^[0-9a-f]{40}\s+\d+\s+\d+", line):
                cur_sha = line.split()[0]
                commit_meta.setdefault(cur_sha, {"sha": cur_sha, "file": rel_path})
            elif line.startswith("author ") and cur_sha:
                commit_meta[cur_sha]["author"] = line[len("author ") :].strip()
            elif line.startswith("author-mail ") and cur_sha:
                mail = line[len("author-mail ") :].strip().strip("<>")
                commit_meta[cur_sha]["email"] = mail
            elif line.startswith("author-time ") and cur_sha:
                try:
                    commit_meta[cur_sha]["timestamp"] = int(line[len("author-time ") :].strip())
                except ValueError:
                    commit_meta[cur_sha]["timestamp"] = int(cur_ts)
            elif line.startswith("summary ") and cur_sha:
                commit_meta[cur_sha]["subject"] = line[len("summary ") :].strip()
            elif line.startswith("\t") and cur_sha:
                if cur_sha.startswith("00000000"):
                    continue
                meta = commit_meta.get(cur_sha, {})
                email = (meta.get("email") or "").lower()
                name = meta.get("author") or email or "unknown"
                author_key = email or name.lower()
                ts = float(meta.get("timestamp") or cur_ts)
                age_days = max(0.0, (cur_ts - ts) / 86400.0)
                weight = _recency_weight(age_days)

                st = author_stats.setdefault(
                    author_key,
                    {
                        "name": name,
                        "email": email,
                        "lines": 0,
                        "weighted_score": 0.0,
                        "latest_ts": 0.0,
                        "latest_commit": None,
                    },
                )
                st["lines"] += 1
                st["weighted_score"] += weight
                if ts >= st["latest_ts"]:
                    st["latest_ts"] = ts
                    st["latest_commit"] = {
                        "sha": cur_sha,
                        "short_sha": cur_sha[:8],
                        "author": name,
                        "email": email,
                        "date": dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d"),
                        "age_days": round(age_days, 1),
                        "subject": meta.get("subject", ""),
                        "file": rel_path,
                    }
                total_lines += 1
                total_weight += weight

    if not author_stats or total_lines == 0:
        return {
            "analyzed_targets": analyzed_targets,
            "total_blamed_lines": 0,
            "primary_author_name": "",
            "primary_author_email": "",
            "is_current_user": False,
            "line_share": 0.0,
            "weighted_share": 0.0,
            "confidence": "LOW",
            "recommendation": "FIX_MYSELF",
            "suspect_commit": None,
            "authors": [],
        }

    ranked = sorted(
        author_stats.values(),
        key=lambda a: (a["weighted_score"], a["latest_ts"], a["lines"]),
        reverse=True,
    )
    top = ranked[0]
    line_share = top["lines"] / total_lines
    weighted_share = top["weighted_score"] / total_weight if total_weight > 0 else 0.0
    is_me = _matches_identity(top["name"], top["email"], identities)
    latest_age = (
        float(top["latest_commit"]["age_days"])
        if isinstance(top.get("latest_commit"), dict)
        else 9999.0
    )

    if is_me:
        confidence = "HIGH" if weighted_share >= 0.6 else "MEDIUM"
        recommendation = "FIX_MYSELF"
    elif total_lines >= 3 and (
        weighted_share >= 0.70 or (weighted_share >= 0.60 and latest_age <= 30.0)
    ):
        confidence = "HIGH"
        recommendation = "REASSIGN_CANDIDATE"
    elif weighted_share >= 0.50:
        confidence = "MEDIUM"
        recommendation = "NEEDS_REVIEW"
    else:
        confidence = "LOW"
        recommendation = "FIX_MYSELF"

    authors_summary = [
        {
            "name": a["name"],
            "email": a["email"],
            "lines": a["lines"],
            "line_share": round(a["lines"] / total_lines, 3),
            "weighted_share": round(a["weighted_score"] / total_weight, 3) if total_weight else 0.0,
            "is_current_user": _matches_identity(a["name"], a["email"], identities),
            "latest_commit": a["latest_commit"],
        }
        for a in ranked[:5]
    ]

    return {
        "analyzed_targets": analyzed_targets,
        "total_blamed_lines": total_lines,
        "primary_author_name": top["name"],
        "primary_author_email": top["email"],
        "is_current_user": is_me,
        "line_share": round(line_share, 3),
        "weighted_share": round(weighted_share, 3),
        "confidence": confidence,
        "recommendation": recommendation,
        "suspect_commit": top["latest_commit"],
        "authors": authors_summary,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="2-Stage Git Blame & Commit Ownership Analyzer for Jira triage"
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="File specs like path/to/File.kt, path/to/File.kt:120, or path/to/File.kt:110-140",
    )
    parser.add_argument("--from-text", help="Extract file/line hints from a ticket text/stacktrace file")
    parser.add_argument("--repo", help="Repository path (defaults to current git root)")
    parser.add_argument("--me", action="append", default=[], help="Additional identity email/alias for current user")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    args = parser.parse_args()

    repo_root = find_repo_root(Path(args.repo) if args.repo else None)
    cfg = load_config(repo_root)
    identities = detect_my_identities(repo_root, cfg) | {m.strip().lower() for m in args.me if m.strip()}

    targets = list(args.targets or [])
    if args.from_text:
        txt = Path(args.from_text).read_text(encoding="utf-8", errors="replace")
        targets.extend(extract_file_hints_from_text(txt, repo_root))

    report = analyze_ownership(targets, repo_root, identities)
    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"Targets:        {', '.join(report['analyzed_targets']) or '(none)'}")
    print(f"Primary Author: {report['primary_author_name']} <{report['primary_author_email']}>")
    print(f"Is Current Dev: {report['is_current_user']}")
    print(f"Ownership:      {report['weighted_share'] * 100:.1f}% weighted ({report['line_share'] * 100:.1f}% lines)")
    print(f"Confidence:     {report['confidence']}")
    print(f"Recommendation: {report['recommendation']}")
    if report["suspect_commit"]:
        sc = report["suspect_commit"]
        print(f"Latest Commit:  {sc['short_sha']} ({sc['date']}) — {sc['subject']}")


if __name__ == "__main__":
    main()
