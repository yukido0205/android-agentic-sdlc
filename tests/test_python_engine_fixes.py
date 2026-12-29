from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "test-runner" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


init_worktree = _load_module("init_worktree_mod", REPO_ROOT / "scripts" / "init_worktree.py")
queue_monitor = _load_module(
    "queue_monitor_mod", REPO_ROOT / "skills" / "flow-queue" / "scripts" / "queue-monitor.py"
)
device_mod = _load_module("device_test_mod", SCRIPTS_DIR / "device.py")
session_transcript = _load_module("session_transcript", SCRIPTS_DIR / "session_transcript.py")
token_usage = _load_module("token_usage_mod", SCRIPTS_DIR / "token-usage.py")


class TestWorktreeBranchNaming(unittest.TestCase):
    def test_resolve_branch_name_aligns_with_flow_bug_and_flow_task(self):
        # Jira project keys classified as bug -> bugfix/<TICKET>[-<slug>]
        self.assertEqual(init_worktree.resolve_branch_name("PAY-101", ticket_type="bug"), "bugfix/PAY-101")
        self.assertEqual(
            init_worktree.resolve_branch_name("PAY-101", ticket_type="bug", slug="Crash on Checkout!"),
            "bugfix/PAY-101-crash-on-checkout",
        )
        # Deduplicates accidental ticket prefix inside slug
        self.assertEqual(
            init_worktree.resolve_branch_name("PAY-101", ticket_type="bug", slug="pay-101-null-token"),
            "bugfix/PAY-101-null-token",
        )
        # Tasks / slices -> feat/<TICKET>[-<slug>]
        self.assertEqual(
            init_worktree.resolve_branch_name("APP-105", ticket_type="task", slug="voucher-sheet"),
            "feat/APP-105-voucher-sheet",
        )
        self.assertEqual(init_worktree.resolve_branch_name("APP-105"), "feat/APP-105")
        self.assertEqual(init_worktree.resolve_branch_name("BUG-404"), "bugfix/BUG-404")
        self.assertEqual(
            init_worktree.resolve_branch_name("APP-105", branch="hotfix/APP-105-urgent"),
            "hotfix/APP-105-urgent",
        )

    def test_queue_monitor_parse_init_spec(self):
        self.assertEqual(queue_monitor.parse_init_spec("PAY-101"), ("PAY-101", []))
        self.assertEqual(queue_monitor.parse_init_spec("bug:PAY-101"), ("PAY-101", ["--type", "bug"]))
        self.assertEqual(
            queue_monitor.parse_init_spec("bug:PAY-101:checkout-crash"),
            ("PAY-101", ["--type", "bug", "--slug", "checkout-crash"]),
        )
        self.assertEqual(
            queue_monitor.parse_init_spec("APP-105:task:voucher-sheet"),
            ("APP-105", ["--type", "task", "--slug", "voucher-sheet"]),
        )
        self.assertEqual(
            queue_monitor.parse_init_spec("PAY-101=bugfix/PAY-101-custom"),
            ("PAY-101", ["-b", "bugfix/PAY-101-custom"]),
        )

    def test_init_worktree_cli_creates_standardized_git_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

            # 1) Python init_worktree.py for Jira bug key PAY-101
            subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "init_worktree.py"),
                    "PAY-101",
                    "--type",
                    "bug",
                    "--slug",
                    "double-charge",
                ],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            )
            b1 = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=repo / ".worktrees" / "PAY-101",
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(b1, "bugfix/PAY-101-double-charge")

            # 2) Shell init-worktree.sh parity for Jira task key APP-105
            subprocess.run(
                [
                    "bash",
                    str(REPO_ROOT / "scripts" / "init-worktree.sh"),
                    "APP-105",
                    "--type",
                    "task",
                    "--slug",
                    "voucher",
                ],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            )
            b2 = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=repo / ".worktrees" / "APP-105",
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(b2, "feat/APP-105-voucher")


class TestDeviceMultiEmulatorAndPorts(unittest.TestCase):
    def setUp(self):
        device_mod.TARGET_SERIAL = None
        device_mod.EXPLICIT_DRIVER_PORT = None
        device_mod._RESOLVED_SERIAL = None

    def test_parse_cli_args_accepts_device_anywhere(self):
        serial, port, rest = device_mod.parse_cli_args(["--device", "emulator-5556", "check", "spec.tsv"])
        self.assertEqual(serial, "emulator-5556")
        self.assertIsNone(port)
        self.assertEqual(rest, ["check", "spec.tsv"])

        serial2, port2, rest2 = device_mod.parse_cli_args(
            ["nodes", "btn_pay", "-s", "emulator-5558", "--driver-port=7010"]
        )
        self.assertEqual(serial2, "emulator-5558")
        self.assertEqual(port2, 7010)
        self.assertEqual(rest2, ["nodes", "btn_pay"])

    def test_resolve_device_serial_blocks_ambiguous_multi_device_without_flag(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANDROID_SERIAL", None)
            with mock.patch.object(device_mod, "list_online_devices", return_value=["emulator-5554", "emulator-5556"]):
                with self.assertRaises(SystemExit) as ctx:
                    device_mod.resolve_device_serial()
                self.assertIn("multiple devices connected", str(ctx.exception))

            with mock.patch.object(device_mod, "list_online_devices", return_value=["emulator-5556"]):
                self.assertEqual(device_mod.resolve_device_serial(), "emulator-5556")

            self.assertEqual(device_mod.resolve_device_serial("emulator-5554"), "emulator-5554")

    def test_resolve_driver_host_port_avoids_7001_collisions_and_preserves_existing_forward(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAESTRO_DRIVER_HOST_PORT", None)
            # Deterministic non-colliding defaults across concurrent emulators
            self.assertEqual(
                device_mod.resolve_driver_host_port("emulator-5554", forwards=[], port_free_fn=lambda p: True),
                7001,
            )
            self.assertEqual(
                device_mod.resolve_driver_host_port("emulator-5556", forwards=[], port_free_fn=lambda p: True),
                7002,
            )
            self.assertEqual(
                device_mod.resolve_driver_host_port("emulator-5558", forwards=[], port_free_fn=lambda p: True),
                7003,
            )

            # Preserves existing Maestro MCP forward owned by the same device
            existing = [("emulator-5554", 7001, 7001), ("emulator-5556", 7019, 7001)]
            self.assertEqual(
                device_mod.resolve_driver_host_port("emulator-5556", forwards=existing, port_free_fn=lambda p: False),
                7019,
            )

            # Physical USB device falls back to 7002 when 7001 is already forwarded to emulator-5554
            self.assertEqual(
                device_mod.resolve_driver_host_port(
                    "R58M42ABCDE",
                    forwards=[("emulator-5554", 7001, 7001)],
                    port_free_fn=lambda p: p != 7001,
                ),
                7002,
            )

    def test_restart_driver_passes_serial_to_both_forward_and_popen(self):
        device_mod.TARGET_SERIAL = "emulator-5556"
        device_mod._RESOLVED_SERIAL = None
        run_calls = []
        popen_calls = []

        def fake_run(cmd, **kwargs):
            run_calls.append(cmd)
            res = mock.Mock()
            if cmd[-2:] == ["forward", "--list"]:
                res.stdout = "emulator-5554 tcp:7001 tcp:7001\n"
            elif cmd[-2:] == ["ps", "-A"]:
                # First check: driver not running; second check after Popen: driver running
                ps_checks = sum(1 for c in run_calls if c[-2:] == ["ps", "-A"])
                txt = "USER PID NAME\n" + ("u0 999 dev.mobile.maestro\n" if ps_checks >= 2 else "")
                res.stdout = txt if kwargs.get("text") else txt.encode("utf-8")
            else:
                res.stdout = b"" if not kwargs.get("text") else ""
            return res

        def fake_popen(cmd, **kwargs):
            popen_calls.append(cmd)
            return mock.Mock()

        with mock.patch.object(device_mod.subprocess, "run", side_effect=fake_run), mock.patch.object(
            device_mod.subprocess, "Popen", side_effect=fake_popen
        ), mock.patch.object(device_mod, "_is_host_port_free", return_value=True), mock.patch.object(
            device_mod.time, "sleep"
        ):
            device_mod.restart_driver()

        forward_cmds = [c for c in run_calls if "forward" in c and "--list" not in c]
        self.assertEqual(len(forward_cmds), 1)
        self.assertEqual(forward_cmds[0][1:3], ["-s", "emulator-5556"])
        self.assertEqual(forward_cmds[0][3:], ["forward", "tcp:7002", "tcp:7001"])

        self.assertEqual(len(popen_calls), 1)
        self.assertEqual(popen_calls[0][1:3], ["-s", "emulator-5556"])


class TestAntigravitySubagentTokensAndSharedTranscript(unittest.TestCase):
    def _write_jsonl(self, path: pathlib.Path, entries: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    def test_antigravity_subagent_token_discovery_and_report(self):
        parent_id = "11111111-1111-4111-8111-111111111111"
        qc_id = "22222222-2222-4222-8222-222222222222"
        rev_id = "33333333-3333-4333-8333-333333333333"
        nested_id = "44444444-4444-4444-8444-444444444444"

        with tempfile.TemporaryDirectory() as tmp:
            brain = pathlib.Path(tmp) / "brain"
            parent_t = brain / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
            parent_full = brain / parent_id / ".system_generated" / "logs" / "transcript_full.jsonl"
            qc_t = brain / qc_id / ".system_generated" / "logs" / "transcript.jsonl"
            rev_t = brain / rev_id / ".system_generated" / "logs" / "transcript.jsonl"
            nested_t = brain / nested_id / ".system_generated" / "logs" / "transcript.jsonl"

            self._write_jsonl(
                parent_t,
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "created_at": "2026-12-29T15:00:00Z",
                        "content": "<USER_REQUEST>Run /flow-task APP-105 --headless</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-29T15:00:05Z",
                        "input_tokens": 1000,
                        "cache_read_tokens": 500,
                        "output_tokens": 200,
                        "thinking_tokens": 50,
                        "tool_calls": [
                            {
                                "name": "invoke_subagent",
                                "args": {"Role": '"QC Tester"', "TypeName": '"self"'},
                            },
                            {
                                "name": "invoke_subagent",
                                "args": {"Role": '"Code Reviewer"', "TypeName": '"research"'},
                            },
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "created_at": "2026-12-29T15:00:06Z",
                        "content": json.dumps({"conversationId": qc_id, "status": "RUNNING"}),
                    },
                    {
                        "step_index": 3,
                        "type": "GENERIC",
                        "created_at": "2026-12-29T15:00:06Z",
                        "content": "<truncated>",
                        "truncated_fields": ["content"],
                    },
                ],
            )
            self._write_jsonl(
                parent_full,
                [
                    {
                        "step_index": 3,
                        "type": "GENERIC",
                        "created_at": "2026-12-29T15:00:06Z",
                        "content": f"Subagent started at conversation://{rev_id}",
                    }
                ],
            )
            self._write_jsonl(
                qc_t,
                [
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-29T15:01:00Z",
                        "input_tokens": 4000,
                        "cache_read_tokens": 2000,
                        "output_tokens": 600,
                        "tool_calls": [
                            {"name": "invoke_subagent", "args": {"Role": "Nested Helper", "TypeName": "research"}}
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "created_at": "2026-12-29T15:01:02Z",
                        "content": f"conversationId: {nested_id}",
                    },
                ],
            )
            self._write_jsonl(
                rev_t,
                [
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-29T15:02:00Z",
                        "input_tokens": 3000,
                        "cache_read_tokens": 1000,
                        "output_tokens": 400,
                    }
                ],
            )
            self._write_jsonl(
                nested_t,
                [
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-29T15:01:30Z",
                        "input_tokens": 500,
                        "cache_read_tokens": 0,
                        "output_tokens": 100,
                    }
                ],
            )

            # 1) Shared headless prompt parser handles Antigravity <USER_REQUEST>
            intent_re = re.compile(r"(--headless|--no-terminal|\bheadless\b)", re.IGNORECASE)
            with mock.patch.dict(os.environ, {"SUITE_RUNNER_ALLOW_HEADLESS": "0"}, clear=False):
                self.assertTrue(
                    session_transcript.user_requested_headless(intent_re, explicit_path=str(parent_t))
                )

            # 2) Recursive subagent discovery finds qc-tester, code-reviewer (via transcript_full), and nested helper
            subs = session_transcript.discover_antigravity_subagents(str(parent_t))
            self.assertEqual(len(subs), 3)
            labels = [lbl for lbl, _ in subs]
            self.assertTrue(any("qc-tester" in l for l in labels), labels)
            self.assertTrue(any("code-reviewer" in l for l in labels), labels)
            self.assertTrue(any("nested-helper" in l for l in labels), labels)

            # 3) token-usage.py report aggregates parent + all 3 Antigravity subagents
            mark_file = pathlib.Path(tmp) / "token-start.json"
            report_file = pathlib.Path(tmp) / "token-usage.md"
            mark_file.write_text(
                json.dumps(
                    {
                        "file": str(parent_t),
                        "since": "2026-12-29T15:00:00Z",
                        "fmt": "antigravity",
                        "start_ctx": 1500,
                        "created_at": "2026-12-29T15:00:00Z",
                    }
                ),
                encoding="utf-8",
            )
            orig_mark = token_usage.MARK
            token_usage.MARK = str(mark_file)
            try:
                token_usage.cmd_report(str(report_file))
            finally:
                token_usage.MARK = orig_mark

            report_md = report_file.read_text(encoding="utf-8")
            # Total uncached input = 1000 + 4000 + 3000 + 500 = 8,500
            self.assertIn("| Input, uncached | 8,500 |", report_md)
            # Total cache read = 500 + 2000 + 1000 + 0 = 3,500
            self.assertIn("| Input, cache read | 3,500 |", report_md)
            # Total output = 200 + 600 + 400 + 100 = 1,300 (incl. 50 thinking)
            self.assertIn("| Output (incl. 50 thinking) | 1,300 |", report_md)
            self.assertIn("3 agent(s), 3 calls", report_md)


if __name__ == "__main__":
    unittest.main()
