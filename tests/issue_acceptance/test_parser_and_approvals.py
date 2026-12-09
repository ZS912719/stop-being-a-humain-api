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


def test_multiline_criterion_continuation_edit_invalidates_approval(repo_policy) -> None:
    before = (
        "### Acceptance criteria\n"
        "- AC-1: Check behavior\n"
        "  Expected observation: reject invalid input\n"
        "  Evidence: unit test\n"
    )
    after = before.replace("reject invalid input", "accept invalid input")

    parsed_before = extract_acceptance_criteria(before)
    parsed_after = extract_acceptance_criteria(after)

    assert parsed_before.error is None
    assert parsed_after.error is None
    assert "Expected observation: reject invalid input" in parsed_before.criteria[0].text
    assert parsed_before.criteria_digest != parsed_after.criteria_digest

    comments = [
        {
            "id": 3001,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": f"criteria_digest: {parsed_before.criteria_digest}",
        }
    ]
    prov_before = verify_maintainer_approvals(
        comments, parsed_before.criteria_digest, None, repo_policy, criteria_error=parsed_before.error
    )
    assert prov_before.status == "verified"

    prov_after = verify_maintainer_approvals(
        comments, parsed_after.criteria_digest, None, repo_policy, criteria_error=parsed_after.error
    )
    assert prov_after.criteria_approved is False
    assert prov_after.status == "invalidated"


def test_duplicate_criterion_ids_fail_closed_and_block_pass(repo_policy) -> None:
    from dataclasses import replace
    from issue_acceptance.collector import compute_snapshot_digest
    from issue_acceptance.provider import ModelReviewResult
    from issue_acceptance.publisher import publish_review
    from conftest import FakeGitHubClient, make_sample_packet

    dup_body = (
        "### Acceptance criteria\n"
        "- AC-1: First requirement\n"
        "- AC-1: Conflicting second requirement\n\n"
        "### Authorized test plan\n"
        "```yaml\nschema_version: 1\ntests: []\n```\n"
    )
    parsed = extract_acceptance_criteria(dup_body)
    assert parsed.error is not None
    assert "AC-1" in parsed.error

    comments = [
        {
            "id": 3002,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": f"criteria_digest: {parsed.criteria_digest}",
        }
    ]
    prov = verify_maintainer_approvals(
        comments, parsed.criteria_digest, None, repo_policy, criteria_error=parsed.error
    )
    assert prov.criteria_approved is False
    assert prov.status == "invalidated"
    assert "AC-1" in (prov.invalidation_reason or "")

    packet = make_sample_packet(authorized=True, has_artifacts=True)
    snap = compute_snapshot_digest(
        issue_title=packet.issue_title,
        issue_body=dup_body,
        criteria_digest=parsed.criteria_digest,
        test_plan_digest=packet.test_plan.digest,
        non_publisher_comments=[],
        head_sha=packet.candidate.head_sha,
    )
    packet = replace(
        packet,
        issue_body=dup_body,
        snapshot_digest=snap,
        criteria=parsed,
        approvals=prov,
    )
    client = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    model_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Checked",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Verified"}],
            "remediations": [],
            "summary": "All good",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )
    outcome = publish_review(
        client, packet, None, model_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/30"
    )
    assert outcome.verdict == "changes_requested"
    assert outcome.closed is False
