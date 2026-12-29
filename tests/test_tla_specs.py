import importlib.util
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = REPO_ROOT / "specs" / "tla"
VERIFY_TLA_PATH = SPEC_DIR / "verify_tla.py"

_spec = importlib.util.spec_from_file_location("verify_tla_mod", VERIFY_TLA_PATH)
verify_tla = importlib.util.module_from_spec(_spec)
sys.modules["verify_tla_mod"] = verify_tla
_spec.loader.exec_module(verify_tla)


SAMPLE_TLC_PASS = """
TLC2 Version 2.18 of Day Month 2024
Running breadth-first search Model-Checking with fp 42 and seed 123 with 4 workers on 8 cores
Model checking completed. No error has been found.
2056 states generated, 642 distinct states found, 0 states left on queue.
The depth of the complete state graph search is 14.
"""

SAMPLE_TLC_INVARIANT_FAIL = """
TLC2 Version 2.18 of Day Month 2024
Error: Invariant DeviceMutualExclusion is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\\ pc = [A1 |-> "Idle", A2 |-> "Idle"]
/\\ activeDevice = [A1 |-> "NONE", A2 |-> "NONE"]

State 2: <BlindWriteLockFile line 92, col 5 to line 98, col 30 of module MultiAgentLocks>
/\\ pc = [A1 |-> "ParentInstalling", A2 |-> "ParentInstalling"]
/\\ activeDevice = [A1 |-> "D1", A2 |-> "D1"]

180 states generated, 92 distinct states found, 18 states left on queue.
"""


class TlaSpecsAndCheckerTests(unittest.TestCase):
    def test_tla_and_cfg_files_are_well_formed_and_aligned(self):
        for mod_name in ("MultiAgentLocks", "SingleFlightRefresh"):
            tla_file = SPEC_DIR / f"{mod_name}.tla"
            cfg_file = SPEC_DIR / f"{mod_name}.cfg"
            self.assertTrue(tla_file.is_file(), f"Missing {tla_file}")
            self.assertTrue(cfg_file.is_file(), f"Missing {cfg_file}")

            tla_text = tla_file.read_text(encoding="utf-8")
            cfg_text = cfg_file.read_text(encoding="utf-8")

            self.assertRegex(tla_text, rf"----\s+MODULE\s+{mod_name}\s+----")
            self.assertRegex(tla_text, r"====\s*$")
            self.assertIn("SPECIFICATION Spec", cfg_text)

            # Every INVARIANT declared in .cfg must be defined in .tla
            in_inv = False
            cfg_invariants = []
            for raw in cfg_text.splitlines():
                line = raw.strip()
                if not line or line.startswith("\\*"):
                    continue
                if line.startswith("INVARIANTS"):
                    in_inv = True
                    continue
                if re.match(r"^(SPECIFICATION|CONSTANTS|PROPERTIES)\b", line):
                    in_inv = False
                    continue
                if in_inv:
                    cfg_invariants.append(line)

            self.assertGreaterEqual(len(cfg_invariants), 3)
            for inv in cfg_invariants:
                self.assertRegex(
                    tla_text,
                    rf"(?m)^{re.escape(inv)}\s*==",
                    f"Invariant '{inv}' from {cfg_file.name} not defined in {tla_file.name}",
                )

    def test_exhaustive_bfs_passes_multi_agent_locks_and_single_flight_refresh(self):
        locks_res = verify_tla.check_multi_agent_locks_bfs(buggy_toctou=False)
        self.assertTrue(locks_res.passed, verify_tla.render_result(locks_res))
        self.assertGreater(locks_res.distinct_states, 1000)

        refresh_res = verify_tla.check_single_flight_refresh_bfs()
        self.assertTrue(refresh_res.passed, verify_tla.render_result(refresh_res))
        self.assertGreater(refresh_res.distinct_states, 50)

    def test_legacy_toctou_bug_model_produces_counterexample_trace(self):
        bug_res = verify_tla.check_multi_agent_locks_bfs(buggy_toctou=True)
        self.assertFalse(bug_res.passed)
        self.assertEqual(bug_res.violated_invariant, "DeviceMutualExclusion")
        self.assertGreaterEqual(len(bug_res.trace), 5)
        self.assertTrue(any("BlindWriteLockFile" in step for step in bug_res.trace))

    def test_tlc_output_parser_handles_pass_and_counterexample_compactly(self):
        ok = verify_tla.parse_tlc_output("MultiAgentLocks", SAMPLE_TLC_PASS, returncode=0)
        self.assertTrue(ok.passed)
        self.assertEqual(ok.distinct_states, 642)
        self.assertEqual(ok.generated_states, 2056)

        fail = verify_tla.parse_tlc_output("MultiAgentLocks", SAMPLE_TLC_INVARIANT_FAIL, returncode=12)
        self.assertFalse(fail.passed)
        self.assertEqual(fail.violated_invariant, "DeviceMutualExclusion")
        self.assertEqual(len(fail.trace), 2)
        self.assertIn("State 2", fail.trace[1])

    def test_verify_tla_cli_json_and_demonstrate_bug(self):
        proc = subprocess.run(
            [sys.executable, str(VERIFY_TLA_PATH), "--mode", "python", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["passed"])
        self.assertEqual(len(payload["results"]), 2)

        demo = subprocess.run(
            [sys.executable, str(VERIFY_TLA_PATH), "--demonstrate-bug"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("DeviceMutualExclusion", demo.stdout)


if __name__ == "__main__":
    unittest.main()
