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
