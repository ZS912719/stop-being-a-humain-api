"""Trusted GitHub actor and publisher identity verification."""

from __future__ import annotations

import re
from typing import Any

from .models import ReviewPolicy

REVIEW_MARKER_RE = re.compile(r"<!--\s*issue-acceptance-review:key=([a-f0-9]{16,64})\s*-->")
EXTERNAL_NOTICE_MARKER = "<!-- issue-acceptance-review:external-notice -->"


def extract_review_marker_key(body: str | None) -> str | None:
    """Extract a review key marker from comment text without treating it as trusted."""
    if not body:
        return None
    match = REVIEW_MARKER_RE.search(body)
    return match.group(1) if match else None


def is_verified_publisher(
    user: dict[str, Any] | None,
    performed_via_github_app: dict[str, Any] | None,
    policy: ReviewPolicy,
) -> bool:
    """Verify configured publisher identity strictly from GitHub identity metadata."""
    if not isinstance(user, dict):
        return False

    ident = policy.publisher_identity
    user_type = str(user.get("type") or "")
    if ident.require_bot_type and user_type != "Bot":
        return False

    user_login = str(user.get("login") or "").lower()
    raw_user_id = user.get("id")
    user_id = int(raw_user_id) if raw_user_id is not None else None
    app_id = None
    if isinstance(performed_via_github_app, dict) and performed_via_github_app.get("id") is not None:
        app_id = int(performed_via_github_app["id"])

    allowed_logins = {login.lower() for login in ident.allowed_bot_logins}
    if user_id is not None and user_id in ident.allowed_bot_user_ids:
        return True
    if user_login and user_login in allowed_logins:
        return True
    if app_id is not None and app_id in ident.allowed_app_ids:
        return True
    return False


def is_genuine_publisher_comment(comment: dict[str, Any], policy: ReviewPolicy) -> bool:
    """Return True only when BOTH verified publisher metadata and a review/notice marker match."""
    if not is_verified_publisher(
        comment.get("user"),
        comment.get("performed_via_github_app"),
        policy,
    ):
        return False
    body = str(comment.get("body") or "")
    return extract_review_marker_key(body) is not None or EXTERNAL_NOTICE_MARKER in body


def classify_actor(
    actor: dict[str, Any] | None,
    performed_via_github_app: dict[str, Any] | None,
    policy: ReviewPolicy,
) -> str:
    """Classify an event or comment author strictly using GitHub identity metadata."""
    if is_verified_publisher(actor, performed_via_github_app, policy):
        return "publisher_bot"
    if not isinstance(actor, dict):
        return "external"

    login = str(actor.get("login") or "")
    user_type = str(actor.get("type") or "")
    maintainers = {m.lower() for m in policy.actors.authorized_maintainers}
    actors = {a.lower() for a in policy.actors.authorized_actors}
    impl_bots = {b.lower() for b in policy.actors.authorized_implementation_bots}

    if user_type == "Bot":
        if login.lower() in impl_bots:
            return "authorized_implementation_bot"
        return "external"

    if login.lower() in maintainers:
        return "authorized_maintainer"
    if login.lower() in actors:
        return "authorized_actor"
    return "external"


def should_skip_event_for_loop(
    event_name: str,
    payload: dict[str, Any],
    policy: ReviewPolicy,
) -> tuple[bool, str | None]:
    """Suppress PR comments and genuine publisher-bot recursive events without trusting forged markers."""
    issue = payload.get("issue") if isinstance(payload.get("issue"), dict) else {}
    if event_name == "issue_comment" and policy.scope.exclude_pull_request_comments:
        if issue.get("pull_request") is not None:
            return True, "pull_request_comment_excluded"

    if event_name == "issue_comment":
        comment = payload.get("comment") if isinstance(payload.get("comment"), dict) else {}
        if is_genuine_publisher_comment(comment, policy):
            return True, "verified_publisher_loop_suppressed"
        return False, None

    if event_name == "issues":
        sender = payload.get("sender") if isinstance(payload.get("sender"), dict) else {}
        if is_verified_publisher(sender, None, policy):
            return True, "verified_publisher_issue_event_suppressed"
        return False, None

    return False, None
