"""Trusted GitHub Issue, discussion, historical corpus, and revision collector."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .identity import (
    EXTERNAL_NOTICE_MARKER,
    classify_actor,
    extract_review_marker_key,
    is_genuine_publisher_comment,
)
from .models import (
    CandidateRevision,
    CommentRecord,
    CorpusMetadata,
    HistoricalIssueRecord,
    ImmutablePacket,
    ReviewPolicy,
    ReviewRequestRef,
)
from .parser import (
    canonical_sha256,
    compute_artifact_flags,
    extract_acceptance_criteria,
    extract_review_requests,
    extract_test_plan,
    verify_maintainer_approvals,
)
from .sanitize import generate_nonce, strip_html_comments_and_controls

HEX_40_RE = re.compile(r"^[0-9a-f]{40}$")
NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubApiError(RuntimeError):
    """Raised when a GitHub API read/write call fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GitHubApiClient:
    """Minimal stdlib GitHub REST API client using explicit URL validation."""

    def __init__(self, token: str, api_base: str = "https://api.github.com", timeout_seconds: int = 30) -> None:
        self._token = token
        self._api_base = api_base.rstrip("/")
        self._timeout = timeout_seconds

    def request_json(
        self,
        method: str,
        path_or_url: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[Any, dict[str, str]]:
        url = path_or_url if path_or_url.startswith("https://") else f"{self._api_base}/{path_or_url.lstrip('/')}"
        if not url.startswith("https://"):
            raise GitHubApiError(f"Refusing non-HTTPS GitHub API URL: {url}")
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "ai-check-issue-acceptance",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                raw_body = resp.read().decode("utf-8")
                parsed = json.loads(raw_body) if raw_body.strip() else None
                return parsed, resp_headers
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
            raise GitHubApiError(f"GitHub API {method} {url} failed ({exc.code}): {err_body}", status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise GitHubApiError(f"GitHub API {method} {url} error: {exc}") from exc

    def paginate_get(self, path: str, max_pages: int = 20) -> tuple[list[Any], int, bool]:
        items: list[Any] = []
        next_url: str | None = path
        pages = 0
        truncated = False
        while next_url:
            if pages >= max_pages:
                truncated = True
                break
            data, headers = self.request_json("GET", next_url)
            pages += 1
            if isinstance(data, list):
                items.extend(data)
            link = headers.get("link", "")
            match = NEXT_LINK_RE.search(link)
            next_url = match.group(1) if match else None
        return items, pages, truncated


def resolve_candidate_revision(
    client: GitHubApiClient,
    policy: ReviewPolicy,
    refs: list[ReviewRequestRef],
) -> CandidateRevision:
    """Resolve linked PRs or exact 40-char commit SHAs; yield needs_clarification on ambiguity."""
    if not refs:
        return CandidateRevision(
            mode="triage",
            status="not_applicable",
            base_sha=None,
            head_sha=None,
            pull_request=None,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
        )

    normalized_targets = {
        (r.base_sha, r.head_sha, r.pull_request)
        for r in refs
    }
    if len(normalized_targets) > 1:
        return CandidateRevision(
            mode="commit_review",
            status="needs_clarification",
            base_sha=None,
            head_sha=None,
            pull_request=None,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
            clarification_reason="Multiple conflicting review-request revisions found",
        )

    ref = refs[-1]
    base_sha = ref.base_sha
    head_sha = ref.head_sha
    pr_num = ref.pull_request

    if pr_num is not None:
        try:
            pr_data, _ = client.request_json("GET", f"repos/{policy.repository}/pulls/{pr_num}")
        except GitHubApiError as exc:
            return CandidateRevision(
                mode="commit_review",
                status="needs_clarification",
                base_sha=base_sha,
                head_sha=head_sha,
                pull_request=pr_num,
                changed_files=[],
                diff_excerpt="",
                commit_messages=[],
                clarification_reason=f"Linked pull request #{pr_num} could not be resolved: {exc}",
            )
        pr_head = str((pr_data.get("head") or {}).get("sha") or "").lower()
        pr_base = str((pr_data.get("base") or {}).get("sha") or "").lower()
        if head_sha and pr_head and head_sha != pr_head:
            return CandidateRevision(
                mode="commit_review",
                status="needs_clarification",
                base_sha=pr_base,
                head_sha=head_sha,
                pull_request=pr_num,
                changed_files=[],
                diff_excerpt="",
                commit_messages=[],
                clarification_reason=f"Requested head_sha {head_sha} conflicts with PR #{pr_num} head {pr_head}",
            )
        head_sha = head_sha or pr_head
        base_sha = base_sha or pr_base

    if not head_sha or not HEX_40_RE.match(head_sha):
        return CandidateRevision(
            mode="commit_review",
            status="needs_clarification",
            base_sha=base_sha,
            head_sha=head_sha,
            pull_request=pr_num,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
            clarification_reason="Missing or non-40-character head_sha",
        )

    if not base_sha or not HEX_40_RE.match(base_sha):
        try:
            commit_data, _ = client.request_json("GET", f"repos/{policy.repository}/commits/{head_sha}")
            parents = commit_data.get("parents") or []
            if parents and isinstance(parents[0], dict) and parents[0].get("sha"):
                base_sha = str(parents[0]["sha"]).lower()
            else:
                return CandidateRevision(
                    mode="commit_review",
                    status="needs_clarification",
                    base_sha=None,
                    head_sha=head_sha,
                    pull_request=pr_num,
                    changed_files=[],
                    diff_excerpt="",
                    commit_messages=[],
                    clarification_reason="Missing explicit base_sha and root commit has no parent",
                )
        except GitHubApiError as exc:
            return CandidateRevision(
                mode="commit_review",
                status="needs_clarification",
                base_sha=base_sha,
                head_sha=head_sha,
                pull_request=pr_num,
                changed_files=[],
                diff_excerpt="",
                commit_messages=[],
                clarification_reason=f"Candidate head_sha {head_sha} is inaccessible: {exc}",
            )

    try:
        compare_data, _ = client.request_json(
            "GET", f"repos/{policy.repository}/compare/{base_sha}...{head_sha}"
        )
    except GitHubApiError as exc:
        return CandidateRevision(
            mode="commit_review",
            status="needs_clarification",
            base_sha=base_sha,
            head_sha=head_sha,
            pull_request=pr_num,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
            clarification_reason=f"Could not compare {base_sha}...{head_sha}: {exc}",
        )

    status = str(compare_data.get("status") or "")
    if status == "diverged":
        return CandidateRevision(
            mode="commit_review",
            status="needs_clarification",
            base_sha=base_sha,
            head_sha=head_sha,
            pull_request=pr_num,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
            clarification_reason=f"Base {base_sha} and head {head_sha} have diverged without explanation",
        )

    files = compare_data.get("files") or []
    changed_files = [str(f.get("filename")) for f in files if isinstance(f, dict) and f.get("filename")]
    patches: list[str] = []
    for f in files[:25]:
        if isinstance(f, dict) and f.get("filename"):
            patch = str(f.get("patch") or "")[:1200]
            patches.append(f"--- {f['filename']} ({f.get('status', 'modified')})\n{patch}")
    commits = [
        str(((c.get("commit") or {}).get("message")) or "").splitlines()[0][:200]
        for c in (compare_data.get("commits") or [])[:20]
        if isinstance(c, dict)
    ]

    return CandidateRevision(
        mode="commit_review",
        status="resolved",
        base_sha=base_sha,
        head_sha=head_sha,
        pull_request=pr_num,
        changed_files=changed_files,
        diff_excerpt="\n".join(patches)[:16000],
        commit_messages=commits,
    )


def build_historical_corpus(
    raw_issues: list[dict[str, Any]],
    target_issue_number: int,
    pages_fetched: int,
    api_truncated: bool,
    policy: ReviewPolicy,
) -> tuple[list[HistoricalIssueRecord], CorpusMetadata]:
    """Build bounded Open+Closed historical Issue corpus excluding PRs and target Issue."""
    records: list[HistoricalIssueRecord] = []
    truncated = api_truncated
    for item in raw_issues:
        if item.get("pull_request") is not None:
            continue
        num = int(item.get("number") or 0)
        if num == 0 or num == target_issue_number:
            continue
        if len(records) >= policy.corpus.max_issues:
            truncated = True
            break
        records.append(
            HistoricalIssueRecord(
                number=num,
                state=str(item.get("state") or "open"),
                title=strip_html_comments_and_controls(str(item.get("title") or ""))[:200],
                body_excerpt=strip_html_comments_and_controls(str(item.get("body") or ""))[
                    : policy.corpus.max_issue_excerpt_chars
                ],
                html_url=str(item.get("html_url") or ""),
                updated_at=str(item.get("updated_at") or ""),
            )
        )

    timestamps = [r.updated_at for r in records if r.updated_at]
    meta = CorpusMetadata(
        examined_count=len(records),
        pages_fetched=pages_fetched,
        truncated=truncated,
        newest_updated_at=max(timestamps) if timestamps else None,
        oldest_updated_at=min(timestamps) if timestamps else None,
    )
    return records, meta


def compute_snapshot_digest(
    issue_title: str,
    issue_body: str,
    criteria_digest: str,
    test_plan_digest: str | None,
    non_publisher_comments: list[CommentRecord],
    head_sha: str | None,
) -> str:
    """Compute canonical snapshot digest excluding genuine publisher reports."""
    return canonical_sha256(
        {
            "title": issue_title,
            "body": issue_body,
            "criteria_digest": criteria_digest,
            "test_plan_digest": test_plan_digest,
            "comments": [
                {
                    "id": c.comment_id,
                    "author": c.author_login,
                    "updated_at": c.updated_at,
                    "body_digest": canonical_sha256(c.body),
                }
                for c in non_publisher_comments
            ],
            "head_sha": head_sha,
        }
    )


def collect_packet(
    client: GitHubApiClient,
    policy: ReviewPolicy,
    issue_number: int,
    event_name: str,
    event_action: str,
    actor_dict: dict[str, Any] | None,
    performed_via_github_app: dict[str, Any] | None,
    reviewer_revision: str,
    manual_nonce: str = "",
) -> ImmutablePacket:
    """Collect the immutable revision-bound packet for triage, testing, review, and publication."""
    issue_data, _ = client.request_json("GET", f"repos/{policy.repository}/issues/{issue_number}")
    raw_comments, _, _ = client.paginate_get(
        f"repos/{policy.repository}/issues/{issue_number}/comments?per_page=100",
        max_pages=20,
    )
    raw_history, hist_pages, hist_api_truncated = client.paginate_get(
        f"repos/{policy.repository}/issues?state=all&sort=updated&direction=desc&per_page={policy.corpus.per_page}",
        max_pages=policy.corpus.max_pages,
    )

    actor_category = classify_actor(actor_dict, performed_via_github_app, policy)
    actor_login = str((actor_dict or {}).get("login") or "unknown")
    authorized_for_paid = actor_category in (
        "authorized_maintainer",
        "authorized_actor",
        "authorized_implementation_bot",
    )

    issue_title = str(issue_data.get("title") or "")
    issue_body = str(issue_data.get("body") or "")
    parsed_criteria = extract_acceptance_criteria(issue_body)
    parsed_plan = extract_test_plan(issue_body)
    approvals = verify_maintainer_approvals(
        raw_comments,
        parsed_criteria.criteria_digest,
        parsed_plan.digest,
        policy,
        criteria_error=parsed_criteria.error,
    )
    review_requests = extract_review_requests(issue_body, raw_comments, policy)
    artifact_flags = compute_artifact_flags(issue_body, parsed_criteria, parsed_plan, review_requests)

    if authorized_for_paid and review_requests:
        candidate = resolve_candidate_revision(client, policy, review_requests)
    else:
        candidate = CandidateRevision(
            mode="triage",
            status="not_applicable",
            base_sha=None,
            head_sha=None,
            pull_request=None,
            changed_files=[],
            diff_excerpt="",
            commit_messages=[],
        )

    comment_records: list[CommentRecord] = []
    non_publisher_comments: list[CommentRecord] = []
    prior_review_keys: list[str] = []
    external_notice_posted = False

    for c in raw_comments:
        user = c.get("user") if isinstance(c.get("user"), dict) else {}
        app = c.get("performed_via_github_app") if isinstance(c.get("performed_via_github_app"), dict) else None
        genuine_pub = is_genuine_publisher_comment(c, policy)
        body_text = str(c.get("body") or "")
        marker_key = extract_review_marker_key(body_text) if genuine_pub else None
        if genuine_pub and marker_key:
            prior_review_keys.append(marker_key)
        if genuine_pub and EXTERNAL_NOTICE_MARKER in body_text:
            external_notice_posted = True
        rec = CommentRecord(
            comment_id=int(c.get("id") or 0),
            author_login=str(user.get("login") or ""),
            author_id=int(user["id"]) if user.get("id") is not None else None,
            author_type=str(user.get("type") or ""),
            app_id=int(app["id"]) if app and app.get("id") is not None else None,
            body=body_text,
            created_at=str(c.get("created_at") or ""),
            updated_at=str(c.get("updated_at") or ""),
            is_verified_publisher=genuine_pub,
            review_key=marker_key,
        )
        comment_records.append(rec)
        if not genuine_pub:
            non_publisher_comments.append(rec)

    historical_issues, corpus_meta = build_historical_corpus(
        raw_history, issue_number, hist_pages, hist_api_truncated, policy
    )

    snapshot_digest = compute_snapshot_digest(
        issue_title=issue_title,
        issue_body=issue_body,
        criteria_digest=parsed_criteria.criteria_digest,
        test_plan_digest=parsed_plan.digest,
        non_publisher_comments=non_publisher_comments,
        head_sha=candidate.head_sha,
    )
    review_key = canonical_sha256(
        {
            "repository": policy.repository,
            "issue_number": issue_number,
            "snapshot_digest": snapshot_digest,
            "base_sha": candidate.base_sha,
            "head_sha": candidate.head_sha,
            "criteria_digest": parsed_criteria.criteria_digest,
            "test_plan_digest": parsed_plan.digest,
            "reviewer_version": policy.publication.reviewer_version,
            "model": policy.provider.model,
            "manual_nonce": manual_nonce.strip(),
        }
    )[:32]

    return ImmutablePacket(
        repository=policy.repository,
        issue_number=issue_number,
        issue_url=str(issue_data.get("html_url") or f"https://github.com/{policy.repository}/issues/{issue_number}"),
        issue_state=str(issue_data.get("state") or "open"),
        issue_author=str((issue_data.get("user") or {}).get("login") or "unknown"),
        actor_login=actor_login,
        actor_category=actor_category,
        authorized_for_paid_review=authorized_for_paid,
        event_name=event_name,
        event_action=event_action,
        review_nonce=generate_nonce(),
        issue_title=issue_title,
        issue_body=issue_body,
        snapshot_digest=snapshot_digest,
        review_key=review_key,
        already_published=(review_key in prior_review_keys),
        external_notice_already_posted=external_notice_posted,
        criteria=parsed_criteria,
        test_plan=parsed_plan,
        approvals=approvals,
        artifact_flags=artifact_flags,
        candidate=candidate,
        comments=comment_records,
        prior_review_keys=prior_review_keys,
        historical_issues=historical_issues,
        corpus=corpus_meta,
        reviewer_version=policy.publication.reviewer_version,
        reviewer_revision=reviewer_revision,
    )
