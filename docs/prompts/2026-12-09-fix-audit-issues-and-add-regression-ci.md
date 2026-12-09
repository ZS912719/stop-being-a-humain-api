---
date: 2026-12-09
task: Resolve audit defects (#3-#7), reconcile standalone documentation (#8), and add offline regression suite and CI (#9)
status: completed
model: Gemini 4 Neon (High)
issue: "#3, #4, #5, #6, #7, #8, #9"
commit: 625920d
context_files:
  - packages/local-execution/agent_knowledge_local/executor.py
  - packages/local-execution/agent_knowledge_local/team.py
  - packages/shared-contracts/agent_knowledge_contracts/mcp.py
  - docs/team-onboarding.md
  - docs/workflow.md
  - docs/mailboxes.md
  - docs/opencode.md
  - docs/unattended-settings.md
  - docs/revision-loop.md
  - docs/two-device-test.md
  - docs/local-execution.md
  - pyproject.toml
  - .github/workflows/ci.yml
  - README.md
  - tests/conftest.py
  - tests/test_mcp_transport.py
  - tests/test_team_collaboration.py
  - tests/test_knowledge_and_tasks.py
  - tests/test_executor_and_recovery.py
  - tests/test_scheduler_and_contracts.py
  - tests/test_packaging_and_cli.py
---

# Prompt Record: Resolve Issues #3-#9 and Add Offline Regression Suite + CI

## Reproducible Prompt

> Check Issues `#3`-`#9` in `ZS912719/stop-being-a-humain-api`, clarify boundaries before acting, push local commits on the active feature branch first, then create an independent branch `fix/issues-3-to-9` from `main` and implement atomic single-responsibility commits for:
> 1. `#3`: Audit security-relevant Git metadata (`config`, `config.worktree`, `HEAD`, `packed-refs`, `commondir`, `refs/**`, `hooks/**`, `info/**`, worktree `.git` pointer/`gitdir`/`commondir`, and staged index entries via `git ls-files --stage -z` while ignoring `git status` stat-cache refreshes) in both `read_only` and `scoped_write` modes, failing with human reconciliation and preserving evidence without silent rollback.
> 2. `#4`: Make `team.overlap()` platform-aware (case-insensitive by default on Windows, case-sensitive on POSIX, with explicit `case_sensitive` override) while keeping `team.covers()` strictly case-sensitive and preserving stored path casing.
> 3. `#5`: Normalize `business_key` via `text_value()` before duplicate lookup, digesting, and persistence in `TeamService.send_team_instruction()`.
> 4. `#6` & `#7`: In `agent_knowledge_contracts.mcp.serve_client`, skip blank lines, emit JSON-RPC `-32700` (`id: null`) on malformed JSON and recover for subsequent valid traffic, and strictly validate JSON-RPC `"2.0"` envelopes (`jsonrpc`, `method`, `params`, `id`, notification rules) with `-32600` before `initialize` or method dispatch without altering MCP `protocolVersion` negotiation.
> 5. `#8`: Reconcile copied `docs/*.md` workflow guides with the standalone `ak-local` / `agent_knowledge_local` entrypoints, 30-tool counts, and valid repository references.
> 6. `#9`: Add an offline `pytest` regression suite under `tests/`, a Windows/Linux GitHub Actions CI workflow (`.github/workflows/ci.yml`), and `README.md` testing/boundary documentation.
>
> Explicit non-goals: zero real LLM or paid API calls, no edits to `#10`-`#13` pipeline files, no restoration of removed legacy wrapper scripts, no auto-merging PRs or closing Issues, and preserve existing untracked local audit files.

## Key Actions

1. Verified `feat/github-issue-acceptance-pipeline` was pushed (`Everything up-to-date`) and branched `fix/issues-3-to-9` from `main` (`8ec7aa3`).
2. Applied and committed single-responsibility fixes for `#3` (`3382c1c`), `#4` (`a711c87`), `#5` (`e26547f`), `#6` (`b677d23`), `#7` (`47285c6`), and `#8` (`5c29239`).
3. Configured `pyproject.toml` (`[tool.pytest.ini_options]`), authored 30 offline regression cases across 6 test modules under `tests/`, added `.github/workflows/ci.yml` covering `ubuntu-latest` and `windows-latest` across source, root-package, split-package, and `npm pack` checks, and documented `Testing & CI` in `README.md` (`625920d`).

## Verified Outcomes

- Offline regression suite (`python -B -m pytest -v tests -p no:cacheprovider`) passed on Windows (`Python 3.14.10`, `pytest 9.2.0`): **30 passed, 0 failed, 0 skipped, 0 warnings** (including isolated `--no-build-isolation --no-deps` root and split pip installs, `npm pack` archive extraction and 30-tool stdio MCP handshake, real local Python subprocess + Git worktree metadata audit checks, and static AST import checks).
- Documentation link and legacy-command verification confirmed zero broken relative links and zero runnable legacy `agent_knowledge` commands in `docs/*.md`.
- Does not prove live GitHub Actions execution, real LLM provider integrations, or adversarial OS-level sandboxing within the same user account.
