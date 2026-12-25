#!/usr/bin/env python3
"""
check-contract-drift.py — Zero-dependency CI gate for SDD + Contract Drift Control.

Validates a CONTRACT.md file against:
1. Frozen contract integrity (Version vs Amendment log; version bump + approver on git diff).
2. §4 API Schemas & Canonical Fixtures (stdlib JSON Schema subset validation + anomaly checks).
3. Fixture-to-ContractTest traceability (test file exists and references fixture; optional --strict-orphans).
4. Kotlin contract symbol drift (optional --src-dir check against §§ 1–3 declarations).

Backward-compatible by default (Opt-In by Presence):
- Legacy CONTRACT.md files without a §4 table exit 0 with a [SKIP] note (fail only under --strict).
- Untouched `DRAFT | FROZEN` status headers emit a warning (exit 0) unless --strict is passed.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

SEMVER_RE = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\b")
VERSION_LINE_RE = re.compile(r"(?:\*\*)?Version(?:\*\*)?\s*:\s*(?:\*\*)?\s*(\d+\.\d+\.\d+)", re.IGNORECASE)
STATUS_LINE_RE = re.compile(r"STATUS\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
KOTLIN_FENCE_RE = re.compile(r"```kotlin\b(.*?)```", re.DOTALL | re.IGNORECASE)
KOTLIN_SYMBOL_RE = re.compile(
    r"^\s*(?:public\s+|internal\s+|private\s+|protected\s+)?"
    r"(?:data\s+class|sealed\s+class|sealed\s+interface|enum\s+class|interface)\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)\b",
    re.MULTILINE,
)
KOTLIN_SRC_DECL_RE = re.compile(
    r"\b(?:class|interface|object)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)

VALID_KINDS = {"happy", "anomaly", "error"}
NA_VALUES = {"", "-", "—", "n/a", "none", "tbd"}
PLACEHOLDER_RE = re.compile(r"<[^>]+>")


@dataclasses.dataclass
class AmendmentRow:
    version: str
    date: str
    change: str
    approved_by: str


@dataclasses.dataclass
class FixtureRow:
    contract_id: str
    endpoint_dto: str
    schema_path: str
    fixture_path: str
    kind: str
    contract_test: str


@dataclasses.dataclass
class ContractDoc:
    status: str  # "DRAFT" | "FROZEN" | "PLACEHOLDER" | "UNKNOWN"
    version: str | None
    amendments: list[AmendmentRow]
    has_section_4: bool
    fixture_rows: list[FixtureRow]
    kotlin_symbols: list[str]


@dataclasses.dataclass
class DriftReport:
    contract: str
    contract_status: str
    version: str | None
    errors: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    skips: list[str] = dataclasses.field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0


def _strip_cell(cell: str) -> str:
    val = cell.strip()
    if len(val) >= 2 and val.startswith("`") and val.endswith("`"):
        val = val[1:-1].strip()
    return val


def _is_na(val: str) -> bool:
    return val.strip().lower() in NA_VALUES


def _is_placeholder(val: str) -> bool:
    cleaned = val.strip()
    return _is_na(cleaned) or bool(PLACEHOLDER_RE.search(cleaned))


def _semver_tuple(ver: str) -> tuple[int, int, int]:
    m = SEMVER_RE.search(ver)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _split_sections(text: str) -> list[tuple[str, str]]:
    matches = list(SECTION_HEADING_RE.finditer(text))
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        title = m.group(1).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections.append((title, text[start:end]))
    return sections


def _parse_markdown_table(body: str) -> list[list[str]]:
    rows: list[list[str]] = []
    header_seen = False
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            if header_seen and rows:
                break
            continue
        cells = [_strip_cell(c) for c in line.strip("|").split("|")]
        # Separator row like |---|---|
        if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
            header_seen = True
            continue
        if not header_seen:
            # First row is header
            header_seen = True
            continue
        rows.append(cells)
    return rows


def parse_contract(text: str) -> ContractDoc:
    # 1. Status
    status = "UNKNOWN"
    m_status = STATUS_LINE_RE.search(text)
    if m_status:
        status_str = m_status.group(1).upper()
        has_draft = "DRAFT" in status_str
        has_frozen = "FROZEN" in status_str
        if has_draft and has_frozen:
            status = "PLACEHOLDER"
        elif has_frozen:
            status = "FROZEN"
        elif has_draft:
            status = "DRAFT"

    # 2. Version
    m_ver = VERSION_LINE_RE.search(text)
    version = m_ver.group(1) if m_ver else None

    # 3. Sections
    sections = _split_sections(text)
    amendments: list[AmendmentRow] = []
    has_section_4 = False
    fixture_rows: list[FixtureRow] = []
    kotlin_symbols: list[str] = []

    for title, body in sections:
        lower_title = title.lower()
        if "amendment log" in lower_title:
            for cells in _parse_markdown_table(body):
                if len(cells) >= 4 and not _is_na(cells[0]):
                    amendments.append(
                        AmendmentRow(
                            version=cells[0],
                            date=cells[1],
                            change=cells[2],
                            approved_by=cells[3],
                        )
                    )
        elif "§4" in title or "api schema" in lower_title or "canonical fixture" in lower_title:
            has_section_4 = True
            for cells in _parse_markdown_table(body):
                if len(cells) < 6:
                    continue
                if _is_na(cells[0]) or _is_placeholder(cells[0]):
                    continue
                fixture_rows.append(
                    FixtureRow(
                        contract_id=cells[0],
                        endpoint_dto=cells[1],
                        schema_path=cells[2],
                        fixture_path=cells[3],
                        kind=cells[4].lower(),
                        contract_test=cells[5],
                    )
                )
        elif any(tag in title for tag in ("§1", "§2", "§3")):
            for block in KOTLIN_FENCE_RE.findall(body):
                for sym in KOTLIN_SYMBOL_RE.findall(block):
                    if sym not in kotlin_symbols:
                        kotlin_symbols.append(sym)

    return ContractDoc(
        status=status,
        version=version,
        amendments=amendments,
        has_section_4=has_section_4,
        fixture_rows=fixture_rows,
        kotlin_symbols=kotlin_symbols,
    )


def _matches_json_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def validate_json_schema(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate a JSON value against a practical JSON Schema / OpenAPI subset."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors

    if instance is None:
        if schema.get("nullable") is True:
            return errors
        expected_type = schema.get("type")
        if expected_type == "null" or (isinstance(expected_type, list) and "null" in expected_type):
            return errors
        if expected_type is not None:
            return [f"{path}: expected {expected_type}, got null"]
        return errors

    expected_type = schema.get("type")
    if expected_type is not None:
        allowed = [expected_type] if isinstance(expected_type, str) else list(expected_type)
        if not any(_matches_json_type(instance, t) for t in allowed):
            errors.append(f"{path}: expected type {expected_type}, got {type(instance).__name__}")
            return errors

    if "enum" in schema and isinstance(schema["enum"], list):
        if instance not in schema["enum"]:
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: value {instance} < minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: value {instance} > maximum {schema['maximum']}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: length {len(instance)} < minLength {schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: string {instance!r} does not match pattern {schema['pattern']!r}")

    if isinstance(instance, dict):
        for req_key in schema.get("required", []):
            if req_key not in instance:
                errors.append(f"{path}: missing required property '{req_key}'")
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in props:
                    errors.append(f"{path}: unexpected additional property '{key}'")
        for key, prop_schema in props.items():
            if key in instance and isinstance(prop_schema, dict):
                errors.extend(validate_json_schema(instance[key], prop_schema, f"{path}.{key}"))

    if isinstance(instance, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(instance):
                errors.extend(validate_json_schema(item, item_schema, f"{path}[{idx}]"))

    return errors


def _run_git(repo_root: pathlib.Path, args: list[str]) -> tuple[int, str, str]:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode, res.stdout, res.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _check_frozen_and_amendments(
    doc: ContractDoc,
    contract_path: pathlib.Path,
    repo_root: pathlib.Path,
    git_base: str | None,
    strict: bool,
    report: DriftReport,
) -> None:
    if doc.status in ("PLACEHOLDER", "UNKNOWN"):
        msg = (
            "CONTRACT.md status is not explicitly set (still 'DRAFT | FROZEN' placeholder or missing). "
            "Set it to either '🔓 DRAFT' or '🔒 FROZEN'."
        )
        if strict:
            report.errors.append(f"[contract-status] {msg}")
        else:
            report.warnings.append(f"[contract-status] {msg}")

    if doc.version and doc.amendments:
        latest_amend = doc.amendments[-1]
        if latest_amend.version != doc.version:
            report.errors.append(
                f"[amendment-log] Declared Version '{doc.version}' does not match latest Amendment log row "
                f"'{latest_amend.version}'."
            )
    elif doc.status == "FROZEN" and not doc.amendments:
        report.errors.append("[amendment-log] FROZEN contract must have at least one row in '## Amendment log'.")

    if git_base and doc.status == "FROZEN":
        try:
            rel_path = contract_path.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            report.warnings.append(
                f"[frozen-guard] Cannot compute relative path for '{contract_path}' under '{repo_root}'; skipped git check."
            )
            return

        rc, diff_out, diff_err = _run_git(repo_root, ["diff", "--name-only", f"{git_base}...HEAD", "--", rel_path])
        if rc != 0:
            report.warnings.append(f"[frozen-guard] git diff against '{git_base}' failed: {diff_err.strip()}")
            return

        # Also check working-tree edits if not committed yet
        rc_wt, wt_out, _ = _run_git(repo_root, ["diff", "--name-only", "--", rel_path])
        modified = bool(diff_out.strip()) or (rc_wt == 0 and bool(wt_out.strip()))
        if not modified:
            return

        rc_show, base_text, _ = _run_git(repo_root, ["show", f"{git_base}:{rel_path}"])
        if rc_show != 0:
            # New file added after git_base — not a modification of an existing frozen contract
            return

        base_doc = parse_contract(base_text)
        if not doc.version or not base_doc.version:
            report.errors.append(
                f"[frozen-guard] FROZEN contract '{rel_path}' modified since '{git_base}', "
                "but Version could not be compared."
            )
            return

        if _semver_tuple(doc.version) <= _semver_tuple(base_doc.version):
            report.errors.append(
                f"[frozen-guard] FROZEN contract '{rel_path}' was modified since '{git_base}' without bumping Version "
                f"(base: {base_doc.version}, current: {doc.version})."
            )

        if not doc.amendments or _is_placeholder(doc.amendments[-1].approved_by):
            report.errors.append(
                f"[frozen-guard] FROZEN contract '{rel_path}' was modified without a named approver "
                "in the latest '## Amendment log' row."
            )


def _load_json(path: pathlib.Path, label: str, report: DriftReport) -> Any | None:
    if not path.is_file():
        report.errors.append(f"[missing-file] {label} not found: '{path}'")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.errors.append(f"[invalid-json] {label} '{path}' is not valid JSON: {exc}")
        return None


def _check_section_4(
    doc: ContractDoc,
    repo_root: pathlib.Path,
    strict: bool,
    strict_orphans: bool,
    report: DriftReport,
) -> None:
    if not doc.has_section_4 or not doc.fixture_rows:
        msg = "§4 API Schemas & Canonical Fixtures not configured (legacy or local-only contract)."
        if strict:
            report.errors.append(f"[section-4-missing] {msg}")
        else:
            report.skips.append(msg)
        return

    registered_fixtures: set[pathlib.Path] = set()
    fixture_dirs: set[pathlib.Path] = set()
    schema_cache: dict[pathlib.Path, Any] = {}

    for row in doc.fixture_rows:
        prefix = f"[{row.contract_id}]"
        if row.kind not in VALID_KINDS:
            report.errors.append(
                f"{prefix} Invalid Kind '{row.kind}'. Expected one of: {', '.join(sorted(VALID_KINDS))}."
            )
            continue

        # Fixture check
        if _is_na(row.fixture_path):
            report.errors.append(f"{prefix} Missing Fixture Path in §4 table.")
            continue
        fix_path = (repo_root / row.fixture_path).resolve()
        registered_fixtures.add(fix_path)
        if fix_path.parent.is_dir():
            fixture_dirs.add(fix_path.parent)
        fixture_data = _load_json(fix_path, f"{prefix} Fixture", report)

        # Schema check
        schema_data = None
        if not _is_na(row.schema_path):
            sch_path = (repo_root / row.schema_path).resolve()
            if sch_path not in schema_cache:
                schema_cache[sch_path] = _load_json(sch_path, f"{prefix} Schema", report)
            schema_data = schema_cache[sch_path]
        elif row.kind == "happy":
            report.errors.append(f"{prefix} 'happy' fixture requires a Schema Path.")

        # Validate fixture against schema
        if fixture_data is not None and isinstance(schema_data, dict):
            violations = validate_json_schema(fixture_data, schema_data)
            if row.kind in ("happy", "error"):
                for v in violations:
                    report.errors.append(f"{prefix} Schema drift in '{row.fixture_path}': {v}")
            elif row.kind == "anomaly" and not violations:
                report.warnings.append(
                    f"{prefix} Anomaly fixture '{row.fixture_path}' satisfies the strict schema without violations; "
                    "verify it actually exercises an unknown/null/edge payload."
                )

        # Contract test traceability check
        if not _is_na(row.contract_test):
            test_path = (repo_root / row.contract_test).resolve()
            if not test_path.is_file():
                report.errors.append(f"{prefix} Contract test file not found: '{row.contract_test}'")
            else:
                test_text = test_path.read_text(encoding="utf-8", errors="replace")
                fixture_name = pathlib.Path(row.fixture_path).name
                if fixture_name not in test_text:
                    report.errors.append(
                        f"{prefix} Contract test '{row.contract_test}' does not reference fixture '{fixture_name}'."
                    )
        else:
            report.errors.append(f"{prefix} Missing Contract Test path for fixture '{row.fixture_path}'.")

    if strict_orphans:
        for fdir in sorted(fixture_dirs):
            for cand in sorted(fdir.glob("*.json")):
                if cand.resolve() not in registered_fixtures:
                    rel_orphan = cand.resolve().relative_to(repo_root.resolve()).as_posix()
                    report.errors.append(
                        f"[orphan-fixture] Unregistered fixture '{rel_orphan}' is not listed in CONTRACT.md §4."
                    )


def _check_kotlin_symbols(
    doc: ContractDoc,
    src_dir: pathlib.Path | None,
    strict: bool,
    report: DriftReport,
) -> None:
    if src_dir is None:
        return
    if not doc.kotlin_symbols:
        report.skips.append("No Kotlin contract symbols declared in §§ 1–3.")
        return
    if not src_dir.is_dir():
        report.errors.append(f"[src-dir] Source directory not found: '{src_dir}'")
        return

    declared_in_src: set[str] = set()
    for kt_file in src_dir.rglob("*.kt"):
        text = kt_file.read_text(encoding="utf-8", errors="replace")
        declared_in_src.update(KOTLIN_SRC_DECL_RE.findall(text))

    for sym in doc.kotlin_symbols:
        if sym not in declared_in_src:
            msg = f"[symbol-drift] Contract symbol '{sym}' from CONTRACT.md §§ 1–3 not found under '{src_dir}'."
            if doc.status == "FROZEN" or strict:
                report.errors.append(msg)
            else:
                report.warnings.append(msg)


def check_contract_drift(
    contract_path: pathlib.Path,
    repo_root: pathlib.Path | None = None,
    src_dir: pathlib.Path | None = None,
    git_base: str | None = None,
    strict: bool = False,
    strict_orphans: bool = False,
) -> DriftReport:
    resolved_contract = contract_path.resolve()
    resolved_root = (repo_root or pathlib.Path.cwd()).resolve()

    if not resolved_contract.is_file():
        return DriftReport(
            contract=str(contract_path),
            contract_status="MISSING",
            version=None,
            errors=[f"[missing-contract] Contract file not found: '{contract_path}'"],
        )

    text = resolved_contract.read_text(encoding="utf-8")
    doc = parse_contract(text)
    report = DriftReport(
        contract=str(contract_path),
        contract_status=doc.status,
        version=doc.version,
    )

    _check_frozen_and_amendments(doc, resolved_contract, resolved_root, git_base, strict, report)
    _check_section_4(doc, resolved_root, strict, strict_orphans, report)
    _check_kotlin_symbols(
        doc,
        (resolved_root / src_dir).resolve() if src_dir and not src_dir.is_absolute() else src_dir,
        strict,
        report,
    )
    return report


def _format_human(report: DriftReport) -> str:
    ver_label = report.version or "unknown"
    verdict = "PASS" if report.passed else "DRIFT DETECTED"
    lines = [
        f"Contract Drift Check: {verdict}",
        f"  File: {report.contract} (Status: {report.contract_status}, Version: {ver_label})",
        f"  Summary: {len(report.errors)} error(s), {len(report.warnings)} warning(s), {len(report.skips)} skip(s)",
    ]
    for skip in report.skips:
        lines.append(f"  [SKIP] {skip}")
    for warn in report.warnings:
        lines.append(f"  [WARN] {warn}")
    for err in report.errors:
        lines.append(f"  [FAIL] {err}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="CI gate verifying CONTRACT.md schemas, canonical fixtures, contract tests, and frozen amendments."
    )
    parser.add_argument("contract", help="Path to plans/<EPIC>/CONTRACT.md")
    parser.add_argument("--repo-root", default=".", help="Repository root for resolving relative paths (default: .)")
    parser.add_argument("--src-dir", default=None, help="Optional Kotlin source directory to verify §§ 1–3 symbols")
    parser.add_argument("--git-base", default=None, help="Optional git base ref (e.g. origin/main) for FROZEN guard")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail on missing §4 table, untouched DRAFT|FROZEN placeholder, or DRAFT symbol drift",
    )
    parser.add_argument(
        "--strict-orphans",
        action="store_true",
        help="Fail if fixture directories contain .json files not registered in CONTRACT.md §4",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)

    report = check_contract_drift(
        contract_path=pathlib.Path(args.contract),
        repo_root=pathlib.Path(args.repo_root),
        src_dir=pathlib.Path(args.src_dir) if args.src_dir else None,
        git_base=args.git_base,
        strict=args.strict,
        strict_orphans=args.strict_orphans,
    )

    if args.as_json:
        payload = {
            "status": "pass" if report.passed else "fail",
            "contract": report.contract,
            "contract_status": report.contract_status,
            "version": report.version,
            "errors": report.errors,
            "warnings": report.warnings,
            "skips": report.skips,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(_format_human(report))

    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
