# Feature Pipeline — Usage (Lean Mode)

`/plan-feature` (requirements) and `/plan-slicing` (contract, slices, steps) form a streamlined, anti-overmanagement pipeline.
All specifications, open questions, stories, step execution ladders, and follow-ups live in **`plans/<EPIC>/PLAN.md`**, with shared code types in **`plans/<EPIC>/CONTRACT.md`**.

## Pick a path first

| Situation | Path |
|---|---|
| One story, no shared state, one developer | **Small feature** — `/plan-feature` only (writes `PLAN.md`) |
| 2+ stories sharing data, or 2+ developers | **Epic** — `/plan-feature` → `/plan-slicing` (`PLAN.md` + `CONTRACT.md`) |
| Rewriting an existing screen's architecture | `/refactor-legacy` |

---

## Epic Path (Lean 2-File Architecture)

### 1. Requirements & Scoping (Lead, once)

```
/plan-feature <TICKET_OR_EPIC>
PRD: ~/Documents/specs/<path>.md
Figma: <url or node id>
API: <path or link>
Replaces: <screen being replaced, if any>
```

- **Output:** Creates `plans/<EPIC>/PLAN.md` (Section 1: Sources & Screen Map, Section 2: Dense Open Questions table, Section 3: Dense Stories & Acceptance Criteria table). Emits persona-aware Slack snippets in chat only, and offloads large raw Figma dumps to optional `plans/<EPIC>/FIGMA-CACHE.md`.
- **Gate:** PM/BE questions resolved or carrying assumption in force; Phase 1 cut confirmed.

### 2. Contract and Slices Overview (Lead, Session 1)

```
/plan-slicing init <EPIC>
```

- **Output:**
  1. Writes `plans/<EPIC>/CONTRACT.md` (Shared models, Repository/UseCase interfaces, MVI state/intent/event).
  2. Appends `§4 Slices Overview` table (`Status: NOT PLANNED`) into `plans/<EPIC>/PLAN.md`.
- **Anti-Hallucination Boundary:** Does NOT plan individual steps for all slices upfront.
- **Handoff:** Review `CONTRACT.md` with the team, then **run `/clear` (open a fresh session)**.

### 3. Plan Your Assigned Slice Outline (Developer, Session 2)

```
/plan-slicing plan slice-01
```

- **Output:** Cuts **only `slice-01`** into a compact 3–5 row step table (`step-01`..`step-05`: Scope + Key Acceptance) plus a collapsible `<details>` Technical Decisions block directly inside `PLAN.md §4`.
- **Granularity:** 3–5 steps, each step = one MR (150–250 lines diff, ≤ 300 max).
- **Handoff:** Once the step table for `slice-01` is saved, **run `/clear` (open a fresh session)** before building `step-01`.

### 4. Micro-Plan & Build One Step Per Fresh Session (Developer, Session 3..N)

```
/plan-slicing step slice-01 step-01
```

- **1 Step = 1 Fresh Session = 1 MR (Inner Loop Pragmatic TDD):**
  - **JIT Micro-Plan:** Scans the codebase only for `step-01`, identifies the exact 3–5 files to touch, and records `Files`, `Decisions`, `Verification Target` (AC → JVM test + fixtures), and `Tasks` inside `slice-01`'s `<details>` block in `PLAN.md §4`.
  - **RED → GREEN → REFACTOR:** Translate `Key Acceptance` into a failing JVM test first (RED), implement the minimal slice within scope (GREEN), then simplify under `rules/code-hygiene.md` (REFACTOR). *(For pure UI polish or legacy modules without JVM test setup, log `TDD: n/a — <reason>`.)*
  - **Drift Control Gate:** When `CONTRACT.md §4` is configured, run `python3 scripts/check-contract-drift.py plans/<EPIC>/CONTRACT.md --src-dir app/src/main` and `./gradlew testDebugUnitTest --tests '*ContractTest'`.
  - **Mergeable discipline:** `step-02` (walking skeleton) merges behind a feature flag or unreachable router.
  - **Tests & Budget check:** At most one behavioral test file (+ optional `*ContractTest`) per step; `git diff --stat <target> -- . ':!*/res/*'` (≤ 300 lines).
  - **Compaction on `DONE`:** Once merged, drop checked-off boilerplate tasks and compact `step-01` inside `<details>` into 1–3 lines of permanent **Technical Decisions** (files, classes, flags, DI seams).
  - **Repeat:** Commit/ship MR via `/ship-mr`, then **run `/clear`** before starting `step-02` in a new session.

### 5. Keep Status Updated

| Say | Effect |
|---|---|
| `slice-01 step-02 in review, MR !1234` | Updates `step-02` row to `REVIEWING` with MR link in `PLAN.md §4` |
| `slice-01 step-02 merged` | Marks `DONE` with commit hash in `PLAN.md §4` and compacts `step-02` inside `<details>` to permanent Technical Decisions |
| `slice-01 step-03 blocked — missing BE API` | Marks `BLOCKED` with reason in `PLAN.md §4`; dependent steps `ON HOLD` |
| `question-02 answered: <ruling>` | Moves `question-02` into the `Resolved Questions` `<details>` table in `PLAN.md §2` with superseded assumption kept as history |
| `/plan-slicing progress <EPIC>` | Reports step progress directly from `PLAN.md §4` verified against git |

---

## Small-Feature Path

```
/plan-feature <TICKET_OR_EPIC>
```

Generates `PLAN.md` with Sections 1–4 directly. No `CONTRACT.md` needed. Step order follows the same discipline: logic → skeleton → happy path → errors → polish.
