import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER_PATH = REPO_ROOT / "scripts" / "maestro-mcp-wrapper.py"
SUITE_RUNNER_PATH = REPO_ROOT / "skills" / "test-runner" / "scripts" / "suite-runner.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wrapper = _load_module("maestro_mcp_wrapper", WRAPPER_PATH)
suite_runner = _load_module("suite_runner_wrapper_test", SUITE_RUNNER_PATH)

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]" clickable="false">
    <node class="android.widget.LinearLayout" bounds="[0,0][1080,2400]" clickable="false">
      <node class="android.view.ViewGroup" bounds="[0,0][1080,200]" clickable="false">
        <node class="android.widget.TextView" resource-id="com.example.app:id/toolbar_title" text="Checkout" bounds="[48,80][420,140]" clickable="false" />
        <node class="android.widget.ImageButton" content-desc="Navigate up" bounds="[0,60][120,160]" clickable="true" />
      </node>
      <node class="androidx.constraintlayout.widget.ConstraintLayout" bounds="[0,200][1080,2000]" clickable="false">
        <node class="android.view.View" bounds="[20,220][1060,222]" clickable="false" />
        <node class="android.widget.Button" resource-id="com.example.app:id/btn_pay" text="Pay Now" bounds="[48,1800][1032,1940]" clickable="true" />
        <node class="android.view.View" bounds="[950,240][1030,320]" clickable="true" />
      </node>
    </node>
  </node>
</hierarchy>
"""


class MaestroMcpWrapperTests(unittest.TestCase):
    def test_xml_drops_layout_wrappers_and_keeps_actionable_descendants(self):
        out = wrapper.filter_hierarchy_payload(SAMPLE_XML)
        self.assertIn("kept 4 of 9 nodes (dropped 5 layout wrappers)", out)
        self.assertIn('id=toolbar_title | text="Checkout"', out)
        self.assertIn('desc="Navigate up" | clickable', out)
        self.assertIn('id=btn_pay | text="Pay Now" | clickable', out)
        # Unlabeled clickable node is preserved
        self.assertIn("clickable | bounds=[950,240][1030,320]", out)
        # Pure layout containers must not appear
        self.assertNotIn("FrameLayout", out)
        self.assertNotIn("LinearLayout", out)
        self.assertNotIn("ConstraintLayout", out)
        self.assertNotIn("com.example.app:id/", out)

    def test_json_tree_hierarchy_filtering(self):
        payload = json.dumps({
            "hierarchy": {
                "attributes": {"class": "android.widget.FrameLayout", "bounds": "[0,0][1080,2400]"},
                "children": [
                    {
                        "attributes": {"class": "android.view.ViewGroup", "clickable": "false"},
                        "children": [
                            {
                                "attributes": {
                                    "resource-id": "com.example.app:id/et_voucher",
                                    "hintText": "Enter promo code",
                                    "clickable": "true",
                                    "bounds": "[40,400][700,520]",
                                },
                                "children": [],
                            },
                            {
                                "attributes": {"class": "android.view.View", "clickable": "false"},
                                "children": [],
                            },
                        ],
                    }
                ],
            }
        })
        out = wrapper.filter_hierarchy_payload(payload)
        self.assertIn("kept 1 of 4 nodes (dropped 3 layout wrappers)", out)
        self.assertIn('id=et_voucher | desc="Enter promo code" | clickable | bounds=[40,400][700,520]', out)

    def test_csv_hierarchy_filtering(self):
        csv_text = (
            "element_num,depth,bounds,attributes\n"
            '0,0,"[0,0][1080,2400]","class=android.widget.FrameLayout; clickable=false"\n'
            '1,1,"[0,0][1080,2400]","class=android.view.ViewGroup; clickable=false"\n'
            '2,2,"[48,600][1032,720]","resource-id=com.example.app:id/btn_login; text=Sign In; clickable=true"\n'
            '3,2,"[900,80][1020,180]","accessibilityText=Close; clickable=true"\n'
        )
        out = wrapper.filter_hierarchy_payload(csv_text)
        self.assertIn("kept 2 of 4 nodes (dropped 2 layout wrappers)", out)
        self.assertIn('id=btn_login | text="Sign In" | clickable | bounds=[48,600][1032,720]', out)
        self.assertIn('desc="Close" | clickable | bounds=[900,80][1020,180]', out)

    def test_fail_open_on_non_hierarchy_and_raw_env_bypass(self):
        plain = "Device emulator-5554 is not responding."
        self.assertEqual(wrapper.filter_hierarchy_payload(plain), plain)

        old = os.environ.get("MAESTRO_WRAPPER_RAW")
        try:
            os.environ["MAESTRO_WRAPPER_RAW"] = "1"
            self.assertEqual(wrapper.filter_hierarchy_payload(SAMPLE_XML), SAMPLE_XML)
        finally:
            if old is None:
                os.environ.pop("MAESTRO_WRAPPER_RAW", None)
            else:
                os.environ["MAESTRO_WRAPPER_RAW"] = old

    def test_max_nodes_cap_prioritizes_labeled_clickable_nodes(self):
        nodes_xml = ["<hierarchy>"]
        for i in range(10):
            nodes_xml.append(f'<node class="android.view.View" bounds="[0,{i}][10,{i+1}]" clickable="true" />')
        nodes_xml.append(
            '<node class="android.widget.Button" resource-id="com.app:id/btn_submit" text="Submit" bounds="[0,500][200,600]" clickable="true" />'
        )
        nodes_xml.append("</hierarchy>")
        out = wrapper.filter_hierarchy_payload("\n".join(nodes_xml), max_nodes=3)
        self.assertIn("capped 8 lower-priority nodes", out)
        self.assertIn('id=btn_submit | text="Submit" | clickable', out)

    def test_cli_filter_mode_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "dump.xml"
            xml_path.write_text(SAMPLE_XML, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(WRAPPER_PATH), "--filter", str(xml_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("kept 4 of 9 nodes", proc.stdout)
            self.assertIn('id=btn_pay | text="Pay Now"', proc.stdout)

    def test_e2e_stdio_mcp_proxy_filters_only_inspect_tools(self):
        mock_server_code = r'''
import json, sys
XML = """<hierarchy>
  <node class="android.widget.FrameLayout" clickable="false">
    <node class="android.view.ViewGroup" clickable="false">
      <node resource-id="com.app:id/btn_ok" text="Confirm" clickable="true" bounds="[10,20][300,100]" />
    </node>
  </node>
</hierarchy>"""
for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    method = req.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05"}}
    elif method == "tools/call":
        name = req["params"]["name"]
        if name == "inspect_screen":
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": XML}]}}
        elif name == "run":
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "<raw_unchanged_payload>"}]}}
        else:
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "ok"}]}}
    else:
        continue
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
'''
        with tempfile.TemporaryDirectory() as tmp:
            mock_srv = Path(tmp) / "mock_maestro_mcp.py"
            mock_srv.write_text(mock_server_code, encoding="utf-8")

            requests = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "inspect_screen", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "run", "arguments": {"flow": "- tapOn: Confirm"}}}),
            ]) + "\n"

            proc = subprocess.run(
                [sys.executable, str(WRAPPER_PATH), "--maestro-cmd", f"{sys.executable} {mock_srv}"],
                input=requests,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            resps = [json.loads(ln) for ln in proc.stdout.strip().splitlines()]
            self.assertEqual(len(resps), 3)
            self.assertEqual(resps[0]["result"]["protocolVersion"], "2024-11-05")

            # inspect_screen response was filtered
            inspect_txt = resps[1]["result"]["content"][0]["text"]
            self.assertIn("kept 1 of 3 nodes (dropped 2 layout wrappers)", inspect_txt)
            self.assertIn('id=btn_ok | text="Confirm" | clickable', inspect_txt)
            self.assertNotIn("FrameLayout", inspect_txt)

            # non-inspect tool (`run`) passed through completely untouched
            run_txt = resps[2]["result"]["content"][0]["text"]
            self.assertEqual(run_txt, "<raw_unchanged_payload>")

    def test_e2e_stdio_mcp_proxy_circuit_breaker_warns_and_blocks_excess_inspects(self):
        mock_server_code = r'''
import json, sys
XML = """<hierarchy>
  <node resource-id="com.app:id/btn_ok" text="Confirm" clickable="true" bounds="[10,20][300,100]" />
</hierarchy>"""
for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    if req.get("method") == "tools/call":
        name = req["params"]["name"]
        txt = XML if name == "inspect_screen" else "run-ok"
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": txt}]}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
'''
        with tempfile.TemporaryDirectory() as tmp:
            mock_srv = Path(tmp) / "mock_maestro_mcp.py"
            mock_srv.write_text(mock_server_code, encoding="utf-8")

            requests = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "inspect_screen", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "inspect_screen", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "inspect_screen", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "run", "arguments": {"flow": "- tapOn: Confirm"}}}),
            ]) + "\n"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(WRAPPER_PATH),
                    "--max-inspects",
                    "2",
                    "--maestro-cmd",
                    f"{sys.executable} {mock_srv}",
                ],
                input=requests,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            resps = {r["id"]: r for r in (json.loads(ln) for ln in proc.stdout.strip().splitlines())}
            self.assertEqual(len(resps), 4)

            # Call 2 hits warning threshold (2/2)
            self.assertIn("WARNING: inspect_screen budget 2/2", resps[2]["result"]["content"][0]["text"])
            # Call 3 is short-circuited by circuit breaker
            self.assertTrue(resps[3]["result"].get("isError"))
            self.assertIn("CIRCUIT BREAKER: inspect_screen limit (2)", resps[3]["result"]["content"][0]["text"])
            # Non-inspect tool `run` still passes through after circuit breaker trips
            self.assertEqual(resps[4]["result"]["content"][0]["text"], "run-ok")

    def test_e2e_stdio_mcp_proxy_clears_pending_id_on_jsonrpc_error(self):
        mock_server_code = r'''
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    if req.get("method") == "tools/call":
        name = req["params"]["name"]
        if name == "inspect_screen":
            resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "device disconnected"}}
        else:
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "<hierarchy><node text=\"Raw\" /></hierarchy>"}]}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
'''
        with tempfile.TemporaryDirectory() as tmp:
            mock_srv = Path(tmp) / "mock_maestro_mcp_err.py"
            mock_srv.write_text(mock_server_code, encoding="utf-8")

            # Reuse id=1 for a subsequent non-inspect call after inspect_screen returns JSON-RPC error
            requests = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "inspect_screen", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "run", "arguments": {"flow": "- tapOn: OK"}}}),
            ]) + "\n"

            proc = subprocess.run(
                [sys.executable, str(WRAPPER_PATH), "--maestro-cmd", f"{sys.executable} {mock_srv}"],
                input=requests,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            resps = [json.loads(ln) for ln in proc.stdout.strip().splitlines()]
            self.assertEqual(len(resps), 2)
            self.assertIn("error", resps[0])
            # Reused id=1 on `run` must NOT be treated as a pending inspect_screen response
            self.assertEqual(resps[1]["result"]["content"][0]["text"], '<hierarchy><node text="Raw" /></hierarchy>')

    def test_suite_runner_select_digest_nodes_keeps_unlabeled_clickable(self):
        nodes = [
            {"id": "", "text": "", "desc": "", "clickable": False, "bounds": "[0,0][100,100]"},
            {"id": "", "text": "", "desc": "", "clickable": True, "bounds": "[900,40][980,120]"},
            {"id": "btn_save", "text": "Save", "desc": "", "clickable": True, "bounds": "[20,500][200,580]"},
        ]
        selected = suite_runner._select_digest_nodes(nodes, "Element not found: btn_save", max_nodes=45)
        self.assertEqual(len(selected), 2)
        self.assertTrue(any(n["bounds"] == "[900,40][980,120]" and n["clickable"] for n in selected))
        self.assertTrue(any(n["id"] == "btn_save" for n in selected))


if __name__ == "__main__":
    unittest.main()
