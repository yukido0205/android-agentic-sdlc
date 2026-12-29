#!/usr/bin/env python3
"""specs/tla/verify_tla.py — Maintainer/CI TLA+ & Exhaustive Finite-State Model Checker.

Supports two execution backends (zero external Python dependencies):
1. Official TLC (`java -cp tla2tools.jar tlc2.TLC`) when Java + `tla2tools.jar` are installed,
   with a token-efficient counterexample parser (< 30 lines output) and auto cleanup of `states/`.
2. Built-in Pure-Python Exhaustive BFS Model Checker mirroring `MultiAgentLocks.tla` and
   `SingleFlightRefresh.tla`, enabling sub-second (< 0.5s) verification in environments
   without a local Java runtime—plus `--demonstrate-bug` to reproduce the exact TOCTOU
   counterexample trace from the legacy `suite-runner.py` check-then-write device lock.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SPEC_DIR = Path(__file__).resolve().parent
DEFAULT_SPECS = [
    ("MultiAgentLocks", SPEC_DIR / "MultiAgentLocks.tla", SPEC_DIR / "MultiAgentLocks.cfg"),
    ("SingleFlightRefresh", SPEC_DIR / "SingleFlightRefresh.tla", SPEC_DIR / "SingleFlightRefresh.cfg"),
]

TLC_FINISHED_OK_RE = re.compile(r"Model checking completed\. No error has been found\.")
TLC_INVARIANT_ERR_RE = re.compile(r"Error:\s*Invariant\s+([A-Za-z0-9_]+)\s+is violated\.")
TLC_DEADLOCK_ERR_RE = re.compile(r"Error:\s*Deadlock reached\.")
TLC_STATES_RE = re.compile(r"(\d+)\s+states generated,\s+(\d+)\s+distinct states found")
TLC_STATE_HDR_RE = re.compile(r"^State\s+(\d+):\s*(.+)$")


@dataclass
class VerificationResult:
    name: str
    backend: str
    passed: bool
    distinct_states: int = 0
    generated_states: int = 0
    violated_invariant: Optional[str] = None
    trace: List[str] = field(default_factory=list)
    error_message: Optional[str] = None


def find_tlc_runtime(explicit_jar: Optional[str] = None) -> Optional[Tuple[str, Path]]:
    """Locate (java_bin, tla2tools_jar) if both exist and Java is runnable."""
    candidates: List[Path] = []
    if explicit_jar:
        candidates.append(Path(explicit_jar).expanduser())
    env_jar = os.environ.get("TLA2TOOLS_JAR", "").strip()
    if env_jar:
        candidates.append(Path(env_jar).expanduser())
    candidates.extend(
        [
            Path.home() / ".cache" / "android-sdlc" / "tla2tools.jar",
            Path("/opt/homebrew/opt/tlaplus/libexec/tla2tools.jar"),
            Path("/usr/local/share/java/tla2tools.jar"),
        ]
    )
    jar_path = next((p.resolve() for p in candidates if p.is_file()), None)
    if jar_path is None:
        return None

    java_bin = shutil.which("java")
    if not java_bin:
        return None
    try:
        probe = subprocess.run([java_bin, "-version"], capture_output=True, text=True, timeout=5)
        if probe.returncode != 0:
            return None
    except Exception:
        return None
    return java_bin, jar_path


def parse_tlc_output(name: str, stdout: str, returncode: int) -> VerificationResult:
    """Parse raw `tlc2.TLC` stdout into a compact, token-efficient VerificationResult."""
    generated, distinct = 0, 0
    for m in TLC_STATES_RE.finditer(stdout):
        generated, distinct = int(m.group(1)), int(m.group(2))

    if returncode == 0 and TLC_FINISHED_OK_RE.search(stdout):
        return VerificationResult(
            name=name,
            backend="tlc",
            passed=True,
            distinct_states=distinct,
            generated_states=generated,
        )

    violated: Optional[str] = None
    m_inv = TLC_INVARIANT_ERR_RE.search(stdout)
    if m_inv:
        violated = m_inv.group(1)
    elif TLC_DEADLOCK_ERR_RE.search(stdout):
        violated = "DeadlockFreedom"

    # Extract concise counterexample state trace
    trace: List[str] = []
    current_step: List[str] = []
    in_state = False
    for raw_line in stdout.splitlines():
        line = raw_line.rstrip()
        m_hdr = TLC_STATE_HDR_RE.match(line.strip())
        if m_hdr:
            if current_step:
                trace.append(" | ".join(current_step))
            current_step = [f"State {m_hdr.group(1)} ({m_hdr.group(2).strip()})"]
            in_state = True
            continue
        if in_state:
            stripped = line.strip()
            if not stripped or TLC_STATES_RE.search(stripped) or stripped.startswith("Progress("):
                if current_step:
                    trace.append(" | ".join(current_step))
                    current_step = []
                in_state = False
                continue
            if stripped.startswith("/\\"):
                current_step.append(stripped[2:].strip())
            else:
                current_step.append(stripped)
    if current_step:
        trace.append(" | ".join(current_step))

    err_msg = None
    if not violated and returncode != 0:
        tail = [l.strip() for l in stdout.splitlines() if l.strip()][-5:]
        err_msg = " ; ".join(tail) or f"TLC exited with code {returncode}"

    return VerificationResult(
        name=name,
        backend="tlc",
        passed=False,
        distinct_states=distinct,
        generated_states=generated,
        violated_invariant=violated,
        trace=trace[:20],
        error_message=err_msg,
    )


def run_tlc_spec(
    name: str,
    tla_path: Path,
    cfg_path: Path,
    java_bin: str,
    jar_path: Path,
    timeout_s: int = 30,
) -> VerificationResult:
    """Execute official `tlc2.TLC` inside an isolated temp working directory (zero leftover `states/`)."""
    with tempfile.TemporaryDirectory(prefix="tlc_meta_") as meta_dir:
        cmd = [
            java_bin,
            "-XX:+UseParallelGC",
            "-cp",
            str(jar_path),
            "tlc2.TLC",
            "-workers",
            "auto",
            "-metadir",
            meta_dir,
            "-cleanup",
            "-config",
            str(cfg_path),
            str(tla_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=tla_path.parent,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            combined = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
            return parse_tlc_output(name, combined, proc.returncode)
        except subprocess.TimeoutExpired:
            return VerificationResult(
                name=name,
                backend="tlc",
                passed=False,
                error_message=f"TLC timed out after {timeout_s}s",
            )


# ---------------------------------------------------------------------------
# Pure-Python Exhaustive BFS Model Checker (0 external dependencies)
# ---------------------------------------------------------------------------


def bfs_model_check(
    name: str,
    init_state: Any,
    next_fn: Callable[[Any], Iterable[Tuple[str, Any]]],
    invariants: List[Tuple[str, Callable[[Any], bool]]],
    format_state: Callable[[Any], str],
    check_deadlock: bool = True,
) -> VerificationResult:
    """Exhaustively explore all reachable states via BFS and verify invariants + deadlock freedom."""
    visited: Dict[Any, Tuple[Optional[Any], str]] = {init_state: (None, "<Initial predicate>")}
    queue: deque[Any] = deque([init_state])
    generated = 0

    def reconstruct_trace(end_state: Any) -> List[str]:
        chain: List[Tuple[str, Any]] = []
        cur: Optional[Any] = end_state
        while cur is not None:
            parent, action = visited[cur]
            chain.append((action, cur))
            cur = parent
        chain.reverse()
        return [f"State {idx} ({act}) | {format_state(st)}" for idx, (act, st) in enumerate(chain, start=1)]

    while queue:
        state = queue.popleft()
        for inv_name, inv_pred in invariants:
            if not inv_pred(state):
                return VerificationResult(
                    name=name,
                    backend="python-bfs",
                    passed=False,
                    distinct_states=len(visited),
                    generated_states=generated,
                    violated_invariant=inv_name,
                    trace=reconstruct_trace(state),
                )

        transitions = list(next_fn(state))
        if check_deadlock and not transitions:
            return VerificationResult(
                name=name,
                backend="python-bfs",
                passed=False,
                distinct_states=len(visited),
                generated_states=generated,
                violated_invariant="DeadlockFreedom",
                trace=reconstruct_trace(state),
            )

        for action_label, nxt_state in transitions:
            generated += 1
            if nxt_state not in visited:
                visited[nxt_state] = (state, action_label)
                queue.append(nxt_state)

    return VerificationResult(
        name=name,
        backend="python-bfs",
        passed=True,
        distinct_states=len(visited),
        generated_states=generated,
    )


def check_multi_agent_locks_bfs(buggy_toctou: bool = False) -> VerificationResult:
    """Exhaustive BFS mirror of `MultiAgentLocks.tla` (or legacy buggy TOCTOU check-then-write)."""
    # Use 2 agents, 1 build slot, 1 device for TOCTOU bug demo (minimal counterexample),
    # and 3 agents, 1 build slot, 2 devices for full protocol verification (matching MultiAgentLocks.cfg).
    agents = ("A1", "A2") if buggy_toctou else ("A1", "A2", "A3")
    slots = ("S1",)
    devices = ("D1",) if buggy_toctou else ("D1", "D2")

    # State tuple: (pc_tuple, build_owner_tuple, dev_owner_tuple, dev_role_tuple, active_dev_tuple)
    init = (
        tuple("Idle" for _ in agents),
        tuple("NONE" for _ in slots),
        tuple("NONE" for _ in devices),
        tuple("FREE" for _ in devices),
        tuple("NONE" for _ in agents),
    )

    def set_at(tup: tuple, idx: int, val: Any) -> tuple:
        lst = list(tup)
        lst[idx] = val
        return tuple(lst)

    def next_states(st: tuple) -> Iterable[Tuple[str, tuple]]:
        pc, b_own, d_own, d_role, act_dev = st
        if all(p in ("Done", "Crashed") for p in pc):
            yield ("Terminated", st)
            return

        for ai, a in enumerate(agents):
            p = pc[ai]
            # 1. AcquireBuildSlot
            if p == "Idle":
                for si, s in enumerate(slots):
                    if b_own[si] == "NONE":
                        yield (
                            f"AcquireBuildSlot({a},{s})",
                            (set_at(pc, ai, "Building"), set_at(b_own, si, a), d_own, d_role, act_dev),
                        )
            # 2. FinishBuild
            elif p == "Building":
                for si, s in enumerate(slots):
                    if b_own[si] == a:
                        yield (
                            f"FinishBuild({a},{s})",
                            (set_at(pc, ai, "Built"), set_at(b_own, si, "NONE"), d_own, d_role, act_dev),
                        )
            # 3. Device Acquisition: Atomic Gate CAS vs Legacy Two-Step TOCTOU
            elif p == "Built":
                for di, d in enumerate(devices):
                    owner = d_own[di]
                    reclaimable = (owner == "NONE") or (pc[agents.index(owner)] == "Crashed")
                    if reclaimable:
                        if buggy_toctou:
                            # Step 3a (Legacy Bug): Check sees device free, pauses before write_text!
                            yield (
                                f"CheckDeviceFree_NonAtomic({a},{d})",
                                (set_at(pc, ai, f"CheckedFree:{di}"), b_own, d_own, d_role, act_dev),
                            )
                        else:
                            # Atomic check-and-claim under .gate flock
                            yield (
                                f"AcquireDeviceAtomic({a},{d})",
                                (
                                    set_at(pc, ai, "ParentInstalling"),
                                    b_own,
                                    set_at(d_own, di, a),
                                    set_at(d_role, di, "PARENT"),
                                    set_at(act_dev, ai, d),
                                ),
                            )
            elif buggy_toctou and p.startswith("CheckedFree:"):
                # Step 3b (Legacy Bug): Blindly overwrites lock_file.write_text() without re-checking!
                di = int(p.split(":")[1])
                d = devices[di]
                yield (
                    f"BlindWriteLockFile({a},{d})",
                    (
                        set_at(pc, ai, "ParentInstalling"),
                        b_own,
                        set_at(d_own, di, a),
                        set_at(d_role, di, "PARENT"),
                        set_at(act_dev, ai, d),
                    ),
                )
            # 4. ParentInstalling -> SpawnTerminalHandoff or FinishTestingAndRelease
            elif p == "ParentInstalling":
                d = act_dev[ai]
                di = devices.index(d)
                if d_own[di] == a and d_role[di] == "PARENT":
                    yield (
                        f"SpawnTerminalHandoff({a},{d})",
                        (set_at(pc, ai, "HandoffPending"), b_own, d_own, set_at(d_role, di, "HANDOFF"), act_dev),
                    )
                    yield (
                        f"FinishTestingAndRelease({a},{d})",
                        (
                            set_at(pc, ai, "Done"),
                            b_own,
                            set_at(d_own, di, "NONE"),
                            set_at(d_role, di, "FREE"),
                            set_at(act_dev, ai, "NONE"),
                        ),
                    )
            # 5. HandoffPending -> ChildTakeoverLease
            elif p == "HandoffPending":
                d = act_dev[ai]
                di = devices.index(d)
                if d_own[di] == a and d_role[di] == "HANDOFF":
                    yield (
                        f"ChildTakeoverLease({a},{d})",
                        (set_at(pc, ai, "ChildTesting"), b_own, d_own, set_at(d_role, di, "CHILD"), act_dev),
                    )
            # 6 & 7. ChildTesting -> ParentLateCleanupNoOp or FinishTestingAndRelease
            elif p == "ChildTesting":
                d = act_dev[ai]
                di = devices.index(d)
                if d_own[di] == a and d_role[di] == "CHILD":
                    yield (f"ParentLateCleanupNoOp({a},{d})", st)
                    yield (
                        f"FinishTestingAndRelease({a},{d})",
                        (
                            set_at(pc, ai, "Done"),
                            b_own,
                            set_at(d_own, di, "NONE"),
                            set_at(d_role, di, "FREE"),
                            set_at(act_dev, ai, "NONE"),
                        ),
                    )

            # 8. AgentCrash
            if p in ("Building", "ParentInstalling", "HandoffPending", "ChildTesting"):
                new_b = tuple("NONE" if owner == a else owner for owner in b_own)
                yield (
                    f"AgentCrash({a})",
                    (set_at(pc, ai, "Crashed"), new_b, d_own, d_role, set_at(act_dev, ai, "NONE")),
                )

    def inv_mutual_exclusion(st: tuple) -> bool:
        active = [d for d in st[4] if d != "NONE"]
        return len(active) == len(set(active))

    def inv_active_owns_lease(st: tuple) -> bool:
        pc, _, d_own, _, act_dev = st
        for ai, a in enumerate(agents):
            if pc[ai] in ("ParentInstalling", "HandoffPending", "ChildTesting"):
                d = act_dev[ai]
                if d == "NONE" or d_own[devices.index(d)] != a:
                    return False
        return True

    def inv_no_hold_and_wait(st: tuple) -> bool:
        pc, b_own, _, _, act_dev = st
        for ai, a in enumerate(agents):
            if act_dev[ai] != "NONE":
                if pc[ai] == "Building" or a in b_own:
                    return False
        return True

    def inv_build_consistency(st: tuple) -> bool:
        pc, b_own, *_ = st
        for owner in b_own:
            if owner != "NONE" and pc[agents.index(owner)] != "Building":
                return False
        return True

    def fmt(st: tuple) -> str:
        pc, b_own, d_own, d_role, act_dev = st
        pc_s = ",".join(f"{a}:{pc[i]}" for i, a in enumerate(agents))
        b_s = ",".join(f"{s}:{b_own[i]}" for i, s in enumerate(slots))
        d_s = ",".join(f"{d}:{d_own[i]}({d_role[i]})" for i, d in enumerate(devices))
        act_s = ",".join(f"{a}->{act_dev[i]}" for i, a in enumerate(agents) if act_dev[i] != "NONE") or "none"
        return f"pc=[{pc_s}] build=[{b_s}] lease=[{d_s}] active=[{act_s}]"

    model_name = "MultiAgentLocks_LegacyBuggyTOCTOU" if buggy_toctou else "MultiAgentLocks"
    return bfs_model_check(
        name=model_name,
        init_state=init,
        next_fn=next_states,
        invariants=[
            ("DeviceMutualExclusion", inv_mutual_exclusion),
            ("ActiveAgentOwnsLease", inv_active_owns_lease),
            ("NoHoldAndWait", inv_no_hold_and_wait),
            ("BuildSlotConsistency", inv_build_consistency),
        ],
        format_state=fmt,
    )


def check_single_flight_refresh_bfs() -> VerificationResult:
    """Exhaustive BFS mirror of `SingleFlightRefresh.tla` (`Callers={C1,C2}, MaxEpoch=3`)."""
    callers = ("C1", "C2")
    max_epoch = 3

    # State: (auth_state, session_epoch, token_gen, in_flight_frozenset, caller_states, caller_seen_gens)
    init = (
        "Authenticated",
        1,
        1,
        frozenset(),
        tuple("Idle" for _ in callers),
        tuple(1 for _ in callers),
    )

    def set_at(tup: tuple, idx: int, val: Any) -> tuple:
        lst = list(tup)
        lst[idx] = val
        return tuple(lst)

    def next_states(st: tuple) -> Iterable[Tuple[str, tuple]]:
        auth, s_ep, t_gen, inflight, c_st, c_seen = st
        if auth == "LoggedOut" and not inflight:
            yield ("Terminated", st)
            return

        for ci, c in enumerate(callers):
            if auth != "LoggedOut" and c_st[ci] == "Idle":
                new_seen = set_at(c_seen, ci, t_gen)
                if auth == "Authenticated" and s_ep < max_epoch:
                    yield (
                        f"CallerHits401_StartRefresh({c},ep={s_ep})",
                        ("Refreshing", s_ep, t_gen, inflight | {s_ep}, set_at(c_st, ci, "WaitingRefresh"), new_seen),
                    )
                elif auth == "Refreshing":
                    yield (
                        f"CallerHits401_JoinSingleFlight({c})",
                        (auth, s_ep, t_gen, inflight, set_at(c_st, ci, "WaitingRefresh"), new_seen),
                    )
                else:
                    yield (
                        f"CallerHits401_BoundFail({c})",
                        (auth, s_ep, t_gen, inflight, set_at(c_st, ci, "FailedAuth"), new_seen),
                    )

            if c_st[ci] in ("RetryingWithNewToken", "FailedAuth"):
                yield (
                    f"CallerComplete({c})",
                    (auth, s_ep, t_gen, inflight, set_at(c_st, ci, "Idle"), c_seen),
                )

        for e in sorted(inflight):
            rem = inflight - {e}
            # RefreshSuccess(e)
            if auth == "Refreshing" and e == s_ep and s_ep < max_epoch:
                woken = tuple("RetryingWithNewToken" if s == "WaitingRefresh" else s for s in c_st)
                yield (
                    f"RefreshSuccess(ep={e})",
                    ("Authenticated", s_ep + 1, t_gen + 1, rem, woken, c_seen),
                )
            else:
                yield (f"RefreshSuccess_DroppedStale(ep={e})", (auth, s_ep, t_gen, rem, c_st, c_seen))

            # RefreshFailure(e)
            if auth == "Refreshing" and e == s_ep:
                failed = tuple("FailedAuth" if s == "WaitingRefresh" else s for s in c_st)
                yield (
                    f"RefreshFailure(ep={e})",
                    ("LoggedOut", s_ep, t_gen, rem, failed, c_seen),
                )
            else:
                yield (f"RefreshFailure_DroppedStale(ep={e})", (auth, s_ep, t_gen, rem, c_st, c_seen))

        if auth != "LoggedOut":
            next_ep = s_ep + 1 if s_ep < max_epoch else s_ep
            aborted = tuple(
                "FailedAuth" if s in ("WaitingRefresh", "RetryingWithNewToken") else s for s in c_st
            )
            yield ("UserLogout", ("LoggedOut", next_ep, t_gen, inflight, aborted, c_seen))

    def inv_single_flight(st: tuple) -> bool:
        _, s_ep, _, inflight, *_ = st
        return len(inflight & {s_ep}) <= 1

    def inv_logged_out_blocks_waiters(st: tuple) -> bool:
        auth, _, _, _, c_st, _ = st
        if auth == "LoggedOut":
            return all(s != "WaitingRefresh" for s in c_st)
        return True

    def inv_retrying_has_fresh_token(st: tuple) -> bool:
        auth, _, t_gen, _, c_st, c_seen = st
        if auth == "LoggedOut":
            return True
        for ci in range(len(callers)):
            if c_st[ci] == "RetryingWithNewToken" and not (t_gen > c_seen[ci]):
                return False
        return True

    def fmt(st: tuple) -> str:
        auth, s_ep, t_gen, inflight, c_st, c_seen = st
        c_s = ",".join(f"{c}:{c_st[i]}(seen={c_seen[i]})" for i, c in enumerate(callers))
        return f"auth={auth} epoch={s_ep} tokenGen={t_gen} inFlight={sorted(inflight)} callers=[{c_s}]"

    return bfs_model_check(
        name="SingleFlightRefresh",
        init_state=init,
        next_fn=next_states,
        invariants=[
            ("AtMostOneCurrentEpochRefresh", inv_single_flight),
            ("LoggedOutBlocksWaiters", inv_logged_out_blocks_waiters),
            ("RetryingCallersHaveFreshToken", inv_retrying_has_fresh_token),
        ],
        format_state=fmt,
    )


def render_result(res: VerificationResult) -> str:
    if res.passed:
        return (
            f"✅ PASS [{res.backend}] {res.name} — "
            f"{res.distinct_states} distinct states ({res.generated_states} transitions) verified, 0 violations."
        )
    lines = [
        f"❌ FAIL [{res.backend}] {res.name} — "
        f"Violated: {res.violated_invariant or res.error_message} "
        f"(after {res.distinct_states} distinct states)"
    ]
    for step in res.trace:
        lines.append(f"   {step}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify TLA+ specs via TLC or exhaustive Python BFS.")
    parser.add_argument(
        "--mode",
        choices=("auto", "tlc", "python"),
        default="auto",
        help="Backend mode: 'auto' uses TLC when Java+tla2tools.jar exist, else Python BFS (default: auto)",
    )
    parser.add_argument("--jar", default=None, help="Explicit path to tla2tools.jar")
    parser.add_argument("--timeout", type=int, default=30, help="Max seconds per TLC run (default: 30)")
    parser.add_argument(
        "--demonstrate-bug",
        action="store_true",
        help="Run model check on the legacy check-then-write TOCTOU device lock to display its counterexample trace",
    )
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.demonstrate_bug:
        bug_res = check_multi_agent_locks_bfs(buggy_toctou=True)
        if args.json_output:
            print(json.dumps(bug_res.__dict__, indent=2))
        else:
            print("🔎 Counterexample demonstration for legacy TOCTOU check-then-write device lock:")
            print(render_result(bug_res))
        return 0 if not bug_res.passed else 1

    results: List[VerificationResult] = []
    tlc_runtime = find_tlc_runtime(args.jar) if args.mode in ("auto", "tlc") else None

    if args.mode == "tlc" and tlc_runtime is None:
        msg = "Java runtime and/or tla2tools.jar not found (set TLA2TOOLS_JAR or use --mode auto)."
        if args.json_output:
            print(json.dumps({"error": msg}))
        else:
            print(f"❌ {msg}", file=sys.stderr)
        return 2

    if tlc_runtime is not None:
        java_bin, jar_path = tlc_runtime
        for name, tla_path, cfg_path in DEFAULT_SPECS:
            results.append(run_tlc_spec(name, tla_path, cfg_path, java_bin, jar_path, timeout_s=args.timeout))
    else:
        results.append(check_multi_agent_locks_bfs(buggy_toctou=False))
        results.append(check_single_flight_refresh_bfs())

    all_passed = all(r.passed for r in results)
    if args.json_output:
        print(json.dumps({"passed": all_passed, "results": [r.__dict__ for r in results]}, indent=2))
    else:
        for r in results:
            print(render_result(r))
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
