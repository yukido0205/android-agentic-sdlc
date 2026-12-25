---
name: flow-task
description: One-command workflow for a standalone Jira/sprint feature or enhancement task without an upfront contract — Understand (Implicit Contract) → Build → Prove on Device → Ship, with the user speaking only at 3 gates. Bridges the gap between full epic slicing and bug fixing. Chains existing skills (code-domain, guard-blast, test-author, test-runner, ship-mr) under code-hygiene.md and suite-runner.py --install. Resumable from plans/<TICKET>/flow-task.md.
when_to_use: Invoke explicitly with /flow-task <TICKET> [description/brief] (or "/flow-task resume <TICKET>"). Use for single mid-sprint tasks without an upfront CONTRACT.md. Do NOT auto-trigger.
disable-model-invocation: true
---

# Flow Task — Understand → Build → Prove on Device → Ship (→ Feedback)

This skill owns the **order**, the **gates**, and the **state file** for a standalone feature or enhancement task. Every phase delegates to an existing skill or tool; do not reinvent their rules.

The user speaks at **3 gates**. Everything between gates executes autonomously.

## State — `plans/<TICKET>/flow-task.md`

Created on first run; read first on every resume. Format:

```markdown
# <TICKET> flow task
Phase: 1|2|3|4|5   Gate passed: 0|1|2|3   Track: fast|sliced   Step: 1/1 (or 1/2)   Branch: <name>   Base: <branch>
## Implicit Contract (Codebase Grounding) ← phase 1 (read-only): existing ViewModels/UseCases/State/Routes
## Blast Radius & Allowlist               ← phase 1: Direct Allowlist | Downstream Consumers | Explicit Non-Impact
## Anomaly Triangle & Acceptance          ← phase 1: 1-line happy path formula + AC-n bullets (safe fallback, errors, lifecycle)
## Open Questions & Trade-offs            ← phase 1: open questions (resolved struck through) + key trade-offs (optional on legacy tasks)
## Decision & Step Ladder                 ← gate 1: user approval + step outline (step-01..step-03 if sliced)
## Baseline                               ← unit test classes that ran + counts, before the change
## Loop Log                               ← phases 3 and 5, one line per round: findings kept / dropped / re-test result
```

`/flow-task resume <TICKET>` continues from the recorded phase. Never redo a passed gate.

---

## Phase 1 — Understand & Ground (Read-Only, Zero Code Changes)

1. **Ticket & Inputs:** Read ticket, description, and attached specs/Figma/API.
   - Missing Figma or API? Never halt. Adopt Mock-First / Skeleton mode; document assumptions in `Open Questions`.
2. **Codebase Grounding & Implicit Contract (Anti-Hallucination):**
   - Read-only scan of the target area in the repository.
   - Extract the **Implicit Contract**: exact class names, methods, ViewModels, `UiState`, `Intent`, UseCases, Repositories, and Navigation routes already in the codebase.
   - **Iron Rule:** Never invent duplicate abstractions or new wrapper interfaces when existing signatures suffice.
3. **Blast Radius & Scope Lock (via `guard-blast`):**
   - **🟢 Direct Impact (Strict Allowlist):** 2–5 files directly created or modified. Any file outside this list fails the scope check.
   - **🟡 Downstream Impact (Consumers):** Adjacent screens/observers that consume modified state/classes.
   - **🔴 Explicit Non-Impact:** Unrelated modules strictly forbidden from refactoring.
4. **Acceptance & Anomaly Triangle:**
   - Happy path is a 1-line formula: `[Current State] + [Event] -> [Target State]`.
   - Acceptance criteria (`AC-01`..`AC-n`) focus 100% on the **Anomaly Triangle**:
     - *Missing/Null Backend Data:* Map to safe state (`UNKNOWN`/empty), never optimistic.
     - *Errors & Resiliency:* Timeouts, 4xx/5xx, offline fallback, retry.
     - *Lifecycle & Stored Invariants:* Process death (`adb shell am kill`), configuration change / rotate, back/reopen.
5. **Track Selection:**
   - **Fast:** Diff ≤ 150 lines, ≤ 4 files, 1 self-contained step (`step-01`).
   - **Sliced:** Diff 150–600 lines → split into 2–3 lightweight steps (≤ 300 lines each):
     - `step-01`: Domain/business logic & validation (no-UI).
     - `step-02`: UI layout, MVI wiring, and mock integration.
     - `step-03`: Real integration, error handling, and polish.
6. **Open Questions & Trade-offs (Outer Loop SDD):** List ambiguities with persona-aware Slack snippets (`👉 [A]` vs `👉 [B]`) and safe default assumptions, plus any non-obvious architectural trade-offs (chosen option vs rejected alternative) to review before touching production code. *(Optional when resuming legacy `flow-task.md` files.)*

### 🚦 Gate 1 — Direction & Scope

Present: Implicit Contract summary, Allowlist files, selected Track, Step Ladder, Acceptance lines, Open Questions, and Key Trade-offs.
Wait for user decision. Record user response under **Decision & Step Ladder**.

---

## Phase 2 — Build (Scoped Inner Loop — Pragmatic TDD)

1. **Branch & Workspace:** Branch `feat/<TICKET>-<slug>` from base. When running in parallel agents, execute inside `.worktrees/<TICKET>` (initialized via `scripts/init-worktree.sh`).
2. **Baseline:** Run project unit tests with `--tests '*<feature>*'` to capture baseline count.
3. **Pure Domain Extraction (if business logic is non-trivial):**
   - Invoke `code-domain` to extract pure Kotlin UseCases into `/domain/` (enforced pure by `pre-tool-guard.py`). Skip for pure UI/CRUD tasks.
4. **Inner Loop TDD (RED → GREEN → REFACTOR per AC):**
   - **RED (Test First):** Translate each behavioral `AC-01..AC-n` (Domain/Mapper/ViewModel `handleIntent`, plus DTO/fixture `*ContractTest` if adding/changing an API payload) into a failing JVM unit test *before* editing production code (at most 1 behavioral test file + optional 1 `*ContractTest` per step). Run targeted unit tests (`./gradlew testDebugUnitTest --tests '*<Feature>Test*'` or `python3 scripts/gradle-build.py ...`) and confirm behavioral failure. *(Escape hatch: for pure UI layout/polish or legacy Android-coupled modules without a JVM test harness, log `TDD: n/a — <reason>` and proceed to GREEN + Phase 3 Maestro E2E.)*
   - **GREEN (Minimal Implementation):** Code strictly the current step within the Direct Impact Allowlist until targeted JVM tests pass.
   - **REFACTOR (`rules/code-hygiene.md`):** Apply YAGNI & Simplify (flatten nesting with guard clauses, strip debug logs and speculative params) and re-run targeted JVM tests to confirm GREEN stays green.
5. **Scope Check:** Run `git diff --name-only` against the Direct Impact Allowlist. Max 300 lines diff (excluding `res/`).
6. **Lint & Decoupled Compile:**
   - Run project linter (`ktlintCheck`, `spotlessCheck`, or `detekt`).
   - **Decoupled Compile:** Run `./gradlew assembleDebug` (in `.worktrees/<TICKET>/`, use `python3 scripts/gradle-build.py assembleDebug` or `.agents/scripts/gradle-build.py` to serialize builds via OS `flock`). Build failure → fix once; if it fails again, stop. (Exit `75` / `[BUILD_SLOT_BUSY]` means another worktree is building—retry without editing code.)

---

## Phase 3 — Prove on Device & Independent Review (Isolated Execution)

Repeat until a round keeps no finding (max 3 rounds). After Phase 2 build succeeds, you may dispatch **`qc-tester`** and **`code-reviewer`** **in parallel**:

1. **Independent QC Execution (`qc-tester` Subagent & Parallel-Safe):**
   - **Delegate to `qc-tester` (`agents/qc-tester.md`, Default):** After Phase 2 coding/build, the main session carries heavy codebase history. Delegate independent test design and device verification (first pass or re-run, including up to 2 selector/overlay fixes) to the **`qc-tester`** clean-context subagent so test cases stay black-box and device tool calls do not re-read main-session history.
     - *Pass only:* ticket ID, PRD / `plans/<TICKET>/flow-task.md` Acceptance bullets, `.maestro/<TICKET>/` path, whether frozen flows already exist, device ID (if known), and whether `--install` is needed. (Do **not** pass Coder reasoning or Kotlin implementation.)
     - *Strict subagent scope:* writes only `plans/<TICKET>/qc-checklist.md` and `.maestro/**`, and runs Maestro MCP / `validate-flow.py` / `suite-runner.py`. **Never touches production source files** (returns genuine `ASSERTION_FAILED` / `APP_CRASH_OR_ANR` failures to the main agent with `debug/digest_*.md` + `issues/NN-*.md` paths).
     - *Inline fallback:* if already running inside a `flow-queue` worker / nested subagent (e.g., `.worktrees/<TICKET>` where subagent nesting is unavailable), execute the exact same steps inline.
   - **First pass (no frozen flows yet):** `qc-tester` writes `plans/<TICKET>/qc-checklist.md` from specs, proves ACs live via `test-author` (Maestro MCP `inspect_screen` at most once per new screen + batched `run`; never `adb shell uiautomator dump`), registers any random app overlays in `.maestro/_shared/popups.json`, freezes standalone `.maestro/<TICKET>/.../ac-NN-<slug>.yaml` flows, and validates with `validate-flow.py`. (Do not re-run `suite-runner.py` in the same round if ACs just passed via MCP.)
   - **Re-runs / subsequent rounds / regression:** `qc-tester` executes frozen flows via `test-runner` with `--install`:
     ```bash
     python3 skills/test-runner/scripts/suite-runner.py .maestro/<TICKET>/ -m step --install
     ```
     *(Auto-leases idle emulator via mutex lock, sets `ANDROID_SERIAL`, installs APK exclusively to locked device, streams live ANSI terminal, and block-waits until completion — never poll `progress.log`. On failure, read `debug/digest_<ac>_<ts>.md` in 1 call).*
   - AC-01 through AC-n must pass.
   - **Negative Control:** For safety guards, verify failure on invalid state or inverted condition.
2. **Independent Code Review (`code-reviewer` Subagent + Diff Audit):**
   - **Delegate to `code-reviewer` (`agents/code-reviewer.md`):** Spawn the read-only `code-reviewer` subagent with only `plans/<TICKET>/flow-task.md` (Implicit Contract, Allowlist, ACs) and `git diff <base>...HEAD` — never the Coder's reasoning. Audits requirement drift, production blast radius, `rules/code-hygiene.md`, and Allowlist (diff size `~300` lines is treated as an advisory should-have, never a blocker).
   - Complete `ship-mr` Step 1–2 and **Claim Check** (every comment/commit stating a cause cites a line read in this session).
3. **Finding Resolution:** Fix kept findings (all 🔴 Blockers from `code-reviewer` and genuine failures from `qc-tester`), re-run unit tests, and append to **Loop Log**.
   *(For Sliced track: when current step passes, commit and proceed to next step).*

### 🚦 Gate 2 — Approvals

Present: `code-reviewer` Verdict & findings, Diff line count, unit test results, `qc-tester` QC Report (`plans/<TICKET>/qc-checklist.md` + live device proof), and remaining steps. Stop until answered.

---

## Phase 4 — Ship

1. **Commit:** Conventional commit message scoped to ticket (e.g. `feat(checkout): add voucher bottom sheet (#APP-105)`).
2. **MR Description:** Generated via `ship-mr` Step 3 with testing checkboxes filled with device proof.
3. **State Update:** Mark Phase 4, Gate 2 passed in `plans/<TICKET>/flow-task.md`.
4. **Retro:** For unexpected gotchas, record candidate in `.agents/gotcha-candidates.md`.

### 🚦 Gate 3 — Hand-off

Print push command (`git push -u origin <branch>`) and MR body. User pushes.

---

## Phase 5 — Review Feedback (Post-Ship)

1. Parse reviewer comments; log valid / invalid in Loop Log.
2. Fix valid feedback, re-test on device (`suite-runner.py -m step --install`), create new commit (not amend).

---

## Hard Rules

- **Zero Code Before Gate 1:** Phase 1 is strictly read-only.
- **Allowlist Scope Enforcement:** `git diff --name-only` must never exceed Direct Impact files. Max 300 lines diff per step.
- **Decoupled Build & Install:** Use `./gradlew assembleDebug` (or `python3 scripts/gradle-build.py assembleDebug` inside `.worktrees/`) to compile; use `suite-runner.py --install` to deploy to device. Raw `./gradlew installDebug` without `ANDROID_SERIAL` is mechanically blocked.
- **Single-File State Tracking:** All status lives in `plans/<TICKET>/flow-task.md`. Never generate redundant markdown files.
- **Strict Selector Quality:** Author Maestro flows using semantic selectors (`id:` / `text:`). Coordinate taps (`point:`) are blocked by `pre-tool-guard.py`.
