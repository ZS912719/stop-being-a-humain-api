"""Shared structured feedback contract; records remain in schema-v1 aggregates."""

from .errors import KnowledgeError

ISSUE_FIELDS = ("issue_id", "location", "problem", "impact", "suggested_fix", "evidence_refs")
ISSUE_SCHEMA = {"type": "object", "properties": {
    **{key: {"type": "string", "minLength": 1} for key in ISSUE_FIELDS if key != "evidence_refs"},
    "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True}},
    "required": list(ISSUE_FIELDS), "additionalProperties": False}


def validate_feedback(value):
    for key in ("feedback_id", "proposal_id", "candidate_commit", "approval_digest"):
        if not isinstance(value[key], str) or not value[key].strip():
            raise KnowledgeError(f"Nonempty {key} required")
    if value["recommendation"] not in ("accept", "request_changes", "blocked"):
        raise KnowledgeError("Unsupported feedback recommendation")
    if not isinstance(value["limitations"], list) or any(not isinstance(item, str) for item in value["limitations"]):
        raise KnowledgeError("Limitations must be strings")
    if value["supersedes"] is not None and (not isinstance(value["supersedes"], str) or not value["supersedes"].strip()):
        raise KnowledgeError("Supersedes must name a feedback record")
    if not isinstance(value["issues"], list):
        raise KnowledgeError("Issues must be an array")
    seen = set()
    for issue in value["issues"]:
        if not isinstance(issue, dict) or set(issue) != set(ISSUE_FIELDS):
            raise KnowledgeError("Issue requires exactly the documented fields")
        if any(not isinstance(issue[key], str) or not issue[key].strip() for key in ISSUE_FIELDS[:-1]):
            raise KnowledgeError("Issue text and stable ID must be nonempty strings")
        refs = issue["evidence_refs"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) or not ref.strip() for ref in refs) or len(set(refs)) != len(refs):
            raise KnowledgeError("Evidence references must be unique evidence IDs")
        if issue["issue_id"] in seen:
            raise KnowledgeError("Duplicate stable issue ID")
        seen.add(issue["issue_id"])
    if value["recommendation"] == "request_changes" and not value["issues"]:
        raise KnowledgeError("Request changes requires actionable issues")
