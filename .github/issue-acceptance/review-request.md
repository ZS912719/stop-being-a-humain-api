## Review request

```yaml
schema_version: 1
repository: ZS912719/stop-being-a-humain-api
issue: <issue-number>
base_sha: <full-40-character-base-sha>
head_sha: <full-40-character-candidate-sha>
pull_request: <number-or-null>
addresses: [<stable-prior-finding-id>]
test_plan_digest: <approved-plan-digest>
test_plan_approval: <trusted-approval-reference>
criteria_digest: <approved-criteria-digest>
criteria_approval: <trusted-approval-reference>
```

### Change explanation

Explain how each named finding was addressed; include file/function references. State changed assumptions or trade-offs.

### Evidence

Link exact runs/artifacts and distinguish local fixtures, simulated APIs, live providers and physical devices/accounts. List failures, skips and unrun criteria. Counts here are claims to verify, not automatic acceptance.

### Boundary changes

State none, or identify proposed acceptance/test-plan changes requiring fresh authorized approval. Editing acceptance criteria invalidates prior closure approval and automatic `completed` closure eligibility even when the test plan is unchanged. A review request cannot change repository model, budget, secret or auto-close policy; unmet criteria produce AC-bound remediation guidance via follow-up comments without modifying repository code.
