"""Deterministic Issue body, acceptance criteria, test plan, and approval parser."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import yaml

from .identity import classify_actor
from .models import (
    AcceptanceCriterion,
    ApprovalProvenance,
    ArtifactFlags,
    ParsedCriteria,
    ParsedTestPlan,
    ReviewPolicy,
    ReviewRequestRef,
    TestSpec,
)

SECTION_HEADING_RE = re.compile(r"^#{2,3}\s+(.+?)\s*$", re.MULTILINE)
AC_START_RE = re.compile(
    r"^\s*(?:[-*+]\s*)?(?:\*\*)?(AC-\d+)(?:\*\*)?\s*[:\-](?:\*\*)?\s*(.*)$"
)
HEADING_RE = re.compile(r"^#{1,6}\s+")
YAML_BLOCK_RE = re.compile(r"```(?:ya?ml)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
FULL_SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")
PR_REF_RE = re.compile(
    r"(?:https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/|pull_request:\s*|PR\s*#)(\d+)\b",
    re.IGNORECASE,
)
HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")

REQUIRED_TEST_FIELDS = {
    "id",
    "acceptance_ids",
    "argv",
    "working_directory",
    "environment",
    "setup_steps",
    "timeout_seconds",
    "network",
    "secret_names",
    "paid_calls",
    "proves",
    "does_not_prove",
    "required",
}


def canonical_sha256(data: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over JSON-canonical data."""
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def parse_issue_sections(body: str | None) -> dict[str, str]:
    """Split an Issue body into normalized lowercase section headings -> content."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    matches = list(SECTION_HEADING_RE.finditer(text))
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        heading = match.group(1).strip().lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections[heading] = text[start:end].strip()
    return sections


def extract_acceptance_criteria(body: str | None) -> ParsedCriteria:
    """Extract canonical multiline AC-* items, reject duplicate IDs, and compute criteria_digest."""
    sections = parse_issue_sections(body)
    if "acceptance criteria" in sections:
        search_text = sections["acceptance criteria"]
    else:
        search_text = (body or "").replace("\r\n", "\n").replace("\r", "\n")

    blocks: list[tuple[str, list[str]]] = []
    current_id: str | None = None
    current_lines: list[str] = []

    for raw_line in search_text.split("\n"):
        match = AC_START_RE.match(raw_line)
        if match:
            if current_id is not None:
                blocks.append((current_id, current_lines))
            current_id = match.group(1).strip().upper()
            first_part = " ".join(match.group(2).split())
            current_lines = [first_part] if first_part else []
            continue

        if current_id is not None:
            if HEADING_RE.match(raw_line.lstrip()):
                blocks.append((current_id, current_lines))
                current_id = None
                current_lines = []
                continue
            norm_line = " ".join(raw_line.split())
            if norm_line:
                current_lines.append(norm_line)

    if current_id is not None:
        blocks.append((current_id, current_lines))

    entries: list[tuple[str, str]] = []
    seen: dict[str, str] = {}
    duplicate_ids: set[str] = set()
    for ac_id, block_lines in blocks:
        ac_text = "\n".join(block_lines)
        entries.append((ac_id, ac_text))
        if ac_id in seen:
            duplicate_ids.add(ac_id)
        else:
            seen[ac_id] = ac_text

    error: str | None = None
    if duplicate_ids:
        sorted_dups = sorted(duplicate_ids, key=lambda item: int(item.split("-")[1]))
        error = f"Duplicate acceptance criterion IDs: {', '.join(sorted_dups)}"

    criteria = [
        AcceptanceCriterion(criterion_id=k, text=v)
        for k, v in sorted(seen.items(), key=lambda item: int(item[0].split("-")[1]))
    ]
    if error is not None:
        digest = canonical_sha256(
            {
                "error": error,
                "entries": [{"id": cid, "text": txt} for cid, txt in entries],
            }
        )
    else:
        digest = canonical_sha256(
            [{"id": c.criterion_id, "text": c.text} for c in criteria]
        )
    return ParsedCriteria(criteria=criteria, criteria_digest=digest, error=error)


def _extract_yaml_payload(section_text: str) -> Any:
    block_match = YAML_BLOCK_RE.search(section_text)
    raw_yaml = block_match.group(1) if block_match else section_text
    return yaml.safe_load(raw_yaml)


def extract_test_plan(body: str | None) -> ParsedTestPlan:
    """Parse and validate the Issue's Authorized test plan YAML section."""
    sections = parse_issue_sections(body)
    section_text = sections.get("authorized test plan")
    if not section_text:
        return ParsedTestPlan(status="missing", tests=[], digest=None, error="No Authorized test plan section")

    try:
        loaded = _extract_yaml_payload(section_text)
    except yaml.YAMLError as exc:
        return ParsedTestPlan(status="malformed", tests=[], digest=None, error=f"YAML parse error: {exc}")

    if not isinstance(loaded, dict):
        return ParsedTestPlan(status="malformed", tests=[], digest=None, error="Test plan must be a YAML mapping")

    if loaded.get("schema_version") != 1:
        return ParsedTestPlan(
            status="malformed",
            tests=[],
            digest=None,
            error=f"Unsupported test plan schema_version: {loaded.get('schema_version')!r}",
        )

    raw_tests = loaded.get("tests")
    if not isinstance(raw_tests, list):
        return ParsedTestPlan(status="malformed", tests=[], digest=None, error="Test plan 'tests' must be a list")

    canonical_payload = {"schema_version": 1, "tests": raw_tests}
    digest = canonical_sha256(canonical_payload)

    if len(raw_tests) == 0:
        return ParsedTestPlan(status="empty_explicit", tests=[], digest=digest)

    specs: list[TestSpec] = []
    for idx, entry in enumerate(raw_tests):
        if not isinstance(entry, dict):
            return ParsedTestPlan(status="malformed", tests=[], digest=None, error=f"Test entry {idx} is not a mapping")
        missing = sorted(REQUIRED_TEST_FIELDS - set(entry.keys()))
        if missing:
            return ParsedTestPlan(
                status="malformed",
                tests=[],
                digest=None,
                error=f"Test entry {idx} missing required fields: {', '.join(missing)}",
            )
        argv = entry.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
            return ParsedTestPlan(status="malformed", tests=[], digest=None, error=f"Test entry {idx} invalid argv")
        acc_ids = entry.get("acceptance_ids")
        if not isinstance(acc_ids, list) or not all(isinstance(x, str) for x in acc_ids):
            return ParsedTestPlan(
                status="malformed", tests=[], digest=None, error=f"Test entry {idx} invalid acceptance_ids"
            )
        setup_steps = entry.get("setup_steps")
        secret_names = entry.get("secret_names")
        if not isinstance(setup_steps, list) or not isinstance(secret_names, list):
            return ParsedTestPlan(
                status="malformed", tests=[], digest=None, error=f"Test entry {idx} invalid setup_steps/secret_names"
            )
        try:
            timeout_s = int(entry["timeout_seconds"])
        except (TypeError, ValueError):
            return ParsedTestPlan(
                status="malformed", tests=[], digest=None, error=f"Test entry {idx} invalid timeout_seconds"
            )
        specs.append(
            TestSpec(
                test_id=str(entry["id"]).strip(),
                acceptance_ids=[str(x).strip().upper() for x in acc_ids],
                argv=[str(x) for x in argv],
                working_directory=str(entry["working_directory"]),
                environment=str(entry["environment"]),
                setup_steps=list(setup_steps),
                timeout_seconds=timeout_s,
                network=str(entry["network"]),
                secret_names=[str(x) for x in secret_names],
                paid_calls=bool(entry["paid_calls"]),
                proves=str(entry["proves"]),
                does_not_prove=str(entry["does_not_prove"]),
                required=bool(entry["required"]),
            )
        )

    return ParsedTestPlan(status="valid", tests=specs, digest=digest)


def _extract_digests_from_maintainer_comment(body: str) -> list[tuple[str | None, str | None]]:
    """Parse explicit digest approvals from a maintainer comment."""
    results: list[tuple[str | None, str | None]] = []
    for match in YAML_BLOCK_RE.finditer(body):
        try:
            loaded = yaml.safe_load(match.group(1))
        except yaml.YAMLError:
            continue
        if isinstance(loaded, dict):
            c_dig = loaded.get("criteria_digest")
            p_dig = loaded.get("test_plan_digest")
            if isinstance(c_dig, str) or isinstance(p_dig, str):
                results.append(
                    (
                        c_dig.strip().lower() if isinstance(c_dig, str) else None,
                        p_dig.strip().lower() if isinstance(p_dig, str) else None,
                    )
                )
    c_line = re.findall(r"(?im)^\s*criteria_digest\s*:\s*([0-9a-f]{64})\s*$", body)
    p_line = re.findall(r"(?im)^\s*test_plan_digest\s*:\s*([0-9a-f]{64})\s*$", body)
    if c_line or p_line:
        results.append(
            (
                c_line[-1].lower() if c_line else None,
                p_line[-1].lower() if p_line else None,
            )
        )
    return results


def verify_maintainer_approvals(
    comments: list[dict[str, Any]],
    criteria_digest: str,
    test_plan_digest: str | None,
    policy: ReviewPolicy,
    criteria_error: str | None = None,
) -> ApprovalProvenance:
    """Resolve verified maintainer approvals bound strictly to current criteria_digest and test_plan_digest."""
    criteria_approved = False
    criteria_approver: str | None = None
    criteria_comment_id: int | None = None
    prior_criteria_digest_seen = False

    plan_approved = False
    plan_approver: str | None = None
    plan_comment_id: int | None = None
    prior_plan_digest_seen = False

    for comment in comments:
        user = comment.get("user")
        app = comment.get("performed_via_github_app")
        if classify_actor(user, app, policy) != "authorized_maintainer":
            continue
        login = str(user.get("login") or "")
        comment_id = int(comment.get("id") or 0)
        body = str(comment.get("body") or "")
        for c_dig, p_dig in _extract_digests_from_maintainer_comment(body):
            if c_dig and HEX_64_RE.match(c_dig):
                if c_dig == criteria_digest:
                    criteria_approved = True
                    criteria_approver = login
                    criteria_comment_id = comment_id
                else:
                    prior_criteria_digest_seen = True
            if p_dig and HEX_64_RE.match(p_dig):
                if test_plan_digest and p_dig == test_plan_digest:
                    plan_approved = True
                    plan_approver = login
                    plan_comment_id = comment_id
                else:
                    prior_plan_digest_seen = True

    invalidation_reasons: list[str] = []
    if criteria_error:
        criteria_approved = False
        criteria_approver = None
        criteria_comment_id = None
        invalidation_reasons.append(criteria_error)
    elif not criteria_approved and prior_criteria_digest_seen:
        invalidation_reasons.append("criteria_digest changed since prior maintainer approval")
    if test_plan_digest and not plan_approved and prior_plan_digest_seen:
        invalidation_reasons.append("test_plan_digest changed since prior maintainer approval")

    if criteria_approved and (test_plan_digest is None or plan_approved):
        status = "verified"
    elif invalidation_reasons:
        status = "invalidated"
    else:
        status = "pending"

    return ApprovalProvenance(
        criteria_approved=criteria_approved,
        criteria_approver=criteria_approver,
        criteria_comment_id=criteria_comment_id,
        criteria_digest=criteria_digest,
        test_plan_approved=plan_approved,
        test_plan_approver=plan_approver,
        test_plan_comment_id=plan_comment_id,
        test_plan_digest=test_plan_digest,
        status=status,
        invalidation_reason="; ".join(invalidation_reasons) if invalidation_reasons else None,
    )


def extract_review_requests(
    body: str | None,
    comments: list[dict[str, Any]],
    policy: ReviewPolicy,
) -> list[ReviewRequestRef]:
    """Extract structured review requests and delivery revision references from authorized sources."""
    refs: list[ReviewRequestRef] = []

    def _scan_text(text: str, comment_id: int | None, author: str, source: str) -> None:
        for match in YAML_BLOCK_RE.finditer(text):
            try:
                loaded = yaml.safe_load(match.group(1))
            except yaml.YAMLError:
                continue
            if not isinstance(loaded, dict):
                continue
            if "head_sha" in loaded or "base_sha" in loaded or "pull_request" in loaded:
                pr_val = loaded.get("pull_request")
                pr_num = int(pr_val) if isinstance(pr_val, int) and pr_val > 0 else None
                base_sha = str(loaded["base_sha"]).strip().lower() if loaded.get("base_sha") else None
                head_sha = str(loaded["head_sha"]).strip().lower() if loaded.get("head_sha") else None
                addresses = [str(x) for x in loaded.get("addresses", [])] if isinstance(loaded.get("addresses"), list) else []
                refs.append(
                    ReviewRequestRef(
                        comment_id=comment_id,
                        author=author,
                        base_sha=base_sha,
                        head_sha=head_sha,
                        pull_request=pr_num,
                        addresses=addresses,
                        raw_source=source,
                    )
                )
                return
        # Fallback for plain delivery links or commit SHAs in delivery section / authorized comments
        shas = FULL_SHA_RE.findall(text)
        prs = [int(x) for x in PR_REF_RE.findall(text)]
        if shas or prs:
            refs.append(
                ReviewRequestRef(
                    comment_id=comment_id,
                    author=author,
                    base_sha=shas[0] if len(shas) >= 2 else None,
                    head_sha=shas[1] if len(shas) >= 2 else (shas[0] if len(shas) == 1 else None),
                    pull_request=prs[-1] if prs else None,
                    addresses=[],
                    raw_source=source,
                )
            )

    sections = parse_issue_sections(body)
    delivery_text = sections.get("delivery and revision references", "")
    if delivery_text and "not delivered yet" not in delivery_text.lower():
        _scan_text(delivery_text, None, "issue_body", "delivery_section")

    for comment in comments:
        user = comment.get("user")
        app = comment.get("performed_via_github_app")
        actor_kind = classify_actor(user, app, policy)
        if actor_kind not in ("authorized_maintainer", "authorized_actor", "authorized_implementation_bot"):
            continue
        _scan_text(
            str(comment.get("body") or ""),
            int(comment.get("id") or 0),
            str(user.get("login") or ""),
            "comment",
        )

    return refs


def compute_artifact_flags(
    body: str | None,
    parsed_criteria: ParsedCriteria,
    parsed_plan: ParsedTestPlan,
    review_requests: list[ReviewRequestRef],
) -> ArtifactFlags:
    """Deterministically detect repository artifacts to guard against out_of_scope abuse."""
    sections = parse_issue_sections(body)
    has_commits_or_prs = bool(review_requests)
    has_ac = len(parsed_criteria.criteria) > 0
    delivery_sec = sections.get("delivery and revision references", "").strip()
    has_delivery = bool(delivery_sec) and "not delivered yet" not in delivery_sec.lower()
    has_plan_or_delivery = parsed_plan.status in ("valid", "empty_explicit", "malformed") or has_delivery
    return ArtifactFlags(
        has_linked_commits_or_prs=has_commits_or_prs,
        has_structured_ac_criteria=has_ac,
        has_test_plan_or_delivery_refs=has_plan_or_delivery,
    )
