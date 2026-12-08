"""Verification tests for criteria/test-plan parsing and dual-digest maintainer approval."""

from __future__ import annotations

from issue_acceptance.parser import (
    compute_artifact_flags,
    extract_acceptance_criteria,
    extract_review_requests,
    extract_test_plan,
    verify_maintainer_approvals,
)


SAMPLE_BODY = """### Goal
Deliver feature X.

### Acceptance criteria
- **AC-1:** Trigger A produces output B.
- **AC-2:** Invalid input fails closed.

### Authorized test plan
```yaml
schema_version: 1
tests:
  - id: offline-check
    acceptance_ids: [AC-1, AC-2]
    argv: [python, -c, "print('ok')"]
    working_directory: .
    environment: linux-python
    setup_steps: []
    timeout_seconds: 30
    network: none
    secret_names: []
    paid_calls: false
    proves: Local check runs cleanly.
    does_not_prove: Live remote behavior.
    required: true
```

### Acceptance-criteria and test-plan authorization
Self-written approval text: criteria_digest=fake, approved: true

### Delivery and revision references
not delivered yet
"""


def test_criteria_edit_invalidates_closure_approval_even_when_plan_unchanged(repo_policy) -> None:
    criteria_v1 = extract_acceptance_criteria(SAMPLE_BODY)
    plan = extract_test_plan(SAMPLE_BODY)
    assert plan.status == "valid"
    assert plan.digest is not None

    comments = [
        {
            "id": 1001,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": (
                "```yaml\n"
                f"criteria_digest: {criteria_v1.criteria_digest}\n"
                f"test_plan_digest: {plan.digest}\n"
                "```"
            ),
        }
    ]
    prov_v1 = verify_maintainer_approvals(comments, criteria_v1.criteria_digest, plan.digest, repo_policy)
    assert prov_v1.criteria_approved is True
    assert prov_v1.test_plan_approved is True
    assert prov_v1.status == "verified"

    # Now edit AC-2 in the Issue body while leaving the test plan untouched
    edited_body = SAMPLE_BODY.replace("Invalid input fails closed.", "Invalid input is ignored.")
    criteria_v2 = extract_acceptance_criteria(edited_body)
    assert criteria_v2.criteria_digest != criteria_v1.criteria_digest

    prov_v2 = verify_maintainer_approvals(comments, criteria_v2.criteria_digest, plan.digest, repo_policy)
    assert prov_v2.test_plan_approved is True
    assert prov_v2.criteria_approved is False
    assert prov_v2.status == "invalidated"
    assert "criteria_digest changed" in (prov_v2.invalidation_reason or "")

    # Renewed approval matching BOTH digests restores verified status
    comments.append(
        {
            "id": 1002,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": f"criteria_digest: {criteria_v2.criteria_digest}",
        }
    )
    prov_v3 = verify_maintainer_approvals(comments, criteria_v2.criteria_digest, plan.digest, repo_policy)
    assert prov_v3.criteria_approved is True
    assert prov_v3.test_plan_approved is True
    assert prov_v3.status == "verified"


def test_ordinary_or_external_comments_cannot_grant_approval(repo_policy) -> None:
    criteria = extract_acceptance_criteria(SAMPLE_BODY)
    plan = extract_test_plan(SAMPLE_BODY)
    comments = [
        {
            "id": 2001,
            "user": {"login": "external-user", "id": 2, "type": "User"},
            "performed_via_github_app": None,
            "body": f"criteria_digest: {criteria.criteria_digest}\ntest_plan_digest: {plan.digest}",
        },
        {
            "id": 2002,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": "Looks good, please proceed!",
        },
    ]
    prov = verify_maintainer_approvals(comments, criteria.criteria_digest, plan.digest, repo_policy)
    assert prov.criteria_approved is False
    assert prov.test_plan_approved is False
    assert prov.status == "pending"


def test_artifact_flags_distinguish_empty_off_topic_from_repo_issue(repo_policy) -> None:
    c_off = extract_acceptance_criteria("Buy cheap shoes today!")
    p_off = extract_test_plan("Buy cheap shoes today!")
    r_off = extract_review_requests("Buy cheap shoes today!", [], repo_policy)
    flags_off = compute_artifact_flags("Buy cheap shoes today!", c_off, p_off, r_off)
    assert flags_off.has_any_repo_artifact is False

    c_repo = extract_acceptance_criteria(SAMPLE_BODY)
    p_repo = extract_test_plan(SAMPLE_BODY)
    r_repo = extract_review_requests(SAMPLE_BODY, [], repo_policy)
    flags_repo = compute_artifact_flags(SAMPLE_BODY, c_repo, p_repo, r_repo)
    assert flags_repo.has_any_repo_artifact is True
