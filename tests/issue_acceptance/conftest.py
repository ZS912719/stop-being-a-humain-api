"""Shared offline fixtures for the Issue acceptance verification suite."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / ".github" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from issue_acceptance.config import load_policy  # noqa: E402
from issue_acceptance.models import (  # noqa: E402
    AcceptanceCriterion,
    ApprovalProvenance,
    ArtifactFlags,
    CandidateRevision,
    CorpusMetadata,
    HistoricalIssueRecord,
    ImmutablePacket,
    ParsedCriteria,
    ParsedTestPlan,
    ReviewPolicy,
)
from issue_acceptance.parser import canonical_sha256  # noqa: E402


class FakeGitHubClient:
    """In-memory fake GitHub API client recording every write without network access."""

    def __init__(
        self,
        issue_payload: dict[str, Any] | None = None,
        comments_payload: list[dict[str, Any]] | None = None,
        labels_existing: set[str] | None = None,
        fail_first_post: bool = False,
        land_comment_on_failed_post: bool = False,
        pulls_payload: dict[int, Any] | None = None,
        commits_payload: dict[str, Any] | None = None,
        compare_payload: dict[tuple[str, str], Any] | None = None,
        history_pages: list[list[dict[str, Any]]] | None = None,
    ) -> None:
        self.issue_payload = issue_payload or {
            "number": 42,
            "title": "Sample Issue",
            "body": "",
            "state": "open",
            "user": {"login": "ZS912719", "id": 1, "type": "User"},
            "html_url": "https://github.com/ZS912719/stop-being-a-humain-api/issues/42",
        }
        self.comments_payload = list(comments_payload or [])
        self.labels_existing = set(labels_existing or set())
        self.fail_first_post = fail_first_post
        self.land_comment_on_failed_post = land_comment_on_failed_post
        self.pulls_payload = dict(pulls_payload or {})
        self.commits_payload = dict(commits_payload or {})
        self.compare_payload = dict(compare_payload or {})
        self.history_pages = history_pages
        self.requests: list[tuple[str, str, Any]] = []
        self._post_attempts = 0

    def request_json(
        self,
        method: str,
        path_or_url: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[Any, dict[str, str]]:
        from issue_acceptance.collector import GitHubApiError

        self.requests.append((method, path_or_url, payload))
        issue_num = int(self.issue_payload.get("number") or 42)
        if method == "GET" and path_or_url.endswith(f"/issues/{issue_num}"):
            return self.issue_payload, {}
        if method == "GET" and "/pulls/" in path_or_url:
            pr_num = int(path_or_url.rsplit("/", 1)[-1])
            if pr_num not in self.pulls_payload:
                raise GitHubApiError("Not Found", status_code=404)
            entry = self.pulls_payload[pr_num]
            if isinstance(entry, Exception):
                raise entry
            return entry, {}
        if method == "GET" and "/commits/" in path_or_url:
            sha = path_or_url.rsplit("/", 1)[-1]
            if sha not in self.commits_payload:
                raise GitHubApiError("Not Found", status_code=404)
            entry = self.commits_payload[sha]
            if isinstance(entry, Exception):
                raise entry
            return entry, {}
        if method == "GET" and "/compare/" in path_or_url:
            spec = path_or_url.rsplit("/", 1)[-1]
            base_sha, head_sha = spec.split("...", 1)
            key = (base_sha, head_sha)
            if key not in self.compare_payload:
                raise GitHubApiError("Not Found", status_code=404)
            entry = self.compare_payload[key]
            if isinstance(entry, Exception):
                raise entry
            return entry, {}
        if method == "GET" and "/labels/" in path_or_url:
            label_name = path_or_url.rsplit("/", 1)[-1]
            if label_name in self.labels_existing:
                return {"name": label_name}, {}
            raise GitHubApiError("Not Found", status_code=404)
        if method == "POST" and path_or_url.endswith("/labels"):
            if payload and payload.get("name"):
                self.labels_existing.add(payload["name"])
            return payload, {}
        if method == "POST" and path_or_url.endswith(f"/issues/{issue_num}/labels"):
            return [{"name": x} for x in (payload or {}).get("labels", [])], {}
        if method == "POST" and path_or_url.endswith(f"/issues/{issue_num}/comments"):
            self._post_attempts += 1
            if self.fail_first_post and self._post_attempts == 1:
                if self.land_comment_on_failed_post and payload:
                    self.comments_payload.append(
                        {
                            "id": 9901,
                            "body": payload["body"],
                            "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
                            "performed_via_github_app": {"id": 15368},
                            "created_at": "2026-12-09T00:00:00Z",
                            "updated_at": "2026-12-09T00:00:00Z",
                        }
                    )
                raise GitHubApiError("Simulated client timeout")
            cid = 8000 + len(self.comments_payload)
            comment = {
                "id": cid,
                "body": (payload or {}).get("body", ""),
                "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
                "performed_via_github_app": {"id": 15368},
            }
            self.comments_payload.append(comment)
            return comment, {}
        if method == "PATCH" and path_or_url.endswith(f"/issues/{issue_num}"):
            if payload:
                self.issue_payload.update(payload)
            return self.issue_payload, {}
        return {}, {}

    def paginate_get(self, path: str, max_pages: int = 20) -> tuple[list[Any], int, bool]:
        if "/comments" in path:
            return list(self.comments_payload), 1, False
        if "/issues" in path and self.history_pages is not None:
            items: list[Any] = []
            pages = 0
            truncated = False
            for page in self.history_pages:
                if pages >= max_pages:
                    truncated = True
                    break
                items.extend(page)
                pages += 1
            return items, pages, truncated
        return [], 1, False


@pytest.fixture()
def repo_policy() -> ReviewPolicy:
    return load_policy(REPO_ROOT / ".github" / "issue-acceptance-config.json")


def make_sample_packet(
    *,
    authorized: bool = True,
    has_artifacts: bool = True,
    head_sha: str | None = "a" * 40,
    base_sha: str | None = "b" * 40,
    criteria_approved: bool = True,
    plan_approved: bool = True,
    historical_issues: list[HistoricalIssueRecord] | None = None,
    corpus_truncated: bool = False,
) -> ImmutablePacket:
    criteria = (
        [AcceptanceCriterion(criterion_id="AC-1", text="Verify offline guardrails")]
        if has_artifacts
        else []
    )
    criteria_digest = canonical_sha256([{"id": c.criterion_id, "text": c.text} for c in criteria])
    plan_digest = canonical_sha256({"schema_version": 1, "tests": []}) if has_artifacts else None
    body = (
        "### Acceptance criteria\n"
        "- AC-1: Verify offline guardrails\n\n"
        "### Authorized test plan\n"
        "```yaml\nschema_version: 1\ntests: []\n```\n"
        if has_artifacts
        else "Hello world"
    )
    effective_head = head_sha if has_artifacts else None
    effective_base = base_sha if has_artifacts else None
    snapshot = canonical_sha256(
        {
            "title": "Sample Issue",
            "body": body,
            "criteria_digest": criteria_digest,
            "test_plan_digest": plan_digest,
            "comments": [],
            "head_sha": effective_head,
        }
    )
    return ImmutablePacket(
        repository="ZS912719/stop-being-a-humain-api",
        issue_number=42,
        issue_url="https://github.com/ZS912719/stop-being-a-humain-api/issues/42",
        issue_state="open",
        issue_author="ZS912719" if authorized else "external-user",
        actor_login="ZS912719" if authorized else "external-user",
        actor_category="authorized_maintainer" if authorized else "external",
        authorized_for_paid_review=authorized,
        event_name="issue_comment",
        event_action="created",
        review_nonce="deadbeef1234567890abcdef12345678",
        issue_title="Sample Issue",
        issue_body=body,
        snapshot_digest=snapshot,
        review_key="1234567890abcdef1234567890abcdef",
        already_published=False,
        external_notice_already_posted=False,
        criteria=ParsedCriteria(criteria=criteria, criteria_digest=criteria_digest),
        test_plan=ParsedTestPlan(
            status="empty_explicit" if has_artifacts else "missing",
            tests=[],
            digest=plan_digest,
        ),
        approvals=ApprovalProvenance(
            criteria_approved=criteria_approved,
            criteria_approver="ZS912719" if criteria_approved else None,
            criteria_comment_id=101 if criteria_approved else None,
            criteria_digest=criteria_digest,
            test_plan_approved=plan_approved,
            test_plan_approver="ZS912719" if plan_approved else None,
            test_plan_comment_id=102 if plan_approved else None,
            test_plan_digest=plan_digest,
            status="verified" if (criteria_approved and plan_approved) else "pending",
        ),
        artifact_flags=ArtifactFlags(
            has_linked_commits_or_prs=bool(head_sha and has_artifacts),
            has_structured_ac_criteria=has_artifacts,
            has_test_plan_or_delivery_refs=has_artifacts,
        ),
        candidate=CandidateRevision(
            mode="commit_review" if (effective_head and has_artifacts) else "triage",
            status="resolved" if (effective_head and has_artifacts) else "not_applicable",
            base_sha=effective_base,
            head_sha=effective_head,
            pull_request=None,
            changed_files=["docs/issue-acceptance.md"] if has_artifacts else [],
            diff_excerpt="diff --git a/docs/issue-acceptance.md b/docs/issue-acceptance.md" if has_artifacts else "",
            commit_messages=["feat: sample"] if has_artifacts else [],
        ),
        comments=[],
        prior_review_keys=[],
        historical_issues=historical_issues or [],
        corpus=CorpusMetadata(
            examined_count=len(historical_issues or []),
            pages_fetched=1,
            truncated=corpus_truncated,
            newest_updated_at="2026-12-08T00:00:00Z",
            oldest_updated_at="2026-12-01T00:00:00Z",
        ),
        reviewer_version="0.2.0",
        reviewer_revision="0548695d0f46ca2b20221cf2c8c5bd25292848f3",
    )
