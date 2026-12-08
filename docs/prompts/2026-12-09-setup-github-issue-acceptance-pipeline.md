---
date: 2026-12-09
task: Set up GitHub Actions Issue acceptance and duplicate triage pipeline via github-issue-acceptance v0.2.0
status: completed
model: Gemini 4 Neon (High)
issue: "#10, #11, #12, #13"
commit: 0548695d0f46ca2b20221cf2c8c5bd25292848f3
context_files:
  - .github/ISSUE_TEMPLATE/acceptance-issue.yml
  - .github/issue-acceptance/review-request.md
  - .github/issue-acceptance/review-report.md
  - .github/issue-acceptance-config.json
  - .github/workflows/issue-acceptance.yml
  - .github/scripts/issue_acceptance/cli.py
  - .github/scripts/issue_acceptance/collector.py
  - .github/scripts/issue_acceptance/test_runner.py
  - .github/scripts/issue_acceptance/budget.py
  - .github/scripts/issue_acceptance/provider.py
  - .github/scripts/issue_acceptance/publisher.py
  - docs/issue-acceptance.md
  - README.md
---

# Prompt Record: Setup GitHub Issue Acceptance Pipeline

## Reproducible Prompt

> Invoke the latest `ai-check-issue` (`github-issue-acceptance` v0.2.0) skill for `ZS912719/stop-being-a-humain-api` (`main`). Clarify execution boundaries via interactive prompts and confirm: all Issues (initial duplicate/quality triage plus all follow-up comments), automated `acceptance-review` label creation/attachment on published reviews, latest-state concurrency coalescing, `@ZS912719` authorized actor/maintainer gate, DeepSeek `deepseek-v4.1-flash` (`DEEPSEEK_API_KEY`) with approved repository content transfer and `2.00 CNY` periodic aggregate cap, Issue-authorized offline test execution with `cache-mode: none`, append-only comments with `auto_close_completed: false` and comment-only duplicate reporting, no edits to `packages/` or `bin/`, no overlap with Issue `#9`, offline verification only, and push to a feature branch after creating single-responsibility GitHub Issues assigned to `@ZS912719`.

## Key Actions

1. Created single-responsibility GitHub Issues `#10`, `#11`, `#12`, and `#13` assigned to `@ZS912719`.
2. Added `.github/ISSUE_TEMPLATE/acceptance-issue.yml`, `.github/issue-acceptance/review-request.md`, `.github/issue-acceptance/review-report.md`, and `.github/issue-acceptance-config.json`.
3. Implemented `.github/scripts/issue_acceptance/` (`config.py`, `models.py`, `identity.py`, `sanitize.py`, `parser.py`, `collector.py`, `test_runner.py`, `budget.py`, `provider.py`, `publisher.py`, `cli.py`).
4. Added `.github/workflows/issue-acceptance.yml` with 4 isolated jobs (`collect`, `test`, `review`, `publish`), `cache-mode: none` isolation, and zero untrusted shell interpolation.
5. Added offline `pytest` verification suite under `tests/issue_acceptance/` and documented the pipeline in `docs/issue-acceptance.md` and `README.md`.

## Verified Outcomes

- Executed `python -m pytest -v tests/issue_acceptance` offline on Windows (Python 3.12.7): 36 passed, 0 failed, 0 skipped.
- Verified zero modifications under `packages/` and `bin/`.
- Live GitHub Actions execution and live DeepSeek smoke testing remain pending until PR merge to `main` and secret/hard-cap configuration.
