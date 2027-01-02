# Command Reference (`android-agentic-sdlc`)

> ← Back to [README.md](../README.md) | [Tiếng Việt (README_VI.md)](../README_VI.md)

Complete syntax, arguments, flags, inputs, outputs, and manual setup paths for all 14 skills, helper scripts, watchers, and pre-tool guards.

---

## 1. Detailed Skill Reference (14 Core Skills)

### 1.1. `plan-feature` — Lean Requirements & User Stories
- **When to Use:** Starting a new feature from a raw PRD, Figma link, Jira epic, or vague request.
- **Trigger / Command:**
  ```bash
  /plan-feature docs/prds/checkout-discount-prd.md
  # or
  /plan-feature "Build a biometric login option for users"
  ```
- **Inputs:** Raw requirement text, PRD markdown file, or user prompt.
- **Outputs:** Creates or updates `plans/<EPIC>/PLAN.md` containing reconciled requirements, self-contained open questions (with persona-aware Slack snippets), Anomaly Triangle User Stories, and technical risks.

---

### 1.2. `plan-slicing` — 3-Tier JIT Contract & Ladder Decomposition
- **When to Use:** Breaking down an epic's User Stories into parallel, reviewable vertical slices ($\le 300$ lines/MR) without causing context rot or planning hallucinations.
- **Trigger / Commands (3 Isolated Session Tiers — `/clear` Between Tiers):**
  ```bash
  # Tier 1 (Lead Session): Freeze Contract & list high-level Slices Overview (NOT PLANNED), then /clear
  /plan-slicing init ORDER-DISCOUNT

  # Tier 2 (Slice Owner's Fresh Session): Cut ONLY your assigned slice into a step outline (step-01..step-05), then /clear
  /plan-slicing plan slice-01

  # Tier 3 (1 Fresh Session Per Step): Scan code for step-01 only, micro-plan tasks, code, verify & ship MR, then /clear
  /plan-slicing step slice-01 step-01
  ```
- **Inputs:** `plans/<EPIC>/PLAN.md`.
- **Outputs:** `plans/<EPIC>/CONTRACT.md` (shared interfaces, DTOs, mocks) and inline step execution ladders inside `plans/<EPIC>/PLAN.md §4`.

---

### 1.3. `design-state` — Statechart Modeling & Static Validation
- **When to Use:** Designing non-trivial state machines ($\ge 4$ states, nested/parallel states, async concurrency/double-submit, or process-death recovery), generating bugfix Before/After state deltas, or reverse-engineering complex ViewModels. Skipped automatically for trivial CRUD.
- **Trigger / Commands:**
  ```bash
  # Mode 1: Forward Design into CONTRACT.md or flow-task.md
  /design-state plans/EPIC-42/PLAN.md

  # Mode 2: Bug Delta (Before -> After) for state/timing bugs
  /design-state --delta plans/APP-8092/flow-bug.md

  # Mode 3: Reverse-engineer an existing ViewModel/Manager
  /design-state app/src/main/java/com/app/checkout/CheckoutViewModel.kt

  # Static Validator (0 tokens): checks reachability, dead-ends, drift, determinism & async safety
  python3 skills/design-state/scripts/validate-statechart.py plans/EPIC-42/CONTRACT.md
  ```
- **Inputs:** `PLAN.md`, `flow-task.md`, `flow-bug.md`, or a Kotlin source file.
- **Outputs:** Dual-representation Statechart (Mermaid `stateDiagram-v2` + Transition & Guard Table with `IGNORE`/`DROP` + Lifecycle Recovery) validated by `validate-statechart.py`.

---

### 1.4. `code-domain` — Pure Domain Logic Extraction
- **When to Use:** Refactoring business logic out of fat ViewModels, Activities, or legacy helpers into pure Kotlin Clean Architecture.
- **Trigger / Command:**
  ```bash
  /code-domain app/src/main/java/com/app/user/UserViewModel.kt
  ```
- **Inputs:** Target Kotlin source file containing tangled logic and Android framework calls.
- **Outputs:**
  - Evaluates complexity (recommends skipping extraction if trivial CRUD).
  - Generates living domain specification: `docs/domain/<feature_name>.md` and pauses at an Approval Gate.
  - Creates pure Kotlin UseCases, Entities, and Sealed Errors with zero `android.*` imports.

---

### 1.5. `test-hunter` — Read-Only Defect Diagnosis
- **When to Use:** Analyzing a Jira defect, crash log, or user bug report without modifying code.
- **Trigger / Command:**
  ```bash
  /test-hunter "APP-8092: ANR occurs when user submits checkout with zero quantity items"
  # or
  /test-hunter crash-logs/anr-trace.txt
  ```
- **Inputs:** Bug description, stack trace, or logcat output.
- **Outputs:** A structured `DIAGNOSIS` report containing root cause failure mechanism, exact trigger conditions, and list of affected source files. **(Modifies zero code files.)**

---

### 1.6. `guard-blast` — Blast Radius, Entity Sync & Regression Matrix
- **When to Use:** Post-diagnosis in bug fixing, Phase 1 grounding in feature tasks, or when PRD/Figma requirements change mid-sprint.
- **Trigger / Commands:**
  ```bash
  # Mode 1: Mid-flight PRD/design delta
  /guard-blast spec docs/prds/v1.md docs/prds/v2.md

  # Mode 2: Feature / bug blast radius, Entity Read/Write Sync & executable regression targets
  /guard-blast plans/APP-8092/flow-bug.md
  ```
- **Inputs:** Diagnosis from `test-hunter`, feature brief, or diff between PRD documents.
- **Outputs:** Strict Allowlist of editable files, 5-edge neighbor touchpoints with `Writers ↔ Readers` live sync checks and legacy epistemic tags (`🟢/🟡/🔴`), plus executable Wide Gradle unit test and Cross-Ticket Maestro (`--impact-nav` / `--impact-domains` / `--impact-ids`) targets (`plans/<TICKET>/regression-plan.md`).

---

### 1.7. `test-author` — Prove-First Maestro Authoring & Static Validation
- **When to Use:** Proving acceptance criteria or bug reproductions live on a device first via Maestro MCP (`inspect_screen` + batched `run`), then freezing passing, standalone Maestro YAML flows to disk for flat-cost repeatable regression runs.
- **Trigger / Commands:**
  ```bash
  # Step 1: Prove ACs live via Maestro MCP and freeze standalone YAML flows
  /test-author plans/APP-8092/flow-bug.md --domain 02-checkout

  # Optional static fallback CLI: Scan XML android:id, Compose testTag & strings.xml by keyword
  python3 skills/test-author/scripts/extract-selectors.py app/src/main -k "checkout"

  # Step 2: Statically validate authored flows (no coordinate taps, assertions present)
  python3 skills/test-author/scripts/validate-flow.py .maestro/APP-8092/
  ```
- **Inputs:** Acceptance criteria, bug reproduction steps, or `PLAN.md` / `flow-bug.md`.
- **Outputs:** Validated, standalone Maestro YAML test flows (e.g., `.maestro/APP-8092/02-checkout/ac-01-repro.yaml`) using semantic selectors, plus overlay dismissal rules in `.maestro/_shared/popups.json`.
- **Note:** Never re-run `suite-runner.py` inside the same `/test-author` session if the ACs just passed via MCP. Use `suite-runner.py` in a fresh session for re-runs, Gate 3, or regression.

---

### 1.8. `test-runner` — Device Test Execution Engine
- **When to Use:** Running frozen Maestro suites for bug reproduction, vertical slice steps, smoke checks, or full regression on an emulator or physical device.
- **Invocation 1 — Inside Agent Chat (Slash Command & Natural Language):**
  ```text
  # Run a single vertical slice step in streaming terminal
  /test-runner .maestro/02-checkout/ -m step

  # Fast in-process bug reproduction run (15s timeout)
  /test-runner plans/APP-8092/flow-bug.md -m repro

  # Full regression suite run with streaming ANSI monitor
  /test-runner plans/APP-8092/flow-bug.md -m regression

  # Smoke tests in headless mode (suppresses external terminal, outputs in chat)
  /test-runner .maestro/ -m smoke --headless
  ```
  Natural language triggers:
  - `"run regression"` / `"verify on device"` → `regression` mode
  - `"test APP-8092"` / `"verify step-03"` → `step` mode
  - `"repro bug APP-8092"` → `repro` mode
  - `"run smoke tests"` → `smoke` mode

- **Invocation 2 — Direct CLI (Terminal / Shell / CI):**
  ```bash
  # Mode 'repro': Fast in-process run for bug reproduction
  python3 skills/test-runner/scripts/suite-runner.py plans/APP-8092/flow-bug.md -m repro

  # Mode 'step': Runs a vertical slice step in an external streaming terminal
  python3 skills/test-runner/scripts/suite-runner.py .maestro/02-checkout/ -m step

  # Mode 'regression': Ticket suite + cross-ticket canonical flows sharing _nav/ or domains
  python3 skills/test-runner/scripts/suite-runner.py plans/APP-8092/flow-bug.md -m regression \
    --impact-nav open-order-list,open-checkout --impact-domains order-list,checkout

  # Dry-run preview of primary + matched cross-ticket canonical flows (<0.2s, skips ad-hoc scratch folders)
  python3 skills/test-runner/scripts/suite-runner.py .maestro/APP-8092/ \
    --impact-nav open-order-list --impact-ids item_price_text --dry-run

  # Mode 'smoke': Fast smoke-tagged check for pull requests
  python3 skills/test-runner/scripts/suite-runner.py .maestro/ -m smoke

  # Headless flag (CI/CD or background runs)
  python3 skills/test-runner/scripts/suite-runner.py .maestro/ -m regression --headless

  # Decoupled build & isolated install for parallel agents (mutex device lock)
  python3 scripts/gradle-build.py assembleDebug
  python3 skills/test-runner/scripts/suite-runner.py .maestro/02-checkout/ -m step --install
  ```
- **Inputs:** Test directory path, test YAML file, or markdown state file containing a test matrix.
- **Outputs:** Live ANSI streaming terminal, `progress.log`, 1-read failure digests (`debug/digest_*.md`), failure screenshots/reports (`issues/`), and token usage summary.

---

### 1.9. `flow-bug` — End-to-End Bug Lifecycle Orchestrator
- **When to Use:** Single-command resolution of a Jira bug (*Diagnose → Repro → Fix → Verify → Ship*) with 3 human approval gates.
- **Trigger / Commands:**
  ```bash
  /flow-bug APP-8092
  /flow-bug resume APP-8092
  ```
- **Inputs:** Jira ticket ID or defect description.
- **Outputs:** Stateful tracking file `plans/<TICKET>/flow-bug.md`, verified minimal fix, and ready-to-merge branch.

---

### 1.10. `flow-task` — Standalone Sprint Task Orchestrator
- **When to Use:** Single-command delivery of an isolated mid-sprint feature or enhancement without an upfront `CONTRACT.md` (*Understand → Build → Prove → Ship*).
- **Trigger / Commands:**
  ```bash
  /flow-task APP-105 "Add voucher selection bottom sheet"
  /flow-task resume APP-105
  ```
- **Inputs:** Ticket ID and brief description or attached specs.
- **Outputs:** Lean single-file tracking state `plans/<TICKET>/flow-task.md`, verified implementation, and ready-to-merge branch.

---

### 1.11. `flow-queue` — Multi-Task Orchestrator
- **When to Use:** Running a batch of bugs and standalone tasks concurrently from one chat prompt in isolated git worktrees with batched Gate approvals.
- **Trigger / Commands:**
  ```bash
  /flow-queue PAY-101 (bug: crash on rotate), APP-105 (task: add date filter)
  /flow-queue status
  ```
- **Inputs:** List of ticket IDs and short briefs (auto-routed to `flow-bug` or `flow-task`).
- **Outputs:** Provisioned `.worktrees/<TICKET>` sandboxes and batched Gate 1/2/3 approvals.

---

### 1.12. `ship-mr` — Diff Auditing & Review Description Author
- **When to Use:** After implementation and verification, to audit staged git diffs against test evidence and draft a conventional commit + MR description.
- **Trigger / Command:**
  ```bash
  /ship-mr
  ```
- **Inputs:** Staged git diff and test output logs.
- **Outputs:** Conventional commit message and Markdown Merge Request description with embedded test evidence.

---

### 1.13. `watch-jira` — Dual-Mode Assigned Jira Watcher & Ownership Triage
- **When to Use:** Pinning a 0-token Coordinator session all day (`/watch-jira start`), triaging newly assigned Jira bugs/tasks (`test-hunter` + 2-stage `author_blame.py`), or reviewing overnight autonomous Draft MRs.
- **Trigger / Commands:**
  ```bash
  # Pin 1 Coordinator session (0 LLM tokens while idle; switches to after-hours worker pool overnight)
  /watch-jira start

  # Triage a single ticket or run one poll cycle
  /watch-jira APP-8092 --mode work-hours
  /watch-jira once
  /watch-jira digest
  ```
- **CLI Entrypoint (`scripts/watch-jira.py` & `scripts/watch-daemon.py`):**
  ```bash
  # 24/7 day-to-overnight daemon (auto-attaches macOS caffeinate; auto-detects Claude Code or Antigravity)
  python3 scripts/watch-daemon.py --daemon --auto-spawn

  # 0-token blocking wakeup inside a pinned Coordinator session
  python3 scripts/watch-daemon.py --wait-for-event --interval 180

  python3 scripts/watch-jira.py --once --mode after-hours --dry-run
  python3 scripts/watch-jira.py --apply-reassign APP-8092 --assignee "<account_id>" --comment-from-digest plans/_overnight/2026-12-29/jira-APP-8092.md
  ```
- **Outputs:** Ownership blame report (`REASSIGN_CANDIDATE` vs `FIX_MYSELF`), interactive Gate 1 or autonomous overnight Draft MR, and 2-tier Morning Digest (`plans/_overnight/YYYY-MM-DD/INDEX.md` + `jira-<TICKET>.md`).

---

### 1.14. `watch-mr` — Draft MR Creator & `BLOCK` / `WARNING` / `INFO` Feedback Watcher
- **When to Use:** Automatically creating tracked Draft MRs from `/ship-mr` output and triaging unresolved GitLab/GitHub review discussions with mandatory code Claim Check.
- **Trigger / Commands:**
  ```bash
  /watch-mr
  /watch-mr 412 --mode work-hours
  /watch-mr create APP-8092
  /watch-mr digest
  ```
- **CLI Entrypoint (`scripts/watch-mr.py`):**
  ```bash
  python3 scripts/watch-mr.py --once --dry-run
  python3 scripts/watch-mr.py --create-mr --ticket APP-8092 --title "fix(checkout): guard empty cart (APP-8092)" --body-file plans/APP-8092/mr-draft.md
  python3 scripts/watch-mr.py --post-reply --mr 412 --discussion "<disc_id>" --message "Fixed in abc1234 with unit test."
  ```
- **Outputs:** `BLOCK` / `WARNING` / `INFO` triage table, verified fix commits on the MR branch, and ready-to-post draft replies in `plans/_overnight/YYYY-MM-DD/mr-<MR_ID>.md`.

---

## 2. Parallel Agent Isolation Scripts & Guards

### Worktree Initializer (`scripts/init-worktree.sh`)
```bash
./scripts/init-worktree.sh PAY-101
# Or with a custom branch name:
./scripts/init-worktree.sh PAY-101 -b feature/pay-checkout
```
Creates `.worktrees/<TICKET>`, adds `.worktrees/` to `.gitignore`, and symlinks `local.properties`, `keystore.properties`, `secrets.properties`, `google-services.json`, `.agents/`, and `.claude/`.

### Serialized Gradle Build Wrapper (`scripts/gradle-build.py`)
```bash
python3 scripts/gradle-build.py assembleDebug
```
Uses OS-level `fcntl.flock()` semaphores (`/tmp/android_gradle_locks/slot-*.lock`, default `1` slot, configurable via `ANDROID_SDLC_GRADLE_SLOTS`) and passes `--max-workers=2` so concurrent worktrees share a single warm Gradle daemon without exhausting RAM.

### Pre-Tool Mechanical Guards (`hooks/scripts/pre-tool-guard.py`)
Runs natively in `<20ms` before `write_file`, `edit_file`, or `run_command`:
- **`[domain-purity-guard]`:** Blocks `import android.*` or `import androidx.*` inside `/domain/`.
- **`[maestro-static-gate]`:** Blocks `.maestro/**/*.yaml` files that violate `ac-NN-<slug>.yaml` naming, use coordinate taps (`point: x, y`), or omit assertions.
- **`[command-safety-guard]`:** Blocks raw `maestro test` CLI invocations (enforces `suite-runner.py`) and prompts confirmation on destructive Git/ADB commands (`git reset --hard`, `git push --force`, `adb uninstall`).
- **`[multi-device-guard]`:** Blocks un-isolated `./gradlew ... install...` commands without `ANDROID_SERIAL` when $\ge 2$ devices/emulators are active.
- **`[worktree-build-guard]`:** Blocks raw `./gradlew` inside `.worktrees/` (enforces `scripts/gradle-build.py`) and blocks `--stop` while another build slot is locked.
- **`[protected-branch-push-guard]`:** Blocks direct `git push` to protected branches (`main`, `master`, `develop`, `release/*`), enforcing feature/bugfix branches and Merge Requests.

### Dual-Mode Jira & MR Watcher Configuration (`.agents/watcher-config.json`)
Set environment variables `JIRA_BASE_URL`, `JIRA_EMAIL` (Jira Cloud), `JIRA_API_TOKEN`, and `GITLAB_TOKEN` / `GITHUB_TOKEN` (or authenticate `glab` / `gh` CLI), and optionally customize `.agents/watcher-config.json`:
```json
{
  "schedule": {
    "work_hours": "08:30-18:00",
    "work_days": ["mon", "tue", "wed", "thu", "fri"],
    "poll_interval_seconds": 180,
    "auto_spawn_work_hours": true,
    "caffeinate_macos": true
  },
  "git_host": { "provider": "auto", "target_branch": "develop" },
  "after_hours": {
    "session_driver": "auto",
    "antigravity_model": "pro",
    "max_concurrent_runs": 2,
    "auto_create_draft_mr": true,
    "allow_jira_reassign": false,
    "allow_auto_reply_info": false
  }
}
```

---

## 3. Manual Installation & Directory Layout

If you prefer manual setup instead of `./install.sh`, place or symlink files as follows:

| Target Platform | Workspace Path (Per-Project) | Global Path (Machine-Wide) |
| :--- | :--- | :--- |
| **Antigravity & Gemini CLI** | `<android-repo>/.agents/skills/*`<br>`<android-repo>/.agents/agents/*`<br>`<android-repo>/.agents/rules/code-hygiene.md`<br>`<android-repo>/.agents/hooks.json`<br>`<android-repo>/.agents/hooks/scripts/pre-tool-guard.py` | `~/.gemini/config/skills/*`<br>`~/.gemini/config/agents/*`<br>`~/.gemini/config/rules/code-hygiene.md`<br>`~/.gemini/config/hooks.json`<br>`~/.gemini/config/hooks/scripts/pre-tool-guard.py` |
| **Claude Code** | `<android-repo>/.claude/skills/*`<br>`<android-repo>/.claude/agents/*`<br>`<android-repo>/.claude/rules/code-hygiene.md`<br>`<android-repo>/.claude/hooks/scripts/pre-tool-guard.py` | `~/.claude/skills/*`<br>`~/.claude/agents/*`<br>`~/.claude/rules/code-hygiene.md`<br>`~/.claude/hooks/scripts/pre-tool-guard.py` |

### Enabling `PreToolUse` Guard in Claude Code (`.claude/settings.local.json` / `~/.claude/settings.json`)

Antigravity and Gemini CLI automatically load `hooks.json` installed by `./install.sh`, and `./install.sh --target claude` (or `--target all`) automatically registers `PreToolUse` into `<android-repo>/.claude/settings.local.json` (project) or `~/.claude/settings.json` (global). If you are installing manually for **Claude Code**, add the following `PreToolUse` entry to activate `pre-tool-guard.py`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Write|Edit|MultiEdit|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python3 -c 'import os,runpy; p=next((x for x in [\".claude/hooks/scripts/pre-tool-guard.py\",os.path.expanduser(\"~/.claude/hooks/scripts/pre-tool-guard.py\")] if os.path.exists(x)), None); p and runpy.run_path(p, run_name=\"__main__\")'",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

### Repository Structure

```text
android-agentic-sdlc/
├── LICENSE                       # MIT License
├── README.md                     # Overview, workflows & quick start (English)
├── README_VI.md                  # Overview, workflows & quick start (Vietnamese)
├── docs/
│   └── COMMANDS.md               # Full command reference, flags & manual setup
├── install.sh                    # 1-click installer for Antigravity, Gemini CLI & Claude Code
├── agents/
│   ├── code-reviewer.md          # Independent read-only code reviewer subagent
│   └── qc-tester.md              # Independent black-box Maestro QC tester subagent
├── scripts/
│   ├── gradle-build.py           # OS-flock Gradle build semaphore wrapper
│   ├── init-worktree.sh          # Native Android Worktree initializer (<0.2s)
│   ├── init_worktree.py          # Cross-platform Python worktree initializer
│   ├── maestro-mcp-wrapper.py    # Layout-only node filter proxy for Maestro MCP
│   ├── render_claude_agent.py    # Renders Antigravity subagents for Claude Code
│   ├── watch-daemon.py           # Unified 0-token Jira + MR watcher daemon (--wait-for-event / --daemon)
│   ├── watch-jira.py             # Jira assigned-ticket watcher & 1-command morning re-assign CLI
│   ├── watch-mr.py               # Draft MR creator & BLOCK/WARNING/INFO feedback watcher CLI
│   └── watchers/                 # Shared zero-dep core (config, state, blame, classifier, providers, digest)
├── hooks/
│   ├── hooks.json                # PreToolUse lifecycle hook configuration (Antigravity / Gemini CLI)
│   └── scripts/
│       └── pre-tool-guard.py     # <20ms mechanical guard
├── rules/
│   └── code-hygiene.md           # Always-on rule: Lean SOLID + Why-only Docs + YAGNI Simplify
├── skills/
│   ├── plan-feature/             # Reconcile PRD/Figma into lean PLAN.md + Slack questions
│   ├── plan-slicing/             # 3-tier JIT contract (CONTRACT.md) & vertical step slicing
│   ├── design-state/             # Harel Statechart modeling (stateDiagram-v2) & static validator
│   ├── code-domain/              # Extract pure Kotlin Clean Architecture domain layer
│   ├── test-hunter/              # Read-only root-cause defect investigator
│   ├── guard-blast/              # Lock editable file allowlist & 3-tier regression matrix
│   ├── test-author/              # Prove ACs live via Maestro MCP & freeze validated YAMLs
│   ├── test-runner/              # Run frozen Maestro suites in external terminal with device lock
│   ├── flow-bug/                 # End-to-end bug fix orchestrator with 3 approval gates
│   ├── flow-task/                # Standalone sprint task orchestrator with 3 approval gates
│   ├── flow-queue/               # Multi-ticket parallel orchestrator in isolated git worktrees
│   ├── watch-jira/               # Dual-mode Jira root-cause + git-blame watcher & overnight Draft MR flow
│   ├── watch-mr/                 # Dual-mode Draft MR creator & BLOCK/WARNING/INFO feedback triage
│   └── ship-mr/                  # Audit git diff against test logs & draft commit/MR description
└── tests/                        # Python unit tests for guards, wrappers & test-runner
```
