from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from watchers.comment_classifier import classify_comment, filter_and_classify_threads


class CommentClassifierTests(unittest.TestCase):
    def test_classify_block_warning_and_info_tiers(self):
        c_block = classify_comment("This causes a NullPointerException crash when cart is empty.")
        self.assertEqual(c_block["severity"], "BLOCK")
        self.assertTrue(c_block["requires_claim_check"])

        c_arch = classify_comment("Please remove `import android.content.Context` from this UseCase.")
        self.assertEqual(c_arch["severity"], "BLOCK")

        c_warn = classify_comment("Consider adding a unit test for the timeout fallback edge case.")
        self.assertEqual(c_warn["severity"], "WARNING")
        self.assertTrue(c_warn["requires_claim_check"])

        # Explicit `nit:` stays INFO even inside a GitLab resolvable/blocking thread
        c_nit = classify_comment("nit: rename `tmpVal` to `discountedTotal` if you touch this again", is_blocking_thread=True)
        self.assertEqual(c_nit["severity"], "INFO")
        self.assertFalse(c_nit["requires_claim_check"])

        c_question = classify_comment("Why did we pick StateFlow over SharedFlow here?")
        self.assertEqual(c_question["severity"], "INFO")

    def test_filter_skips_resolved_bots_and_self_reply_loops(self):
        threads = [
            # 1. Resolved thread -> ignored
            {
                "discussion_id": "d-resolved",
                "resolved": True,
                "is_blocking": False,
                "file_path": "A.kt",
                "line": 10,
                "notes": [{"id": "1", "author": "reviewer1", "body": "Must fix crash", "system": False}],
            },
            # 2. Bot comment -> ignored
            {
                "discussion_id": "d-bot",
                "resolved": False,
                "is_blocking": False,
                "file_path": "",
                "line": None,
                "notes": [{"id": "2", "author": "github-actions[bot]", "body": "APK size report", "system": False}],
            },
            # 3. Self-reply last -> ignored (waiting for reviewer follow-up!)
            {
                "discussion_id": "d-already-replied",
                "resolved": False,
                "is_blocking": True,
                "file_path": "B.kt",
                "line": 22,
                "notes": [
                    {"id": "3a", "author": "reviewer1", "body": "Possible race condition here", "system": False},
                    {"id": "3b", "author": "hieudo", "body": "Guarded by mutex on line 18.", "system": False},
                ],
            },
            # 4. Reviewer followed up after our reply -> actionable!
            {
                "discussion_id": "d-followup",
                "resolved": False,
                "is_blocking": True,
                "file_path": "B.kt",
                "line": 30,
                "notes": [
                    {"id": "4a", "author": "hieudo", "body": "Updated.", "system": False},
                    {"id": "4b", "author": "reviewer1", "body": "[BLOCK] Mutex is unlocked before emit!", "system": False},
                ],
            },
            # 5. Info question -> actionable, sorted after BLOCK
            {
                "discussion_id": "d-info",
                "resolved": False,
                "is_blocking": False,
                "file_path": "C.kt",
                "line": 5,
                "notes": [{"id": "5a", "author": "reviewer2", "body": "fyi: nice clean extraction!", "system": False}],
            },
        ]

        out = filter_and_classify_threads(
            threads,
            current_users={"hieudo", "hieu@company.com"},
            ignore_bots={"gitlab-bot"},
        )
        self.assertEqual([x["discussion_id"] for x in out], ["d-followup", "d-info"])
        self.assertEqual(out[0]["severity"], "BLOCK")
        self.assertEqual(out[0]["note_id"], "4b")
        self.assertEqual(out[1]["severity"], "INFO")


if __name__ == "__main__":
    unittest.main()
