import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SUITE_RUNNER_PATH = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "test-runner"
    / "scripts"
    / "suite-runner.py"
)

_spec = importlib.util.spec_from_file_location("suite_runner", SUITE_RUNNER_PATH)
suite_runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(suite_runner)


class CrossTicketDiscoveryTests(unittest.TestCase):
    def _write(self, base: Path, rel: str, content: str) -> Path:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def _seed_sample_maestro_tree(self, maestro_root: Path) -> None:
        # Shared navigation & popup config (must never execute as standalone flows)
        self._write(
            maestro_root,
            "_nav/open-order-list.yaml",
            "appId: com.example.app\n---\n- tapOn: { id: tab_orders }\n",
        )
        self._write(
            maestro_root,
            "_nav/open-checkout.yaml",
            "appId: com.example.app\n---\n- tapOn: { id: tab_checkout }\n",
        )
        self._write(maestro_root, "_shared/popups.json", '{"rules": []}\n')

        # Canonical prior ticket PROJ-101 with 2 semantic domain suites + internal artifacts
        self._write(
            maestro_root,
            "PROJ-101/01-order-list/ac-01-display-all-orders.yaml",
            (
                "# @orders @smoke\n"
                "appId: com.example.app\n"
                "name: AC-01 Display all orders\n"
                "---\n"
                "- launchApp: { clearState: false, stopApp: true }\n"
                "- runFlow: ../../_nav/open-order-list.yaml\n"
                "- assertVisible: { id: order_row_container }\n"
            ),
        )
        self._write(
            maestro_root,
            "PROJ-101/01-order-list/issues/01-old-defect.yaml",
            "not_a_flow: true\n",
        )
        self._write(
            maestro_root,
            "PROJ-101/01-order-list/e2e-runs/snapshot.yaml",
            "not_a_flow: true\n",
        )
        self._write(
            maestro_root,
            "PROJ-101/03-checkout-payment/ac-01-apply-discount-code.yaml",
            (
                "# @checkout\n"
                "appId: com.example.app\n"
                "name: AC-01 Apply discount code\n"
                "---\n"
                "- launchApp: { clearState: false, stopApp: true }\n"
                "- runFlow:\n"
                "    file: ../../_nav/open-checkout.yaml\n"
                "- tapOn: { id: btn_apply_discount }\n"
                "- assertVisible: { id: item_price_text }\n"
            ),
        )

        # Current ticket APP-8092
        self._write(
            maestro_root,
            "APP-8092/01-order-filter/ac-01-filter-orders-by-price.yaml",
            (
                "appId: com.example.app\n"
                "name: AC-01 Filter orders by price\n"
                "---\n"
                "- launchApp: { clearState: false, stopApp: true }\n"
                "- runFlow: ../../_nav/open-order-list.yaml\n"
                "- assertVisible: { id: item_price_text }\n"
            ),
        )

        # Root-level scratch / ad-hoc experiment folders & loose files (MUST BE IGNORED)
        self._write(
            maestro_root,
            "scratch-bench-01/01-order-list/ac-01-bench.yaml",
            (
                "appId: com.example.app\n"
                "---\n"
                "- runFlow: ../../_nav/open-order-list.yaml\n"
                "- assertVisible: { id: item_price_text }\n"
            ),
        )
        self._write(
            maestro_root,
            "02-adhoc-experiment/ac-01-draft.yaml",
            (
                "appId: com.example.app\n"
                "---\n"
                "- runFlow: ../_nav/open-order-list.yaml\n"
                "- assertVisible: { id: item_price_text }\n"
            ),
        )
        self._write(
            maestro_root,
            "PROJ-202/loose-unstructured-draft.yaml",
            (
                "appId: com.example.app\n"
                "---\n"
                "- runFlow: ../_nav/open-order-list.yaml\n"
                "- assertVisible: { id: item_price_text }\n"
            ),
        )
        self._write(
            maestro_root,
            "draft-single-file.yaml",
            "appId: com.example.app\n---\n- runFlow: _nav/open-order-list.yaml\n",
        )

    def test_matches_by_impact_nav_and_excludes_current_ticket_and_scratch_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            maestro_root = Path(tmp) / ".maestro"
            self._seed_sample_maestro_tree(maestro_root)

            target_dir = maestro_root / "APP-8092"
            primary = suite_runner.find_flows(str(target_dir))
            self.assertEqual(len(primary), 1)

            related = suite_runner.find_related_canonical_flows(
                maestro_root=maestro_root,
                excluded_paths={f["path"] for f in primary},
                excluded_target=str(target_dir),
                impact_nav="open-order-list",
            )
            self.assertEqual(len(related), 1)
            self.assertEqual(related[0]["source_ticket"], "PROJ-101")
            self.assertIn("01-order-list/ac-01-display-all-orders.yaml", related[0]["path"])
            self.assertIn("nav:open-order-list", related[0]["match_reasons"])
            self.assertTrue(related[0]["step_title"].startswith("[Related PROJ-101]"))

    def test_matches_by_impact_domains_and_tags_and_selector_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            maestro_root = Path(tmp) / ".maestro"
            self._seed_sample_maestro_tree(maestro_root)
            target_dir = maestro_root / "APP-8092"

            by_domain = suite_runner.find_related_canonical_flows(
                maestro_root=maestro_root,
                excluded_paths=set(),
                excluded_target=str(target_dir),
                impact_domains="checkout-payment",
            )
            self.assertEqual(len(by_domain), 1)
            self.assertIn("03-checkout-payment/ac-01-apply-discount-code.yaml", by_domain[0]["path"])

            by_tag = suite_runner.find_related_canonical_flows(
                maestro_root=maestro_root,
                excluded_paths=set(),
                excluded_target=str(target_dir),
                impact_domains="@smoke",
            )
            self.assertEqual(len(by_tag), 1)
            self.assertIn("01-order-list/ac-01-display-all-orders.yaml", by_tag[0]["path"])

            by_id = suite_runner.find_related_canonical_flows(
                maestro_root=maestro_root,
                excluded_paths=set(),
                excluded_target=str(target_dir),
                impact_ids="btn_apply_discount",
            )
            self.assertEqual(len(by_id), 1)
            self.assertIn("id:btn_apply_discount", by_id[0]["match_reasons"])

    def test_cli_dry_run_combines_primary_and_related_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            maestro_root = Path(tmp) / ".maestro"
            self._seed_sample_maestro_tree(maestro_root)
            target_dir = maestro_root / "APP-8092"

            res = subprocess.run(
                [
                    sys.executable,
                    str(SUITE_RUNNER_PATH),
                    str(target_dir),
                    "--impact-nav",
                    "_nav/open-order-list.yaml,open-checkout",
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Discovered 3 flows (1 primary, 2 related)", res.stdout)
            self.assertNotIn("scratch-bench-01", res.stdout)
            self.assertNotIn("02-adhoc-experiment", res.stdout)
            self.assertNotIn("loose-unstructured-draft", res.stdout)


if __name__ == "__main__":
    unittest.main()
