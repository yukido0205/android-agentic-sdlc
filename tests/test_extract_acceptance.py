import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
AUTHOR_EXTRACT = REPO_ROOT / "skills" / "test-author" / "scripts" / "extract-acceptance.sh"
RUNNER_EXTRACT = REPO_ROOT / "skills" / "test-runner" / "scripts" / "extract-acceptance.sh"
FEATURE_TEMPLATE = REPO_ROOT / "skills" / "plan-feature" / "assets" / "PLAN.template.md"
SLICING_TEMPLATE = REPO_ROOT / "skills" / "plan-slicing" / "assets" / "PLAN.template.md"


class ExtractAcceptanceTests(unittest.TestCase):
    def _run_extract(self, plan_path: Path, filter_arg: str = "") -> list[str]:
        cmd = ["bash", str(AUTHOR_EXTRACT), str(plan_path)]
        if filter_arg:
            cmd.append(filter_arg)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return [line for line in proc.stdout.splitlines() if line.strip()]

    def test_duplicate_templates_and_scripts_stay_in_sync(self) -> None:
        self.assertEqual(FEATURE_TEMPLATE.read_text(), SLICING_TEMPLATE.read_text())
        self.assertEqual(AUTHOR_EXTRACT.read_text(), RUNNER_EXTRACT.read_text())

    def test_extracts_compact_gherkin_from_plan_template(self) -> None:
        lines = self._run_extract(FEATURE_TEMPLATE)
        # 3 Story 01 ACs + 5 slice-01 steps = 8 extracted ACs
        self.assertEqual(len(lines), 8)
        self.assertIn("[Story 01] AC-1 (Safe State): Given API returns unknown or missing fields", lines[0])
        self.assertIn("[Story 01] AC-2 (Failure): Given form is filled", lines[1])
        self.assertIn("[Story 01] AC-3 (Invariant): Given item is saved", lines[2])
        self.assertIn("[step-01] Given unexpected or null backend payload", lines[3])
        self.assertIn("[step-02] Given feature flag is on", lines[4])

    def test_filters_by_story_slice_and_step(self) -> None:
        story_lines = self._run_extract(FEATURE_TEMPLATE, "Story 01")
        self.assertEqual(len(story_lines), 3)
        self.assertTrue(all("[Story 01]" in line for line in story_lines))

        step_lines = self._run_extract(FEATURE_TEMPLATE, "step-04")
        self.assertEqual(len(step_lines), 1)
        self.assertIn("[step-04] Given network fails on load", step_lines[0])

        slice_lines = self._run_extract(FEATURE_TEMPLATE, "slice-01")
        self.assertEqual(len(slice_lines), 8)

    def test_extracts_optional_gherkin_scenario_blocks(self) -> None:
        doc = """# Feature Plan

## 3 · User Stories & Acceptance Criteria

<details>
<summary>Detailed Gherkin Scenarios</summary>

```gherkin
Scenario: Offline retry preserves form input
  Given user filled the checkout form
  And device loses network connectivity
  When user taps Submit
  Then retry snackbar is displayed
  But form input remains populated

Scenario Outline: Unknown status maps to safe badge
  Given API returns status "<raw>"
  When screen loads
  Then neutral badge is rendered
  Examples:
    | raw |
    | LEGACY_V0 |
```

</details>
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            plan_path = Path(tmpdir) / "PLAN.md"
            plan_path.write_text(doc)
            lines = self._run_extract(plan_path)

        self.assertEqual(len(lines), 2)
        self.assertEqual(
            lines[0],
            "AC-01  [Scenario] Offline retry preserves form input: "
            "Given user filled the checkout form, "
            "And device loses network connectivity, "
            "When user taps Submit, "
            "Then retry snackbar is displayed, "
            "But form input remains populated",
        )
        self.assertEqual(
            lines[1],
            'AC-02  [Scenario] Unknown status maps to safe badge: '
            'Given API returns status "<raw>", '
            "When screen loads, "
            "Then neutral badge is rendered",
        )

    def test_backward_compatible_with_flow_bug_acceptance(self) -> None:
        doc = """# Bug Fix

## Acceptance
- Given expired token, when user opens profile, then redirect to login
- Given valid token, when user pulls to refresh, then reload succeeds
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            bug_path = Path(tmpdir) / "flow-bug.md"
            bug_path.write_text(doc)
            lines = self._run_extract(bug_path)

        self.assertEqual(len(lines), 2)
        self.assertIn("Given expired token", lines[0])
        self.assertIn("Given valid token", lines[1])


if __name__ == "__main__":
    unittest.main()
