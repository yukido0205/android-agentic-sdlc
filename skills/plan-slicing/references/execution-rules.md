# Execution Rules — Steps, Tests, Status, Evidence

How a slice turns into merged code, and how progress is proven. Each rule
carries its reason; drop the reason and it becomes ritual.

## Granularity

- 3–7 slices per epic, 3–5 steps per slice. More steps than that usually means
  the slice is really two — split it rather than stretching the list.

## What a step is

- **One step = one MR.** Estimate in days (0.5–4), but *size* in diff:
  - Target **150–250 changed lines**; **hard limit 300** — over it, split.
  - **~3–5 files (soft target)** — Clean Architecture layers may touch 6–7 small
    files; never cram multiple classes into one file just to lower the file count.
  - Resource files are ignored in both counts (Android `res/`; iOS asset
    catalogs and `.strings`).
- Each step has its own **Tasks** and **Acceptance** written as observable
  behaviour a reviewer or tester can check.
- **Acceptance about stored data is checked after reopening** — act, leave the
  screen (or restart the app), come back, observe. A screen that closes cleanly
  says nothing about what it wrote.
- **Shared data gets one line per entry point AND a live backstack sync check.** When two screens reach the same
  write with different inputs (the whole list vs only the new items), each
  entry is its own line — that is where one caller's assumption breaks another.
  Whenever another screen mutates data read by this screen (or vice versa), check
  `open reader (V1) → mutate on writer (V2) → press Back without restarting → observe V2`
  so one-shot `init {}` staleness bugs never slip past slice verification.
- **Assertions must pass the Vacuous-Pass Check.** Never accept a presence-only
  assertion (`assertVisible: results_list`); prove causal value predicates or
  before/after deltas.
- **A screen that holds input or picked state gets three lifecycle lines**, each
  checked on a device: process death (Home → `adb shell am kill <package>` →
  reopen from recents), configuration change (rotate, split screen / pop-up),
  and offline (at open and at the action). A line that cannot apply is written
  `n/a — <reason>`, never dropped. The edge-case checklist names these probes;
  this is what makes them tested instead of noted.

## Order of steps inside a slice

1. **No UI first** — validation, clocks, formatters. Things that fail silently
   get tested before a screen exists to hide them; a skeleton on static data
   proves nothing a reviewer can't see by eye.
2. **Walking skeleton** — UI on mock data, wired to the real logic from step 1,
   events fire. **Merged unreachable** behind the router/flag that hides the new
   screen (created here if missing) — mock data never reaches a user.
3. **Happy path** — the real API/DB for the success case only.
4. **Errors and edge cases** — timeout, 4xx, 5xx, carried from API up to UI.
5. **Polish** — loading skeletons, analytics, local cache, haptics.

**Every intermediate step must be shippable as merged.** Steps 2–3 fall back to
the *safe* state, never the optimistic one: a happy-path-only MR that merges
alone must not show success it cannot prove.

## Discipline while building

- **Scope isolation** — code only the current step; pre-built logic for the
  next step lands untested under the wrong MR.
- **Reuse before you add** — existing base components and utils first; no new
  helper/view class that duplicates one.
- **Ambiguity → stop.** Unspecified logic becomes a new `question-<NN>` in
  `PLAN.md §2 (Questions)`; the plan gives it an assumption in force; the step
  continues on that assumption. Never guess silently.
- **A screen being replaced is read-only.** Only the cutover MR touches it, and
  that MR deletes it — refactoring it pays twice for code about to vanish.
- **Branches are purely additive** — no shared config (`.editorconfig`, build
  files, lint baselines). Restructure your own code instead.
- **Prefix shared resource files per developer**, append at the end of your own
  block, never reflow — two devs in one big strings file conflict daily.
- **Run it on a device before calling a step done.** Insets, backgrounds and
  wrapping labels are invisible to green unit tests.
- **A wrong value on screen is fixed where the value is made, not where QA saw
  it.** Before writing the fix, grep every reader of that field (formatter,
  mapper, card, detail, form, email) and list them in the MR description; fix
  each one or route it to `PLAN.md §5 (Follow-ups & Phase 2)`. Fixing one reader of a shared value is
  how a resolved bug returns from the next entry point.
- **One bug, one MR.** Put tickets in one MR only when they share a root cause or
  the same lines, and the 300-line limit still applies. A bundle of unrelated
  fixes is reviewed as a whole and its regressions are traced to nobody.
- **Never invent a constant** (threshold, latency, cap) without a real source.
- **Check the budget before handing over:**
  `git diff --stat <target> -- . ':!*/res/*'` (Android) — add
  `':!*.xcassets/*' ':!*.strings'` on iOS.
- If the plans folder is gitignored, **code comments must not cite it** — state
  the reason itself.

## Tests per step (Layer-by-Layer Unit Test Coverage Gate)

- **Cover every touched layer with non-trivial logic** (Domain/UseCase business
  rules & `UNKNOWN` fallbacks, ViewModel state/concurrency transitions,
  Data/Repository error mapping & caching, UI formatters/helpers) so each
  layer's invariants are verified directly — including error, guard, and edge
  paths, not just the happy path.
- **Do not test (exempt)**: DTOs, data models, entities, enums; pure DI
  modules/wiring; repository wrappers that only pass through to API/DB with no
  branching; plain field-copy mappers.
- **Do test** a mapper that encodes a rule — unknown → safe state, enum
  fallbacks, derived states. That mapper is where a slice's behaviour switches on.
- **Run the touched Gradle module's full unit test suite before Gate / MR**
  (`./gradlew :<touched-module>:testDebugUnitTest`), not just `--tests '*<Feature>*'`,
  so shared-contract regressions surface before device QA.
- Inline mock data over ~15 lines goes into a shared fixture.

## Step status

```
TODO → IN PROGRESS → REVIEWING (MR open) → DONE (merged)
                         │
                  external blocker
                         ▼
                      BLOCKED  →  dependent steps: ON HOLD
```

- **Before `REVIEWING`, route every "Not this step's" line** to a `PLAN.md §5 (Follow-ups & Phase 2)` row
  or a named step in the owning slice. A note left in a finished step file is
  never read again.
- **Code done + tests green + MR open** → `PLAN.md §4`: tick the step's Acceptance, its header
  `REVIEWING`; dashboard: `REVIEWING` + MR link. **Do not tick the dashboard.**
- **Merged** → dashboard: tick, `DONE`, commit hash.
- **Blocked** (no API, no design) → dashboard: `BLOCKED` + reason + who
  unblocks; question into `PLAN.md §2 (Questions)`; dependent steps `ON HOLD`.

## Evidence

- **Every ✅ names its commit**, verified with `git merge-base --is-ancestor`,
  never from memory.
- **Built ≠ merged** — `REVIEWING` vs `DONE`; the gap is routinely days of work.
- **Abandoned work is VOID with a reason**, never ticked.
- **Say which estimates were agreed and which were derived.**
- Re-derive the percentage from the plan's own numbers and state the
  denominator — scope found mid-epic moves it *down*.
- **Progress reports start from `PLAN.md §4` but verify its ✅s against
  the tree.** The costliest mistakes are records that disagree with reality.

## Maintaining the plans

- **Never rewrite a finished plan.** A contradicting ruling gets a *superseded*
  banner and a pointer; the original reasoning stays as the record.
- **New scope gets a new plan folder**, not an edit to a closed slice.
- **Deferred work has one home:** the `PLAN.md §5 Follow-ups & Phase 2` section.
- **When an answer arrives, reconcile dependent records** in `PLAN.md §2` and `CONTRACT.md`, and fold the resolved question into `<details><summary>Resolved Questions (N)</summary>`.
- **Control length inside `PLAN.md` instead of splitting slices:** Splitting `PLAN.md` into `slices/*.md` forces agents to read every slice file on cross-slice deltas. Instead, keep all slices in `PLAN.md §4` as 1-row-per-step tables, fold active step details inside `<details>`, and **compact `DONE` steps** to 1–3 lines of permanent Technical Decisions (files, classes, flags, DI seams, invariants). Offload raw Figma node dumps to optional `FIGMA-CACHE.md` and keep Slack snippets chat-only.

## Plan folder layout (Lean 2-File Architecture + Optional Cache)

```
plans/<EPIC>/
  PLAN.md        ← Single source of truth: Scope/Screen Map, Questions, Stories, Compact Step Tables & <details> Technical Decisions, Phase 2
  CONTRACT.md    ← Shared Kotlin/Swift types, interfaces, MVI state/intent (if shared across slices)
  FIGMA-CACHE.md ← Optional machine-read cache for raw Figma node trees, tokens & copy (large Figma only)
```

**Anti-Overmanagement:** Eliminate `TASK-BREAKDOWN.md`, `PRD-TRACE.md`, `REGRESSION.md`, `TICKETS.md`, `use-cases.md`, and individual `slices/*.md` files. Keep cross-slice delta checks to a single read (`PLAN.md` + `CONTRACT.md`). Prefer a gitignored folder (`plans/`) over a new root folder that git would track.
