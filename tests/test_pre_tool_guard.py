import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
HOOK_SCRIPT = REPO_ROOT / "hooks" / "scripts" / "pre-tool-guard.py"


def run_hook(payload, *, env_overrides=None, cwd=None):
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    stdin_text = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd or REPO_ROOT),
        timeout=5,
    )
    return proc.returncode, json.loads(proc.stdout.strip())


class TestPreToolGuard(unittest.TestCase):
    # --- 1. Domain Purity Guard ---
    def test_domain_purity_denies_android_import_antigravity(self):
        rc, out = run_hook(
            {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": "app/src/main/java/com/example/domain/CheckoutUseCase.kt",
                        "Content": "package com.example.domain\nimport android.content.Context\nclass CheckoutUseCase",
                    },
                }
            }
        )
        self.assertEqual(rc, 0)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("[domain-purity-guard]", out["reason"])

    def test_domain_purity_denies_androidx_import_claude_protocol(self):
        rc, out = run_hook(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {
                    "file_path": "feature/cart/domain/CartRules.kt",
                    "content": "package com.example.domain\nimport androidx.lifecycle.ViewModel\nclass CartRules",
                },
            }
        )
        self.assertEqual(rc, 0)
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("[domain-purity-guard]", hso["permissionDecisionReason"])

    def test_domain_purity_allows_pure_kotlin_and_non_domain_android(self):
        rc1, out1 = run_hook(
            {
                "tool_name": "Write",
                "tool_input": {
                    "file_path": "feature/cart/domain/CartRules.kt",
                    "content": "package com.example.domain\nclass CartRules { fun total() = 0 }",
                },
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["hookSpecificOutput"]["permissionDecision"], "allow")

        rc2, out2 = run_hook(
            {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": "feature/cart/ui/CartScreen.kt",
                        "Content": "import androidx.compose.runtime.Composable\n",
                    },
                }
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["decision"], "allow")

    # --- 2. Maestro Static Gate ---
    def test_maestro_denies_invalid_filename(self):
        rc, out = run_hook(
            {
                "tool_name": "Write",
                "tool_input": {
                    "file_path": ".maestro/APP-101/login.yaml",
                    "content": "appId: com.example\n---\n- assertVisible: 'Home'\n",
                },
            }
        )
        self.assertEqual(rc, 0)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Invalid Maestro filename", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_maestro_denies_coordinate_tap_and_missing_assertion(self):
        rc1, out1 = run_hook(
            {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": ".maestro/APP-101/ac-01-checkout.yaml",
                        "Content": "appId: com.example\n---\n- tapOn:\n    point: 120, 400\n- assertVisible: 'Done'\n",
                    },
                }
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["decision"], "deny")
        self.assertIn("Hardcoded coordinate tap", out1["reason"])

        rc2, out2 = run_hook(
            {
                "tool_name": "Write",
                "tool_input": {
                    "file_path": ".maestro/APP-101/ac-02-checkout.yaml",
                    "content": "appId: com.example\n---\n- tapOn: 'Pay'\n",
                },
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Missing assertion", out2["hookSpecificOutput"]["permissionDecisionReason"])

    def test_maestro_allows_helper_without_assertion_and_valid_flow(self):
        rc1, out1 = run_hook(
            {
                "tool_name": "Write",
                "tool_input": {
                    "file_path": ".maestro/_shared/_login.yaml",
                    "content": "appId: com.example\n---\n- tapOn: 'Login'\n",
                },
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["hookSpecificOutput"]["permissionDecision"], "allow")

        rc2, out2 = run_hook(
            {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": ".maestro/APP-101/ac-01-login.yaml",
                        "Content": "appId: com.example\n---\n- tapOn: 'Login'\n- assertVisible: 'Home'\n",
                    },
                }
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["decision"], "allow")

    # --- 3. Command Safety Guard ---
    def test_command_safety_denies_raw_maestro_test_both_protocols(self):
        rc1, out1 = run_hook(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "maestro test .maestro/APP-101/ac-01-login.yaml"},
                }
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["decision"], "deny")
        self.assertIn("[command-safety-guard]", out1["reason"])

        rc2, out2 = run_hook(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "maestro test .maestro/APP-101/"},
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("[command-safety-guard]", out2["hookSpecificOutput"]["permissionDecisionReason"])

    def test_destructive_command_maps_force_ask_for_agy_and_ask_for_claude(self):
        rc1, out1 = run_hook(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git push --force origin feat/test"},
                }
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["decision"], "force_ask")

        rc2, out2 = run_hook(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "adb uninstall com.example.app"},
            }
        )
        self.assertEqual(rc2, 0)
        hso = out2["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "ask")
        self.assertIn("adb uninstall", hso["permissionDecisionReason"])

    def test_headless_runner_blocked_when_transcript_lacks_headless_intent(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
            tf.write(json.dumps({"type": "user", "message": {"content": "run regression tests"}}) + "\n")
            t_path = tf.name
        try:
            rc, out = run_hook(
                {
                    "tool_name": "Bash",
                    "transcript_path": t_path,
                    "tool_input": {
                        "command": "python3 skills/test-runner/scripts/suite-runner.py .maestro/APP-1/ --headless"
                    },
                },
                env_overrides={"SUITE_RUNNER_ALLOW_HEADLESS": "0"},
            )
            self.assertEqual(rc, 0)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        finally:
            os.unlink(t_path)

    # --- 4. Worktree Build Guard ---
    def test_worktree_blocks_raw_gradlew_but_allows_readonly_flags(self):
        rc1, out1 = run_hook(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "cd .worktrees/APP-1 && ./gradlew assembleDebug"},
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("[worktree-build-guard]", out1["hookSpecificOutput"]["permissionDecisionReason"])

        rc2, out2 = run_hook(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "cd .worktrees/APP-1 && ./gradlew --version"},
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["hookSpecificOutput"]["permissionDecision"], "allow")

    # --- 4b. Protected Branch Push Guard ---
    def test_protected_branch_push_blocked_while_feature_branches_allowed(self):
        for blocked_cmd in (
            "git push origin main",
            "git push -u origin develop",
            "git push origin HEAD:release/2.4.0",
            "git push origin bugfix/APP-1:refs/heads/master",
        ):
            rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": blocked_cmd}})
            self.assertEqual(rc, 0, msg=blocked_cmd)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny", msg=blocked_cmd)
            self.assertIn("[protected-branch-push-guard]", out["hookSpecificOutput"]["permissionDecisionReason"])

        for allowed_cmd in (
            "git push -u origin bugfix/APP-8092-main-screen",
            "git push -u origin feat/APP-105-release-notes",
            "git push --dry-run origin main",
        ):
            rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": allowed_cmd}})
            self.assertEqual(rc, 0, msg=allowed_cmd)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow", msg=allowed_cmd)

        # Bare `git push`, `git push origin`, `git push origin HEAD`, `git -C <dir> push`, and `--all`
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp) / "sample repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

            # Checked out on `main`: implicit pushes, subshells, trailing-colon refspecs, and HEAD/@ pushes must be denied
            for implicit_blocked in (
                "git push",
                "git push origin",
                "git push -u origin",
                "git push origin HEAD",
                "git push origin @",
                "git push origin :",
                "git push origin +:",
                "git push origin main:",
                "git push origin HEAD:",
                "(git push origin main)",
                "git push --all origin",
            ):
                rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": implicit_blocked}}, cwd=repo)
                self.assertEqual(rc, 0, msg=implicit_blocked)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny", msg=implicit_blocked)

            # `git -C`, `git --git-dir`, `cd --`, and subshell `(cd "<repo>" && git push)` from parent dir
            for cross_dir_cmd in (
                f'git -C "{repo}" push',
                f'git --git-dir="{repo / ".git"}" push',
                f'cd "{repo}" && git push origin',
                f'cd -P -- "{repo}" && git push',
                f'(cd "{repo}" && git push)',
                f'(cd "{repo}" && git push origin main)',
            ):
                rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": cross_dir_cmd}}, cwd=tmp)
                self.assertEqual(rc, 0, msg=cross_dir_cmd)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny", msg=cross_dir_cmd)

            # Tag-only push, dry-run, and pushing main to a new feature branch are allowed even while on `main`
            for safe_on_main in ("git push origin --tags", "git push --dry-run", "git push origin main:feat/new-branch"):
                rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": safe_on_main}}, cwd=repo)
                self.assertEqual(rc, 0, msg=safe_on_main)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow", msg=safe_on_main)

            # Switch to feature branch: bare `git push`, `HEAD:`, and subshell push are allowed (while `:` still blocks if local `main` exists)
            subprocess.run(["git", "checkout", "-q", "-b", "feat/PAY-101-checkout"], cwd=repo, check=True)
            for feat_allowed in ("git push", "git push origin", "git push -u origin HEAD", "git push origin HEAD:"):
                rc, out = run_hook({"tool_name": "Bash", "tool_input": {"command": feat_allowed}}, cwd=repo)
                self.assertEqual(rc, 0, msg=feat_allowed)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow", msg=feat_allowed)

            # Subshell CWD pops back after `(cd ...)` closes
            feat_repo = pathlib.Path(tmp) / "feat repo"
            feat_repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "feat/safe"], cwd=feat_repo, check=True)
            rc_sub, out_sub = run_hook(
                {"tool_name": "Bash", "tool_input": {"command": f'(cd "{repo}" && git status) && git push origin HEAD'}},
                cwd=feat_repo,
            )
            self.assertEqual(rc_sub, 0)
            self.assertEqual(out_sub["hookSpecificOutput"]["permissionDecision"], "allow")

    # --- 5. Fail-open & Unrelated Tools ---
    def test_malformed_stdin_fails_open_and_unknown_tool_allowed(self):
        rc1, out1 = run_hook("not-valid-json")
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["decision"], "allow")

        rc2, out2 = run_hook({"tool_name": "Read", "tool_input": {"file_path": "README.md"}})
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["hookSpecificOutput"]["permissionDecision"], "allow")

    def test_multiedit_batch_edits_and_legacy_file_tools_enforced(self):
        # 1) Claude MultiEdit with prohibited Android import in second chunk
        rc1, out1 = run_hook(
            {
                "tool_name": "MultiEdit",
                "tool_input": {
                    "file_path": "feature/pay/domain/PayUseCase.kt",
                    "edits": [
                        {"old_string": "val a = 1", "new_string": "val a = 2"},
                        {"old_string": "class PayUseCase", "new_string": "import android.os.Bundle\nclass PayUseCase"},
                    ],
                },
            }
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(out1["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("[domain-purity-guard]", out1["hookSpecificOutput"]["permissionDecisionReason"])

        # 2) Antigravity edit_file batch Edits with coordinate tap in second chunk
        rc2, out2 = run_hook(
            {
                "toolCall": {
                    "name": "edit_file",
                    "args": {
                        "Path": ".maestro/APP-101/ac-01-pay.yaml",
                        "Edits": [
                            {"Target": "tapOn: 'Old'", "Replacement": "tapOn: 'New'"},
                            {"Target": "tapOn: 'Next'", "Replacement": "tapOn:\n    point: 200, 450"},
                        ],
                    },
                }
            }
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(out2["decision"], "deny")
        self.assertIn("Hardcoded coordinate tap", out2["reason"])

        # 3) Legacy write_to_file / replace_file_content / multi_replace_file_content
        rc3, out3 = run_hook(
            {
                "toolCall": {
                    "name": "write_to_file",
                    "args": {
                        "TargetFile": "app/src/main/java/com/app/domain/OrderRule.kt",
                        "CodeContent": "import androidx.compose.ui.Modifier\n",
                    },
                }
            }
        )
        self.assertEqual(rc3, 0)
        self.assertEqual(out3["decision"], "deny")

        rc3b, out3b = run_hook(
            {
                "toolCall": {
                    "name": "replace_file_content",
                    "args": {
                        "TargetFile": "app/src/main/java/com/app/domain/OrderRule.kt",
                        "ReplacementContent": "import android.content.Intent\n",
                    },
                }
            }
        )
        self.assertEqual(rc3b, 0)
        self.assertEqual(out3b["decision"], "deny")
        self.assertIn("[domain-purity-guard]", out3b["reason"])

        rc4, out4 = run_hook(
            {
                "toolCall": {
                    "name": "multi_replace_file_content",
                    "args": {
                        "TargetFile": ".maestro/APP-101/ac-02-pay.yaml",
                        "ReplacementChunks": [{"ReplacementContent": "- tapOn:\n    point: 50, 80\n"}],
                    },
                }
            }
        )
        self.assertEqual(rc4, 0)
        self.assertEqual(out4["decision"], "deny")

        # 4) write_file with Append=True does not falsely reject partial appended lines
        rc5, out5 = run_hook(
            {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": ".maestro/APP-101/ac-01-pay.yaml",
                        "Append": True,
                        "Content": "- tapOn: 'Confirm'\n",
                    },
                }
            }
        )
        self.assertEqual(rc5, 0)
        self.assertEqual(out5["decision"], "allow")

    def test_standalone_copy_without_session_transcript_fails_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            isolated_hook = pathlib.Path(tmp) / "hooks" / "scripts" / "pre-tool-guard.py"
            isolated_hook.parent.mkdir(parents=True)
            isolated_hook.write_text(HOOK_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

            # Normal command succeeds cleanly with exit 0 (no ModuleNotFoundError)
            proc1 = subprocess.run(
                [sys.executable, str(isolated_hook)],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ok"}}),
                capture_output=True,
                text=True,
                cwd=tmp,
                timeout=5,
            )
            self.assertEqual(proc1.returncode, 0, msg=proc1.stderr)
            self.assertEqual(json.loads(proc1.stdout)["hookSpecificOutput"]["permissionDecision"], "allow")

            # Headless suite-runner without session_transcript degrades safely to 'ask' instead of crashing
            env = os.environ.copy()
            env["SUITE_RUNNER_ALLOW_HEADLESS"] = "0"
            proc2 = subprocess.run(
                [sys.executable, str(isolated_hook)],
                input=json.dumps(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": "python3 suite-runner.py .maestro/APP-1/ --headless"},
                    }
                ),
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
                timeout=5,
            )
            self.assertEqual(proc2.returncode, 0, msg=proc2.stderr)
            self.assertEqual(json.loads(proc2.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
