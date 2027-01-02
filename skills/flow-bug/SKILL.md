---
name: flow-bug
description: One-command bug workflow for a single Jira bug — Understand → Fix → Prove → Ship (→ Feedback), with the user speaking only at 3 gates. Checks fire on the shape of the fix, and every run ends with a retro that feeds gotcha candidates back into the skills. Chains existing skills (test-hunter, guard-blast, test-author, test-runner, ship-mr) under the always-on code-hygiene rule and loops review → fix → device check on its own. Resumable from plans/<TICKET>/flow-bug.md.
when_to_use: Invoke explicitly with /flow-bug <TICKET> (or "/flow-bug resume <TICKET>"). Do NOT auto-trigger.
disable-model-invocation: true
---

# Flow bug — Understand → Fix → Prove → Ship (→ Feedback)

This skill owns only the **order**, the **gates** and the **state file**. Every step borrows an existing
skill or agent; read that skill when you reach it and do not restate it here.

The user speaks at **3 gates**. Everything between gates runs without asking, except where a
hard rule below says to ask.

## State — `plans/<TICKET>/flow-bug.md`

Create on first run; read it first on every run. It is the resume point. Layout:

```markdown
# <TICKET> flow bug
Phase: 1|2|3|4|5   Gate passed: 0|1|2|3   Track: fast|full   Branch: <name>   Base: <branch>
reviewed_head_sha: <HEAD-SHA-from-final-code-reviewer>
## Root cause      ← phase 1, ≤6 bullets
## Decision        ← gate 1, the user's words + any PM ruling id
## Fix-shape checks ← phase 1 step 6 (b–e): the checks that fired and their tables
## Statechart delta ← phase 1 step 6f (when check c, d, or e fires on Full track): Before -> After statechart, else `Statechart: SKIPPED (<reason>)`
## Risks           ← phase 1, top 5 only
## Regression plan ← path to regression-plan.md
## Acceptance      ← device lines, one "- " bullet each (the e2e skill reads them as AC-n):
                     first the repro line (ticket steps → expected result), then the
                     regression-plan lines
## Open questions  ← phase 1; resolved ones struck through
## Baseline        ← test classes that ran + counts, before the change
## Loop log        ← phases 3 and 5, one line per round: findings kept / dropped (why) / re-test result
```

`/flow-bug resume <TICKET>` (or `/flow-bug <TICKET>` with an existing state file) → continue at the
recorded phase. Never redo a passed gate.

## Phase 1 — Understand (no code changes)

1. Ticket: read the Jira issue (read-only). The branch name gives the ticket when none is passed.
2. Root cause: spawn the `test-hunter` agent with the ticket text and the suspected area. Keep its
   DIAGNOSIS, including `Files this fix touches`. On NEEDS-INFO, carry its questions to Gate 1 and
   re-spawn it with the answers. **At most 2 NEEDS-INFO rounds**: still unclear after round 2 →
   list what is unknown and stop. Never fix blind.
3. Reproduce on device (**Clean-Context Subagent** when not inside a `flow-queue` worker; inline fallback otherwise):
   a. Write the repro line as the first bullet of **Acceptance** in `plans/<TICKET>/flow-bug.md`
      (the ticket's steps → its **expected** result).
   b. **Prove & Freeze Repro Flow (`qc-tester`):** delegate to the **`qc-tester`** subagent (`agents/qc-tester.md`, scoped strictly to `plans/<TICKET>/qc-checklist.md` + `.maestro/**` + Maestro MCP / `validate-flow.py` / `suite-runner.py`; pass only ticket ID, repro AC bullet, and `.maestro/<TICKET>/` path) to record the repro TC and run `test-author` (Prove-First via Maestro MCP `inspect_screen` + batched `run`, never `adb shell uiautomator dump`, then freeze `.maestro/<TICKET>/.../ac-01-repro.yaml` and validate with `validate-flow.py`). The flow asserts the **expected** behaviour, so it fails today (reproduced) and will pass after the fix.
   c. *(Optional re-check if flow already existed)*: run `test-runner` with `-m repro`:
      `python3 skills/test-runner/scripts/suite-runner.py plans/<TICKET>/flow-bug.md -m repro`
      *(block-waits for external Terminal summary — never poll `progress.log`; read `debug/digest_*.md` on failure).*
   d. Record the compact subagent result under **Root cause**: reproduced / not reproduced (with the data or device
      state tried). A NEEDS-INFO question the device can answer (which value is sent, what the server
      returns) is answered here, not carried to Gate 1.
4. Pick the track and record it in the state file:
   - **Fast**: fix ≤5 lines, one file, and no change to a business flow (only a wrong value, a guard,
     or a mapping). Skip step 5. The regression plan = the repro line + one adjacent flow (plus any existing canonical flows matched via `--impact-nav` for the touched screen).
   - **Full**: anything else.
5. Blast radius, entity sync + regression (Full only): invoke `guard-blast` (Mode 2: Feature & Bug Blast Radius, Entity Sync & Regression Guard) using the `test-hunter` DIAGNOSIS:
   a. Trace 1–2 hops along the 5 coupling edges to map **Direct Impact (strict Allowlist)**, **Downstream Impact (`Writers ↔ Readers` live sync + neighbor epistemic tags `🟢 Invariant` / `🟡 Unverified` / `🔴 Suspected Bug`)**, and **Explicit Non-Impact (perimeter)**. Carry any `🟡`/`🔴` neighbor ambiguity to Gate 1 instead of mimicking latent bugs.
   b. Derive the Regression Matrix (Tier 1 Repro with Vacuous-Pass causal assertion, Tier 2 Live Backstack Sync & Cross-Ticket `_nav/` flows, Tier 3 Lifecycle/state invariants) and record concrete `--impact-nav` / `--impact-domains` / `--impact-ids` flags (previewed via `suite-runner.py --dry-run`).
   c. Write `plans/<TICKET>/regression-plan.md` and append the derived regression lines to **Acceptance** in `plans/<TICKET>/flow-bug.md`.
6. Open questions. Classify the planned fix by its shape and run every check whose trigger matches
   (none match → only (a)). Record (b–e) under **Fix-shape checks**.
   a. Always: for each step in the fix path ask "what if this fails / is empty / is duplicated /
      races / is retried?"
   b. **Bypass** — the fix skips, short-circuits, reorders or replaces an existing path (early
      return, skipped screen/callback/loader/init, new fast path). Read the old path and list
      everything it does. Mark each item: still done elsewhere (where) / not needed (why) / must be
      added. Read the code; don't list it from memory.
   c. **New or changed state** — a field, static, singleton, cache, preference, DB row or flag. Name
      the state's owner, derive every event that creates, resets or outlives that owner, and fill one
      row per state. A cell nobody can fill is a Gate 1 question. Default events by owner:
      View/Fragment/Activity → fresh launch, config change, recreation (background kill), back/finish ·
      ViewModel → process death, navigation pop · process static → new launch in a live process,
      process death · persisted (prefs/DB) → logout, account switch, app update, reinstall ·
      server/session → token refresh, offline.
   d. **Timing** — the fix depends on order, threads, delays, callbacks or lifecycle timing. List the
      interleavings it must survive; each one becomes a device or unit line.
   e. **Global Stream & Multi-Emission** — the fix adds a new listener/collector to a shared/global
      stream (`StateFlow`, `SharedFlow`, `EventBus`, singleton callback). Before writing code, fill all 3 items:
      1. **All Publishers (Write-Before-Emit Ordering):** list every publisher and verify dependent stores/state/singletons are written *before* `emit`/`notify`.
      2. **All Sibling Subscribers (Cascading Emission):** list other active subscribers on the same stream and check if any background listener triggers a cascading Event 2 after Event 1.
      3. **Combinatorial Input Matrix:** when the flow has ≥2 independent dimensions (e.g., 2×2 `Option A / Skip A` × `Option B / Skip B`), list both the ticket cell and adjacent cells for the test table.
   f. **Statechart Delta (when `c`, `d`, or `e` fires on Full track)** — invoke `design-state` Mode 2 (`--delta`) to render `### Before (Buggy)` (auto-ignored by validator) vs `### After (Fixed)` `stateDiagram-v2` + Transition Table in `plans/<TICKET>/flow-bug.md` (highlighting missing `IGNORE`/`DROP` or broken exits) and validate with `python3 skills/design-state/scripts/validate-statechart.py plans/<TICKET>/flow-bug.md`.
   Then list only the questions the code and PRD cannot answer. Check the PRD and the
   other platform's fix if the user mentions one.

### 🚦 Gate 1 — direction

Show: the repro result, root cause (≤6 bullets), the track and why, **Blast Radius (Allowlist + Downstream consumers)**, **Regression Matrix** (adjacent flows to be verified), the fix-shape checks that fired (with their tables), **Statechart Delta** (if generated), top risks, and open questions. One `AskUserQuestion` with the questions plus "approach to take" (and any extra downstream scenarios the user wants tested). The user adds context (other platform, PM ruling). Record it under **Decision**. Stop here until answered.

## Phase 2 — Fix

1. Branch: `bugfix/<TICKET>-<slug>` from the base the user names (default: the current release
   branch). If already inside a pre-provisioned `.worktrees/<TICKET>` whose branch lacks `-<slug>` or uses a generic prefix, rename it in place (`git branch -m bugfix/<TICKET>-<slug>`). If on a dirty tree, ask.
2. Baseline: Run the project's debug unit test task (e.g. `./gradlew testDebugUnitTest` or `./gradlew :app:test<Flavor>DebugUnitTest` per `build.gradle`) with `--tests '*<feature>*'` → record the test classes
   that actually ran and their counts. Zero classes, or only unrelated ones (quarantine, filter
   mismatch) → say so; don't record it as a baseline.
3. Implement the Decision following `rules/code-hygiene.md` ("Why"-only comments, verified claims).
4. **YAGNI & Simplify gate on the diff** (`rules/code-hygiene.md` §3) — remove anything nobody needs today:
   - logging no one reads, log-only interface methods, speculative params/flags/abstractions;
   - new public API that only tests call;
   - flatten deep nesting with guard clauses and strip dead code on the changed files.
5. **Scope check**: `git diff --name-only` against `guard-blast`'s Direct Impact Allowlist (from `plans/<TICKET>/regression-plan.md`). Any extra file not in the allowlist is either explicitly justified in one line in the state file or reverted. No cleanup-while-here.
6. **Layer-by-Layer unit tests** for the new behaviour (cover every touched logic-bearing layer — Domain/UseCase, ViewModel/State, Data/Repo — skipping pure pass-through DI/wiring):
   - **Opposite Branch & Combinatorial Matrix:** Whenever a shared guard/branch is modified, include at least 1 unit test for the **nearest opposite branch** (and adjacent cells from the Combinatorial Input Matrix if ≥2 dimensions exist).
   - **Multi-Event Sequence (≥2 Events):** For any async / reactive stream flow, include at least 1 unit test simulating **≥2 consecutive events** (e.g., Event 1 session/state change → Event 2 background data update → screen re-entry), not just isolated single-intent tests.
   - *(Testing Pyramid Boundary: keep full combinatorial & multi-event matrices in fast Unit Tests; keep device E2E tightly scoped to Repro + 1–2 adjacent flows.)*
   Run the feature tests during iteration, then run the **full unit test suite of every touched Gradle module** (`./gradlew :<touched-module>:testDebugUnitTest`, plus downstream consumer tests if cross-module) + the project linter (e.g. `:app:ktlintCheck`, `detekt`, or `spotlessCheck`) before Phase 3. A failing test →
   fix it, never skip it. **Build or compile failure → fix once; if it fails again, stop and show the
   error.** No retry loop.
   A test may be waived only with a named cause, from a full stack trace (or a thread dump if it
   hangs), that cannot be fixed inside the test. "A similar test is quarantined" or "the class is
   hard to test" is not a cause. Show the waiver at Gate 2.

## Phase 3 — Prove (loops on its own)

Repeat until a round keeps no finding (max 3 rounds; a 4th needs the user):

1. Device (**`qc-tester` Subagent** when not inside a `flow-queue` worker; inline fallback otherwise — may run in parallel with `code-reviewer` in step 2b once the APK is built):
   a. Add the regression plan's lines to **Acceptance** (once) in `plans/<TICKET>/flow-bug.md`.
   b. Build the debug APK (`./gradlew assembleDebug` or `gradle-build.py` in `.worktrees/`), then delegate device execution to **`qc-tester`** (`agents/qc-tester.md`, **Bugfix-Scoped QC** mode; prefer a fast/lightweight model tier if the host runtime supports selecting one, e.g. `flash` on Antigravity/Gemini or `sonnet` on Claude Code, instead of a heavy reasoning model; strict write scope `plans/<TICKET>/qc-checklist.md` + `.maestro/**` only — never edit app source code; returns a ≤20-line QC Report + `debug/digest_*.md` / `issues/NN-*.md` paths). **Split Authoring and Regression into 2 separate fresh-context `qc-tester` sessions** whenever both are needed (never run both in one session):
      - **Session A — Authoring (only if new regression ACs lack frozen flows):** deploy the freshly built APK to the target `<device_id>` first (`ANDROID_SERIAL=<device_id> ./gradlew installDebug` or `adb -s <device_id> install -r <apk>`) so live MCP proving runs against the fixed build rather than the stale Phase 1 APK; then pass only ticket ID, the missing Acceptance bullets (Repro + 1–2 adjacent flows from `regression-plan.md`), `<device_id>`, and `.maestro/<TICKET>/` → prove live via `test-author` (Maestro MCP → freeze standalone `.yaml` + `validate-flow.py`; never `adb shell uiautomator dump`), then end Session A.
      - **Session B — Frozen Suite & Cross-Ticket Regression Execution (fresh session):** pass only ticket ID, `plans/<TICKET>/regression-plan.md`, `.maestro/<TICKET>/`, `--install`, and the `--impact-nav` / `--impact-domains` / `--impact-ids` targets → run `python3 skills/test-runner/scripts/suite-runner.py plans/<TICKET>/flow-bug.md -m regression --install [--impact-nav <csv>] [--impact-domains <csv>] [--impact-ids <csv>]` (block-waits for Terminal completion — never poll `progress.log`; on failure read `debug/digest_<ac>_<ts>.md` in 1 call; stop immediately on `DATA_MISMATCH` if ≥2 old flows fail on hardcoded IDs, or fix up to 2 selector/overlay issues before returning genuine app failures).
   c. AC-1 (the repro) must now pass; all regression flows must also pass. If `qc-tester` returns `PASS_WITH_GAPS` (e.g., a race condition or HTTP fault classified as `Unit-Test-Delegated` after Tier 1–2), verify the delegated scenario is covered by a passing unit test with negative control and surface the explicit gap at Gate 2.
   d. **Negative control** — each line added for this ticket that guards new behaviour (not a line
      that checks an adjacent flow is unchanged) runs once on unfixed code: the base build, or the
      fix reverted locally and restored right after (check `git diff`). It must fail at its check,
      not at its precondition. Log both runs. A unit test for new behaviour gets the same treatment.
   e. New device flows: a precondition and the check fail with different messages, and no
      precondition depends on timing. Hold the state deterministically (fixture, offline, paused
      loader) instead of racing an animation, a network call or a timer.
2. Review, in three parts:
   a. `ship-mr` Step 1–2 (review + gate, no MR text yet).
   b. **Independent (`code-reviewer`)** (Full track, or any fix where a fix-shape check fired) — spawn the
      **`code-reviewer`** agent (`agents/code-reviewer.md`, read-only) with **only objective inputs**: the diff (`git diff <base>...HEAD`), the ticket's **Expected Result / Acceptance Criteria**, the Allowlist (`plans/<TICKET>/regression-plan.md`), the **Fix-shape checks** tables, `plans/<TICKET>/qc-checklist.md` (if present, to verify `Unit-Test-Delegated` gaps), and the **Statechart Delta** (if generated).
      - **Anti-Anchoring (Mandatory):** Do **NOT** pass the `plans/<TICKET>/flow-bug.md` file path (it contains `## Root cause` and `## Decision`); paste/extract only the objective sections above.
      - **No Leading Prompts:** Do **NOT** add a subjective checklist such as *"Specifically check: X, Y, Z"* to the reviewer prompt — let the reviewer discover blind spots independently.
      Its findings (including Concurrency/Shared Stream/State Leakage/Silent Failures, Anti-Dismissal checks, and Layer-by-Layer Unit Test Coverage Gate) go through step 3 like any other.
   c. **Claim check** — every code comment and commit-message line that states a cause or a source
      ("X is created by Y", "Z never runs here") cites a line read in this session. Otherwise fix it
      or delete it.
3. For **each** finding answer two questions before touching code:
   - *Who needs this, and what breaks for them without it?* No concrete answer → drop it, log why.
   - *What is the risk of changing it?* High → carry to Gate 2 instead of fixing.
   A failure that doesn't reproduce but has no root cause is not dropped: carry it to Gate 2 as an
   open risk, with its evidence path.
4. Fix the kept findings, re-run phase 2 steps 5–6, append one line to **Loop log**.
5. **Post-Review SHA Lock & Mechanical Proof (`prove.py` when `agentic-sdlc-core` is installed):**
   - Record `reviewed_head_sha: <git rev-parse HEAD>` in `plans/<TICKET>/flow-bug.md` immediately after the clean `code-reviewer` pass. Any subsequent 1-line edit invalidates the SHA and requires re-running `code-reviewer`.
   - When `agentic-sdlc-core` is present, run `python3 <core>/scripts/prove.py <TICKET>` to mechanically verify `Root cause`, `Baseline`, `Negative control`, `Allowlist` scope, 3-Tier Maturity (`LEVEL_1_CODE_WRITTEN` / `LEVEL_2_AUTOMATED_TESTS_PASSED` / `LEVEL_3_PHYSICAL_DEVICE_VERIFIED`), and `voice` simulation metrics tables before shipping.
   - *(Overnight Low-Risk Fast-Track)*: During `after-hours` runs on low-risk pure-logic bugs (`Track: fast`), passing unit tests + negative control satisfies automated verification without forcing full device E2E, provided physical-device status is explicitly disclosed.

Fast track: one round only, unless the review finds a 🔴.

### 🚦 Gate 2 — approvals

Present together: `code-reviewer` Verdict, `Flow & Completeness Map` & `Layer-by-Layer Test Gate`, unit test results (plus any waiver), `qc-tester` QC Report (`PASS` / `PASS_WITH_GAPS` with explicit `Coverage Gaps` if any, `plans/<TICKET>/qc-checklist.md` + negative control), findings carried for a decision, and any outward action still needed (real API mutations, external side effects, uninstalling a build). Device lines that need data the account lacks follow the e2e skill's data rule. Resume the loop with the answers.

## Phase 4 — Ship

1. Commit (conventional message, ticket in scope, attribution per session reminder). Stage only
   this fix's files; leave untracked agent configuration files out.
2. MR text: `ship-mr` Step 3, testing section from the e2e results — every box ticked or
   explicitly marked not run with the reason.
3. Update the state file: Phase 4, Gate 2 passed.
4. **Retro** — for each miss found after Gate 1 (by the device, the review, or the user), answer
   "which rule or knowledge would have caught it, and where does it belong?"
   - a process rule any bug could need → candidate for **flow-bug**;
   - tool or environment knowledge → candidate for **that skill's Gotchas**;
   - a fact about this codebase → memory, or tell the user.
   Record candidates in `.agents/gotcha-candidates.md` (Skill target / Status: pending /
   Found: date + ticket), phrased without the ticket's specifics.
   No miss → write nothing.

### 🚦 Gate 3 — hand-off

Print the push command (`git push -u origin <branch>`, plus GitHub `gh pr create` or GitLab `-o merge_request.create` as applicable) and the MR/PR text. The user pushes.

## Phase 5 — Review feedback (after Gate 3)

1. Check each comment against the code before accepting it; log valid / invalid (why) in the Loop log.
2. Valid → fix, test, negative control (Phase 3 step 1d), re-run the affected flows, then a new commit
   (not an amend) and updated MR testing lines.
3. Retro (Phase 4 step 4).

## Hard rules

- Every device action follows the 2-tier pipeline: new ACs/repro are proved live and frozen via `test-author` (Maestro MCP `inspect_screen` + `run` → standalone `.yaml` + `validate-flow.py`), while existing flows & regression execute via `test-runner` (`suite-runner.py` with `--open-terminal`). No full-screen screenshots on passing steps or raw `adb shell input tap` exploration.
- The Loop log and MR testing section record only what actually ran. A skipped step is written as
  skipped, with the reason.
- Never write to Jira; never push; never type credentials or create accounts.
- Outward effects (send, publish, delete real records) only on the user's yes, only to recipients
  the user named.
- Logs never contain email addresses or other PII — exception type, ids only.
- Code comments never cite `plans/`, Figma node ids or ticket analysis paths.
- Not in the PRD or the Decision → don't build it.

## Output per phase

End each phase with ≤8 lines: what is now true, what the next gate needs. No file dumps.
At each gate, when the session is long, end with: "Resume in a fresh session: `/flow-bug resume
<TICKET>`". The state file carries everything the next phase needs.
