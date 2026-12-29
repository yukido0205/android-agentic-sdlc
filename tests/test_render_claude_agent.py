import pathlib
import subprocess
import tempfile
import unittest

from scripts.render_claude_agent import render_claude_agent

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class RenderClaudeAgentTests(unittest.TestCase):
    def test_code_reviewer_renders_read_only_claude_frontmatter(self) -> None:
        src = (REPO_ROOT / "agents" / "code-reviewer.md").read_text(encoding="utf-8")
        rendered = render_claude_agent(src)

        self.assertIn("name: code-reviewer\n", rendered)
        self.assertIn("tools: Read, Glob, Grep, Bash\n", rendered)
        self.assertIn("disallowedTools: Write, Edit, MultiEdit\n", rendered)
        self.assertNotIn("subagent:", rendered)
        self.assertIn("# Code Reviewer — Independent Production-Impact & Requirement Auditor", rendered)
        self.assertIn("Layer-by-Layer Unit Test Coverage Gate", rendered)
        self.assertIn("Concurrency, State Leakage & Silent Failures Audit", rendered)
        self.assertIn("Anti-Dismissal Rule", rendered)
        self.assertIn("Shared Stream Publisher & Cascading Subscriber Audit", rendered)
        self.assertIn("State Trace Table", rendered)

    def test_qc_tester_renders_maestro_mcp_and_write_tools(self) -> None:
        src = (REPO_ROOT / "agents" / "qc-tester.md").read_text(encoding="utf-8")
        # Canonical agent stays provider-agnostic (no Claude-specific model pinned)
        self.assertNotIn("\nmodel:", src)
        rendered = render_claude_agent(src)

        self.assertIn("name: qc-tester\n", rendered)
        self.assertIn("model: sonnet\n", rendered)
        self.assertIn("tools: Read, Glob, Grep, Edit, MultiEdit, Write, Bash, mcp__maestro__list_devices, mcp__maestro__inspect_screen, mcp__maestro__run, mcp__maestro__cheat_sheet\n", rendered)
        self.assertNotIn("disallowedTools:", rendered)
        self.assertIn("# QC Tester — Independent Doc-Driven Test Author & Executor", rendered)
        self.assertIn("Concurrency & Fault-Injection Playbook (3 Tiers)", rendered)
        self.assertIn("Unit-Test-Delegated", rendered)
        self.assertIn("PASS_WITH_GAPS", rendered)
        self.assertIn("Bugfix-Scoped QC", rendered)
        self.assertIn("Data-Mismatch Stop Rule", rendered)

    def test_install_sh_installs_agents_for_both_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [str(REPO_ROOT / "install.sh"), "--project", tmp, "--target", "all", "--with-root-scripts"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            tmp_path = pathlib.Path(tmp)
            agy_reviewer = tmp_path / ".agents" / "agents" / "code-reviewer.md"
            agy_qc = tmp_path / ".agents" / "agents" / "qc-tester.md"
            claude_reviewer = tmp_path / ".claude" / "agents" / "code-reviewer.md"
            claude_qc = tmp_path / ".claude" / "agents" / "qc-tester.md"

            self.assertTrue(agy_reviewer.is_symlink())
            self.assertTrue(agy_qc.is_symlink())
            self.assertTrue(claude_reviewer.is_file() and not claude_reviewer.is_symlink())
            self.assertTrue(claude_qc.is_file() and not claude_qc.is_symlink())

            self.assertIn("disallowedTools: Write, Edit, MultiEdit", claude_reviewer.read_text(encoding="utf-8"))
            self.assertIn("mcp__maestro__inspect_screen", claude_qc.read_text(encoding="utf-8"))

            for base in (tmp_path / ".agents", tmp_path / ".claude"):
                self.assertTrue((base / "skills" / "watch-jira" / "SKILL.md").is_file())
                self.assertTrue((base / "skills" / "watch-mr" / "SKILL.md").is_file())
                self.assertTrue((base / "scripts" / "watch-daemon.py").is_file())
                self.assertTrue((base / "scripts" / "watch-jira.py").is_file())
                self.assertTrue((base / "scripts" / "watch-mr.py").is_file())
                self.assertTrue((base / "scripts" / "watchers" / "config.py").is_file())

            self.assertTrue((tmp_path / "scripts" / "watch-daemon.py").is_symlink())
            self.assertTrue((tmp_path / "scripts" / "watchers" / "digest.py").is_file())


if __name__ == "__main__":
    unittest.main()
