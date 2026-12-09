"""Verification tests for duplicate reporting, closure policies, freshness drift, and labels."""

from __future__ import annotations

from dataclasses import replace

from issue_acceptance.models import HistoricalIssueRecord, TestCheckResult, TestEvidenceBundle
from issue_acceptance.provider import ModelReviewResult
from issue_acceptance.publisher import publish_review

from conftest import FakeGitHubClient, make_sample_packet


def test_duplicate_found_comments_canonical_url_and_never_auto_closes(repo_policy) -> None:
    # Even if auto_close_completed were enabled, duplicate_found must NEVER close
    enabled_close_policy = replace(
        repo_policy,
        publication=replace(repo_policy.publication, auto_close_completed=True),
    )
    hist = [
        HistoricalIssueRecord(
            number=7,
            state="closed",
            title="MCP initialize accepts invalid version",
            body_excerpt="Original issue details",
            html_url="https://github.com/ZS912719/stop-being-a-humain-api/issues/7",
            updated_at="2026-12-08T00:00:00Z",
        )
    ]
    packet = make_sample_packet(authorized=True, has_artifacts=True, historical_issues=hist, corpus_truncated=True)
    client = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    model_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "duplicate_found",
            "duplicate_status": "duplicate_found",
            "canonical_issues": [{"number": 7, "reason": "Matches MCP initialize envelope bug"}],
            "issue_quality_notes": "Duplicates closed issue 7",
            "findings": [],
            "remediations": [],
            "summary": "Matches existing closed issue.",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=400,
        output_tokens=100,
        cost_cny=0.001,
    )
    outcome = publish_review(client, packet, None, model_res, enabled_close_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/20")
    assert outcome.verdict == "duplicate_found"
    assert outcome.closed is False
    assert outcome.label_applied is True
    assert "acceptance-review" in client.labels_existing
    body = client.comments_payload[-1]["body"]
    assert "https://github.com/ZS912719/stop-being-a-humain-api/issues/7" in body
    assert "truncated=true" in body


def test_unverified_or_circular_duplicate_fails_closed(repo_policy) -> None:
    hist = [
        HistoricalIssueRecord(
            number=8,
            state="open",
            title="Circular duplicate of #42",
            body_excerpt="duplicate of #42",
            html_url="https://github.com/ZS912719/stop-being-a-humain-api/issues/8",
            updated_at="2026-12-08T00:00:00Z",
        )
    ]
    packet = make_sample_packet(authorized=True, has_artifacts=True, historical_issues=hist)
    client = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    model_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "duplicate_found",
            "duplicate_status": "duplicate_found",
            "canonical_issues": [{"number": 8, "reason": "Circular reference"}],
            "issue_quality_notes": "Bad ref",
            "findings": [],
            "remediations": [],
            "summary": "Summary",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=400,
        output_tokens=100,
        cost_cny=0.001,
    )
    outcome = publish_review(client, packet, None, model_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/21")
    assert outcome.verdict == "rejected_output"
    assert outcome.closed is False


def test_auto_close_disabled_keeps_passing_issue_open(repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True, criteria_approved=True, plan_approved=True)
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet.issue_title,
            "body": packet.issue_body,
            "state": "open",
        }
    )
    model_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Well formed",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Verified"}],
            "remediations": [],
            "summary": "All criteria verified.",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=400,
        output_tokens=100,
        cost_cny=0.001,
    )
    outcome = publish_review(client, packet, None, model_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/22")
    assert outcome.verdict == "pass"
    assert outcome.closed is False
    assert client.issue_payload["state"] == "open"


def test_auto_close_enabled_requires_dual_digest_approval_and_freshness(repo_policy) -> None:
    enabled_policy = replace(
        repo_policy,
        publication=replace(repo_policy.publication, auto_close_completed=True),
    )
    # Missing criteria approval blocks closure even if plan_approved=True and model says pass
    packet_unapproved = make_sample_packet(
        authorized=True,
        has_artifacts=True,
        criteria_approved=False,
        plan_approved=True,
    )
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet_unapproved.issue_title,
            "body": packet_unapproved.issue_body,
            "state": "open",
        }
    )
    pass_result = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Complete",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Verified"}],
            "remediations": [],
            "summary": "Passed",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=400,
        output_tokens=100,
        cost_cny=0.001,
    )
    outcome_block = publish_review(client, packet_unapproved, None, pass_result, enabled_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/23")
    assert outcome_block.closed is False

    # With both approvals verified and fresh snapshot, completed closure executes
    packet_ok = make_sample_packet(
        authorized=True,
        has_artifacts=True,
        criteria_approved=True,
        plan_approved=True,
    )
    client_ok = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet_ok.issue_title,
            "body": packet_ok.issue_body,
            "state": "open",
        }
    )
    evidence = TestEvidenceBundle(
        executed=True,
        skip_reason=None,
        test_plan_digest=packet_ok.test_plan.digest,
        approver="ZS912719",
        results=[
            TestCheckResult(
                test_id="t1",
                acceptance_ids=["AC-1"],
                environment="linux-python",
                mode="offline_isolated",
                status="pass",
                required=True,
                exit_code=0,
                duration_seconds=0.1,
                proves="Unit check passed",
                does_not_prove="Live behavior",
                output_excerpt="ok",
            )
        ],
    )
    outcome_ok = publish_review(client_ok, packet_ok, evidence, pass_result, enabled_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/24")
    assert outcome_ok.closed is True
    assert client_ok.issue_payload["state"] == "closed"
    assert client_ok.issue_payload["state_reason"] == "completed"


def test_freshness_drift_marks_report_stale(repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet.issue_title,
            "body": packet.issue_body + "\n- **AC-2:** Sneaky late edit",
            "state": "open",
        }
    )
    outcome = publish_review(client, packet, None, None, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/25")
    assert outcome.verdict == "stale"
    assert outcome.closed is False


def test_remote_write_timeout_reconciles_existing_comment(repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet.issue_title,
            "body": packet.issue_body,
            "state": "open",
        },
        fail_first_post=True,
        land_comment_on_failed_post=True,
    )
    model_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "changes_requested",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "AC-1 incomplete",
            "findings": [{"id": "AC-1", "status": "remaining", "evidence": "Missing test"}],
            "remediations": [
                {
                    "id": "AC-1",
                    "why_unmet": "Missing check at " + packet.candidate.head_sha,
                    "fix_direction": "Add check",
                    "required_evidence": "Pytest pass",
                }
            ],
            "summary": "Needs fix",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=400,
        output_tokens=100,
        cost_cny=0.001,
    )
    outcome = publish_review(client, packet, None, model_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/26")
    assert outcome.action == "reconciled"
    assert outcome.comment_id == 9901
    assert len(client.comments_payload) == 1


def test_linked_pr_head_drift_triggers_stale_without_issue_edit(repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    packet = replace(packet, candidate=replace(packet.candidate, pull_request=7))
    drifted_head = "c" * 40
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet.issue_title,
            "body": packet.issue_body,
            "state": "open",
        },
        pulls_payload={
            7: {
                "number": 7,
                "head": {"sha": drifted_head},
                "base": {"sha": packet.candidate.base_sha},
            }
        },
    )
    outcome = publish_review(
        client, packet, None, None, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/27"
    )
    assert outcome.verdict == "stale"
    assert outcome.closed is False
    assert any(method == "GET" and path.endswith("/pulls/7") for method, path, _ in client.requests)


def test_linked_pr_resolution_failure_fails_closed_to_stale(repo_policy) -> None:
    from issue_acceptance.collector import GitHubApiError

    packet = make_sample_packet(authorized=True, has_artifacts=True)
    packet = replace(packet, candidate=replace(packet.candidate, pull_request=7))
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": packet.issue_title,
            "body": packet.issue_body,
            "state": "open",
        },
        pulls_payload={7: GitHubApiError("PR unavailable", status_code=502)},
    )
    outcome = publish_review(
        client, packet, None, None, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/28"
    )
    assert outcome.verdict == "stale"
    assert outcome.closed is False


def test_contradictory_pass_with_remaining_or_remediations_downgrades_to_changes_requested(repo_policy) -> None:
    enabled_policy = replace(
        repo_policy,
        publication=replace(repo_policy.publication, auto_close_completed=True),
    )
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    client = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    contradictory = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Well formed",
            "findings": [{"id": "AC-1", "status": "remaining", "evidence": "Required behavior is missing"}],
            "remediations": [],
            "summary": "Looks good",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )
    outcome = publish_review(
        client, packet, None, contradictory, enabled_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/29"
    )
    assert outcome.verdict == "changes_requested"
    assert outcome.closed is False

    client_rem = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    with_remediation = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Well formed",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Checked"}],
            "remediations": [
                {
                    "id": "AC-1",
                    "why_unmet": "Still needs guard at " + (packet.candidate.head_sha or ""),
                    "fix_direction": "Add guard",
                    "required_evidence": "Regression test",
                }
            ],
            "summary": "Looks good",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )
    outcome_rem = publish_review(
        client_rem, packet, None, with_remediation, enabled_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/30"
    )
    assert outcome_rem.verdict == "changes_requested"
    assert outcome_rem.closed is False


def test_contradictory_pass_with_unverified_or_missing_ac_downgrades_to_incomplete(repo_policy) -> None:
    from issue_acceptance.models import AcceptanceCriterion

    packet = make_sample_packet(authorized=True, has_artifacts=True)
    client_unverified = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    unverified_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Well formed",
            "findings": [{"id": "AC-1", "status": "unverified", "evidence": "Not yet verified"}],
            "remediations": [],
            "summary": "Pass",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )
    out_unverified = publish_review(
        client_unverified, packet, None, unverified_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/31"
    )
    assert out_unverified.verdict == "incomplete"
    assert out_unverified.closed is False

    # Missing declared AC-2 from findings
    two_ac_packet = replace(
        packet,
        criteria=replace(
            packet.criteria,
            criteria=[
                AcceptanceCriterion(criterion_id="AC-1", text="First"),
                AcceptanceCriterion(criterion_id="AC-2", text="Second"),
            ],
        ),
    )
    client_missing = FakeGitHubClient(
        issue_payload={"number": 42, "title": two_ac_packet.issue_title, "body": two_ac_packet.issue_body, "state": "open"}
    )
    missing_ac_res = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Well formed",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Verified"}],
            "remediations": [],
            "summary": "Pass",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )
    out_missing = publish_review(
        client_missing, two_ac_packet, None, missing_ac_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/32"
    )
    assert out_missing.verdict == "incomplete"
    assert out_missing.closed is False


def test_required_test_failures_and_provider_failures_publish_bounded_verdicts(repo_policy) -> None:
    from issue_acceptance.models import ParsedTestPlan, TestSpec
    from issue_acceptance.parser import canonical_sha256

    spec = TestSpec(
        test_id="req-unit",
        acceptance_ids=["AC-1"],
        argv=["python", "-m", "pytest", "-q"],
        working_directory=".",
        environment="linux-python",
        setup_steps=[],
        timeout_seconds=30,
        network="none",
        secret_names=[],
        paid_calls=False,
        proves="Unit checks",
        does_not_prove="Live network",
        required=True,
    )
    base_packet = make_sample_packet(authorized=True, has_artifacts=True)
    body_with_plan = (
        "### Acceptance criteria\n"
        "- AC-1: Verify offline guardrails\n\n"
        "### Authorized test plan\n"
        "```yaml\nschema_version: 1\ntests:\n"
        "  - id: req-unit\n"
        "    acceptance_ids: [AC-1]\n"
        "    argv: [python, -m, pytest, -q]\n"
        "    working_directory: .\n"
        "    environment: linux-python\n"
        "    setup_steps: []\n"
        "    timeout_seconds: 30\n"
        "    network: none\n"
        "    secret_names: []\n"
        "    paid_calls: false\n"
        "    proves: Unit checks\n"
        "    does_not_prove: Live network\n"
        "    required: true\n"
        "```\n"
    )
    from issue_acceptance.parser import extract_acceptance_criteria, extract_test_plan
    from issue_acceptance.collector import compute_snapshot_digest

    parsed_c = extract_acceptance_criteria(body_with_plan)
    parsed_p = extract_test_plan(body_with_plan)
    snap = compute_snapshot_digest(
        issue_title=base_packet.issue_title,
        issue_body=body_with_plan,
        criteria_digest=parsed_c.criteria_digest,
        test_plan_digest=parsed_p.digest,
        non_publisher_comments=[],
        head_sha=base_packet.candidate.head_sha,
    )
    packet = replace(
        base_packet,
        issue_body=body_with_plan,
        snapshot_digest=snap,
        criteria=parsed_c,
        test_plan=parsed_p,
    )
    pass_model = ModelReviewResult(
        status="ok",
        model_output={
            "verdict": "pass",
            "duplicate_status": "unique",
            "canonical_issues": [],
            "issue_quality_notes": "Complete",
            "findings": [{"id": "AC-1", "status": "fixed", "evidence": "Verified"}],
            "remediations": [],
            "summary": "Passed",
            "out_of_scope_reason": "",
        },
        calls_made=1,
        input_tokens=300,
        output_tokens=80,
        cost_cny=0.001,
    )

    for test_status in ("fail", "timeout", "unavailable"):
        client = FakeGitHubClient(
            issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
        )
        ev = TestEvidenceBundle(
            executed=True,
            skip_reason=None,
            test_plan_digest=packet.test_plan.digest,
            approver="ZS912719",
            results=[
                TestCheckResult(
                    test_id="req-unit",
                    acceptance_ids=["AC-1"],
                    environment="linux-python",
                    mode="offline_isolated",
                    status=test_status,
                    required=True,
                    exit_code=1 if test_status == "fail" else None,
                    duration_seconds=0.2,
                    proves=spec.proves,
                    does_not_prove=spec.does_not_prove,
                    output_excerpt="err",
                    reason=test_status,
                )
            ],
        )
        out = publish_review(
            client, packet, ev, pass_model, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/33"
        )
        assert out.verdict == "changes_requested"
        assert out.closed is False

    # Unexecuted required test downgrades pass -> incomplete
    client_unrun = FakeGitHubClient(
        issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
    )
    ev_unrun = TestEvidenceBundle(
        executed=False,
        skip_reason="Missing approval",
        test_plan_digest=packet.test_plan.digest,
        approver=None,
        results=[],
    )
    out_unrun = publish_review(
        client_unrun, packet, ev_unrun, pass_model, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/34"
    )
    assert out_unrun.verdict == "incomplete"
    assert out_unrun.closed is False

    # Provider unavailable / malformed_output / budget_exhausted
    for prov_status, expected_verdict in (
        ("unavailable", "unavailable"),
        ("malformed_output", "rejected_output"),
        ("budget_exhausted", "budget_exhausted"),
    ):
        c_prov = FakeGitHubClient(
            issue_payload={"number": 42, "title": packet.issue_title, "body": packet.issue_body, "state": "open"}
        )
        m_res = ModelReviewResult(
            status=prov_status,
            model_output=None,
            calls_made=1,
            input_tokens=100,
            output_tokens=0,
            cost_cny=0.001,
            error=prov_status,
        )
        out_prov = publish_review(
            c_prov, packet, None, m_res, repo_policy, "https://github.com/ZS912719/stop-being-a-humain-api/actions/runs/35"
        )
        assert out_prov.verdict == expected_verdict
        assert out_prov.closed is False
