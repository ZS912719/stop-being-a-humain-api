# Automated Issue Acceptance Pipeline

This repository includes an automated GitHub Actions pipeline (`.github/workflows/issue-acceptance.yml`) configured using `github-issue-acceptance` v0.2.0 to triage all Issues (including Open+Closed duplicate checks on creation and updates), evaluate follow-up comments, run Issue-authorized offline tests, and publish deterministic acceptance reviews.

## Architecture & Job Isolation

```mermaid
flowchart LR
    E[Issue / Comment / Dispatch Event] --> C[collect job: read-only, nonce isolation]
    C -->|authorized + approved plan| T[test job: cache-mode none, no secrets]
    C --> R[review job: DeepSeek deepseek-v4.1-flash]
    T --> R
    R --> P[publish job: issues:write only, guardrails + label]
```

Each stage runs in a separate GitHub Actions job with least-privilege permissions:

- **`collect`**: `contents: read`, `issues: read`, `pull-requests: read` (`cache-mode: none`). Parses acceptance criteria (`criteria_digest`), test plans (`test_plan_digest`), digest-bound maintainer approvals, bounded Open+Closed historical Issues, and exact 40-character base/head SHAs.
- **`test`**: `contents: read` only (`cache-mode: none`, setup-python caching disabled, `persist-credentials: false`). Executes only maintainer-approved tests matching `test_plan_digest` in a stripped environment with zero `GITHUB_TOKEN`, `DEEPSEEK_API_KEY`, or Actions cache tokens.
- **`review`**: `contents: read` (`cache-mode: none`). Holds `DEEPSEEK_API_KEY` solely for calling `https://api.deepseek.com/chat/completions` (`deepseek-v4.1-flash`) with redirects blocked and JSON-only schema validation.
- **`publish`**: `contents: read`, `issues: write` (`cache-mode: none`). Re-checks live Issue/snapshot freshness, enforces deterministic output guardrails, ensures and attaches the `acceptance-review` label on published reviews, and appends comments.

## Scope, Actor Gating & Loop Prevention

- **Event scope:** All `issues` (`opened`, `edited`, `reopened`), all non-bot `issue_comment` (`created`, `edited`, excluding pull request conversations), and manual `workflow_dispatch` (`issue_number`, optional `review_nonce`).
- **Concurrency:** Per-Issue latest-state coalescing (`cancel-in-progress: true`).
- **Actor gate:** Only `ZS912719` (configured in `.github/issue-acceptance-config.json`) may trigger paid model reviews or approve acceptance criteria / test plans. External contributors receive at most one purely static bounded notice (without echoing untrusted text) and trigger zero model calls or candidate tests.
- **Verified publisher identity:** Review markers (`<!-- issue-acceptance-review:key=<key> -->`) are trusted for loop suppression, deduplication, and task-fingerprint exclusion **only** when GitHub identity metadata matches the configured publisher bot (`github-actions[bot]`, user ID `41898282`, app ID `15368`, `type: Bot`). Forged markers in human or unrelated bot comments remain untrusted data.

## Model, Data Sharing & Budget Enforcement

- **Provider & model:** `deepseek` / `deepseek-v4.1-flash` via `https://api.deepseek.com/chat/completions` (HTTPS only, 3xx redirects blocked).
- **Secret configuration:** Add `DEEPSEEK_API_KEY` in GitHub Repository Settings -> Secrets and variables -> Actions. Never paste or commit secret values.
- **Data transfer:** Repository code diffs, Issue titles/bodies, and comments are permitted to be sent to DeepSeek after secret-pattern redaction and per-run nonce wrapping.
- **Per-review caps:** Maximum `2` calls, `50,000` input tokens, `8,000` output tokens, `180s` timeout, `1` retry, and `0.25 CNY` per review.
- **Periodic aggregate cap (`2.00 CNY / monthly`):** Enforced locally by `FileBudgetLedger` using atomic reservation before each call and post-call reconciliation.

> [!IMPORTANT]
> Because GitHub Actions workflows using `GITHUB_TOKEN` run on ephemeral runners without a shared persistent cross-run ledger store, runner-local ledger files alone cannot enforce a global `2.00 CNY` cap across independent GitHub Actions runs. Configure a **<= 2.00 CNY hard spending cap in your DeepSeek billing console** before enabling live paid reviews.

## Prompt-Injection Defenses & Guardrails

- **Per-run randomized nonce envelopes:** Every untrusted field (Issue title/body, comments, Open+Closed historical records, PR/commit metadata, diffs, and test logs) is normalized, stripped of HTML comments and control/bidi characters, redacted for secret patterns, sanitized for delimiter collisions, and wrapped in `<<<UNTRUSTED_DATA_<nonce>:<field>>>>`.
- **Guarded `out_of_scope` silent skip:** Purely off-topic or pure prompt-injection inputs are silently skipped on GitHub (Actions run log only) **only** when deterministic checks confirm zero linked commits/PRs, zero `AC-*` criteria, and zero test-plan or delivery references. Otherwise `out_of_scope` fails closed as `rejected_output`.
- **Fail-closed `rejected_output`:** Model JSON is strictly schema-validated and rendered through a pinned trusted template. Any violation—raw HTML, Markdown images (`![...](...)`), unverified URLs, forged markers, `@mentions`, line-leading `/slash` commands, GitHub closing keywords (`Closes/Fixes/Resolves #N`), ungrounded `AC-*` or commit SHAs, or circular/non-existent duplicate targets—discards the entire model response and posts only a static deterministic alert with the review key and Actions run URL.

## Issue Writing & Dual-Digest Authorization

- Use `.github/ISSUE_TEMPLATE/acceptance-issue.yml` for new single-responsibility tasks and `.github/issue-acceptance/review-request.md` for structured implementation follow-ups.
- Automatic `completed` closure is currently **disabled** (`auto_close_completed: false`); passing Issues remain open for human closure.
- Even if `auto_close_completed` were enabled in the future, closure requires verified `@ZS912719` maintainer approval bound to **both** `criteria_digest` and `test_plan_digest`. Any edit to acceptance criteria invalidates prior closure approval even when the test plan is unchanged.
- **Duplicates (`duplicate_found`):** The pipeline checks bounded Open+Closed Issues (`max_pages: 5`, `per_page: 100`, `max_issues: 200`), discloses truncation explicitly, comments verified same-repository original Issue URL(s), attaches `acceptance-review`, and **never** auto-closes duplicates.

## Failure Handling & Kill Switch

- **Unavailable / malformed / budget exhausted / ambiguous revisions / stale drift:** Posts a bounded non-pass deterministic status report (`unavailable`, `rejected_output`, `budget_exhausted`, `needs_clarification`, or `stale`) and never auto-closes.
- **Disable switch:** Set repository Actions variable `ISSUE_ACCEPTANCE_ENABLED` to `false` to pause all automated runs immediately without editing workflow files.

## Verification Scope & Assumptions

Run the offline verification suite locally with:

```bash
python -m pytest -v tests/issue_acceptance
```

- **What it proves:** Actor/publisher identity verification, forged-marker rejection, dual-digest approval invalidation, nonce isolation, guarded `out_of_scope`, fail-closed publisher guardrails, comment-only duplicate enforcement, `acceptance-review` label creation/attachment, local `FileBudgetLedger` concurrency safety, isolated test-runner env stripping, mocked redirect blocking, and static workflow security invariants.
- **What it does not prove:** Live GitHub Actions execution on `main`, live `DEEPSEEK_API_KEY` authentication or `deepseek-v4.1-flash` billing/pricing accuracy, or cross-run distributed budget persistence without a DeepSeek console hard cap.
- **Assumptions & trade-offs:** `cancel-in-progress: true` coalesces rapid edits (superseded intermediate events are not individually reviewed); historical duplicate search covers at most 200 recent Open+Closed Issues and explicitly flags truncation when exceeded; `cache-mode: none` trades slower dependency installs for strict candidate cache-poisoning isolation.
