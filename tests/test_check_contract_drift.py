from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check-contract-drift.py"

_spec = importlib.util.spec_from_file_location("check_contract_drift", SCRIPT_PATH)
drift = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = drift
_spec.loader.exec_module(drift)

ORDER_SCHEMA = {
    "type": "object",
    "required": ["id", "status", "totalCents", "items"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "status": {"type": "string", "enum": ["ACTIVE", "PAUSED", "EXPIRED"]},
        "totalCents": {"type": "integer", "minimum": 0},
        "note": {"type": "string", "nullable": True},
        "couponCode": {"type": ["string", "null"]},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["sku", "qty"],
                "properties": {
                    "sku": {"type": "string"},
                    "qty": {"type": "integer", "minimum": 1},
                },
            },
        },
    },
}

ERROR_SCHEMA = {
    "type": "object",
    "required": ["code", "message"],
    "properties": {
        "code": {"type": "string"},
        "message": {"type": "string"},
    },
}


def _write(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _write_json(root: Path, rel: str, payload: dict) -> Path:
    return _write(root, rel, json.dumps(payload, indent=2))


def _make_contract(
    status_line: str = "STATUS: 🔒 FROZEN",
    version: str = "1.0.0",
    amendment_rows: str = "| 1.0.0 | 2026-12-20 | Initial | @lead |",
    section_4: str | None = None,
) -> str:
    default_s4 = """## §4 API Schemas & Canonical Fixtures (Drift Control Gate)

| Contract ID | Endpoint / DTO | Schema Path | Fixture Path | Kind | Contract Test |
|---|---|---|---|---|---|
| C-01 | `GET /v1/orders` → `OrderDto` | `contracts/schemas/order.schema.json` | `app/src/test/resources/fixtures/orders/order_happy.json` | `happy` | `app/src/test/java/com/app/orders/OrderContractTest.kt` |
| C-02 | `GET /v1/orders` → `OrderDto` | `contracts/schemas/order.schema.json` | `app/src/test/resources/fixtures/orders/order_unknown_status.json` | `anomaly` | `app/src/test/java/com/app/orders/OrderContractTest.kt` |
| C-03 | `GET /v1/orders` → `ErrorDto` | `contracts/schemas/error.schema.json` | `app/src/test/resources/fixtures/orders/order_500.json` | `error` | `app/src/test/java/com/app/orders/OrderContractTest.kt` |
"""
    s4_block = default_s4 if section_4 is None else section_4
    return f"""# Technical Contract — ORDERS

> {status_line}

- **Version:** {version}  ·  **Owner:** @dev

## §1 Shared Data Models

```kotlin
data class OrderSummary(val id: String)
enum class OrderState {{ ACTIVE, PAUSED, EXPIRED, UNKNOWN }}
```

## §2 Shared Interfaces

```kotlin
interface OrderRepository {{
    suspend fun fetchOrder(id: String): OrderSummary
}}
```

## §3 Shared UI State

```kotlin
data class OrderUiState(val order: OrderSummary? = null)
```

{s4_block}

## Amendment log

| Version | Date | Change | Approved by |
|---------|------|--------|-------------|
{amendment_rows}
"""


def _seed_valid_repo(root: Path, contract_text: str | None = None) -> Path:
    _write_json(root, "contracts/schemas/order.schema.json", ORDER_SCHEMA)
    _write_json(root, "contracts/schemas/error.schema.json", ERROR_SCHEMA)
    _write_json(
        root,
        "app/src/test/resources/fixtures/orders/order_happy.json",
        {
            "id": "ord-1",
            "status": "ACTIVE",
            "totalCents": 1500,
            "note": None,
            "couponCode": None,
            "items": [{"sku": "SKU-1", "qty": 2}],
        },
    )
    _write_json(
        root,
        "app/src/test/resources/fixtures/orders/order_unknown_status.json",
        {
            "id": "ord-2",
            "status": "FUTURE_STATUS_V9",
            "totalCents": 1500,
            "items": [{"sku": "SKU-1", "qty": 1}],
        },
    )
    _write_json(
        root,
        "app/src/test/resources/fixtures/orders/order_500.json",
        {"code": "INTERNAL_ERROR", "message": "Upstream timeout"},
    )
    _write(
        root,
        "app/src/test/java/com/app/orders/OrderContractTest.kt",
        """
        class OrderContractTest {
            val happy = "order_happy.json"
            val unknown = "order_unknown_status.json"
            val err = "order_500.json"
        }
        """,
    )
    _write(
        root,
        "app/src/main/java/com/app/orders/OrderModels.kt",
        """
        data class OrderSummary(val id: String)
        enum class OrderState { ACTIVE, PAUSED, EXPIRED, UNKNOWN }
        interface OrderRepository { suspend fun fetchOrder(id: String): OrderSummary }
        data class OrderUiState(val order: OrderSummary? = null)
        """,
    )
    return _write(root, "plans/ORDERS/CONTRACT.md", contract_text or _make_contract())


class CheckContractDriftTests(unittest.TestCase):
    def test_valid_frozen_contract_passes_all_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            report = drift.check_contract_drift(
                contract,
                repo_root=root,
                src_dir=root / "app/src/main",
                strict=True,
                strict_orphans=True,
            )
            self.assertTrue(report.passed, report.errors)
            self.assertEqual(report.warnings, [])
            self.assertEqual(report.skips, [])

    def test_legacy_contract_without_section_4_skips_cleanly_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _write(
                root,
                "plans/LEGACY/CONTRACT.md",
                _make_contract(
                    status_line="STATUS: 🔓 DRAFT | 🔒 FROZEN",
                    section_4="",
                ),
            )
            # Default (backward-compatible) mode exits clean with skip + warning
            report = drift.check_contract_drift(contract, repo_root=root)
            self.assertTrue(report.passed, report.errors)
            self.assertEqual(len(report.skips), 1)
            self.assertTrue(any("DRAFT | FROZEN" in w for w in report.warnings))

            # Strict mode rejects both untouched status and missing §4
            strict_report = drift.check_contract_drift(contract, repo_root=root, strict=True)
            self.assertFalse(strict_report.passed)
            self.assertTrue(any("[contract-status]" in e for e in strict_report.errors))
            self.assertTrue(any("[section-4-missing]" in e for e in strict_report.errors))

    def test_version_mismatch_with_amendment_log_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(
                root,
                _make_contract(
                    version="1.1.0",
                    amendment_rows="| 1.0.0 | 2026-12-20 | Initial | @lead |",
                ),
            )
            report = drift.check_contract_drift(contract, repo_root=root)
            self.assertFalse(report.passed)
            self.assertTrue(any("[amendment-log]" in e for e in report.errors))

    def test_happy_fixture_schema_drift_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            # Corrupt happy fixture: bad enum, bool instead of int, extra unknown field, missing item qty
            _write_json(
                root,
                "app/src/test/resources/fixtures/orders/order_happy.json",
                {
                    "id": "",
                    "status": "INVALID_STATUS",
                    "totalCents": True,
                    "unexpected": 123,
                    "items": [{"sku": "SKU-1"}],
                },
            )
            report = drift.check_contract_drift(contract, repo_root=root)
            self.assertFalse(report.passed)
            joined = "\n".join(report.errors)
            self.assertIn("minLength", joined)
            self.assertIn("not in enum", joined)
            self.assertIn("expected type integer", joined)
            self.assertIn("unexpected additional property 'unexpected'", joined)
            self.assertIn("missing required property 'qty'", joined)

    def test_anomaly_fixture_matching_strict_schema_emits_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            # Overwrite anomaly fixture with a totally valid happy payload
            _write_json(
                root,
                "app/src/test/resources/fixtures/orders/order_unknown_status.json",
                {
                    "id": "ord-2",
                    "status": "ACTIVE",
                    "totalCents": 1500,
                    "items": [{"sku": "SKU-1", "qty": 1}],
                },
            )
            report = drift.check_contract_drift(contract, repo_root=root)
            self.assertTrue(report.passed, report.errors)
            self.assertTrue(any("Anomaly fixture" in w for w in report.warnings))

    def test_unreferenced_fixture_in_contract_test_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            _write(
                root,
                "app/src/test/java/com/app/orders/OrderContractTest.kt",
                'class OrderContractTest { val happy = "order_happy.json" }',
            )
            report = drift.check_contract_drift(contract, repo_root=root)
            self.assertFalse(report.passed)
            self.assertTrue(any("order_unknown_status.json" in e for e in report.errors))
            self.assertTrue(any("order_500.json" in e for e in report.errors))

    def test_strict_orphans_detects_unregistered_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            _write_json(root, "app/src/test/resources/fixtures/orders/stray.json", {"x": 1})
            report = drift.check_contract_drift(contract, repo_root=root, strict_orphans=True)
            self.assertFalse(report.passed)
            self.assertTrue(any("[orphan-fixture]" in e and "stray.json" in e for e in report.errors))

    def test_kotlin_symbol_drift_error_on_frozen_warning_on_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            # Remove OrderUiState from Kotlin source
            _write(
                root,
                "app/src/main/java/com/app/orders/OrderModels.kt",
                "data class OrderSummary(val id: String)\nenum class OrderState { UNKNOWN }\ninterface OrderRepository\n",
            )
            frozen_report = drift.check_contract_drift(contract, repo_root=root, src_dir=root / "app/src/main")
            self.assertFalse(frozen_report.passed)
            self.assertTrue(any("OrderUiState" in e for e in frozen_report.errors))

            # Switch to DRAFT: missing symbol is warning, not error
            _write(root, "plans/ORDERS/CONTRACT.md", _make_contract(status_line="STATUS: 🔓 DRAFT"))
            draft_report = drift.check_contract_drift(contract, repo_root=root, src_dir=root / "app/src/main")
            self.assertTrue(draft_report.passed, draft_report.errors)
            self.assertTrue(any("OrderUiState" in w for w in draft_report.warnings))

    def test_git_base_frozen_contract_requires_version_bump_and_approver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)

            contract = _seed_valid_repo(root)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=root, check=True)
            base_ref = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

            # Modify frozen contract without version bump
            _write(root, "plans/ORDERS/CONTRACT.md", _make_contract() + "\n// sneaky edit\n")
            report_unbumped = drift.check_contract_drift(contract, repo_root=root, git_base=base_ref)
            self.assertFalse(report_unbumped.passed)
            self.assertTrue(any("without bumping Version" in e for e in report_unbumped.errors))

            # Bump version + add approver -> passes
            bumped = _make_contract(
                version="1.1.0",
                amendment_rows=(
                    "| 1.0.0 | 2026-12-20 | Initial | @lead |\n"
                    "| 1.1.0 | 2026-12-25 | Add note field | @tech-lead |"
                ),
            )
            _write(root, "plans/ORDERS/CONTRACT.md", bumped)
            report_bumped = drift.check_contract_drift(contract, repo_root=root, git_base=base_ref)
            self.assertTrue(report_bumped.passed, report_bumped.errors)

    def test_cli_json_output_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contract = _seed_valid_repo(root)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = drift.main([str(contract), "--repo-root", str(root), "--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["status"], "pass")
            self.assertEqual(parsed["version"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
