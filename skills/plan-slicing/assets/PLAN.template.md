# Feature & Execution Plan — <EPIC / FEATURE NAME>

> **Status:** 🟡 DRAFT | 🟢 READY TO BUILD | 🚀 IN PROGRESS | ✅ DONE
> **Lead / Owner:** <Name>
> **Architecture:** Android MVI (`handleIntent`) + Clean Architecture
> **Files:** Lean 2-File Mode (`PLAN.md` + optional `CONTRACT.md` & `FIGMA-CACHE.md`)

---

## 1 · Triad Sources & Scope
- **PRD:** <link, pinned version + commit>
- **Figma:** <link / file key> *(raw node trees, tokens & copy cached in `FIGMA-CACHE.md` when large)*
- **API Docs:** <path / endpoint specs>
- **Replaced Screen (if any):** <screen being replaced, or None>
- **Phase 1 Goal:** <1–2 sentences on what this milestone ships>

### Screen Map (Delta Routing)
| Screen | Figma Node ID | Owning Slice | Known Traps / Stale Frames |
|---|---|---|---|
| <Screen Name> | `<node_id>` | `slice-01` | <e.g. Node `1:23` is outdated; use `FIGMA-CACHE.md#screen-a`> |

---

## 2 · Open Questions & Assumptions (Anomaly Triangle)
> **Chat-Only Slack Snippets:** Emit persona-aware Slack snippets in chat when running `/plan-feature` (or on demand); never bloat `PLAN.md` with copy-paste messages.
> When asking PM/Design: visual & UX terms only. When asking BE: data flow & field responsibilities.

### Open Questions
| Question ID | Conflict / Gap (PRD vs Figma vs API) | Technical Risk | Assumption in Force (Defensive Strategy) | Owner | Impact |
|---|---|---|---|---|---|
| question-01 | PRD (§2.1) vs Figma (`1:23`): <exact discrepancy> | <What breaks if wrong> | <Safe fallback / mock fixture> | PM / BE / Design | `slice-01` / `step-02` |

<details>
<summary>Resolved Questions (0)</summary>

| Question ID | Final Ruling | Superseded Assumption | Impact |
|---|---|---|---|
| — | — | — | — |

</details>

### Key Trade-offs & Decisions *(Optional — review before touching production code)*
| Decision | Chosen Option | Rejected Alternative & Why | Reversible? |
|---|---|---|---|
| <e.g. Cache strategy> | <e.g. In-memory StateFlow> | <e.g. Room DB — adds migration risk for ephemeral data> | Yes / No |

---

## 3 · User Stories & Acceptance Criteria
> Focus 100% on the **Anomaly Triangle**: missing data fallbacks, failures/timeouts, stored invariants (`act → leave → reopen → observe`).
> Zero Happy Path prose: standard flow is 1 formula `[State] + [Event] -> [Target State]`.
> **Compact Gherkin (BDD) Rule:** Write every AC as `Given <precondition>, when <action>, then <observable outcome>` (separated by `;` in the table — never use `|` or `;` inside a single AC). Use an optional `<details>` `Scenario:` block only for complex multi-variant rules.

| Story ID | Capability & Happy Path | Key Anomalies (AC-1..AC-n — Compact Gherkin) | Slice |
|---|---|---|---|
| Story 01 | **<Actor>:** <capability> — `[Idle] + [Action] -> [Success]` | **AC-1 (Safe State):** Given API returns unknown or missing fields, when screen loads, then render neutral fallback UI without crash; **AC-2 (Failure):** Given form is filled and network times out or returns 5xx, when user taps Submit, then show retry snackbar and preserve input; **AC-3 (Invariant):** Given item is saved, when user leaves and reopens screen, then persisted item is shown | `slice-01` |

### Key Technical Risks & Mitigations
- **Risk-01:** <e.g. DB migration rollback, API rate limit, backward compatibility> → Mitigation: <strategy>

---

## 4 · Slices & Step Execution Ladder
> **One step = One MR ≤ 300 changed lines**, ~3–5 files (excl. resources).
> **Inner Loop (Pragmatic TDD):** Translate each step's Compact Gherkin AC into a failing JVM test (**RED**), implement the minimal slice (**GREEN**), then simplify under `rules/code-hygiene.md` (**REFACTOR**). *(For pure UI polish or legacy modules without JVM test setup, log `TDD: n/a — <reason>`.)*
> **Step Order:** (1) No-UI logic → (2) Walking skeleton (unreachable) → (3) Happy path → (4) Errors & edge cases → (5) Polish.
> **Status Lifecycle:** `NOT PLANNED` → `TODO` → `IN PROGRESS` → `REVIEWING` (MR open) → `DONE` (merged)
> **Compaction Rule:** Keep active step `Files` / `Decisions` / `Tasks` inside `<details>`. When a step is `DONE`, drop checked-off boilerplate tasks and compact into 1–3 lines of permanent **Technical Decisions** (anti-hallucination anchor for subsequent steps & deltas).

### Slices Overview
| Slice ID | Name / Ticket | Owner | Delivers | Consumes / Mocks | Status |
|---|---|---|---|---|---|
| slice-01 | <PROJ-101> | <Dev> | <Capability> | <Contract types / Mock> | TODO |

---

### slice-01: <Name> (`PROJ-101`)
| Step | Scope | Key Acceptance (Observable — Compact Gherkin) | Status | MR / Commit |
|---|---|---|---|---|
| step-01 | No-UI logic: validation, use cases, mappers (unknown → safe state) | Given unexpected or null backend payload, when mapper runs, then map to `SafeType.UNKNOWN` without crash | DONE | `!101` `a1b2c3d` |
| step-02 | Walking skeleton: MVI ViewModel (`handleIntent`), UiState, Screen UI on mock | Given feature flag is on and mock repo returns 2 items, when screen opens, then list renders 2 items and intents update state | IN PROGRESS | — |
| step-03 | Happy path integration: real API / DB for success scenario only | Given authenticated user with real API 200 response, when screen opens, then real data renders on device | TODO | — |
| step-04 | Errors & edge cases: timeouts, 4xx/5xx, retry, empty states | Given network fails on load, when user sees retry banner and taps Retry, then screen recovers and renders data | TODO | — |
| step-05 | Polish & telemetry: loading skeleton, analytics, UI polish | Given screen loads and user completes primary action, when inspecting logcat/device, then loading skeleton transitions smoothly and analytics event fires | TODO | — |

<details>
<summary>📌 Technical Decisions & Active Step Plan (slice-01)</summary>

- **step-01 (DONE — Decisions):** `domain/<pkg>/<Validator>.kt` (pure Kotlin); `data/mapper/<Mapper>.kt` maps unknown/null → `SafeType.UNKNOWN`; unit tests in `<Mapper>Test.kt`.
- **step-02 (IN PROGRESS):**
  - **Files:** `ui/<pkg>/<Feature>ViewModel.kt`, `ui/<pkg>/<Feature>Screen.kt`, `di/<Feature>FakeModule.kt`, `<Router>.kt`
  - **Decisions:** Gate route behind `ff_<feature>_v2`; reuse existing `<SharedBanner>`; `Fake<Feature>Repository` returns 2 static items.
  - **Verification Target:** TDD (`<Feature>ViewModelTest#ac02_renders_mock_items` — RED → GREEN); Contract/Fixtures: `n/a` (or `C-01..C-03`)
  - **Tasks:**
    - [x] Define `UiState`, `Intent`, `Event` per `CONTRACT.md`
    - [ ] Write failing ViewModel test for `Key Acceptance` (RED)
    - [ ] Implement `handleIntent` on `Fake<Feature>Repository` (GREEN) & refactor
    - [ ] Connect Composable/Fragment to ViewModel behind feature flag

</details>

---

## 5 · Follow-ups & Phase 2 (Deferred Scope)
> Discovered technical debt, non-critical edge cases, or follow-up tickets found during implementation.

| Follow-up ID | Description | Originating Step | Target Ticket / Milestone |
|---|---|---|---|
| Followup-01 | <Deferred item> | step-03 | Phase 2 / PROJ-202 |
