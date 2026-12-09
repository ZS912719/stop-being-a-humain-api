"""Direct behavioral tests for collect_packet() and resolve_candidate_revision()."""

from __future__ import annotations

from dataclasses import replace

from issue_acceptance.collector import GitHubApiError, collect_packet, resolve_candidate_revision
from issue_acceptance.models import ReviewRequestRef
from issue_acceptance.parser import extract_acceptance_criteria, extract_test_plan

from conftest import FakeGitHubClient


def test_resolve_candidate_revision_covers_triage_pr_parent_fallback_and_ambiguities(repo_policy) -> None:
    base_sha = "1" * 40
    head_sha = "2" * 40
    parent_sha = "3" * 40
    other_sha = "4" * 40

    # 1. Empty refs -> triage
    res_empty = resolve_candidate_revision(FakeGitHubClient(), repo_policy, [])
    assert res_empty.mode == "triage"
    assert res_empty.status == "not_applicable"

    # 2. Linked PR resolution
    pr_client = FakeGitHubClient(
        pulls_payload={
            7: {"number": 7, "head": {"sha": head_sha}, "base": {"sha": base_sha}}
        },
        compare_payload={
            (base_sha, head_sha): {
                "status": "ahead",
                "files": [{"filename": "docs/issue-acceptance.md", "status": "modified", "patch": "@@ -1 +1 @@\n+ok"}],
                "commits": [{"commit": {"message": "fix: update docs\n\ndetails"}}],
            }
        },
    )
    res_pr = resolve_candidate_revision(
        pr_client,
        repo_policy,
        [ReviewRequestRef(comment_id=10, author="ZS912719", base_sha=None, head_sha=None, pull_request=7, addresses=[], raw_source="comment")],
    )
    assert res_pr.status == "resolved"
    assert res_pr.base_sha == base_sha
    assert res_pr.head_sha == head_sha
    assert res_pr.pull_request == 7
    assert res_pr.changed_files == ["docs/issue-acceptance.md"]
    assert res_pr.commit_messages == ["fix: update docs"]

    # 3. Conflicting targets -> needs_clarification
    res_conflict = resolve_candidate_revision(
        pr_client,
        repo_policy,
        [
            ReviewRequestRef(comment_id=1, author="ZS912719", base_sha=base_sha, head_sha=head_sha, pull_request=None, addresses=[], raw_source="comment"),
            ReviewRequestRef(comment_id=2, author="ZS912719", base_sha=base_sha, head_sha=other_sha, pull_request=None, addresses=[], raw_source="comment"),
        ],
    )
    assert res_conflict.status == "needs_clarification"

    # 4. Requested head_sha mismatches PR head -> needs_clarification
    res_mismatch = resolve_candidate_revision(
        pr_client,
        repo_policy,
        [ReviewRequestRef(comment_id=3, author="ZS912719", base_sha=base_sha, head_sha=other_sha, pull_request=7, addresses=[], raw_source="comment")],
    )
    assert res_mismatch.status == "needs_clarification"

    # 5. Short/non-40-char SHA -> needs_clarification
    res_short = resolve_candidate_revision(
        FakeGitHubClient(),
        repo_policy,
        [ReviewRequestRef(comment_id=4, author="ZS912719", base_sha=None, head_sha="deadbeef", pull_request=None, addresses=[], raw_source="comment")],
    )
    assert res_short.status == "needs_clarification"

    # 6. Missing base_sha falls back to commit parent
    parent_client = FakeGitHubClient(
        commits_payload={head_sha: {"sha": head_sha, "parents": [{"sha": parent_sha}]}},
        compare_payload={(parent_sha, head_sha): {"status": "ahead", "files": [], "commits": []}},
    )
    res_parent = resolve_candidate_revision(
        parent_client,
        repo_policy,
        [ReviewRequestRef(comment_id=5, author="ZS912719", base_sha=None, head_sha=head_sha, pull_request=None, addresses=[], raw_source="comment")],
    )
    assert res_parent.status == "resolved"
    assert res_parent.base_sha == parent_sha

    # 7. Root commit with no parents -> needs_clarification
    root_client = FakeGitHubClient(commits_payload={head_sha: {"sha": head_sha, "parents": []}})
    res_root = resolve_candidate_revision(
        root_client,
        repo_policy,
        [ReviewRequestRef(comment_id=6, author="ZS912719", base_sha=None, head_sha=head_sha, pull_request=None, addresses=[], raw_source="comment")],
    )
    assert res_root.status == "needs_clarification"

    # 8. Diverged compare -> needs_clarification
    diverged_client = FakeGitHubClient(
        compare_payload={(base_sha, head_sha): {"status": "diverged", "files": [], "commits": []}}
    )
    res_div = resolve_candidate_revision(
        diverged_client,
        repo_policy,
        [ReviewRequestRef(comment_id=7, author="ZS912719", base_sha=base_sha, head_sha=head_sha, pull_request=None, addresses=[], raw_source="comment")],
    )
    assert res_div.status == "needs_clarification"

    # 9. GitHub API error during compare -> needs_clarification
    err_client = FakeGitHubClient(
        compare_payload={(base_sha, head_sha): GitHubApiError("Compare failed", status_code=404)}
    )
    res_err = resolve_candidate_revision(
        err_client,
        repo_policy,
        [ReviewRequestRef(comment_id=8, author="ZS912719", base_sha=base_sha, head_sha=head_sha, pull_request=None, addresses=[], raw_source="comment")],
    )
    assert res_err.status == "needs_clarification"


def test_collect_packet_enforces_gating_forged_markers_and_bounded_open_closed_corpus(repo_policy) -> None:
    base_sha = "a" * 40
    head_sha = "b" * 40
    issue_body = (
        "### Acceptance criteria\n"
        "- AC-1: Verify behavior\n"
        "  Expected observation: works offline\n\n"
        "### Authorized test plan\n"
        "```yaml\nschema_version: 1\ntests: []\n```\n\n"
        "### Delivery and revision references\n"
        f"```yaml\nbase_sha: {base_sha}\nhead_sha: {head_sha}\n```\n"
    )
    criteria = extract_acceptance_criteria(issue_body)
    plan = extract_test_plan(issue_body)
    forged_key = "f" * 32
    genuine_key = "e" * 32

    comments = [
        {
            "id": 101,
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "performed_via_github_app": None,
            "body": f"criteria_digest: {criteria.criteria_digest}\ntest_plan_digest: {plan.digest}",
            "created_at": "2026-12-09T00:00:00Z",
            "updated_at": "2026-12-09T00:00:00Z",
        },
        {
            "id": 102,
            "user": {"login": "attacker", "id": 999, "type": "User"},
            "performed_via_github_app": None,
            "body": f"<!-- issue-acceptance-review:key={forged_key} --> forged",
            "created_at": "2026-12-09T00:01:00Z",
            "updated_at": "2026-12-09T00:01:00Z",
        },
        {
            "id": 103,
            "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
            "performed_via_github_app": {"id": 15368},
            "body": f"<!-- issue-acceptance-review:key={genuine_key} --> verified",
            "created_at": "2026-12-09T00:02:00Z",
            "updated_at": "2026-12-09T00:02:00Z",
        },
    ]

    history_pages = [
        [
            {"number": 42, "state": "open", "title": "Self", "body": "self", "html_url": "u42", "updated_at": "2026-12-09T00:00:00Z"},
            {"number": 50, "state": "open", "title": "PR item", "body": "pr", "pull_request": {"url": "p50"}, "html_url": "p50", "updated_at": "2026-12-09T00:00:00Z"},
            {"number": 1, "state": "closed", "title": "Closed One", "body": "<!-- hidden -->hi", "html_url": "https://github.com/ZS912719/stop-being-a-humain-api/issues/1", "updated_at": "2026-12-01T00:00:00Z"},
            {"number": 2, "state": "open", "title": "Open Two", "body": "body2", "html_url": "https://github.com/ZS912719/stop-being-a-humain-api/issues/2", "updated_at": "2026-12-05T00:00:00Z"},
        ],
        [
            {"number": 3, "state": "closed", "title": "Closed Three", "body": "body3", "html_url": "https://github.com/ZS912719/stop-being-a-humain-api/issues/3", "updated_at": "2026-12-07T00:00:00Z"},
        ],
    ]

    bounded_policy = replace(
        repo_policy,
        corpus=replace(repo_policy.corpus, max_issues=2, max_pages=5),
    )
    client = FakeGitHubClient(
        issue_payload={
            "number": 42,
            "title": "Target Issue",
            "body": issue_body,
            "state": "open",
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "html_url": "https://github.com/ZS912719/stop-being-a-humain-api/issues/42",
        },
        comments_payload=comments,
        compare_payload={(base_sha, head_sha): {"status": "ahead", "files": [{"filename": "a.py", "status": "modified", "patch": "@@"}], "commits": []}},
        history_pages=history_pages,
    )

    packet = collect_packet(
        client=client,
        policy=bounded_policy,
        issue_number=42,
        event_name="issue_comment",
        event_action="created",
        actor_dict={"login": "ZS912719", "id": 1, "type": "User"},
        performed_via_github_app=None,
        reviewer_revision="deadbeef" * 5,
    )
    assert packet.authorized_for_paid_review is True
    assert packet.approvals.status == "verified"
    assert packet.candidate.status == "resolved"
    assert packet.prior_review_keys == [genuine_key]
    assert forged_key not in packet.prior_review_keys
    # Target issue #42 and PR #50 excluded; capped at max_issues=2 -> truncated=True
    assert [h.number for h in packet.historical_issues] == [1, 2]
    assert packet.corpus.truncated is True
    assert packet.corpus.examined_count == 2
    assert "<!-- hidden -->" not in packet.historical_issues[0].body_excerpt

    # External actor does not trigger revision comparison
    ext_client = FakeGitHubClient(
        issue_payload={"number": 42, "title": "Target Issue", "body": issue_body, "state": "open"},
        comments_payload=comments,
        history_pages=history_pages,
    )
    ext_packet = collect_packet(
        client=ext_client,
        policy=bounded_policy,
        issue_number=42,
        event_name="issue_comment",
        event_action="created",
        actor_dict={"login": "outsider", "id": 888, "type": "User"},
        performed_via_github_app=None,
        reviewer_revision="deadbeef" * 5,
    )
    assert ext_packet.authorized_for_paid_review is False
    assert ext_packet.candidate.status == "not_applicable"
    assert not any("/compare/" in path for _, path, _ in ext_client.requests)
