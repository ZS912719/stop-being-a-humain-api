"""CLI entrypoint orchestrating collect, run-tests, review, and publish stages."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .budget import BudgetTracker, FileBudgetLedger
from .collector import GitHubApiClient, collect_packet
from .config import load_policy
from .identity import should_skip_event_for_loop
from .models import (
    AcceptanceCriterion,
    ApprovalProvenance,
    ArtifactFlags,
    CandidateRevision,
    CommentRecord,
    CorpusMetadata,
    HistoricalIssueRecord,
    ImmutablePacket,
    ParsedCriteria,
    ParsedTestPlan,
    TestCheckResult,
    TestEvidenceBundle,
    TestSpec,
)
from .provider import ModelReviewResult, run_deepseek_review
from .publisher import publish_review
from .test_runner import run_authorized_tests


def _write_github_outputs(outputs: dict[str, str]) -> None:
    out_file = os.environ.get("GITHUB_OUTPUT")
    if not out_file:
        return
    with open(out_file, "a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")


def _packet_from_dict(data: dict[str, Any]) -> ImmutablePacket:
    return ImmutablePacket(
        repository=data["repository"],
        issue_number=int(data["issue_number"]),
        issue_url=data["issue_url"],
        issue_state=data["issue_state"],
        issue_author=data["issue_author"],
        actor_login=data["actor_login"],
        actor_category=data["actor_category"],
        authorized_for_paid_review=bool(data["authorized_for_paid_review"]),
        event_name=data["event_name"],
        event_action=data["event_action"],
        review_nonce=data["review_nonce"],
        issue_title=data["issue_title"],
        issue_body=data["issue_body"],
        snapshot_digest=data["snapshot_digest"],
        review_key=data["review_key"],
        already_published=bool(data["already_published"]),
        external_notice_already_posted=bool(data["external_notice_already_posted"]),
        criteria=ParsedCriteria(
            criteria=[AcceptanceCriterion(**c) for c in data["criteria"]["criteria"]],
            criteria_digest=data["criteria"]["criteria_digest"],
            error=data["criteria"].get("error"),
        ),
        test_plan=ParsedTestPlan(
            status=data["test_plan"]["status"],
            tests=[TestSpec(**t) for t in data["test_plan"]["tests"]],
            digest=data["test_plan"]["digest"],
            error=data["test_plan"].get("error"),
        ),
        approvals=ApprovalProvenance(**data["approvals"]),
        artifact_flags=ArtifactFlags(**data["artifact_flags"]),
        candidate=CandidateRevision(**data["candidate"]),
        comments=[CommentRecord(**c) for c in data["comments"]],
        prior_review_keys=list(data["prior_review_keys"]),
        historical_issues=[HistoricalIssueRecord(**h) for h in data["historical_issues"]],
        corpus=CorpusMetadata(**data["corpus"]),
        reviewer_version=data["reviewer_version"],
        reviewer_revision=data["reviewer_revision"],
    )


def _evidence_from_dict(data: dict[str, Any]) -> TestEvidenceBundle:
    return TestEvidenceBundle(
        executed=bool(data["executed"]),
        skip_reason=data.get("skip_reason"),
        test_plan_digest=data.get("test_plan_digest"),
        approver=data.get("approver"),
        results=[TestCheckResult(**r) for r in data.get("results", [])],
    )


def _cmd_collect(args: argparse.Namespace) -> int:
    policy = load_policy(args.config)
    event_name = os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch")
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    payload: dict[str, Any] = {}
    if event_path and Path(event_path).is_file():
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))

    skip, skip_reason = should_skip_event_for_loop(event_name, payload, policy)
    if skip:
        print(json.dumps({"skipped": True, "reason": skip_reason}))
        _write_github_outputs(
            {
                "should_continue": "false",
                "should_run_tests": "false",
                "should_run_review": "false",
                "head_sha": "",
                "review_key": "",
            }
        )
        return 0

    if event_name == "workflow_dispatch":
        inputs = payload.get("inputs") or {}
        issue_number = int(inputs.get("issue_number") or 0)
        manual_nonce = str(inputs.get("review_nonce") or "")
        actor_dict = payload.get("sender")
        performed_via_app = None
        event_action = "manual"
    else:
        issue = payload.get("issue") or {}
        issue_number = int(issue.get("number") or 0)
        manual_nonce = ""
        event_action = str(payload.get("action") or "")
        if event_name == "issue_comment":
            comment = payload.get("comment") or {}
            actor_dict = comment.get("user") or payload.get("sender")
            performed_via_app = comment.get("performed_via_github_app")
        else:
            actor_dict = payload.get("sender") or issue.get("user")
            performed_via_app = None

    if issue_number <= 0:
        raise SystemExit("Unable to determine valid issue_number from GitHub event payload")

    token = os.environ.get("GITHUB_TOKEN", "")
    client = GitHubApiClient(token=token)
    packet = collect_packet(
        client=client,
        policy=policy,
        issue_number=issue_number,
        event_name=event_name,
        event_action=event_action,
        actor_dict=actor_dict,
        performed_via_github_app=performed_via_app,
        reviewer_revision=os.environ.get("GITHUB_SHA", "local"),
        manual_nonce=manual_nonce,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(packet.to_dict(), indent=2), encoding="utf-8")

    should_continue = not (
        packet.already_published
        or (not packet.authorized_for_paid_review and packet.external_notice_already_posted)
    )
    should_run_tests = (
        should_continue
        and packet.authorized_for_paid_review
        and packet.candidate.status == "resolved"
        and packet.test_plan.status == "valid"
        and bool(packet.test_plan.tests)
        and packet.approvals.test_plan_approved
    )
    should_run_review = (
        should_continue
        and packet.authorized_for_paid_review
        and packet.candidate.status != "needs_clarification"
    )
    _write_github_outputs(
        {
            "should_continue": "true" if should_continue else "false",
            "should_run_tests": "true" if should_run_tests else "false",
            "should_run_review": "true" if should_run_review else "false",
            "head_sha": packet.candidate.head_sha or "",
            "review_key": packet.review_key,
        }
    )
    return 0


def _cmd_run_tests(args: argparse.Namespace) -> int:
    policy = load_policy(args.config)
    packet = _packet_from_dict(json.loads(Path(args.packet).read_text(encoding="utf-8")))
    evidence = run_authorized_tests(packet, args.candidate_dir, policy)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence.to_dict(), indent=2), encoding="utf-8")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    policy = load_policy(args.config)
    packet = _packet_from_dict(json.loads(Path(args.packet).read_text(encoding="utf-8")))
    evidence: TestEvidenceBundle | None = None
    if args.evidence and Path(args.evidence).is_file():
        evidence = _evidence_from_dict(json.loads(Path(args.evidence).read_text(encoding="utf-8")))

    ledger = FileBudgetLedger(args.ledger)
    tracker = BudgetTracker(policy, ledger)
    api_key = os.environ.get(policy.provider.secret_name, "")
    result = run_deepseek_review(packet, evidence, policy, api_key, tracker)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    policy = load_policy(args.config)
    packet = _packet_from_dict(json.loads(Path(args.packet).read_text(encoding="utf-8")))
    evidence: TestEvidenceBundle | None = None
    if args.evidence and Path(args.evidence).is_file():
        evidence = _evidence_from_dict(json.loads(Path(args.evidence).read_text(encoding="utf-8")))

    model_result: ModelReviewResult | None = None
    if args.review and Path(args.review).is_file():
        raw_res = json.loads(Path(args.review).read_text(encoding="utf-8"))
        model_result = ModelReviewResult(**raw_res)

    token = os.environ.get("GITHUB_TOKEN", "")
    client = GitHubApiClient(token=token)
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID", "0")
    run_url = f"{server}/{policy.repository}/actions/runs/{run_id}"
    outcome = publish_review(client, packet, evidence, model_result, policy, run_url)
    print(json.dumps(asdict(outcome), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Issue acceptance pipeline CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--config", required=True)
    p_collect.add_argument("--output", required=True)

    p_tests = sub.add_parser("run-tests")
    p_tests.add_argument("--config", required=True)
    p_tests.add_argument("--packet", required=True)
    p_tests.add_argument("--candidate-dir", required=True)
    p_tests.add_argument("--output", required=True)

    p_rev = sub.add_parser("review")
    p_rev.add_argument("--config", required=True)
    p_rev.add_argument("--packet", required=True)
    p_rev.add_argument("--evidence")
    p_rev.add_argument("--ledger", required=True)
    p_rev.add_argument("--output", required=True)

    p_pub = sub.add_parser("publish")
    p_pub.add_argument("--config", required=True)
    p_pub.add_argument("--packet", required=True)
    p_pub.add_argument("--evidence")
    p_pub.add_argument("--review")

    args = parser.parse_args(argv)
    if args.command == "collect":
        return _cmd_collect(args)
    if args.command == "run-tests":
        return _cmd_run_tests(args)
    if args.command == "review":
        return _cmd_review(args)
    if args.command == "publish":
        return _cmd_publish(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
