#!/usr/bin/env python3
"""Configuration loader and schedule-aware mode resolver (`work-hours` vs `after-hours`)."""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
import json
import os
from pathlib import Path
import subprocess

WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
VALID_MODES = ("auto", "work-hours", "after-hours")
VALID_DRIVERS = ("auto", "claude", "antigravity", "custom")

DEFAULT_CLAUDE_AFTER_HOURS_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "MultiEdit",
    "Write",
    "Bash",
    "Agent",
    "Task",
    "mcp__maestro__list_devices",
    "mcp__maestro__inspect_screen",
    "mcp__maestro__run",
    "mcp__maestro__cheat_sheet",
)
DEFAULT_CLAUDE_PHASE1_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "Write",
    "Bash",
    "Agent",
    "Task",
)


def find_repo_root(cwd: Path | None = None) -> Path:
    """Resolve the true root git repository even when invoked from inside `.worktrees/<TICKET>`."""
    base = (cwd or Path.cwd()).resolve()
    res = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=base,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        raw = res.stdout.strip()
        if raw and raw != ".git":
            common_path = Path(raw)
            if not common_path.is_absolute():
                common_path = (base / common_path).resolve()
            else:
                common_path = common_path.resolve()
            return common_path.parent
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=base,
        capture_output=True,
        text=True,
    )
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).resolve()
    return base


@dataclass
class ScheduleConfig:
    work_hours: str = "08:30-18:00"
    work_days: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri")
    poll_interval_seconds: int = 180
    auto_spawn_work_hours: bool = False
    caffeinate_macos: bool = True


@dataclass
class JiraConfig:
    base_url_env: str = "JIRA_BASE_URL"
    email_env: str = "JIRA_EMAIL"
    token_env: str = "JIRA_API_TOKEN"
    api_version: str = "auto"  # auto | 2 | 3
    jql: str = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"
    max_results: int = 20
    my_aliases: tuple[str, ...] = ()


@dataclass
class GitHostConfig:
    provider: str = "auto"  # auto | gitlab | github
    gitlab_url_env: str = "GITLAB_BASE_URL"
    gitlab_token_env: str = "GITLAB_TOKEN"
    github_api_url_env: str = "GITHUB_API_URL"
    github_token_env: str = "GITHUB_TOKEN"
    target_branch: str = "develop"
    protected_branches: tuple[str, ...] = ("main", "master", "develop", "release/*")
    ignore_bots: tuple[str, ...] = (
        "gitlab-bot",
        "dependabot",
        "dependabot[bot]",
        "renovate",
        "renovate[bot]",
        "github-actions[bot]",
    )


@dataclass
class AfterHoursConfig:
    session_driver: str = "auto"  # auto | claude | antigravity | custom
    agent_cmd: str = "claude -p {prompt}"
    claude_allowed_tools: tuple[str, ...] = DEFAULT_CLAUDE_AFTER_HOURS_TOOLS
    claude_phase1_allowed_tools: tuple[str, ...] = DEFAULT_CLAUDE_PHASE1_TOOLS
    antigravity_model: str = "pro"
    max_concurrent_runs: int = 2
    run_timeout_seconds: int = 1500
    max_attempts_per_item: int = 2
    auto_create_draft_mr: bool = True
    allow_jira_reassign: bool = False
    allow_auto_reply_info: bool = False


@dataclass
class WatcherConfig:
    repo_root: Path
    config_path: Path | None = None
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    jira: JiraConfig = field(default_factory=JiraConfig)
    git_host: GitHostConfig = field(default_factory=GitHostConfig)
    after_hours: AfterHoursConfig = field(default_factory=AfterHoursConfig)


def _discover_config_path(repo_root: Path, explicit_path: Path | None = None) -> Path | None:
    if explicit_path:
        p = Path(explicit_path).expanduser().resolve()
        return p if p.is_file() else None
    env_path = os.environ.get("ANDROID_SDLC_WATCHER_CONFIG", "").strip()
    if env_path:
        p = Path(env_path).expanduser().resolve()
        if p.is_file():
            return p
    candidates = (
        repo_root / ".agents" / "watcher-config.json",
        repo_root / ".claude" / "watcher-config.json",
        Path.home() / ".gemini" / "config" / "watcher-config.json",
        Path.home() / ".claude" / "watcher-config.json",
    )
    return next((c for c in candidates if c.is_file()), None)


def load_config(repo_root: Path | None = None, explicit_path: Path | None = None) -> WatcherConfig:
    """Load watcher configuration with safe defaults when no config file is present."""
    root = find_repo_root(repo_root)
    cfg_path = _discover_config_path(root, explicit_path)
    raw: dict = {}
    if cfg_path:
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = {}

    sched_raw = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    jira_raw = raw.get("jira") if isinstance(raw.get("jira"), dict) else {}
    git_raw = raw.get("git_host") if isinstance(raw.get("git_host"), dict) else {}
    ah_raw = raw.get("after_hours") if isinstance(raw.get("after_hours"), dict) else {}

    work_days_raw = sched_raw.get("work_days", ScheduleConfig.work_days)
    work_days = tuple(str(d).strip().lower()[:3] for d in work_days_raw if str(d).strip())

    schedule = ScheduleConfig(
        work_hours=str(sched_raw.get("work_hours", ScheduleConfig.work_hours)).strip(),
        work_days=work_days or ScheduleConfig.work_days,
        poll_interval_seconds=max(10, int(sched_raw.get("poll_interval_seconds", ScheduleConfig.poll_interval_seconds))),
        auto_spawn_work_hours=bool(sched_raw.get("auto_spawn_work_hours", ScheduleConfig.auto_spawn_work_hours)),
        caffeinate_macos=bool(sched_raw.get("caffeinate_macos", ScheduleConfig.caffeinate_macos)),
    )
    jira = JiraConfig(
        base_url_env=str(jira_raw.get("base_url_env", JiraConfig.base_url_env)),
        email_env=str(jira_raw.get("email_env", JiraConfig.email_env)),
        token_env=str(jira_raw.get("token_env", JiraConfig.token_env)),
        api_version=str(jira_raw.get("api_version", JiraConfig.api_version)).lower(),
        jql=str(jira_raw.get("jql", JiraConfig.jql)),
        max_results=max(1, int(jira_raw.get("max_results", JiraConfig.max_results))),
        my_aliases=tuple(str(x).strip() for x in jira_raw.get("my_aliases", ()) if str(x).strip()),
    )
    git_host = GitHostConfig(
        provider=str(git_raw.get("provider", GitHostConfig.provider)).lower(),
        gitlab_url_env=str(git_raw.get("gitlab_url_env", GitHostConfig.gitlab_url_env)),
        gitlab_token_env=str(git_raw.get("gitlab_token_env", GitHostConfig.gitlab_token_env)),
        github_api_url_env=str(git_raw.get("github_api_url_env", GitHostConfig.github_api_url_env)),
        github_token_env=str(git_raw.get("github_token_env", GitHostConfig.github_token_env)),
        target_branch=str(git_raw.get("target_branch", GitHostConfig.target_branch)),
        protected_branches=tuple(
            str(b).strip()
            for b in git_raw.get("protected_branches", GitHostConfig.protected_branches)
            if str(b).strip()
        ),
        ignore_bots=tuple(
            str(b).strip()
            for b in git_raw.get("ignore_bots", GitHostConfig.ignore_bots)
            if str(b).strip()
        ),
    )
    driver_val = str(ah_raw.get("session_driver", AfterHoursConfig.session_driver)).strip().lower()
    if driver_val not in VALID_DRIVERS:
        driver_val = "auto"
    ah_tools_raw = ah_raw.get("claude_allowed_tools", DEFAULT_CLAUDE_AFTER_HOURS_TOOLS)
    p1_tools_raw = ah_raw.get("claude_phase1_allowed_tools", DEFAULT_CLAUDE_PHASE1_TOOLS)

    after_hours = AfterHoursConfig(
        session_driver=driver_val,
        agent_cmd=str(ah_raw.get("agent_cmd", AfterHoursConfig.agent_cmd)),
        claude_allowed_tools=tuple(str(t).strip() for t in ah_tools_raw if str(t).strip()) or DEFAULT_CLAUDE_AFTER_HOURS_TOOLS,
        claude_phase1_allowed_tools=tuple(str(t).strip() for t in p1_tools_raw if str(t).strip()) or DEFAULT_CLAUDE_PHASE1_TOOLS,
        antigravity_model=str(ah_raw.get("antigravity_model", AfterHoursConfig.antigravity_model)).strip(),
        max_concurrent_runs=max(1, min(6, int(ah_raw.get("max_concurrent_runs", AfterHoursConfig.max_concurrent_runs)))),
        run_timeout_seconds=max(60, int(ah_raw.get("run_timeout_seconds", AfterHoursConfig.run_timeout_seconds))),
        max_attempts_per_item=max(1, int(ah_raw.get("max_attempts_per_item", AfterHoursConfig.max_attempts_per_item))),
        auto_create_draft_mr=bool(ah_raw.get("auto_create_draft_mr", AfterHoursConfig.auto_create_draft_mr)),
        allow_jira_reassign=bool(ah_raw.get("allow_jira_reassign", AfterHoursConfig.allow_jira_reassign)),
        allow_auto_reply_info=bool(ah_raw.get("allow_auto_reply_info", AfterHoursConfig.allow_auto_reply_info)),
    )
    return WatcherConfig(
        repo_root=root,
        config_path=cfg_path,
        schedule=schedule,
        jira=jira,
        git_host=git_host,
        after_hours=after_hours,
    )


def _parse_hhmm(value: str) -> int:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time '{value}'")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Out-of-range HH:MM time '{value}'")
    return h * 60 + m


def parse_work_hours_window(window: str) -> tuple[int, int]:
    """Parse 'HH:MM-HH:MM' into (start_minutes, end_minutes) from midnight."""
    if "-" not in window:
        raise ValueError(f"Invalid work_hours range '{window}', expected 'HH:MM-HH:MM'")
    left, right = window.split("-", 1)
    return _parse_hhmm(left), _parse_hhmm(right)


def resolve_mode(
    now: dt.datetime | None = None,
    cfg: WatcherConfig | None = None,
    override: str = "auto",
) -> str:
    """Resolve current operating mode: 'work-hours' or 'after-hours'."""
    norm_override = (override or "auto").strip().lower()
    if norm_override not in VALID_MODES:
        raise ValueError(f"Invalid mode override '{override}'; expected one of {VALID_MODES}")
    if norm_override != "auto":
        return norm_override

    env_mode = os.environ.get("ANDROID_SDLC_WATCHER_MODE", "").strip().lower()
    if env_mode in ("work-hours", "after-hours"):
        return env_mode

    sched = cfg.schedule if cfg else ScheduleConfig()
    ts = now or dt.datetime.now()
    day_abbr = WEEKDAY_NAMES[ts.weekday()]
    if day_abbr not in sched.work_days:
        return "after-hours"

    start_min, end_min = parse_work_hours_window(sched.work_hours)
    cur_min = ts.hour * 60 + ts.minute
    if start_min <= end_min:
        in_window = start_min <= cur_min < end_min
    else:
        # Supports wrap-around shift windows such as 22:00-06:00
        in_window = cur_min >= start_min or cur_min < end_min
    return "work-hours" if in_window else "after-hours"


def detect_my_identities(repo_root: Path, cfg: WatcherConfig | None = None) -> set[str]:
    """Collect current developer identities (git email, git name, Jira email, configured aliases)."""
    identities: set[str] = set()
    for git_key in ("user.email", "user.name"):
        res = subprocess.run(
            ["git", "config", "--get", git_key],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            val = res.stdout.strip().lower()
            identities.add(val)
            if "@" in val:
                identities.add(val.split("@", 1)[0])

    jira_cfg = cfg.jira if cfg else JiraConfig()
    jira_email = os.environ.get(jira_cfg.email_env, "").strip().lower()
    if jira_email:
        identities.add(jira_email)
        if "@" in jira_email:
            identities.add(jira_email.split("@", 1)[0])

    for alias in jira_cfg.my_aliases:
        norm = alias.strip().lower()
        if norm:
            identities.add(norm)
            if "@" in norm:
                identities.add(norm.split("@", 1)[0])
    return identities
