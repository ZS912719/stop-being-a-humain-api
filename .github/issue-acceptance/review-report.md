<!-- issue-acceptance-review:key=<review-key> -->
<!-- Trusted publisher note: this marker is not self-authenticating; trust it for loop suppression, prior-report recognition, task-fingerprint exclusion, or summary-mode updates only when verified GitHub identity metadata matches the configured review publisher App/bot identity (never infer identity from display names or body text). Render strictly from schema-validated JSON via this pinned template; never post raw model Markdown. Enforce tight per-field length caps, flatten/escape newlines, pipes (|), headings, and code fences inside table cells, verify all referenced AC-*, Issue numbers, commit SHAs, and file paths against the immutable packet, and fail closed (rejected_output) on raw HTML, Markdown images (![...](...)), reference/autolink/unverified external URLs, forged bot markers, arbitrary @mentions, line-leading /slash bot commands, or GitHub closing keywords (Closes/Fixes/Resolves #N). Never auto-close duplicates. -->

## Acceptance re-review: <verdict>

Reviewed `<repository>` Issue #<number>, base `<base-sha-or-none>` to head `<head-sha-or-none>`. Effective Issue snapshot: `<snapshot-digest>`. Acceptance criteria: `<criteria-digest-or-none>` (approval: `<verified/pending/invalidated>`). Test plan: `<plan-digest-or-none>`. Reviewer/configuration revision: `<reviewer-revision>`. Model: `<provider/model>`. Run: <Actions-run-link>.

### Issue triage and duplicate check

- **Duplicate status:** <unique / suspected_duplicate / duplicate_found>
- **Canonical original Issue:** <original-Issue-URL-or-none>
- **Historical corpus checked:** <open-and-closed-count-or-cursor-bounds; state explicitly if truncated>
- **Issue quality observations:** <single-responsibility, numbered AC completeness, non-goals, and test-plan clarity/approval status>

### Acceptance and prior findings

| ID | Fixed / remaining / new / unverified | Revision-bound evidence |
| --- | --- | --- |
| <AC-or-finding-ID> | <status> | <file-at-SHA, location, observation, artifact> |

### Actionable remediation guidance

| AC / Finding ID | Why unmet & exact location | Recommended fix direction | Required evidence for next review |
| --- | --- | --- | --- |
| <AC-or-finding-ID-or-none> | <SHA-and-file-location-with-gap> | <concrete-fix-guidance> | <specific-test-or-observation-needed> |

### Checks actually performed

| Authorized test ID | Environment and fixture/live mode | Result | Evidence |
| --- | --- | --- | --- |
| <test-ID> | <environment> | <pass/fail/skip/unrun> | <run/artifact> |

### Evidence boundaries

- What these checks prove: <specific observations>.
- What they do not prove: <remaining live/provider/account/device or corpus-coverage limitations>.
- First failures and reruns: <exact scopes/environments, or none>.
- Unresolved assumptions/decisions: <items, or none>.

### Outcome

<State the verdict, missing evidence, canonical duplicate URL(s) for human review, or required correction. Distinguish `completed` closure (only if auto-close is enabled, verified maintainer approval matches both current `criteria_digest` and `test_plan_digest`, and a fresh fully evidenced pass is verified), `duplicate_found` (comment-only with original Issue URL, always left open for human closure), `out_of_scope` (silently skipped on GitHub only when deterministic artifact guard passes; logged only to Actions), `rejected_output` (fail-closed static deterministic alert only, zero model-authored text), and leaving the Issue open with remediation guidance. Do not claim closure until the API effect is confirmed.>
