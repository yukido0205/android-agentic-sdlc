---
name: ship-mr
description: 3-step Merge Request (MR) review, verification gate, and description author for mobile teams. Steps 1–2 audit the diff, claims, correctness (via the project reviewer) and tests; Step 3 generates conventional commit messages and structured MR bodies with testing evidence.
version: 1.1.0
tags: [git, merge-request, pull-request, conventional-commits, code-review]
---

# MR Message — 3-Step Review & Description Workflow

Use this skill to audit code changes and produce professional, review-ready Merge Requests (GitLab / GitHub).

---

## Step 1: Scope & Diff Audit (Review)

Before writing any MR description, audit the change:
1. **Diff Size & Budget:**
   - Run `git diff --stat <target-branch>...HEAD -- . ':!*/res/*' ':!*/test/*' ':!*/androidTest/*'`
     (target: ≤ 300 lines of production code; tests do not count, and are never dropped to fit).
   - Flag any large diffs that should be split into smaller slices.
2. **Scope Discipline:**
   - Verify every modified file directly corresponds to the planned fix or feature.
   - Any unrelated file (formatting-only, unrelated refactor) must be reverted or justified.
3. **Claim Check:**
   - Audit every claim in code comments or commit messages ("X is instantiated by Y", "Z never runs here").
   - Every claim must cite concrete code inspected in this session. Remove or correct unproven assumptions.
   - "Ported as is" / "same as the old code" is not a pass: a bug carried over is still a finding.
   - A comment or test that pins an order ("the server answers after X") is a hint: check the other order.
4. **Correctness Review (delegate, do not duplicate):**
   - Steps 1–3 check *what* changed, not whether it is *correct*. A diff can be in scope, lint-clean
     and green and still ship a race. Run the project's own reviewer on the branch:
     `.claude/skills/code-review/` if the project has one, otherwise the built-in `/code-review`.
   - If the project keeps a list of bugs past reviews let through (e.g. `.claude/skills/review-misses.md`),
     read it and check every changed file against the entries that match it.
   - The project reviewer's spec pass (PRD, API docs, designer notes) is the spec check. Record the
     version it checked against (PRD commit, design cache date) for Step 3. With no spec found, say
     "not checked against a spec" — never imply it passed.
   - Any 🔴 finding blocks shipping. Fix it, or name it in the MR as a known risk with the author's reason.

---

## Step 2: Quality Gate (Verification)

Check the following before approving readiness to ship:
- [ ] **Linter / Formatting:** Run the project linter (e.g. `:app:ktlintCheck`, `detekt`, or `spotlessCheck`). Zero new violations allowed.
- [ ] **Unit Tests:** Relevant feature unit tests pass.
- [ ] **Async State Tests:** Code that collects a flow into state, or has two writers on the same state,
  has at least one test that holds a response back (e.g. a `CompletableDeferred` gate) and lets the other
  writer finish first. `flowOf(...)` stubs emit everything at once, so they cannot show a race.
- [ ] **E2E / Device Tests:** AC-1 (reproduction) passes; regression suite passes.
- [ ] **Negative Control (Bug fixes):** The test or flow fails on unfixed code and passes with the fix.
- [ ] **Review Miss (Bug fixes):** `git blame` the lines the fix changes to find the MR that introduced
  the bug. If a review passed that MR, the project's reviewer missed it: tell the author, and suggest a
  follow-up MR that records the miss and adds the check (if the project keeps a misses list). Never put
  reviewer/skill changes inside the fix MR.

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

If the project has its own MR template (e.g. `docs/merge-request-template.md`, or an MR-message skill
that follows it), use that instead and only make sure it carries the spec version and review result below.

```markdown
## Summary
Brief 2-3 sentence overview of what changed and why.

## Ticket
- Closes [PROJ-123](https://jira.example.com/browse/PROJ-123)

## Changes
- Concise bullet points of technical modifications:
  - Added `...`
  - Fixed race condition in `...`

## Spec & Review
- **Checked against:** `<prd-file>` @ `<commit>`, design cache `<date>` (or "no spec — not checked")
- **Code review:** `<reviewer>` — `<N>` findings, `<M>` fixed; open ones listed under Risks

## Testing Evidence
- [x] **Unit Tests:** `<X> passing` (`<TestClass>`)
- [x] **Device / Maestro E2E:**
  - Repro Flow (`ac-01-repro.yaml`): **PASS**
  - Regression Flows: **PASS** (`<folder>/`)
- [ ] **Manual / QC Checklist:**
  - Verified on Android emulator (API XX)

## Blast Radius & Risks
- **Impacted Areas:** `<screen or domain components>`
- **Non-Impacted Areas:** Verified `<shared components>` remain untouched.
```
