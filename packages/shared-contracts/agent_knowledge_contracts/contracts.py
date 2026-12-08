"""Versioned 1.0 handoff contracts and strict boundary validators."""

from datetime import datetime
import re

from .errors import ContractValidationError

CONTRACT_VERSION = "1.0"
CLIENT_KINDS = frozenset({"deepseek", "antigravity", "codex", "claude", "opencode"})
WRITE_MODES = frozenset({"read_only", "scoped_write"})
EXECUTION_STATUSES = frozenset({"completed", "failed", "canceled", "uncertain_execution"})
SYNC_SOURCE_KINDS = frozenset({"execution_receipt", "progress_intent"})
SYNC_STATUSES = frozenset(
    {
        "pending_sync",
        "unavailable_offline",
        "reconciling",
        "confirmed_remote",
        "ambiguous_remote",
        "conflict_stale_revision",
        "auth_or_permission_denied",
    }
)
INTENDED_STATES = frozenset({"todo", "in_progress", "blocked", "in_review", "done"})
IN_FLIGHT_INTENDED_STATES = frozenset({"todo", "in_progress", "blocked"})
KNOWLEDGE_AVAILABILITY = frozenset(
    {"resolved", "branch_missing", "access_denied", "unavailable_offline", "stale_reference"}
)
KNOWLEDGE_OPERATIONS = frozenset({"add", "update", "delete"})
RECONCILIATION_DECISIONS = frozenset({"confirmed_failed", "confirmed_abandoned", "superseded_by_human"})

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_FORBIDDEN_KNOWLEDGE_SUFFIXES = (".sqlite", ".sqlite3", ".db", "-wal", "-shm", ".env")
_SECRET_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._~+/-]{8,})",
    re.I,
)
_LOCAL_PATH_RE = re.compile(r"(?:[A-Za-z]:[/\\]|^/|\\\\|/Users/|/home/|\\Users\\)")


def _require_mapping(value, label):
    if not isinstance(value, dict):
        raise ContractValidationError(f"{label} must be an object")
    return value


def _require_nonempty_str(value, label, max_length=None):
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{label} must be a non-empty string")
    if max_length is not None and len(value) > max_length:
        raise ContractValidationError(f"{label} exceeds max length {max_length}")
    return value


def _require_bool(value, label):
    if type(value) is not bool:
        raise ContractValidationError(f"{label} must be a boolean")
    return value


def _require_positive_int(value, label):
    if type(value) is not int or value <= 0:
        raise ContractValidationError(f"{label} must be a positive integer")
    return value


def _require_nonnegative_int(value, label):
    if type(value) is not int or value < 0:
        raise ContractValidationError(f"{label} must be a non-negative integer")
    return value


def _require_iso_timestamp(value, label):
    text = _require_nonempty_str(value, label)
    if not (text.endswith("Z") or text.endswith("+00:00")):
        raise ContractValidationError(f"{label} must be an ISO-8601 UTC timestamp")
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ContractValidationError(f"{label} is not a valid ISO-8601 timestamp") from error
    return text


def _reject_paths_and_secrets(value, label):
    if _SECRET_RE.search(value):
        raise ContractValidationError(f"{label} must not embed credentials or tokens")
    if _LOCAL_PATH_RE.search(value):
        raise ContractValidationError(f"{label} must not embed machine-specific filesystem paths")


def _require_safe_id(value, label):
    text = _require_nonempty_str(value, label)
    if not _ID_RE.fullmatch(text):
        raise ContractValidationError(f"{label} must be a safe opaque identifier")
    _reject_paths_and_secrets(text, label)
    return text


def _require_sha256_prefixed(value, label):
    text = _require_nonempty_str(value, label)
    if not _SHA256_RE.fullmatch(text):
        raise ContractValidationError(f"{label} must match sha256:<64 hex chars>")
    return text


def normalize_relative_path(path, allow_glob=False):
    """Validate and normalize a workspace-relative POSIX path without traversal."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ContractValidationError("Relative path must be a non-empty string without NUL bytes")
    if _LOCAL_PATH_RE.search(path) or path.startswith(("/", "\\")):
        raise ContractValidationError("Path must be relative, not absolute")
    normalized = path.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        raise ContractValidationError("Path must not be empty or contain '..' traversal")
    if not allow_glob and any(char in normalized for char in ("*", "?", "[")):
        raise ContractValidationError("Wildcard glob characters are not permitted here")
    return "/".join(parts)


def _validate_executor(value):
    executor = _require_mapping(value, "executor")
    _require_safe_id(executor.get("worker_id"), "executor.worker_id")
    _require_safe_id(executor.get("device_id"), "executor.device_id")
    return executor


def _validate_artifacts(value, label="artifacts"):
    if not isinstance(value, list):
        raise ContractValidationError(f"{label} must be an array")
    for index, item in enumerate(value):
        entry = _require_mapping(item, f"{label}[{index}]")
        _require_nonempty_str(entry.get("kind"), f"{label}[{index}].kind")
        ref = _require_nonempty_str(entry.get("ref"), f"{label}[{index}].ref")
        _reject_paths_and_secrets(ref, f"{label}[{index}].ref")
        _require_sha256_prefixed(entry.get("sha256"), f"{label}[{index}].sha256")
        _require_nonnegative_int(entry.get("byte_length"), f"{label}[{index}].byte_length")
    return value


def _validate_knowledge_documents(docs, label="documents"):
    if not isinstance(docs, list):
        raise ContractValidationError(f"{label} must be an array")
    for index, doc in enumerate(docs):
        entry = _require_mapping(doc, f"{label}[{index}]")
        normalize_relative_path(entry.get("path"))
        _require_sha256_prefixed(entry.get("sha256"), f"{label}[{index}].sha256")
        _require_nonnegative_int(entry.get("byte_length"), f"{label}[{index}].byte_length")
    return docs


def validate_knowledge_reference(payload):
    """Validate a version 1.0 knowledge-reference contract."""
    data = _require_mapping(payload, "knowledge-reference")
    if data.get("contract_type") != "knowledge-reference":
        raise ContractValidationError("contract_type must be 'knowledge-reference'")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise ContractValidationError("contract_version must be '1.0'")
    repo = _require_nonempty_str(data.get("repository"), "repository")
    if not _REPO_RE.fullmatch(repo):
        raise ContractValidationError("repository must match owner/name")
    branch = _require_nonempty_str(data.get("knowledge_branch"), "knowledge_branch")
    _reject_paths_and_secrets(branch, "knowledge_branch")
    if data.get("retrieval_mode") != "github_api_process_free":
        raise ContractValidationError("retrieval_mode must be 'github_api_process_free'")
    status = data.get("availability_status")
    if status not in KNOWLEDGE_AVAILABILITY:
        raise ContractValidationError("Invalid knowledge availability_status")

    commit = data.get("knowledge_commit")
    index_path = data.get("context_index_path")
    docs = data.get("documents")
    diag = data.get("diagnostic_code")

    if status == "resolved":
        commit_str = _require_nonempty_str(commit, "knowledge_commit")
        if not _COMMIT_SHA_RE.fullmatch(commit_str):
            raise ContractValidationError("knowledge_commit must be a 40-char lowercase Git SHA")
        normalize_relative_path(index_path)
        _validate_knowledge_documents(docs)
        if diag is not None:
            raise ContractValidationError("diagnostic_code must be null when availability_status is 'resolved'")
    elif status in {"branch_missing", "access_denied", "unavailable_offline"}:
        if commit is not None:
            raise ContractValidationError(f"knowledge_commit must be null when availability_status is '{status}'")
        if index_path is not None:
            raise ContractValidationError(f"context_index_path must be null when availability_status is '{status}'")
        if docs is not None:
            raise ContractValidationError(f"documents must be null when availability_status is '{status}'")
        _require_safe_id(diag, "diagnostic_code")
    else:  # stale_reference
        commit_str = _require_nonempty_str(commit, "knowledge_commit")
        if not _COMMIT_SHA_RE.fullmatch(commit_str):
            raise ContractValidationError("knowledge_commit must be a 40-char lowercase Git SHA")
        if index_path is not None:
            normalize_relative_path(index_path)
        if docs is not None:
            _validate_knowledge_documents(docs)
        _require_safe_id(diag, "diagnostic_code")

    linked = data.get("linked_task")
    if linked is not None:
        linked_obj = _require_mapping(linked, "linked_task")
        if linked_obj.get("issue_number") is not None:
            _require_positive_int(linked_obj["issue_number"], "linked_task.issue_number")
        if linked_obj.get("pr_number") is not None:
            _require_positive_int(linked_obj["pr_number"], "linked_task.pr_number")
        if linked_obj.get("source_commit") is not None and not _COMMIT_SHA_RE.fullmatch(str(linked_obj["source_commit"])):
            raise ContractValidationError("linked_task.source_commit must be a 40-char lowercase Git SHA")
    return data


def validate_knowledge_proposal(payload):
    """Validate a version 1.0 knowledge-proposal contract for human-gated branch updates."""
    data = _require_mapping(payload, "knowledge-proposal")
    if data.get("contract_type") != "knowledge-proposal":
        raise ContractValidationError("contract_type must be 'knowledge-proposal'")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise ContractValidationError("contract_version must be '1.0'")
    _require_safe_id(data.get("proposal_id"), "proposal_id")
    repo = _require_nonempty_str(data.get("repository"), "repository")
    if not _REPO_RE.fullmatch(repo):
        raise ContractValidationError("repository must match owner/name")
    branch = _require_nonempty_str(data.get("knowledge_branch"), "knowledge_branch")
    _reject_paths_and_secrets(branch, "knowledge_branch")
    if any(ch.isspace() for ch in branch) or ".." in branch:
        raise ContractValidationError("knowledge_branch must not contain whitespace or '..'")

    initial = data.get("initial_branch_proposal", False)
    _require_bool(initial, "initial_branch_proposal")
    base_commit = data.get("base_knowledge_commit")
    if base_commit is None:
        if not initial:
            raise ContractValidationError("base_knowledge_commit is required unless initial_branch_proposal=True")
    else:
        commit_str = _require_nonempty_str(base_commit, "base_knowledge_commit")
        if not _COMMIT_SHA_RE.fullmatch(commit_str):
            raise ContractValidationError("base_knowledge_commit must be a 40-char lowercase Git SHA")

    linked = _require_mapping(data.get("linked_task"), "linked_task")
    _require_positive_int(linked.get("issue_number"), "linked_task.issue_number")
    if linked.get("pr_number") is not None:
        _require_positive_int(linked["pr_number"], "linked_task.pr_number")
    src_commit = _require_nonempty_str(linked.get("source_commit"), "linked_task.source_commit")
    if not _COMMIT_SHA_RE.fullmatch(src_commit):
        raise ContractValidationError("linked_task.source_commit must be a 40-char lowercase Git SHA")

    _validate_executor(data.get("proposer"))

    docs = data.get("documents")
    if not isinstance(docs, list) or not docs:
        raise ContractValidationError("documents must be a non-empty array")
    for index, doc in enumerate(docs):
        entry = _require_mapping(doc, f"documents[{index}]")
        rel = normalize_relative_path(entry.get("path"))
        parts = rel.split("/")
        if parts[0] in {".local", ".git"} or any(rel.lower().endswith(suffix) for suffix in _FORBIDDEN_KNOWLEDGE_SUFFIXES):
            raise ContractValidationError(f"documents[{index}].path targets forbidden private/runtime file '{rel}'")
        op = entry.get("operation")
        if op not in KNOWLEDGE_OPERATIONS:
            raise ContractValidationError(f"documents[{index}].operation must be add, update, or delete")
        _require_sha256_prefixed(entry.get("sha256"), f"documents[{index}].sha256")
        _require_nonnegative_int(entry.get("byte_length"), f"documents[{index}].byte_length")

    evidence_refs = data.get("evidence_refs")
    if not isinstance(evidence_refs, list) or not evidence_refs:
        raise ContractValidationError("evidence_refs must be a non-empty array")
    for index, item in enumerate(evidence_refs):
        text = _require_nonempty_str(item, f"evidence_refs[{index}]", max_length=500)
        _reject_paths_and_secrets(text, f"evidence_refs[{index}]")

    summary = _require_nonempty_str(data.get("summary"), "summary", max_length=4000)
    _reject_paths_and_secrets(summary, "summary")
    requires_approval = _require_bool(data.get("requires_human_approval"), "requires_human_approval")
    if not requires_approval:
        raise ContractValidationError("knowledge-proposal requires requires_human_approval=True")
    _require_iso_timestamp(data.get("created_at"), "created_at")
    return data


def validate_execution_request(payload):
    """Validate a version 1.0 execution-request contract."""
    data = _require_mapping(payload, "execution-request")
    if data.get("contract_type") != "execution-request":
        raise ContractValidationError("contract_type must be 'execution-request'")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise ContractValidationError("contract_version must be '1.0'")
    _require_safe_id(data.get("request_id"), "request_id")

    task_ref = _require_mapping(data.get("task_ref"), "task_ref")
    repo = _require_nonempty_str(task_ref.get("repository"), "task_ref.repository")
    if not _REPO_RE.fullmatch(repo):
        raise ContractValidationError("task_ref.repository must match owner/name")
    _require_positive_int(task_ref.get("issue_number"), "task_ref.issue_number")
    _require_iso_timestamp(task_ref.get("issue_updated_at"), "task_ref.issue_updated_at")
    _require_sha256_prefixed(task_ref.get("task_digest"), "task_ref.task_digest")

    user = _require_nonempty_str(data.get("accountable_github_user"), "accountable_github_user")
    _reject_paths_and_secrets(user, "accountable_github_user")
    _validate_executor(data.get("executor"))

    wb = _require_mapping(data.get("workspace_boundary"), "workspace_boundary")
    scope = _require_nonempty_str(wb.get("workspace_scope"), "workspace_boundary.workspace_scope")
    _reject_paths_and_secrets(scope, "workspace_boundary.workspace_scope")
    base_commit = _require_nonempty_str(wb.get("base_commit"), "workspace_boundary.base_commit")
    if not _COMMIT_SHA_RE.fullmatch(base_commit):
        raise ContractValidationError("workspace_boundary.base_commit must be a 40-char lowercase Git SHA")
    write_mode = wb.get("write_mode")
    if write_mode not in WRITE_MODES:
        raise ContractValidationError("workspace_boundary.write_mode must be 'read_only' or 'scoped_write'")
    allowed_paths = wb.get("allowed_paths")
    if not isinstance(allowed_paths, list):
        raise ContractValidationError("workspace_boundary.allowed_paths must be an array")
    for item in allowed_paths:
        normalize_relative_path(item)
    if write_mode == "scoped_write" and not allowed_paths:
        raise ContractValidationError("scoped_write requires at least one relative path in allowed_paths")

    pb = _require_mapping(data.get("permission_boundary"), "permission_boundary")
    _require_nonempty_str(pb.get("role"), "permission_boundary.role")
    if pb.get("client_kind") not in CLIENT_KINDS:
        raise ContractValidationError("permission_boundary.client_kind is unsupported")
    _require_nonempty_str(pb.get("approval_mode"), "permission_boundary.approval_mode")
    _require_bool(pb.get("network_required_for_local_run"), "permission_boundary.network_required_for_local_run")

    if data.get("knowledge_ref") is not None:
        validate_knowledge_reference(data["knowledge_ref"])
    _require_iso_timestamp(data.get("authorized_at"), "authorized_at")
    return data


def validate_execution_receipt(payload):
    """Validate a version 1.0 execution-receipt contract and safety invariants."""
    data = _require_mapping(payload, "execution-receipt")
    if data.get("contract_type") != "execution-receipt":
        raise ContractValidationError("contract_type must be 'execution-receipt'")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise ContractValidationError("contract_version must be '1.0'")
    _require_safe_id(data.get("receipt_id"), "receipt_id")
    _require_safe_id(data.get("request_id"), "request_id")

    task_ref = _require_mapping(data.get("task_ref"), "task_ref")
    repo = _require_nonempty_str(task_ref.get("repository"), "task_ref.repository")
    if not _REPO_RE.fullmatch(repo):
        raise ContractValidationError("task_ref.repository must match owner/name")
    _require_positive_int(task_ref.get("issue_number"), "task_ref.issue_number")
    _require_sha256_prefixed(task_ref.get("task_digest"), "task_ref.task_digest")

    _validate_executor(data.get("executor"))

    status = data.get("status")
    if status not in EXECUTION_STATUSES:
        raise ContractValidationError("Invalid execution-receipt status")
    requires_human = _require_bool(data.get("requires_human_reconciliation"), "requires_human_reconciliation")
    replay_permitted = _require_bool(data.get("replay_permitted"), "replay_permitted")
    if status == "uncertain_execution":
        if not requires_human:
            raise ContractValidationError("uncertain_execution requires requires_human_reconciliation=True")
        if replay_permitted:
            raise ContractValidationError("uncertain_execution requires replay_permitted=False")
    if status == "completed" and replay_permitted:
        raise ContractValidationError("completed receipts require replay_permitted=False")

    _validate_artifacts(data.get("artifacts"), "artifacts")
    if data.get("knowledge_ref_used") is not None:
        validate_knowledge_reference(data["knowledge_ref_used"])
    summary = _require_nonempty_str(data.get("summary"), "summary", max_length=4000)
    _reject_paths_and_secrets(summary, "summary")
    _require_iso_timestamp(data.get("finished_at"), "finished_at")
    return data


def validate_synchronization_receipt(payload):
    """Validate a version 1.0 synchronization-receipt contract."""
    data = _require_mapping(payload, "synchronization-receipt")
    if data.get("contract_type") != "synchronization-receipt":
        raise ContractValidationError("contract_type must be 'synchronization-receipt'")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise ContractValidationError("contract_version must be '1.0'")
    _require_safe_id(data.get("sync_id"), "sync_id")
    source_kind = data.get("source_kind")
    if source_kind not in SYNC_SOURCE_KINDS:
        raise ContractValidationError("source_kind must be 'execution_receipt' or 'progress_intent'")

    exec_receipt_id = data.get("execution_receipt_id")
    request_id = data.get("request_id")
    if source_kind == "execution_receipt":
        _require_safe_id(exec_receipt_id, "execution_receipt_id")
        if request_id is not None:
            _require_safe_id(request_id, "request_id")
    else:
        if exec_receipt_id is not None:
            raise ContractValidationError("execution_receipt_id must be null when source_kind is 'progress_intent'")
        _require_safe_id(request_id, "request_id")

    _require_safe_id(data.get("operation_id"), "operation_id")

    target = _require_mapping(data.get("intended_target"), "intended_target")
    repo = _require_nonempty_str(target.get("repository"), "intended_target.repository")
    if not _REPO_RE.fullmatch(repo):
        raise ContractValidationError("intended_target.repository must match owner/name")
    _require_nonempty_str(target.get("target_kind"), "intended_target.target_kind")
    _require_positive_int(target.get("target_number"), "intended_target.target_number")
    _require_sha256_prefixed(target.get("expected_task_digest"), "intended_target.expected_task_digest")
    cand_ref = target.get("expected_candidate_ref")
    if source_kind == "progress_intent":
        if cand_ref is not None:
            raise ContractValidationError(
                "intended_target.expected_candidate_ref must be null when source_kind is 'progress_intent'"
            )
    elif cand_ref is not None:
        cand_str = _require_nonempty_str(cand_ref, "intended_target.expected_candidate_ref")
        _reject_paths_and_secrets(cand_str, "intended_target.expected_candidate_ref")

    intended_state = data.get("intended_state")
    if intended_state not in INTENDED_STATES:
        raise ContractValidationError("Invalid intended_state")
    if source_kind == "progress_intent" and intended_state not in IN_FLIGHT_INTENDED_STATES:
        raise ContractValidationError(
            "progress_intent intended_state must be an in-flight state ('todo', 'in_progress', or 'blocked')"
        )
    _require_sha256_prefixed(data.get("payload_digest"), "payload_digest")
    sync_status = data.get("sync_status")
    if sync_status not in SYNC_STATUSES:
        raise ContractValidationError("Invalid sync_status")

    evidence = data.get("remote_evidence")
    if evidence is not None:
        ev = _require_mapping(evidence, "remote_evidence")
        _require_nonnegative_int(ev.get("observed_comment_id"), "remote_evidence.observed_comment_id")
        _require_iso_timestamp(ev.get("observed_updated_at"), "remote_evidence.observed_updated_at")
        matched = ev.get("matched_fields")
        if not isinstance(matched, list) or not all(isinstance(item, str) and item for item in matched):
            raise ContractValidationError("remote_evidence.matched_fields must be a list of strings")

    requires_human = _require_bool(data.get("requires_human_action"), "requires_human_action")
    if sync_status in {"ambiguous_remote", "conflict_stale_revision", "auth_or_permission_denied"} and not requires_human:
        raise ContractValidationError(f"sync_status '{sync_status}' requires requires_human_action=True")
    _require_iso_timestamp(data.get("last_checked_at"), "last_checked_at")
    return data
