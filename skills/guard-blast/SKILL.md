---
name: guard-blast
description: Analyzes PRD/design delta or bug fix blast radius, establishes strict allowlists, and derives high-signal regression test matrices to prevent regressions and context drift.
version: 2.0.0
tags: [guard-blast, blast-radius, regression-testing, bug-fixing, scope-control]
---

# Guard Blast & Regression Guard

Acts as a defensive guardrail against AI hallucination, unwarranted refactoring, cross-screen stale state, and regression bugs. Operates in two distinct modes:
- **Mode 1: Spec / Design Delta** — for mid-flight PRD or Figma requirement changes.
- **Mode 2: Feature & Bug Blast Radius, Entity Sync & Regression Guard** — for `flow-bug`, `flow-task`, and `plan-slicing` to trace connected feature nodes, catch cross-screen staleness, separate legacy invariants from latent bugs, and output executable regression targets.

---

## Mode 1: Spec & Design Delta (Mid-flight Requirements Change)

Used when product requirements (PRD) or Figma designs change during feature development.

### Phase 1: Delta Isolation & Strategy
1. **Delta Isolation (Diffing):**
   Compare previous vs new specifications:
   | Change Item | Previous Spec | New Spec | Type (UI / Logic / Data / Contract) |
   |---|---|---|---|
   | ... | ... | ... | ... |

2. **Complexity Assessment:**
   - **Trivial (Low):** Text/color tweaks, single field addition without state side effects.
   - **Moderate (Medium):** State transition updates, modified ViewModel logic within an isolated screen.
   - **Complex (High):** Breaking contract changes, database schema migration, multi-screen navigation overhaul (requires vertical slicing).

3. **Re-sweep Finished Work:**
   For every delta row, grep existing code and completed AC lines. Re-verify each against the new spec. Any expectation that changed is rewritten and flagged `[flow ✎]`. If a delta reverses earlier work, revert the earlier commit rather than layering over.

4. **Allowlist & Execution Plan:**
   Produce target file list (allowlist), ordered implementation steps, and explicit constraints.

---

## Mode 2: Feature & Bug Blast Radius, Entity Sync & Regression Guard

Used after `test-hunter` produces `DIAGNOSIS` (in `flow-bug`) or during Phase 1 grounding (in `flow-task` / `plan-slicing`), before any code is modified. Prevents the top 3 causes of post-merge QC failures: **fixing/building point A while breaking neighbor B**, **cross-screen stale state**, and **blindly copying latent legacy bugs**.

### 1. 5-Edge Hop Trace (1–2 Hops Only — Never Read the Whole Codebase)
From the candidate files to touch, trace **1–2 hops outward** strictly along these 5 cross-feature coupling edges:
1. **Shared State & Storage:** `StateFlow`/`SharedFlow`, `@Singleton` caches, Room tables/DAOs, DataStore/SharedPreferences keys.
2. **Navigation & Backstack Scope:** NavGraph routes, navigation result keys, Activity- or NavGraph-scoped shared ViewModels.
3. **Shared Domain & Data Contracts:** Shared UseCases, Repositories, DTO/Entity mappers consumed by sibling screens.
4. **Cross-Cutting Lifecycle & Session:** Auth/logout reset hooks, token refresh, feature flags, process-death state.
5. **Maestro `_nav/` & UI Surface:** Shared `.maestro/_nav/*.yaml` subflows and existing canonical `.maestro/<TICKET>/` suites traversing the touched screens or resource IDs.

### 2. Blast Radius Mapping (The 3 Perimeters)
Map the exact boundary of the change:

| Perimeter | Scope | Rules / Actions |
|---|---|---|
| **🟢 Direct Impact (Allowlist)** | Files, classes, and methods directly modified or added. | Becomes the **strict Allowlist**. Any file modified outside this list fails the scope check. |
| **🟡 Downstream Impact (Consumers)** | Neighbor screens, ViewModels, UseCases, Observers, or DB queries connected via the 5 edges above. | Analyzed for side effects and **Cross-Screen Entity Sync**. Drives both Wide Unit Tests and Cross-Ticket Maestro targets. |
| **🔴 Explicit Non-Impact (Perimeter)** | Unrelated modules, shared base classes, or theme values verified untouched. | Agent is **strictly prohibited** from refactoring, reformatting, or cleaning up these files. |

### 3. Entity Read/Write Sync & Legacy Epistemic Tagging
1. **Entity Writers ↔ Readers Sync Check (Anti-Stale-State):**
   For every shared entity/state read or mutated by this ticket:
   - *External Writers → Current Screen (Reader):* Can another screen/sheet/tab mutate this entity while the current screen sits alive in the backstack? If yes, require reactive `Flow<T>` observation from Single Source of Truth (or an explicit navigation-result / resume refresh hook) — **forbid** isolated one-shot `init { fetch() }`.
   - *Current Screen (Writer) → External Readers:* When this screen mutates data, verify the shared Repository stream / Room / cache emits or invalidates so live backstack readers update immediately.
2. **Epistemic Tagging of Neighbor Legacy Behavior (Code ≠ Spec):**
   Never assume legacy code on a connected node is bug-free specification. Tag each relevant neighbor behavior for Gate 1:
   - `🟢 Confirmed Invariant` — backed by PRD, `docs/domain/`, a passing `.maestro/` flow, or an intentional unit test → **must preserve and include in regression**.
   - `🟡 Unverified Legacy` — observed in code only with no spec/test → **1-line confirmation note at Gate 1**.
   - `🔴 Suspected Legacy Bug` — racy, contradictory, or broken behavior on an adjacent edge → **surface as a Gate 1 Open Question** (never silently mimic it and never silently fix it out of scope).

### 4. High-Signal Regression Matrix & Executable Targets
Derive concrete test scenarios AND machine-runnable commands:

```markdown
### Regression Matrix for <TICKET>
| Tier | Scenario / Flow | Component / Screen | Test Type | Causal Invariant / Expected Post-Condition |
|---|---|---|---|---|
| **Tier 1: Primary** | AC-01: Ticket repro or primary AC | Target screen | E2E (Maestro) | Causal value predicate / delta verified (passes Vacuous-Pass Check). |
| **Tier 2: Live Sync** | AC-02: Writer ↔ Reader backstack sync | Target ↔ Neighbor screen | E2E or ViewModel Test | Mutating on screen B and pressing Back updates live screen A without restart. |
| **Tier 2: Cross-Ticket** | Existing canonical flows via `_nav/` | Downstream screens | `suite-runner.py --impact-*` | Existing neighbor flows continue passing without regression. |
| **Tier 3: Invariant** | AC-03: Lifecycle / Process Death | Affected feature | E2E / Unit Test | State recovers cleanly after recreation or process kill. |

### Executable Regression Targets
- **Fast Dev Unit Loop:** `./gradlew :<module>:testDebugUnitTest --tests '*<Feature>*'`
- **Pre-Gate 2 Wide Unit Suite (Mandatory):** `./gradlew :<touched-module>:testDebugUnitTest` (plus downstream consumer test classes if cross-module)
- **Cross-Ticket Maestro E2E Flags:** `--impact-nav <nav1,nav2> --impact-domains <domain1,domain2> [--impact-ids <id1>]`
  *(Previewed via `python3 skills/test-runner/scripts/suite-runner.py .maestro/<TICKET>/ --impact-nav ... --dry-run`)*
```

### 5. Output: `plans/<TICKET>/regression-plan.md` (or inline section in `flow-task.md`)
Generate the artifact containing:
1. **Summary of Delta & 5-Edge Touchpoints**
2. **Blast Radius Table** (Direct Allowlist, Downstream Consumers, Explicit Non-Impact)
3. **Entity Read/Write Sync & Legacy Epistemic Tags (`🟢/🟡/🔴`)**
4. **Regression Matrix & Executable Regression Targets** (Wide Gradle unit tasks + `--impact-nav` / `--impact-domains` preview count)
5. **Gate 1 Briefing Lines** (Concise 3–5 bullet summary for human review at Gate 1)

---

## Execution & Verification Discipline (Universal)

1. **Allowlist Discipline:** Only touch files in the Direct Impact list. `git diff --name-only` must match the allowlist.
2. **Diff Budgeting:** Keep changes focused strictly on the fix/delta. No unsolicited cleanups or reformatting.
3. **Verification Checklist:**
   - [ ] No compilation errors across dependent modules.
   - [ ] All Tier 1 (Repro) and Tier 2/3 (Downstream Regression) tests pass.
   - [ ] Negative control verified (Tier 1 fails on unfixed code).
   - [ ] No regression on untouched shared utilities or adjacent screens.
