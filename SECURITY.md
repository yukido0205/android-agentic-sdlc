# Security Policy

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.**

Instead, please report them privately using GitHub's **Private Vulnerability Reporting**:
1. Go to the [**Security** tab](https://github.com/yukido0205/android-agentic-sdlc/security/advisories/new) of this repository.
2. Click **"Report a vulnerability"** and include reproduction steps, affected files/scripts (e.g., `hooks/scripts/pre-tool-guard.py`, `scripts/maestro-mcp-wrapper.py`, `install.sh`), and potential impact.

You can expect an initial response acknowledging your report as soon as practical, followed by status updates as a fix is prepared and verified.

## Security Model & Scope

`android-agentic-sdlc` runs locally inside a developer's machine and AI coding assistant session (Claude Code, Gemini CLI, Antigravity):
- **Zero telemetry & strictly scoped network access:** Core guardrails, skills, and build/device scripts (`hooks/`, `skills/`, `scripts/gradle-build.py`, `scripts/init_worktree.py`, `scripts/maestro-mcp-wrapper.py`) operate 100% locally on `git`, `adb`, Gradle, and Maestro stdio streams with zero outbound network calls. The opt-in watcher suite (`scripts/watch-jira.py`, `scripts/watch-mr.py`, `scripts/watch-daemon.py`, and `scripts/watchers/` — specifically `providers.py` for Jira/GitLab/GitHub HTTPS APIs or local `gh`/`glab` CLI auth, and `dispatcher.py` for localhost Antigravity `ConversationService` RPC) connects **only** to user-configured endpoints using user-supplied credentials — never to third-party telemetry services.
- **Defense-in-depth hooks:** `hooks/scripts/pre-tool-guard.py` acts as a local guardrail against accidental destructive commands and architectural leaks, not as an untrusted-code sandbox boundary. Always review third-party pull requests and untrusted Maestro YAML flows before executing them locally.
