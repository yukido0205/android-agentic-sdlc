import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from watchers.config import WatcherConfig
from watchers.digest import find_latest_digest_index, write_jira_digest_entry, write_mr_digest_entry
from watchers.dispatcher import parse_claude_cli_output, resolve_session_driver, spawn_agent_session
from watchers.providers import GitHubClient, GitLabClient, JiraClient, parse_git_remote
from watchers.state import WatcherStateStore


def _load_watch_daemon():
    spec = importlib.util.spec_from_file_location("watch_daemon_test_mod", REPO_ROOT / "scripts" / "watch-daemon.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WatcherProvidersDigestAndDaemonTests(unittest.TestCase):
    def test_parse_git_remote_gitlab_subgroups_and_github(self):
        gl = parse_git_remote("git@gitlab.corp.example:mobile/android/super-app.git")
        self.assertEqual(gl["provider"], "gitlab")
        self.assertEqual(gl["host"], "gitlab.corp.example")
        self.assertEqual(gl["project_path"], "mobile/android/super-app")

        gh = parse_git_remote("https://github.com/yukido0205/android-agentic-sdlc.git")
        self.assertEqual(gh["provider"], "github")
        self.assertEqual(gh["owner"], "yukido0205")
        self.assertEqual(gh["repo"], "android-agentic-sdlc")

    def test_jira_cloud_adf_parsing_and_write_payloads(self):
        calls = []

        def fake_http(method, url, *, headers=None, payload=None, timeout=20):
            calls.append((method, url, headers, payload))
            if method == "GET":
                return {
                    "issues": [
                        {
                            "key": "APP-8092",
                            "fields": {
                                "summary": "Crash on zero quantity checkout",
                                "description": {
                                    "type": "doc",
                                    "version": 1,
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [{"type": "text", "text": "NPE at CheckoutViewModel.kt:88"}],
                                        }
                                    ],
                                },
                                "issuetype": {"name": "Bug"},
                                "status": {"name": "In Progress"},
                                "updated": "2026-12-29T12:00:00.000+0700",
                            },
                        }
                    ]
                }
            return {"id": "100"}

        client = JiraClient(
            "https://team.atlassian.net",
            "secret-token",
            email="dev@team.com",
            http_fn=fake_http,
        )
        self.assertEqual(client.api_version, "3")
        issues = client.fetch_assigned_issues("assignee = currentUser()")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["key"], "APP-8092")
        self.assertEqual(issues[0]["description"], "NPE at CheckoutViewModel.kt:88")

        client.add_comment("APP-8092", "Root cause confirmed.")
        client.reassign_issue("APP-8092", "acc-12345")
        self.assertEqual(calls[-2][3]["body"]["type"], "doc")
        self.assertEqual(calls[-1][3], {"accountId": "acc-12345"})

    def test_gitlab_and_github_clients_enforce_draft_mr_creation(self):
        gl_calls = []

        def fake_gl_http(method, url, *, headers=None, payload=None, timeout=20):
            gl_calls.append((method, url, payload))
            return {"iid": 412, "title": payload["title"], "web_url": "https://gitlab.example/mr/412"}

        gl = GitLabClient("gitlab.example", "mobile/app", token="gl-tok", http_fn=fake_gl_http)
        created_gl = gl.create_mr(
            source_branch="bugfix/app-8092",
            target_branch="develop",
            title="fix(checkout): guard empty cart (APP-8092)",
            description="## Summary",
            draft=True,
        )
        self.assertTrue(created_gl["title"].startswith("Draft: "))
        self.assertEqual(created_gl["mr_id"], "412")

        gh_calls = []

        def fake_gh_http(method, url, *, headers=None, payload=None, timeout=20):
            gh_calls.append((method, url, payload))
            return {"number": 99, "title": payload["title"], "draft": payload["draft"], "html_url": "https://github.com/o/r/pull/99"}

        gh = GitHubClient("github.com", "o", "r", token="gh-tok", http_fn=fake_gh_http)
        created_gh = gh.create_mr(
            source_branch="feat/app-105",
            target_branch="main",
            title="feat(voucher): add filter (APP-105)",
            description="## Summary",
            draft=True,
        )
        self.assertTrue(created_gh["draft"])
        self.assertEqual(gh_calls[-1][2]["draft"], True)

    def test_two_tier_morning_digest_atomic_files_and_idempotent_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)

            j_detail, idx1 = write_jira_digest_entry(
                root,
                ticket="APP-8092",
                summary="Crash on zero quantity",
                outcome="DRAFT_MR",
                root_cause="Missing guard in CheckoutUseCase",
                best_option="Return Sealed Error.EmptyCart before network call",
                alternatives_rejected=["Disable button only in XML (misses deep-link path)"],
                assumptions=["Zero quantity items cannot be checked out"],
                verification="Unit: 6 pass | ktlint: PASS | Reviewer: APPROVE | E2E: PASS",
                mr_url="https://gitlab.example/mr/412",
                date_str="2026-12-29",
            )
            m_detail, idx2 = write_mr_digest_entry(
                root,
                mr_id="412",
                title="Draft: fix(checkout): guard empty cart",
                branch="bugfix/app-8092",
                mr_url="https://gitlab.example/mr/412",
                outcome="FIXED",
                verification="Unit: 7 pass",
                comments_triaged=[
                    {
                        "discussion_id": "disc-1",
                        "severity": "BLOCK",
                        "author": "lead",
                        "file_path": "CheckoutUseCase.kt",
                        "line": 24,
                        "body": "Handle negative quantity too",
                        "claim_verdict": "VALID",
                        "resolution": "Fixed in a1b2c3d",
                        "draft_reply": "Good catch — changed `== 0` to `<= 0` in a1b2c3d + added test.",
                    }
                ],
                date_str="2026-12-29",
            )
            # Re-writing APP-8092 must update in place without duplicating rows in INDEX.md
            write_jira_digest_entry(
                root,
                ticket="APP-8092",
                summary="Crash on zero quantity",
                outcome="DRAFT_MR",
                verification="Unit: 7 pass | E2E: PASS",
                mr_url="https://gitlab.example/mr/412",
                date_str="2026-12-29",
            )

            self.assertTrue(j_detail.is_file())
            self.assertTrue(m_detail.is_file())
            self.assertEqual(idx1, idx2)
            idx_text = idx2.read_text(encoding="utf-8")
            self.assertEqual(idx_text.count("`APP-8092`"), 2)  # 1 in summary table + 1 in checklist
            self.assertIn("[jira-APP-8092.md](./jira-APP-8092.md)", idx_text)
            self.assertIn("[mr-412.md](./mr-412.md)", idx_text)
            self.assertEqual(find_latest_digest_index(root), idx2)

    def test_watch_daemon_wait_for_event_wakes_in_work_hours_and_pools_after_hours(self):
        daemon = _load_watch_daemon()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", "-b", "develop"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "me@team.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Me"], cwd=root, check=True)
            (root / "README.md").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)

            cfg = WatcherConfig(repo_root=root)
            store = WatcherStateStore(root)

            class StubJira:
                def fetch_assigned_issues(self, jql, max_results=20):
                    return [
                        {
                            "key": "APP-500",
                            "summary": "Add date filter to history",
                            "description": "Standalone sprint task",
                            "issue_type": "Task",
                            "updated": "2026-12-29T20:00:00Z",
                            "url": "https://jira/browse/APP-500",
                        }
                    ]

            class StubMR:
                def get_current_user(self):
                    return "me"

                def list_my_open_mrs(self):
                    return []

            # 1. Work-hours with wait_for_event=True -> wakes Coordinator session immediately!
            should_wake, payload = daemon.run_unified_cycle(
                cfg,
                store,
                mode_override="work-hours",
                wait_for_event=True,
                jira_client=StubJira(),
                mr_client=StubMR(),
            )
            self.assertTrue(should_wake)
            self.assertEqual(payload["event"], "WATCHER_WORK_HOURS_EVENTS")
            self.assertEqual(payload["jira_count"], 1)

            # 2. After-hours with wait_for_event=True -> stays in daemon (should_wake=False), runs worker & writes digest!
            def fake_runner(prompt, _cfg, cwd):
                out = (
                    "Completed autonomous overnight run.\n"
                    "```json\n"
                    '{"status": "draft_mr", "root_cause": "Implemented filter UseCase", '
                    '"best_option": "Pure Kotlin DateRangeFilterUseCase", '
                    '"verification": "Unit: 4 pass | Reviewer: APPROVE", '
                    '"mr_url": "https://gitlab.example/mr/501", '
                    '"morning_action": "Review Draft MR !501"}\n'
                    "```\n"
                )
                return 0, out, ""

            # Copy init_worktree.py into temp repo scripts/ so dispatcher can provision .worktrees/APP-500
            (root / "scripts").mkdir(exist_ok=True)
            (root / "scripts" / "init_worktree.py").write_text(
                (REPO_ROOT / "scripts" / "init_worktree.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            # Point from_ref to local `develop` via target_branch; create fake origin/develop ref
            subprocess.run(["git", "update-ref", "refs/remotes/origin/develop", "HEAD"], cwd=root, check=True)

            should_wake_ah, payload_ah = daemon.run_unified_cycle(
                cfg,
                store,
                mode_override="after-hours",
                wait_for_event=True,
                jira_client=StubJira(),
                mr_client=StubMR(),
                runner_fn=fake_runner,
            )
            self.assertFalse(should_wake_ah)
            self.assertEqual(payload_ah["event"], "AFTER_HOURS_POOL_CYCLE")
            self.assertEqual(payload_ah["processed_count"], 1)
            self.assertEqual(payload_ah["results"][0]["status"], "draft_mr")

            # 3. Next morning entering work-hours -> wakes session once with MORNING_DIGEST_READY!
            should_wake_morning, payload_morning = daemon.run_unified_cycle(
                cfg,
                store,
                mode_override="work-hours",
                wait_for_event=True,
                jira_client=StubJira(),
                mr_client=StubMR(),
            )
            self.assertTrue(should_wake_morning)
            self.assertEqual(payload_morning["event"], "MORNING_DIGEST_READY")
            self.assertIn("`APP-500`", payload_morning["index_markdown"])

    def test_claude_driver_strips_nested_env_passes_allowed_tools_and_captures_session_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp).resolve()
            fake_claude = tmp_dir / "claude"
            fake_claude.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "if os.environ.get('CLAUDECODE') == '1':\n"
                "    sys.stderr.write('Nested CLAUDECODE=1 leaked!')\n"
                "    sys.exit(2)\n"
                "assert '--output-format' in sys.argv and 'json' in sys.argv\n"
                "assert '--allowedTools' in sys.argv\n"
                "tools_arg = sys.argv[sys.argv.index('--allowedTools') + 1]\n"
                "assert 'Edit' in tools_arg and 'Bash' in tools_arg\n"
                "assert os.environ.get('SUITE_RUNNER_ALLOW_HEADLESS') == '1'\n"
                "envelope = {\n"
                "    'type': 'result',\n"
                "    'is_error': False,\n"
                "    'session_id': 'sess-987654321',\n"
                "    'result': 'Done!\\n```json\\n{\"status\": \"draft_mr\", \"mr_url\": \"https://git/mr/77\"}\\n```'\n"
                "}\n"
                "print(json.dumps(envelope))\n",
                encoding="utf-8",
            )
            fake_claude.chmod(0o755)

            cfg = WatcherConfig(repo_root=tmp_dir)
            old_path = os.environ.get("PATH", "")
            old_cc = os.environ.get("CLAUDECODE")
            os.environ["PATH"] = f"{tmp_dir}:{old_path}"
            os.environ["CLAUDECODE"] = "1"
            try:
                self.assertEqual(
                    resolve_session_driver(cfg, env={}, claude_bin_finder=lambda: str(fake_claude)),
                    "claude",
                )
                res = spawn_agent_session(
                    "Fix ticket APP-77",
                    cfg,
                    tmp_dir,
                    title="Overnight APP-77",
                    tags=["watcher"],
                    driver_override="claude",
                )
            finally:
                os.environ["PATH"] = old_path
                if old_cc is None:
                    os.environ.pop("CLAUDECODE", None)
                else:
                    os.environ["CLAUDECODE"] = old_cc

            self.assertEqual(res["returncode"], 0, msg=res["stderr"])
            self.assertEqual(res["driver"], "claude")
            self.assertEqual(res["session_id"], "sess-987654321")
            self.assertEqual(res["session_ref"], "claude:sess-987")
            self.assertIn("claude --resume sess-987654321", res["resume_cmd"])
            text, sid, is_err = parse_claude_cli_output(res["text"])
            self.assertFalse(is_err)
            self.assertIn("draft_mr", text)

    def test_antigravity_driver_creates_conversation_and_polls_until_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp).resolve()
            cfg = WatcherConfig(repo_root=tmp_dir)
            rpc_calls = []

            def fake_ag_post(url, headers, payload):
                rpc_calls.append((url, headers, payload))
                if url.endswith("/CreateConversation"):
                    return {"conversation": {"id": "conv-abc-123", "state": {"runState": "RUN_STATE_RUNNING"}}}
                return {
                    "conversation": {
                        "id": "conv-abc-123",
                        "state": {"runState": "RUN_STATE_IDLE", "summary": "Created Draft MR !88"},
                    }
                }

            old_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
            old_csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
            old_proj = os.environ.get("ANTIGRAVITY_PROJECT_ID")
            os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:59999"
            os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "csrf-test-tok"
            os.environ["ANTIGRAVITY_PROJECT_ID"] = "proj-sdlc"
            try:
                self.assertEqual(resolve_session_driver(cfg), "antigravity")
                res = spawn_agent_session(
                    "Handle APP-88",
                    cfg,
                    tmp_dir,
                    title="[Overnight Jira] APP-88",
                    tags=["watcher", "overnight"],
                    driver_override="antigravity",
                    ag_http_fn=fake_ag_post,
                )
            finally:
                for k, prev in (
                    ("ANTIGRAVITY_LS_ADDRESS", old_addr),
                    ("ANTIGRAVITY_CSRF_TOKEN", old_csrf),
                    ("ANTIGRAVITY_PROJECT_ID", old_proj),
                ):
                    if prev is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = prev

            self.assertEqual(res["returncode"], 0)
            self.assertEqual(res["driver"], "antigravity")
            self.assertEqual(res["session_id"], "conv-abc-123")
            self.assertEqual(res["session_ref"], "conversation://conv-abc-123")
            self.assertEqual(len(rpc_calls), 2)
            self.assertEqual(rpc_calls[0][1]["Connect-Protocol-Version"], "1")
            self.assertEqual(rpc_calls[0][1]["x-antigravity-csrf-token"], "csrf-test-tok")
            self.assertEqual(rpc_calls[0][2]["projectId"], "proj-sdlc")


if __name__ == "__main__":
    unittest.main()
