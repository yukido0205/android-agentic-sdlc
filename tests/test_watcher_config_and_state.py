import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from watchers.config import ScheduleConfig, WatcherConfig, load_config, resolve_mode
from watchers.state import WatcherStateStore, is_active_in_workspace


class WatcherConfigAndStateTests(unittest.TestCase):
    def test_resolve_mode_work_hours_after_hours_and_weekends(self):
        cfg = WatcherConfig(repo_root=REPO_ROOT)
        # Tuesday 10:15 -> work-hours
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 29, 10, 15), cfg), "work-hours")
        # Tuesday 08:29 -> after-hours
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 29, 8, 29), cfg), "after-hours")
        # Tuesday 18:00 (end exclusive) -> after-hours
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 29, 18, 0), cfg), "after-hours")
        # Saturday 11:00 -> after-hours
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 26, 11, 0), cfg), "after-hours")
        # Explicit override wins
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 26, 11, 0), cfg, override="work-hours"), "work-hours")

    def test_resolve_mode_supports_overnight_shift_window(self):
        cfg = WatcherConfig(
            repo_root=REPO_ROOT,
            schedule=ScheduleConfig(work_hours="22:00-06:00", work_days=("tue", "wed")),
        )
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 29, 23, 30), cfg), "work-hours")
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 30, 5, 15), cfg), "work-hours")
        self.assertEqual(resolve_mode(dt.datetime(2026, 12, 29, 14, 0), cfg), "after-hours")

    def test_load_config_reads_custom_json_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "watcher-config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "schedule": {"work_hours": "09:00-17:30", "poll_interval_seconds": 90},
                        "after_hours": {"max_concurrent_runs": 3, "allow_jira_reassign": True},
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_config(Path(tmp), explicit_path=cfg_file)
            self.assertEqual(cfg.schedule.work_hours, "09:00-17:30")
            self.assertEqual(cfg.schedule.poll_interval_seconds, 90)
            self.assertEqual(cfg.after_hours.max_concurrent_runs, 3)
            self.assertTrue(cfg.after_hours.allow_jira_reassign)

    def test_state_store_dedupe_circuit_breaker_and_claim_leases(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
            store = WatcherStateStore(tmp_path)

            # Verify .git/info/exclude got populated without touching .gitignore
            exclude_text = (tmp_path / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertIn("plans/_overnight/", exclude_text)
            self.assertFalse((tmp_path / ".gitignore").exists())

            # Jira retry circuit breaker
            self.assertTrue(store.should_process_jira("APP-101", "2026-12-29T10:00:00Z", max_attempts=2))
            store.record_jira_result("APP-101", "2026-12-29T10:00:00Z", "failed")
            self.assertTrue(store.should_process_jira("APP-101", "2026-12-29T10:00:00Z", max_attempts=2))
            store.record_jira_result("APP-101", "2026-12-29T10:00:00Z", "failed")
            # 2 failed attempts reached -> circuit breaker blocks 3rd run on same timestamp
            self.assertFalse(store.should_process_jira("APP-101", "2026-12-29T10:00:00Z", max_attempts=2))
            # Ticket updated in Jira -> resets and allows re-triage
            self.assertTrue(store.should_process_jira("APP-101", "2026-12-29T11:00:00Z", max_attempts=2))
            store.record_jira_result("APP-101", "2026-12-29T11:00:00Z", "draft_mr", mr_url="https://git/mr/1")
            self.assertFalse(store.should_process_jira("APP-101", "2026-12-29T11:00:00Z", max_attempts=2))

            # Multi-session claim lease: active PID blocks second owner
            self.assertTrue(store.try_claim("jira:APP-202", "session-A", ttl_seconds=300, pid=os.getpid(), now=1000.0))
            self.assertFalse(store.try_claim("jira:APP-202", "session-B", ttl_seconds=300, pid=os.getpid(), now=1050.0))
            # Expired TTL allows session-B to steal lease
            self.assertTrue(store.try_claim("jira:APP-202", "session-B", ttl_seconds=300, pid=os.getpid(), now=1400.0))
            # Dead PID allows immediate steal even before TTL
            store.release_claim("jira:APP-202")
            self.assertTrue(store.try_claim("jira:APP-202", "dead-worker", ttl_seconds=300, pid=99999991, now=2000.0))
            self.assertTrue(store.try_claim("jira:APP-202", "live-worker", ttl_seconds=300, pid=os.getpid(), now=2005.0))

    def test_is_active_in_workspace_detects_root_plan_and_checked_out_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", "-b", "bugfix/APP-900-crash"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "dev@test.local"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Dev"], cwd=root, check=True)
            (root / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)

            active_br, reason_br = is_active_in_workspace(root, "APP-900", "bugfix/APP-900-crash")
            self.assertTrue(active_br)
            self.assertIn("checked out in main workspace", reason_br)

            active_other, _ = is_active_in_workspace(root, "APP-901", "bugfix/APP-901")
            self.assertFalse(active_other)

            plan_dir = root / "plans" / "APP-901"
            plan_dir.mkdir(parents=True)
            (plan_dir / "flow-bug.md").write_text("# APP-901 flow bug\n", encoding="utf-8")
            active_plan, reason_plan = is_active_in_workspace(root, "APP-901", "bugfix/APP-901")
            self.assertTrue(active_plan)
            self.assertIn("plans/APP-901/flow-bug.md", reason_plan)


if __name__ == "__main__":
    unittest.main()
