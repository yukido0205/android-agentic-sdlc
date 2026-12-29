# Formal Verification Specs (`specs/tla/`)

Maintainer-level **TLA+ specifications** verifying concurrency protocols in `android-agentic-sdlc` and pre-verifying reference Android MVI concurrency archetypes for `/design-state`.

> **Why Maintainer-Level TLA+ (Zero Runtime Token Cost)?**
> Asking an LLM agent to write free-form `.tla` files on every Android ticket burns retry tokens on TLA+ syntax/bounds and requires end users to manage `tla2tools.jar`. Instead, we formally prove core protocols and reusable MVI concurrency archetypes here once, enforce them mechanically in Python (`suite-runner.py`, `gradle-build.py`), and embed the proven **Safety Invariants + Kotlin MVI mappings** directly into `/design-state`.

---

## Included Specifications

| Spec | Target System | Key Safety Invariants Proven |
| :--- | :--- | :--- |
| `MultiAgentLocks.tla` (`.cfg`) | `/flow-queue` + `scripts/gradle-build.py` + `skills/test-runner/scripts/suite-runner.py` | `DeviceMutualExclusion`, `ActiveAgentOwnsLease` (across `Parent -> Terminal.app` child handoff), `NoHoldAndWait` (no circular deadlock between Gradle slots and emulator leases), `BuildSlotConsistency` |
| `SingleFlightRefresh.tla` (`.cfg`) | `/design-state` Pattern 5 (Single-Flight Auth Refresh & Epoch-Guarded Stale Callback `DROP`) | `AtMostOneCurrentEpochRefresh`, `LoggedOutBlocksWaiters` (no zombie session resurrection after logout), `RetryingCallersHaveFreshToken` |

---

## Running Verification

`verify_tla.py` uses **official `tlc2.TLC`** when Java + `tla2tools.jar` (`$TLA2TOOLS_JAR` or `~/.cache/android-sdlc/tla2tools.jar`) are available, and automatically falls back to a **built-in pure-Python exhaustive BFS model checker** (`< 0.5s`, zero external dependencies) when Java is absent:

```bash
# Verify all specs (auto-selects TLC if available, else exhaustive Python BFS)
python3 specs/tla/verify_tla.py

# Reproduce the shortest counterexample trace of the legacy TOCTOU device-lock bug
python3 specs/tla/verify_tla.py --demonstrate-bug

# Force official TLC (when JDK 17+ and tla2tools.jar are installed)
TLA2TOOLS_JAR=/path/to/tla2tools.jar python3 specs/tla/verify_tla.py --mode tlc
```
