"""Deterministic template renderer, output guardrails, closure policy, and GitHub publisher."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .collector import (
    GitHubApiClient,
    GitHubApiError,
    compute_snapshot_digest,
)
from .identity import (
    EXTERNAL_NOTICE_MARKER,
    extract_review_marker_key,
    is_genuine_publisher_comment,
)
from .models import (
    CommentRecord,
    ImmutablePacket,
    ReviewPolicy,
    TestEvidenceBundle,
)
from .parser import (
    extract_acceptance_criteria,
    extract_test_plan,
    verify_maintainer_approvals,
)
from .provider import ModelReviewResult

HTML_TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")
MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(")
FORGED_MARKER_RE = re.compile(r"issue-acceptance-review:", re.IGNORECASE)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\([^)]+\)")
REF_LINK_RE = re.compile(r"(?m)^\s*\[[^\]]+\]:\s*\S+")
AUTOLINK_RE = re.compile(r"<https?://[^>]+>", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
SLASH_CMD_RE = re.compile(
    r"(?im)^\s*/(?:merge|approve|deploy|close|reopen|label|assign|cc|retest|lgtm|hold)\b"
)
CLOSING_KEYWORD_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+"
)
CROSS_REPO_REF_RE = re.compile(r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+")
SHA40_RE = re.compile(r"\b[0-9a-f]{40}\b")


class OutputGuardrailError(ValueError):
    """Raised when model output violates publisher guardrails or packet grounding."""


@dataclass(frozen=True)
class PublishOutcome:
    action: str  # "published" | "reconciled" | "skipped_duplicate" | "silent_skip_out_of_scope" | "skipped_external_duplicate"
    verdict: str
    closed: bool
    label_applied: bool
    comment_id: int | None
    review_key: str
    reason: str


def _escape_table_cell(text: str, max_chars: int) -> str:
    flat = " ".join((text or "").replace("\r", " ").replace("\n", " ").split())
    flat = flat.replace("|", "\\|").replace("```", "` ` `")
    while flat.startswith("#"):
        flat = "\\" + flat
    if len(flat) > max_chars:
        flat = flat[:max_chars].rstrip() + "..."
    return flat or "none"


def _check_text_safety(text: str, field_name: str, max_chars: int) -> str:
    if len(text) > max_chars:
        raise OutputGuardrailError(f"Field '{field_name}' exceeds max length ({len(text)}>{max_chars})")
    if HTML_TAG_RE.search(text):
        raise OutputGuardrailError(f"Raw HTML detected in '{field_name}'")
    if MD_IMAGE_RE.search(text):
        raise OutputGuardrailError(f"Markdown image syntax detected in '{field_name}'")
    if FORGED_MARKER_RE.search(text):
        raise OutputGuardrailError(f"Forged review marker detected in '{field_name}'")
    if URL_RE.search(text) or MD_LINK_RE.search(text) or REF_LINK_RE.search(text) or AUTOLINK_RE.search(text):
        raise OutputGuardrailError(f"Unverified URL or link syntax detected in '{field_name}'")
    if MENTION_RE.search(text):
        raise OutputGuardrailError(f"@mention detected in '{field_name}'")
    if SLASH_CMD_RE.search(text):
        raise OutputGuardrailError(f"Line-leading bot slash command detected in '{field_name}'")
    if CLOSING_KEYWORD_RE.search(text) or CROSS_REPO_REF_RE.search(text):
        raise OutputGuardrailError(f"Closing keyword or cross-repo reference detected in '{field_name}'")
    return text


def _verify_grounding(text: str, packet: ImmutablePacket, field_name: str) -> None:
    allowed_shas = {s for s in (packet.candidate.base_sha, packet.candidate.head_sha) if s}
    for sha in SHA40_RE.findall(text):
        if sha not in allowed_shas:
            raise OutputGuardrailError(f"Ungrounded 40-char SHA '{sha}' in '{field_name}'")


def _verify_canonical_duplicates(
    canonical_issues: list[dict[str, Any]],
    packet: ImmutablePacket,
) -> list[dict[str, Any]]:
    history_map = {h.number: h for h in packet.historical_issues}
    verified: list[dict[str, Any]] = []
    seen_nums: set[int] = set()
    for item in canonical_issues:
        num = item["number"]
        if num == packet.issue_number:
            raise OutputGuardrailError(f"Self-referential canonical duplicate #{num}")
        if num not in history_map:
            raise OutputGuardrailError(f"Canonical duplicate #{num} not found in verified repo corpus")
        hist = history_map[num]
        circular_pattern = re.compile(rf"(?i)(?:duplicate\s+of|canonical[^#\n]*)\s*#{packet.issue_number}\b")
        if circular_pattern.search(hist.body_excerpt) or circular_pattern.search(hist.title):
            raise OutputGuardrailError(f"Circular duplicate reference between #{packet.issue_number} and #{num}")
        if num not in seen_nums:
            seen_nums.add(num)
            verified.append(
                {
                    "number": num,
                    "url": hist.html_url or f"https://github.com/{packet.repository}/issues/{num}",
                    "state": hist.state,
                    "reason": item["reason"],
                }
            )
    return verified


def validate_and_sanitize_model_output(
    raw_output: dict[str, Any],
    packet: ImmutablePacket,
    policy: ReviewPolicy,
) -> dict[str, Any]:
    """Validate guardrails, grounding, canonical duplicates, and field length caps."""
    limits = policy.limits
    known_ac_ids = {c.criterion_id for c in packet.criteria.criteria}

    summary = _check_text_safety(raw_output["summary"], "summary", limits.max_summary_chars)
    _verify_grounding(summary, packet, "summary")

    quality = _check_text_safety(
        raw_output["issue_quality_notes"], "issue_quality_notes", limits.max_summary_chars
    )
    _verify_grounding(quality, packet, "issue_quality_notes")

    canonical_list = raw_output["canonical_issues"][: limits.max_duplicates]
    for idx, c in enumerate(canonical_list):
        _check_text_safety(c["reason"], f"canonical_issues[{idx}].reason", limits.max_cell_chars)
    verified_dups = _verify_canonical_duplicates(canonical_list, packet)

    findings = raw_output["findings"][: limits.max_findings]
    sanitized_findings: list[dict[str, str]] = []
    for idx, f in enumerate(findings):
        fid = f["id"].strip().upper()
        if fid.startswith("AC-") and known_ac_ids and fid not in known_ac_ids:
            raise OutputGuardrailError(f"Ungrounded criterion ID '{fid}' in findings[{idx}]")
        _check_text_safety(fid, f"findings[{idx}].id", 32)
        ev = _check_text_safety(f["evidence"], f"findings[{idx}].evidence", limits.max_cell_chars)
        _verify_grounding(ev, packet, f"findings[{idx}].evidence")
        sanitized_findings.append(
            {
                "id": _escape_table_cell(fid, 32),
                "status": f["status"],
                "evidence": _escape_table_cell(ev, limits.max_cell_chars),
            }
        )

    remediations = raw_output["remediations"][: limits.max_remediations]
    sanitized_remediations: list[dict[str, str]] = []
    for idx, r in enumerate(remediations):
        rid = r["id"].strip().upper()
        if rid.startswith("AC-") and known_ac_ids and rid not in known_ac_ids:
            raise OutputGuardrailError(f"Ungrounded criterion ID '{rid}' in remediations[{idx}]")
        _check_text_safety(rid, f"remediations[{idx}].id", 32)
        why = _check_text_safety(r["why_unmet"], f"remediations[{idx}].why_unmet", limits.max_cell_chars)
        fix = _check_text_safety(r["fix_direction"], f"remediations[{idx}].fix_direction", limits.max_cell_chars)
        req_ev = _check_text_safety(
            r["required_evidence"], f"remediations[{idx}].required_evidence", limits.max_cell_chars
        )
        _verify_grounding(why, packet, f"remediations[{idx}].why_unmet")
        sanitized_remediations.append(
            {
                "id": _escape_table_cell(rid, 32),
                "why_unmet": _escape_table_cell(why, limits.max_cell_chars),
                "fix_direction": _escape_table_cell(fix, limits.max_cell_chars),
                "required_evidence": _escape_table_cell(req_ev, limits.max_cell_chars),
            }
        )

    return {
        "verdict": raw_output["verdict"],
        "duplicate_status": raw_output["duplicate_status"],
        "verified_duplicates": verified_dups,
        "issue_quality_notes": _escape_table_cell(quality, limits.max_summary_chars),
        "findings": sanitized_findings,
        "remediations": sanitized_remediations,
        "summary": _escape_table_cell(summary, limits.max_summary_chars),
    }


def render_rejected_output_alert(
    packet: ImmutablePacket,
    policy: ReviewPolicy,
    run_url: str,
    reason_code: str,
) -> str:
    """Render fail-closed static deterministic alert containing zero model-authored text."""
    return (
        f"<!-- issue-acceptance-review:key={packet.review_key} -->\n\n"
        "## Acceptance re-review: `rejected_output`\n\n"
        f"Reviewed `{packet.repository}` Issue #{packet.issue_number}. "
        f"Review key: `{packet.review_key}`. Model: `{policy.provider.name}/{policy.provider.model}`. "
        f"Run: {run_url}\n\n"
        "### Outcome\n\n"
        "The model output failed deterministic publisher safety or grounding guardrails "
        f"(`{reason_code}`) and was discarded. No model-authored text was published, "
        "and the Issue remains open for human maintainer review.\n"
    )


def render_external_contributor_notice(policy: ReviewPolicy) -> str:
    """Render purely static bounded notice for external/unverified actors (no untrusted echo)."""
    maintainers = ", ".join(f"`@{m}`" for m in policy.actors.authorized_maintainers) or "a maintainer"
    return (
        f"{EXTERNAL_NOTICE_MARKER}\n\n"
        "## Acceptance review pending maintainer confirmation\n\n"
        "This Issue or follow-up comment was submitted by an account outside the configured "
        "authorized actor list. No paid model review or candidate test execution was triggered.\n\n"
        f"A maintainer ({maintainers}) can trigger triage/review and approve any test plan "
        "with a digest-bound confirmation comment.\n"
    )


def render_verified_report(
    packet: ImmutablePacket,
    evidence: TestEvidenceBundle | None,
    sanitized: dict[str, Any] | None,
    final_verdict: str,
    policy: ReviewPolicy,
    run_url: str,
    status_note: str,
) -> str:
    """Render the complete acceptance review comment strictly from the pinned trusted template."""
    base_sha = packet.candidate.base_sha or "none"
    head_sha = packet.candidate.head_sha or "none"
    plan_digest = packet.test_plan.digest or "none"
    approval_status = packet.approvals.status
    corpus_note = (
        f"{packet.corpus.examined_count} issues across {packet.corpus.pages_fetched} page(s) "
        f"(truncated={str(packet.corpus.truncated).lower()}, "
        f"window={packet.corpus.oldest_updated_at or 'none'}..{packet.corpus.newest_updated_at or 'none'})"
    )

    if sanitized:
        dup_status = sanitized["duplicate_status"]
        dups = sanitized["verified_duplicates"]
        dup_urls = ", ".join(f"{d['url']} ({d['state']})" for d in dups) if dups else "none"
        quality_obs = sanitized["issue_quality_notes"]
        findings = sanitized["findings"]
        remediations = sanitized["remediations"]
        summary_text = sanitized["summary"]
    else:
        dup_status = "unchecked"
        dup_urls = "none"
        quality_obs = status_note
        findings = []
        remediations = []
        summary_text = status_note

    finding_rows = (
        "\n".join(f"| {f['id']} | {f['status']} | {f['evidence']} |" for f in findings)
        if findings
        else "| none | unverified | No revision-bound findings emitted |"
    )
    remediation_rows = (
        "\n".join(
            f"| {r['id']} | {r['why_unmet']} | {r['fix_direction']} | {r['required_evidence']} |"
            for r in remediations
        )
        if remediations
        else "| none | none | none | none |"
    )

    if evidence and evidence.results:
        check_rows = "\n".join(
            f"| {_escape_table_cell(r.test_id, 64)} | {_escape_table_cell(r.environment + '/' + r.mode, 64)} | "
            f"{r.status} | {_escape_table_cell(r.reason or r.output_excerpt or 'recorded in Actions run', 160)} |"
            for r in evidence.results
        )
        proves_text = "; ".join(sorted({r.proves for r in evidence.results if r.proves})) or "none"
        not_proves_text = (
            "; ".join(sorted({r.does_not_prove for r in evidence.results if r.does_not_prove}))
            or "Live DeepSeek authentication, cross-run budget persistence, or physical multi-device checks."
        )
    else:
        skip_reason = evidence.skip_reason if evidence else "No candidate tests executed"
        check_rows = f"| none | none | unrun | {_escape_table_cell(skip_reason or 'unrun', 160)} |"
        proves_text = "Issue-level triage and deterministic policy/snapshot validation only."
        not_proves_text = (
            "Candidate runtime behavior, live DeepSeek API billing guarantees, or unrun Issue test plans."
        )

    if packet.corpus.truncated:
        not_proves_text += " Historical Open+Closed duplicate corpus was truncated; exhaustive uniqueness is not proved."

    closure_note = (
        "Auto-close (`completed`) is disabled by repository policy; Issue remains open for human maintainer decision."
        if not policy.publication.auto_close_completed
        else (
            "Auto-close (`completed`) criteria met."
            if final_verdict == "pass"
            else "Issue remains open."
        )
    )
    if final_verdict == "duplicate_found":
        closure_note = (
            "Duplicate detected (comment-only policy); Issue remains open for human maintainer confirmation and closure."
        )

    body = (
        f"<!-- issue-acceptance-review:key={packet.review_key} -->\n\n"
        f"## Acceptance re-review: `{final_verdict}`\n\n"
        f"Reviewed `{packet.repository}` Issue #{packet.issue_number}, base `{base_sha}` to head `{head_sha}`. "
        f"Effective Issue snapshot: `{packet.snapshot_digest}`. "
        f"Acceptance criteria: `{packet.criteria.criteria_digest}` (approval: `{approval_status}`). "
        f"Test plan: `{plan_digest}`. Reviewer revision: `{packet.reviewer_revision}`. "
        f"Model: `{policy.provider.name}/{policy.provider.model}`. Run: {run_url}\n\n"
        "### Issue triage and duplicate check\n\n"
        f"- **Duplicate status:** `{dup_status}`\n"
        f"- **Canonical original Issue:** {dup_urls}\n"
        f"- **Historical corpus checked:** {corpus_note}\n"
        f"- **Issue quality observations:** {quality_obs}\n\n"
        "### Acceptance and prior findings\n\n"
        "| ID | Fixed / remaining / new / unverified | Revision-bound evidence |\n"
        "| --- | --- | --- |\n"
        f"{finding_rows}\n\n"
        "### Actionable remediation guidance\n\n"
        "| AC / Finding ID | Why unmet & exact location | Recommended fix direction | Required evidence for next review |\n"
        "| --- | --- | --- | --- |\n"
        f"{remediation_rows}\n\n"
        "### Checks actually performed\n\n"
        "| Authorized test ID | Environment and fixture/live mode | Result | Evidence |\n"
        "| --- | --- | --- | --- |\n"
        f"{check_rows}\n\n"
        "### Evidence boundaries\n\n"
        f"- What these checks prove: {_escape_table_cell(proves_text, 600)}\n"
        f"- What they do not prove: {_escape_table_cell(not_proves_text, 600)}\n"
        f"- First failures and reruns: none\n"
        f"- Unresolved assumptions/decisions: {_escape_table_cell(status_note, 400)}\n\n"
        "### Outcome\n\n"
        f"{summary_text} {closure_note}\n"
    )
    return body[: policy.limits.max_report_chars]


def check_freshness(
    client: GitHubApiClient,
    packet: ImmutablePacket,
    policy: ReviewPolicy,
) -> tuple[bool, str | None]:
    """Re-fetch live Issue and comments to detect input drift before publishing or closing."""
    live_issue, _ = client.request_json("GET", f"repos/{policy.repository}/issues/{packet.issue_number}")
    live_comments, _, _ = client.paginate_get(
        f"repos/{policy.repository}/issues/{packet.issue_number}/comments?per_page=100",
        max_pages=20,
    )
    live_title = str(live_issue.get("title") or "")
    live_body = str(live_issue.get("body") or "")
    live_criteria = extract_acceptance_criteria(live_body)
    live_plan = extract_test_plan(live_body)

    non_pub: list[CommentRecord] = []
    for c in live_comments:
        if not is_genuine_publisher_comment(c, policy):
            user = c.get("user") if isinstance(c.get("user"), dict) else {}
            non_pub.append(
                CommentRecord(
                    comment_id=int(c.get("id") or 0),
                    author_login=str(user.get("login") or ""),
                    author_id=int(user["id"]) if user.get("id") is not None else None,
                    author_type=str(user.get("type") or ""),
                    app_id=None,
                    body=str(c.get("body") or ""),
                    created_at=str(c.get("created_at") or ""),
                    updated_at=str(c.get("updated_at") or ""),
                    is_verified_publisher=False,
                    review_key=None,
                )
            )

    live_head_sha = packet.candidate.head_sha
    if packet.candidate.pull_request is not None:
        try:
            pr_data, _ = client.request_json(
                "GET", f"repos/{policy.repository}/pulls/{packet.candidate.pull_request}"
            )
        except GitHubApiError as exc:
            return (
                False,
                f"Linked PR #{packet.candidate.pull_request} could not be re-resolved: {exc}",
            )
        if not isinstance(pr_data, dict) or not isinstance(pr_data.get("head"), dict):
            return (
                False,
                f"Linked PR #{packet.candidate.pull_request} returned invalid head payload",
            )
        live_pr_head = str(pr_data["head"].get("sha") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", live_pr_head):
            return (
                False,
                f"Linked PR #{packet.candidate.pull_request} head SHA is missing or invalid",
            )
        if packet.candidate.head_sha and live_pr_head != packet.candidate.head_sha.lower():
            return (
                False,
                f"Linked PR #{packet.candidate.pull_request} head drifted from {packet.candidate.head_sha} to {live_pr_head}",
            )
        live_head_sha = live_pr_head

    live_snapshot = compute_snapshot_digest(
        issue_title=live_title,
        issue_body=live_body,
        criteria_digest=live_criteria.criteria_digest,
        test_plan_digest=live_plan.digest,
        non_publisher_comments=non_pub,
        head_sha=live_head_sha,
    )
    if live_criteria.error and live_criteria.error != packet.criteria.error:
        return False, f"Acceptance criteria invalid: {live_criteria.error}"
    if live_criteria.criteria_digest != packet.criteria.criteria_digest:
        return False, "Acceptance criteria changed since review began"
    if live_plan.digest != packet.test_plan.digest:
        return False, "Test plan changed since review began"
    if live_snapshot != packet.snapshot_digest:
        return False, "Issue title, body, or discussion changed since review began"
    return True, None


def should_auto_close_completed(
    packet: ImmutablePacket,
    evidence: TestEvidenceBundle | None,
    final_verdict: str,
    fresh: bool,
    policy: ReviewPolicy,
) -> bool:
    """Deterministic gate for completed closure; duplicates and unapproved criteria never close."""
    if not policy.publication.auto_close_completed:
        return False
    if not fresh or final_verdict != "pass" or packet.criteria.error:
        return False
    if not packet.approvals.criteria_approved or not packet.approvals.test_plan_approved:
        return False
    if packet.test_plan.status == "valid" and packet.test_plan.tests:
        if evidence is None or not evidence.executed or not evidence.all_required_passed:
            return False
    return True


def _ensure_and_apply_review_label(
    client: GitHubApiClient,
    issue_number: int,
    policy: ReviewPolicy,
) -> bool:
    lp = policy.label_policy
    try:
        client.request_json("GET", f"repos/{policy.repository}/labels/{lp.review_label}")
    except GitHubApiError as exc:
        if exc.status_code == 404 and lp.auto_create_label:
            client.request_json(
                "POST",
                f"repos/{policy.repository}/labels",
                {
                    "name": lp.review_label,
                    "color": lp.label_color,
                    "description": lp.label_description,
                },
            )
        else:
            raise
    client.request_json(
        "POST",
        f"repos/{policy.repository}/issues/{issue_number}/labels",
        {"labels": [lp.review_label]},
    )
    return True


def _post_comment_with_reconcile(
    client: GitHubApiClient,
    packet: ImmutablePacket,
    body: str,
    policy: ReviewPolicy,
    marker_key: str | None,
) -> tuple[int | None, bool]:
    """Post comment and reconcile against live remote comments if the POST response timed out."""
    try:
        created, _ = client.request_json(
            "POST",
            f"repos/{policy.repository}/issues/{packet.issue_number}/comments",
            {"body": body},
        )
        return (int(created["id"]) if isinstance(created, dict) and created.get("id") else None), False
    except GitHubApiError:
        if not marker_key:
            raise
        live_comments, _, _ = client.paginate_get(
            f"repos/{policy.repository}/issues/{packet.issue_number}/comments?per_page=100",
            max_pages=20,
        )
        for c in live_comments:
            if is_genuine_publisher_comment(c, policy) and extract_review_marker_key(str(c.get("body") or "")) == marker_key:
                return int(c.get("id") or 0), True
        raise


def publish_review(
    client: GitHubApiClient,
    packet: ImmutablePacket,
    evidence: TestEvidenceBundle | None,
    model_result: ModelReviewResult | None,
    policy: ReviewPolicy,
    run_url: str,
) -> PublishOutcome:
    """Enforce deterministic guardrails, freshness, label application, and comment publication."""
    if not packet.authorized_for_paid_review:
        if packet.external_notice_already_posted:
            return PublishOutcome(
                action="skipped_external_duplicate",
                verdict="external_pending",
                closed=False,
                label_applied=False,
                comment_id=None,
                review_key=packet.review_key,
                reason="Static external-contributor notice already posted",
            )
        notice = render_external_contributor_notice(policy)
        comment_id, reconciled = _post_comment_with_reconcile(client, packet, notice, policy, None)
        return PublishOutcome(
            action="reconciled" if reconciled else "published",
            verdict="external_pending",
            closed=False,
            label_applied=False,
            comment_id=comment_id,
            review_key=packet.review_key,
            reason="Posted purely static external contributor notice",
        )

    if packet.already_published:
        return PublishOutcome(
            action="skipped_duplicate",
            verdict="deduplicated",
            closed=False,
            label_applied=False,
            comment_id=None,
            review_key=packet.review_key,
            reason="Verified publisher report already exists for this review_key",
        )

    fresh, drift_reason = check_freshness(client, packet, policy)
    if not fresh:
        body = render_verified_report(
            packet=packet,
            evidence=evidence,
            sanitized=None,
            final_verdict="stale",
            policy=policy,
            run_url=run_url,
            status_note=drift_reason or "Snapshot drifted prior to publication",
        )
        comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
        labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
        return PublishOutcome(
            action="reconciled" if reconciled else "published",
            verdict="stale",
            closed=False,
            label_applied=labeled,
            comment_id=comment_id,
            review_key=packet.review_key,
            reason=drift_reason or "Input snapshot drifted",
        )

    if packet.candidate.status == "needs_clarification":
        body = render_verified_report(
            packet=packet,
            evidence=evidence,
            sanitized=None,
            final_verdict="needs_clarification",
            policy=policy,
            run_url=run_url,
            status_note=packet.candidate.clarification_reason or "Candidate commits are ambiguous or missing",
        )
        comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
        labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
        return PublishOutcome(
            action="reconciled" if reconciled else "published",
            verdict="needs_clarification",
            closed=False,
            label_applied=labeled,
            comment_id=comment_id,
            review_key=packet.review_key,
            reason=packet.candidate.clarification_reason or "Needs clarification",
        )

    if model_result is None or model_result.status != "ok" or model_result.model_output is None:
        non_pass_verdict = (
            "budget_exhausted"
            if model_result and model_result.status == "budget_exhausted"
            else ("rejected_output" if model_result and model_result.status == "malformed_output" else "unavailable")
        )
        if non_pass_verdict == "rejected_output":
            body = render_rejected_output_alert(packet, policy, run_url, "invalid_model_json")
        else:
            body = render_verified_report(
                packet=packet,
                evidence=evidence,
                sanitized=None,
                final_verdict=non_pass_verdict,
                policy=policy,
                run_url=run_url,
                status_note=(model_result.error if model_result else None) or "Model review unavailable",
            )
        comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
        labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
        return PublishOutcome(
            action="reconciled" if reconciled else "published",
            verdict=non_pass_verdict,
            closed=False,
            label_applied=labeled,
            comment_id=comment_id,
            review_key=packet.review_key,
            reason=(model_result.error if model_result else "Model unavailable") or non_pass_verdict,
        )

    raw_out = model_result.model_output
    if raw_out["verdict"] == "out_of_scope":
        if packet.artifact_flags.has_any_repo_artifact:
            body = render_rejected_output_alert(packet, policy, run_url, "out_of_scope_with_repo_artifacts")
            comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
            labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
            return PublishOutcome(
                action="reconciled" if reconciled else "published",
                verdict="rejected_output",
                closed=False,
                label_applied=labeled,
                comment_id=comment_id,
                review_key=packet.review_key,
                reason="Downgraded out_of_scope to rejected_output because repository artifacts exist",
            )
        print(
            json.dumps(
                {
                    "event": "out_of_scope_silent_skip",
                    "repository": packet.repository,
                    "issue_number": packet.issue_number,
                    "review_key": packet.review_key,
                    "reason": str(raw_out.get("out_of_scope_reason") or "off-topic"),
                }
            )
        )
        return PublishOutcome(
            action="silent_skip_out_of_scope",
            verdict="out_of_scope",
            closed=False,
            label_applied=False,
            comment_id=None,
            review_key=packet.review_key,
            reason="Pure off-topic/injection without repository artifacts silently skipped on GitHub",
        )

    try:
        sanitized = validate_and_sanitize_model_output(raw_out, packet, policy)
    except OutputGuardrailError as exc:
        body = render_rejected_output_alert(packet, policy, run_url, type(exc).__name__)
        comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
        labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
        return PublishOutcome(
            action="reconciled" if reconciled else "published",
            verdict="rejected_output",
            closed=False,
            label_applied=labeled,
            comment_id=comment_id,
            review_key=packet.review_key,
            reason=str(exc),
        )

    final_verdict = sanitized["verdict"]
    status_note = "Review published under deterministic policy."

    if sanitized["duplicate_status"] == "duplicate_found" or final_verdict == "duplicate_found":
        if not sanitized["verified_duplicates"]:
            body = render_rejected_output_alert(packet, policy, run_url, "missing_verified_canonical_duplicate")
            comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
            labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)
            return PublishOutcome(
                action="reconciled" if reconciled else "published",
                verdict="rejected_output",
                closed=False,
                label_applied=labeled,
                comment_id=comment_id,
                review_key=packet.review_key,
                reason="Duplicate verdict lacked verified canonical Issue URL",
            )
        final_verdict = "duplicate_found"
        status_note = "Duplicate reported by comment only; Issue kept open for human confirmation."

    if final_verdict == "pass":
        if packet.criteria.error:
            final_verdict = "changes_requested"
            status_note = f"Acceptance criteria invalid ({packet.criteria.error}); downgraded from pass."
        else:
            blocking_findings = [
                f for f in sanitized["findings"] if f["status"] in ("remaining", "new")
            ]
            unverified_findings = [
                f for f in sanitized["findings"] if f["status"] == "unverified"
            ]
            declared_acs = [c.criterion_id.upper() for c in packet.criteria.criteria]
            fixed_acs = {
                f["id"].upper() for f in sanitized["findings"] if f["status"] == "fixed"
            }
            missing_acs = [ac for ac in declared_acs if ac not in fixed_acs]
            if blocking_findings or sanitized["remediations"]:
                final_verdict = "changes_requested"
                status_note = (
                    "Model verdict 'pass' contradicted by unresolved findings or remediations; "
                    "downgraded to changes_requested."
                )
            elif packet.test_plan.status == "valid" and packet.test_plan.tests and (
                evidence is None or not evidence.executed or not evidence.all_required_passed
            ):
                final_verdict = "changes_requested" if (evidence and evidence.executed) else "incomplete"
                status_note = "Required authorized tests did not execute and pass; downgraded from pass."
            elif unverified_findings or missing_acs:
                final_verdict = "incomplete"
                status_note = (
                    "Model verdict 'pass' had unverified findings or missing acceptance criteria evidence; "
                    "downgraded to incomplete."
                )
            elif packet.approvals.status != "verified":
                status_note = f"Acceptance criteria approval status is '{packet.approvals.status}'."

    should_close = should_auto_close_completed(packet, evidence, final_verdict, fresh, policy)
    body = render_verified_report(
        packet=packet,
        evidence=evidence,
        sanitized=sanitized,
        final_verdict=final_verdict,
        policy=policy,
        run_url=run_url,
        status_note=status_note,
    )
    comment_id, reconciled = _post_comment_with_reconcile(client, packet, body, policy, packet.review_key)
    labeled = _ensure_and_apply_review_label(client, packet.issue_number, policy)

    closed = False
    if should_close:
        client.request_json(
            "PATCH",
            f"repos/{policy.repository}/issues/{packet.issue_number}",
            {"state": "closed", "state_reason": "completed"},
        )
        closed = True

    return PublishOutcome(
        action="reconciled" if reconciled else "published",
        verdict=final_verdict,
        closed=closed,
        label_applied=labeled,
        comment_id=comment_id,
        review_key=packet.review_key,
        reason=status_note,
    )
