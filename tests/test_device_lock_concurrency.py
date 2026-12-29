import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SUITE_RUNNER_PATH = REPO_ROOT / "skills" / "test-runner" / "scripts" / "suite-runner.py"
QUEUE_MONITOR_PATH = REPO_ROOT / "skills" / "flow-queue" / "scripts" / "queue-monitor.py"

_sr_spec = importlib.util.spec_from_file_location("suite_runner_lock_mod", SUITE_RUNNER_PATH)
suite_runner = importlib.util.module_from_spec(_sr_spec)
sys.modules["suite_runner_lock_mod"] = suite_runner
_sr_spec.loader.exec_module(suite_runner)

_qm_spec = importlib.util.spec_from_file_location("queue_monitor_lock_mod", QUEUE_MONITOR_PATH)
queue_monitor = importlib.util.module_from_spec(_qm_spec)
sys.modules["queue_monitor_lock_mod"] = queue_monitor
_qm_spec.loader.exec_module(queue_monitor)


WORKER_CONTEND_SCRIPT = """
import importlib.util, json, os, sys, time
from pathlib import Path

suite_runner_path, lock_dir, device_id, barrier_file = sys.argv[1:5]
spec = importlib.util.spec_from_file_location("sr", suite_runner_path)
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)
sr.DEVICE_LOCK_DIR = Path(lock_dir)

# Spin-wait until barrier_file appears so all workers contend simultaneously
deadline = time.time() + 5.0
while not os.path.exists(barrier_file) and time.time() < deadline:
    time.sleep(0.002)

ok, data = sr.try_acquire_device_lock(device_id, target=f"worker-{os.getpid()}")
if ok:
    # Hold lock long enough that all concurrent contenders overlap
    time.sleep(0.15)
print(json.dumps({"pid": os.getpid(), "acquired": ok, "owner": (data or {}).get("pid")}))
"""


class DeviceLockConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.lock_dir = Path(self._tmp.name) / "device_locks"
        self._orig_sr_dir = suite_runner.DEVICE_LOCK_DIR
        self._orig_qm_dir = queue_monitor.LOCK_DIR
        suite_runner.DEVICE_LOCK_DIR = self.lock_dir
        queue_monitor.LOCK_DIR = self.lock_dir

    def tearDown(self):
        suite_runner.DEVICE_LOCK_DIR = self._orig_sr_dir
        queue_monitor.LOCK_DIR = self._orig_qm_dir
        self._tmp.cleanup()

    def test_atomic_acquire_prevents_foreign_overwrite(self):
        # Simulate an active foreign process (parent PID / init or spawned sleeper) holding the device
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
        try:
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            lock_file = self.lock_dir / "emulator-5554.lock"
            lock_file.write_text(
                json.dumps(
                    {
                        "device_id": "emulator-5554",
                        "pid": sleeper.pid,
                        "target": "PAY-101",
                        "acquired_at": time.time(),
                    }
                ),
                encoding="utf-8",
            )

            ok, holder = suite_runner.try_acquire_device_lock("emulator-5554", target="APP-105")
            self.assertFalse(ok)
            self.assertEqual(holder["pid"], sleeper.pid)

            # Even legacy acquire_device_lock() must refuse to overwrite an active foreign lease
            self.assertFalse(suite_runner.acquire_device_lock("emulator-5554", target="APP-105"))
            on_disk = json.loads(lock_file.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["pid"], sleeper.pid)
            self.assertEqual(on_disk["target"], "PAY-101")
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=5)

    def test_multiprocess_contention_allows_exactly_one_winner(self):
        barrier = Path(self._tmp.name) / "go.barrier"
        procs = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    WORKER_CONTEND_SCRIPT,
                    str(SUITE_RUNNER_PATH),
                    str(self.lock_dir),
                    "emulator-5554",
                    str(barrier),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(6)
        ]
        time.sleep(0.08)
        barrier.write_text("go", encoding="utf-8")

        results = []
        for p in procs:
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 0, err)
            results.append(json.loads(out.strip()))

        winners = [r for r in results if r["acquired"]]
        self.assertEqual(len(winners), 1, f"Expected exactly 1 winner under contention, got: {results}")
        winner_pid = winners[0]["pid"]
        for r in results:
            self.assertEqual(r["owner"], winner_pid)

    def test_parent_to_terminal_child_handoff_and_safe_parent_cleanup(self):
        parent_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
        try:
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            lock_file = self.lock_dir / "emulator-5556.lock"
            lock_file.write_text(
                json.dumps(
                    {
                        "device_id": "emulator-5556",
                        "pid": parent_proc.pid,
                        "target": "PAY-202",
                        "acquired_at": time.time(),
                        "handoff_until": time.time() + 30.0,
                    }
                ),
                encoding="utf-8",
            )

            # Unrelated process WITHOUT inherited_lock_pid is rejected
            ok_stranger, _ = suite_runner.try_acquire_device_lock("emulator-5556", target="STRANGER")
            self.assertFalse(ok_stranger)

            # Terminal child WITH inherited_lock_pid == parent_proc.pid atomically takes over
            ok_child, child_lease = suite_runner.try_acquire_device_lock(
                "emulator-5556",
                target="PAY-202",
                owned_pids={os.getpid(), parent_proc.pid},
            )
            self.assertTrue(ok_child)
            self.assertEqual(child_lease["pid"], os.getpid())
            self.assertNotIn("handoff_until", child_lease)

            # queue-monitor sees only *.lock (ignores hidden .gate files)
            visible_locks = queue_monitor.read_device_locks()
            self.assertEqual(list(visible_locks.keys()), ["emulator-5556"])
            self.assertEqual(visible_locks["emulator-5556"]["pid"], os.getpid())

            suite_runner.release_device_lock("emulator-5556")
            self.assertIsNone(suite_runner.get_device_lock_info("emulator-5556"))
        finally:
            parent_proc.terminate()
            parent_proc.wait(timeout=5)

    def test_no_wait_handoff_grace_protects_dead_parent_until_expiry(self):
        # Spawn and wait for exit so we get a guaranteed-dead PID
        short_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        short_proc.wait(timeout=5)
        dead_pid = short_proc.pid

        self.lock_dir.mkdir(parents=True, exist_ok=True)
        lock_file = self.lock_dir / "emulator-5558.lock"
        now = time.time()
        lock_file.write_text(
            json.dumps(
                {
                    "device_id": "emulator-5558",
                    "pid": dead_pid,
                    "target": "NOWAIT-1",
                    "acquired_at": now,
                    "handoff_until": now + 20.0,
                }
            ),
            encoding="utf-8",
        )

        # Active handoff_until protects lease even after --no-wait parent exits
        ok_early, _ = suite_runner.try_acquire_device_lock("emulator-5558", target="CONTENDER")
        self.assertFalse(ok_early)
        self.assertIn("emulator-5558", queue_monitor.read_device_locks())

        # Once handoff_until expires and PID is dead, atomic CAS reclaims the stale lease cleanly
        lock_file.write_text(
            json.dumps(
                {
                    "device_id": "emulator-5558",
                    "pid": dead_pid,
                    "target": "NOWAIT-1",
                    "acquired_at": now - 40.0,
                    "handoff_until": now - 1.0,
                }
            ),
            encoding="utf-8",
        )
        ok_reclaim, reclaimed = suite_runner.try_acquire_device_lock("emulator-5558", target="RECLAIMER")
        self.assertTrue(ok_reclaim)
        self.assertEqual(reclaimed["pid"], os.getpid())
        suite_runner.release_device_lock("emulator-5558")


if __name__ == "__main__":
    unittest.main()
