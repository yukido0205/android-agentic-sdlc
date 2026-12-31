---
name: ship-mr
description: 3-step Merge Request (MR) review, verification gate, and description author for mobile teams. Steps 1–2 audit the diff, test coverage, and claims; Step 3 generates conventional commit messages and structured MR bodies with testing evidence.
version: 1.0.0
tags: [git, merge-request, pull-request, conventional-commits, code-review]
---

# MR Message — 3-Step Review & Description Workflow

Use this skill to audit code changes and produce professional, review-ready Merge Requests (GitLab / GitHub).

---

## Step 1: Scope & Diff Audit (Review)

Before writing any MR description, audit the change:
1. **Diff Size & Budget:**
   - Run `git diff --stat <target-branch>...HEAD -- . ':!*/res/*'` (target: ≤ 300 lines).
   - Flag any large diffs that should be split into smaller slices.
2. **Scope Discipline:**
   - Verify every modified file directly corresponds to the planned fix or feature.
   - Any unrelated file (formatting-only, unrelated refactor) must be reverted or justified.
3. **Claim Check:**
   - Audit every claim in code comments or commit messages ("X is instantiated by Y", "Z never runs here").
   - Every claim must cite concrete code inspected in this session. Remove or correct unproven assumptions.
4. **Statechart Alignment Check (Anti-Drift):**
   - When `CONTRACT.md §3`, `plans/<TICKET>/flow-task.md`, `plans/<TICKET>/flow-bug.md`, or `docs/domain/<feature>.md` defines a Statechart, verify `handleIntent` / state-machine code matches every Transition Table row (including `IGNORE`/`DROP` guards). If implementation evolved a transition, update the Statechart and re-run `python3 skills/design-state/scripts/validate-statechart.py <file>` before shipping.

---

## Step 2: Quality Gate (Verification)

Check the following before approving readiness to ship:
- [ ] **Linter / Formatting:** Run the project linter (e.g. `:app:ktlintCheck`, `detekt`, or `spotlessCheck`). Zero new violations allowed.
- [ ] **Layer-by-Layer Unit Tests:** Touched logic layers (Domain / ViewModel / Data) and any `Unit-Test-Delegated` QC gaps have passing unit tests.
- [ ] **E2E / Device Tests:** AC-1 (reproduction) passes; regression suite passes. If QC verdict is `PASS_WITH_GAPS`, every gap is explicitly listed with its verifying unit test.
- [ ] **Negative Control (Bug fixes):** The test or flow fails on unfixed code and passes with the fix.
- [ ] **Mechanical Proof & Hygiene (`prove.py` when `agentic-sdlc-core` is active):** `reviewed_head_sha` matches `git rev-parse HEAD` (zero post-review edits), 3-Tier Maturity level is stated accurately (never claim "Done" before `LEVEL_3_PHYSICAL_DEVICE_VERIFIED`), `voice` changes include a Before/After metrics table using *"simulation runs"* terminology, and attachments contain zero PII/emails/tokens.

---

## Step 3: Author MR & Commit Message (Ship)

Generate the commit message and MR description according to this standard:

### 1. Commit Message (Conventional Commits)
```text
<type>(<scope>): <short imperative description> (PROJ-123)

[Optional body explaining context, root cause, and architectural decision]
```
* **Types:** `feat` (new feature), `fix` (bug fix), `refactor` (code restructuring), `test` (adding/updating tests), `chore` (build/deps).
* **Length:** First line ≤ 72 characters.

### 2. Merge Request Body Template

```markdown
## Summary
Brief 2-3 sentence overview of what changed and why.

## Ticket
- Closes [PROJ-123](https://jira.example.com/browse/PROJ-123)

## Changes
- Concise bullet points of technical modifications:
  - Added `...`
  - Fixed race condition in `...`

## Testing Evidence
- [x] **Layer-by-Layer Unit Tests:** `<X> passing` (`Domain` / `ViewModel` / `Data` — `<TestClasses>`)
- [x] **Device / Maestro E2E (`QC Verdict: PASS | PASS_WITH_GAPS`):**
  - `E2E-Real` / `E2E-Fault` / `E2E-Stress`: **PASS** (`<folder>/`)
  - `Unit-Test-Delegated` Gaps *(if `PASS_WITH_GAPS`)*: None | `<TC-XX>` verified by `<UnitTestClass>`
- [ ] **Manual / QC Checklist:**
  - Verified on Android emulator (API XX) (`plans/<TICKET>/qc-checklist.md`)

## Blast Radius & Risks
- **Impacted Areas:** `<screen or domain components>`
- **Non-Impacted Areas:** Verified `<shared components>` remain untouched.

<!-- Optional: If /design-state generated a Statechart, replace this comment with the validated ```mermaid stateDiagram-v2 ... ``` block -->
```
