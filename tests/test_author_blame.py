import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from watchers.author_blame import analyze_ownership, extract_file_hints_from_text


def _git_commit(repo: Path, author_name: str, author_email: str, date_iso: str, msg: str) -> None:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_AUTHOR_DATE": date_iso,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
            "GIT_COMMITTER_DATE": date_iso,
        }
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo, env=env, check=True)


class AuthorBlameTests(unittest.TestCase):
    def test_two_stage_stacktrace_extraction_and_ownership_blame(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

            kt_rel = Path("app/src/main/java/com/app/pay/PaymentManager.kt")
            kt_abs = repo / kt_rel
            kt_abs.parent.mkdir(parents=True, exist_ok=True)

            # Commit 1: Current developer wrote initial class 8 months ago
            initial_lines = [
                "package com.app.pay",
                "",
                "class PaymentManager {",
                "    fun prepare(): Boolean {",
                "        val ready = true",
                "        return ready",
                "    }",
                "",
                "    fun charge(amount: Long): String {",
                "        require(amount > 0)",
                "        return \"OK\"",
                "    }",
                "}",
            ]
            kt_abs.write_text("\n".join(initial_lines) + "\n", encoding="utf-8")
            _git_commit(repo, "Hieu Do", "hieu@company.com", "2026-04-01T10:00:00+07:00", "feat(pay): initial manager")

            # Commit 2: Another author recently modified charge() lines 9-16 introducing a crash
            updated_lines = [
                "package com.app.pay",
                "",
                "class PaymentManager {",
                "    fun prepare(): Boolean {",
                "        val ready = true",
                "        return ready",
                "    }",
                "",
                "    fun charge(amount: Long): String {",
                "        val discountCode: String? = null",
                "        val trimmed = discountCode!!.trim()",
                "        if (trimmed.isEmpty()) error(\"empty\")",
                "        val total = amount - trimmed.length",
                "        check(total >= 0)",
                "        return \"OK:$total\"",
                "    }",
                "}",
            ]
            kt_abs.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
            _git_commit(
                repo,
                "Bob Tran",
                "bob@company.com",
                "2026-12-25T15:00:00+07:00",
                "refactor(pay): add discount code enforcement",
            )

            # Stage 1: Extract file & line range from Jira crash stacktrace
            ticket_desc = (
                "Crash when tapping Pay Now:\n"
                "java.lang.NullPointerException\n"
                "    at com.app.pay.PaymentManager.charge(PaymentManager.kt:11)\n"
                "    at com.app.pay.PayViewModel.onSubmit(PayViewModel.kt:44)\n"
            )
            hints = extract_file_hints_from_text(ticket_desc, repo, context_lines=2)
            self.assertEqual(hints, ["app/src/main/java/com/app/pay/PaymentManager.kt:9-13"])

            # Stage 2: Blame those faulty lines -> Bob Tran (REASSIGN_CANDIDATE, HIGH)
            now_ts = 1798550000.0  # ~2026-12-29
            report_bob = analyze_ownership(
                ["app/src/main/java/com/app/pay/PaymentManager.kt:10-15"],
                repo,
                my_identities={"hieu@company.com", "hieu do"},
                now_ts=now_ts,
            )
            self.assertEqual(report_bob["primary_author_email"], "bob@company.com")
            self.assertFalse(report_bob["is_current_user"])
            self.assertEqual(report_bob["confidence"], "HIGH")
            self.assertEqual(report_bob["recommendation"], "REASSIGN_CANDIDATE")
            self.assertIn("discount code", report_bob["suspect_commit"]["subject"])

            # Stage 2 on prepare() lines 4-7 -> Hieu Do (FIX_MYSELF)
            report_me = analyze_ownership(
                ["app/src/main/java/com/app/pay/PaymentManager.kt:4-7"],
                repo,
                my_identities={"hieu@company.com", "hieu do"},
                now_ts=now_ts,
            )
            self.assertTrue(report_me["is_current_user"])
            self.assertEqual(report_me["recommendation"], "FIX_MYSELF")


if __name__ == "__main__":
    unittest.main()
