---
date: 2026-12-09
task: Remediate Issue #11, #12, and #13 acceptance review findings on feat/github-issue-acceptance-pipeline
status: completed
model: Gemini 4 Neon (High)
issue: "#11, #12, #13"
commit: "f60084e, 3b191bc (and #13 verification suite commit)"
context_files:
  - .github/scripts/issue_acceptance/models.py
  - .github/scripts/issue_acceptance/parser.py
  - .github/scripts/issue_acceptance/collector.py
  - .github/scripts/issue_acceptance/cli.py
  - .github/scripts/issue_acceptance/publisher.py
  - .github/scripts/issue_acceptance/provider.py
  - .github/scripts/issue_acceptance/budget.py
  - tests/issue_acceptance/conftest.py
  - tests/issue_acceptance/test_collector_and_revision.py
  - tests/issue_acceptance/test_duplicates_and_closure.py
  - tests/issue_acceptance/test_parser_and_approvals.py
  - tests/issue_acceptance/test_runner_and_budget.py
---

# Prompt Record: Remediate Issue Acceptance Review Findings (#11-#13)

## Reproducible Prompt

> Inspect the acceptance review comments on Issues `#10`-`#13` on `feat/github-issue-acceptance-pipeline` and remediate all blocking findings (`F-11-1`, `F-12-1`, `F-12-2`, `F-12-3`, `F-12-4`) and verification coverage gaps (`#13`):
> - For `F-11-1`: canonicalize multiline `AC-*` criteria blocks including continuation lines/nested evidence, and fail closed with a structured error on `ParsedCriteria.error` when duplicate `AC-N` IDs appear (blocking approval and `pass` without crashing `collect`).
> - For `F-12-1`: re-resolve linked PR head SHAs in `check_freshness()` and fail closed on drift or PR lookup errors.
> - For `F-12-2`: apply tiered downgrade on contradictory `pass` verdicts (`remaining`/`new` findings or non-empty `remediations` -> `changes_requested`; `unverified` findings or declared `AC-*` missing `fixed` evidence -> `incomplete`, with executed required test failures taking precedence as `changes_requested`).
> - For `F-12-3`: validate provider HTTP 200 JSON envelope types (`dict` root, non-empty `choices` list of `dict`, `dict` message, `str` content) and classify malformed envelopes as `unavailable` under the configured retry cap without leaking uncaught exceptions.
> - For `F-12-4`: reconcile each budget reservation exact-once across all provider execution and error paths, backed by idempotent reservation tracking in `BudgetTracker` and `FileBudgetLedger`.
> - For `#13`: add regression tests for `F-11-1` and `F-12-1`..`F-12-4`, direct behavioral tests for `collect_packet()` and `resolve_candidate_revision()`, deterministic required-test and provider failure contract tests, and `__test__ = False` on `TestSpec`, `TestCheckResult`, and `TestEvidenceBundle` to eliminate pytest collection warnings.
> - Keep `packages/` and `bin/` untouched, perform offline verification only, split changes into single-responsibility commits for `#11`, `#12`, and `#13`, and push `feat/github-issue-acceptance-pipeline`.

## Key Actions

1. Updated `models.py`, `parser.py`, `collector.py`, `cli.py`, and `publisher.py` to capture multiline `AC-*` continuation lines in `criteria_digest` and fail closed on duplicate criterion IDs (`#11`).
2. Updated `publisher.py`, `provider.py`, and `budget.py` to re-verify linked PR head SHAs in `check_freshness()`, enforce tiered `pass` consistency checks, validate provider HTTP 200 JSON envelopes as `unavailable` on structural mismatch, reconcile each budget reservation exact-once, and retry transient Windows lock permission races (`#12`).
3. Marked `TestSpec`, `TestCheckResult`, and `TestEvidenceBundle` with `__test__ = False`, extended `FakeGitHubClient`, added `test_collector_and_revision.py` and regressions across `test_parser_and_approvals.py`, `test_duplicates_and_closure.py`, and `test_runner_and_budget.py` (`#13`).

## Verified Outcomes

- Executed `python -B -m pytest -v tests/issue_acceptance -p no:cacheprovider` offline on Windows (Python 3.14.10, pytest 9.2.0, PyYAML 6.0.4): **53 passed, 0 failed, 0 skipped, 0 warnings**.
- Confirmed `git diff --name-only 8ec7aa3..HEAD -- packages bin` is empty.
- Live GitHub Actions execution and live DeepSeek API smoke testing remain unrun offline until PR merge and secret/hard-cap setup.
