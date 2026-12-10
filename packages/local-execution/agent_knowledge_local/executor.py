"""Bounded local code-writing execution engine emitting v1 execution receipts."""

from datetime import datetime, timezone
import inspect
import os
from pathlib import Path
import re
import subprocess
import uuid

from agent_knowledge_contracts.contracts import (
    normalize_relative_path,
    validate_execution_request,
)
from agent_knowledge_contracts.digest import sha256_hex

from .adapters import client_kind, invocation, reject_session_switches
from .coordinator import client_environment, redact, run_process
from .errors import Conflict, Denied, KnowledgeError, ProcessNotStarted
from .receipts import ReceiptStore, safe_process_identity

APPROVED_MODES = frozenset({"explicit_operator_grant", "managed_schedule_grant"})
_GIT_METADATA_FILES = frozenset({"config", "config.worktree", "HEAD", "packed-refs", "commondir"})
_GIT_METADATA_DIRS = frozenset({"refs", "hooks", "info"})


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_client_for_execution(client, expected_kind):
    if not isinstance(client, dict) or not isinstance(client.get("args", []), list):
        raise KnowledgeError("Client configuration must be an object with an argv array")
    kind = client_kind(client)
    if kind != expected_kind:
        raise Denied(f"Client kind '{kind}' does not match permission_boundary.client_kind '{expected_kind}'")
    if not isinstance(client.get("command"), list) or not client["command"]:
        raise KnowledgeError("Client requires an explicit command argv")
    if not all(isinstance(arg, str) and arg for arg in client["command"] + client.get("args", [])):
        raise KnowledgeError("Client argv must contain nonempty strings")
    reject_session_switches(client)
    if Path(client["command"][0]).suffix.lower() in {".cmd", ".bat", ".ps1"}:
        raise KnowledgeError("Use the executable/Node entry point, not a shell launcher")
    if any(
        re.search(r"^--?(api[-_]?key|token|password|secret)(=|$)", arg, re.I)
        for arg in client["command"] + client.get("args", [])
    ):
        raise KnowledgeError("Credentials belong in client credential storage, never argv")
    environment = client.get("environment", {})
    if not isinstance(environment, dict) or any(
        not isinstance(k, str)
        or not isinstance(v, str)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v)
        for k, v in environment.items()
    ):
        raise KnowledgeError("Client environment maps variable names to source environment variable names")


def _snapshot_workspace(workspace_path):
    snapshot = {}
    for item in workspace_path.rglob("*"):
        if ".git" in item.parts:
            continue
        if item.is_file():
            rel = item.relative_to(workspace_path).as_posix()
            raw = item.read_bytes()
            snapshot[rel] = (sha256_hex(raw), len(raw))
    return snapshot


def _resolve_git_locations(workspace_path):
    dot_git = workspace_path / ".git"
    if not dot_git.exists():
        return None
    if dot_git.is_dir():
        resolved = dot_git.resolve()
        return {"dot_git_file": None, "gitdir": resolved, "commondir": resolved}
    if dot_git.is_file():
        text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if not text.lower().startswith("gitdir:"):
            return {"dot_git_file": dot_git, "gitdir": None, "commondir": None}
        raw_gitdir = text.split(":", 1)[1].strip()
        if not raw_gitdir:
            return {"dot_git_file": dot_git, "gitdir": None, "commondir": None}
        gitdir_candidate = Path(raw_gitdir)
        if not gitdir_candidate.is_absolute():
            gitdir_candidate = workspace_path / gitdir_candidate
        gitdir = gitdir_candidate.resolve()
        commondir = gitdir
        commondir_file = gitdir / "commondir"
        if commondir_file.is_file():
            raw_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw_common:
                common_candidate = Path(raw_common)
                if not common_candidate.is_absolute():
                    common_candidate = gitdir / common_candidate
                commondir = common_candidate.resolve()
        return {"dot_git_file": dot_git, "gitdir": gitdir, "commondir": commondir}
    return None


def _snapshot_git_dir(root_dir, prefix):
    snapshot = {}
    if root_dir is None or not root_dir.is_dir():
        return snapshot
    for name in sorted(_GIT_METADATA_FILES):
        item = root_dir / name
        if item.is_file():
            raw = item.read_bytes()
            snapshot[f"{prefix}/{name}"] = (sha256_hex(raw), len(raw))
    for subdir in sorted(_GIT_METADATA_DIRS):
        sub_path = root_dir / subdir
        if not sub_path.is_dir():
            continue
        for item in sub_path.rglob("*"):
            if item.is_file():
                rel = item.relative_to(sub_path).as_posix()
                raw = item.read_bytes()
                snapshot[f"{prefix}/{subdir}/{rel}"] = (sha256_hex(raw), len(raw))
    return snapshot


def _snapshot_staged_index(workspace_path):
    """Hash staged index entries while ignoring benign stat-cache refreshes from git status."""
    result = subprocess.run(
        ["git", "-C", str(workspace_path), "ls-files", "--stage", "-z"],
        capture_output=True,
        timeout=15,
    )
    if result.returncode != 0:
        return {}
    return {".git/index:staged-entries": (sha256_hex(result.stdout), len(result.stdout))}


def _snapshot_git_metadata(workspace_path):
    """Snapshot security-relevant Git metadata (including worktree gitdir/commondir) using safe relative refs."""
    locations = _resolve_git_locations(workspace_path)
    if locations is None:
        return {}
    snapshot = {}
    if locations["dot_git_file"] is not None:
        raw = locations["dot_git_file"].read_bytes()
        snapshot[".git"] = (sha256_hex(raw), len(raw))
    gitdir = locations["gitdir"]
    commondir = locations["commondir"]
    if gitdir is not None:
        if gitdir == commondir:
            snapshot.update(_snapshot_git_dir(gitdir, ".git"))
        else:
            snapshot.update(_snapshot_git_dir(gitdir, ".git/worktree"))
            snapshot.update(_snapshot_git_dir(commondir, ".git/common"))
    snapshot.update(_snapshot_staged_index(workspace_path))
    return snapshot


def _path_allowed(rel_path, allowed_paths):
    normalized = normalize_relative_path(rel_path)
    for raw_allowed in allowed_paths:
        allowed = normalize_relative_path(raw_allowed)
        if normalized == allowed or normalized.startswith(allowed + "/"):
            return True
    return False


def _sanitize_summary(text, workspace_path):
    cleaned = redact(str(text))
    cleaned = cleaned.replace(str(workspace_path), "<workspace>")
    cleaned = cleaned.replace(workspace_path.as_posix(), "<workspace>")
    cleaned = cleaned.strip() or "Local execution finished."
    return cleaned[:4000]


class LocalExecutor:
    """Execute one explicitly authorized local task without requiring GitHub connectivity."""

    def __init__(self, store, runner=run_process, handoff_dir=None):
        self.store = store
        self.receipts = ReceiptStore(store, handoff_dir=handoff_dir)
        self.runner = runner

    def execute(self, request, client, workspace, prompt, timeout=300, stopped=None):
        validated = validate_execution_request(request)
        pb = validated["permission_boundary"]
        wb = validated["workspace_boundary"]
        if pb["approval_mode"] not in APPROVED_MODES:
            raise Denied("Execution requires an explicit operator or managed-schedule approval grant")
        _validate_client_for_execution(client, pb["client_kind"])

        self.receipts.materialize_unfinished_attempts()

        task_ref = validated["task_ref"]
        request_id = validated["request_id"]
        unresolved = self.receipts.unresolved_uncertain_for(
            request_id, task_ref["repository"], task_ref["issue_number"]
        )
        if unresolved:
            raise Conflict(
                f"Task has unresolved execution receipt '{unresolved[0]['receipt_id']}' "
                "requiring human reconciliation; automatic replay is forbidden"
            )
        active = self.receipts.active_attempts_for(
            request_id, task_ref["repository"], task_ref["issue_number"]
        )
        if active:
            raise Conflict(
                f"Task already has an active execution attempt '{active[0]['id']}'; "
                "concurrent execution is forbidden"
            )
        if self.receipts.has_receipt_for_request(request_id):
            raise Conflict(f"Execution request '{request_id}' already has an execution receipt; replay is forbidden")

        workspace_path = Path(workspace).resolve()
        if not workspace_path.is_dir():
            raise KnowledgeError("Authorized workspace directory must exist")
        if (workspace_path / ".git").exists():
            head = subprocess.run(
                ["git", "-C", str(workspace_path), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if head.returncode != 0 or head.stdout.strip() != wb["base_commit"]:
                raise Conflict("Workspace HEAD does not match authorized base_commit")

        argv, stdin = invocation(client, prompt, write_mode=wb["write_mode"])
        environment = client_environment(client)
        receipt_id = f"exec-{uuid.uuid4().hex[:16]}"
        owner_pid = os.getpid()
        attempt_meta = {
            "id": receipt_id,
            "request_id": request_id,
            "task_ref": {
                "repository": task_ref["repository"],
                "issue_number": task_ref["issue_number"],
                "task_digest": task_ref["task_digest"],
            },
            "executor": dict(validated["executor"]),
            "knowledge_ref_used": validated.get("knowledge_ref"),
            "owner_pid": owner_pid,
            "owner_process_identity": safe_process_identity(owner_pid),
            "status": "prepared",
            "started_at": _utc_now(),
        }

        def on_started(pid):
            self.receipts.mark_attempt_launched(receipt_id, pid)

        stop_fn = stopped or (lambda: False)
        status = "uncertain_execution"
        requires_human = True
        replay_permitted = False
        summary_text = ""

        finalized = False
        self.receipts.reserve_attempt(validated, attempt_meta)
        try:
            before = _snapshot_workspace(workspace_path)
            before_git = _snapshot_git_metadata(workspace_path)
            try:
                params = inspect.signature(self.runner).parameters
                kwargs = {}
                if "on_started" in params:
                    kwargs["on_started"] = on_started
                if "env" in params:
                    kwargs["env"] = environment
                result = self.runner(argv, str(workspace_path), stdin, timeout, stop_fn, **kwargs)
            except ProcessNotStarted as error:
                status = "failed"
                requires_human = False
                summary_text = f"Process failed to start before execution: {error}"
                after = before
                after_git = before_git
            except (OSError, KnowledgeError, subprocess.SubprocessError) as error:
                status = "uncertain_execution"
                requires_human = True
                summary_text = f"Uncertain local execution outcome requiring human reconciliation: {error}"
                after = _snapshot_workspace(workspace_path)
                after_git = _snapshot_git_metadata(workspace_path)
            else:
                after = _snapshot_workspace(workspace_path)
                after_git = _snapshot_git_metadata(workspace_path)
                reason = result.get("reason")
                exit_code = result.get("exit_code")
                changed = sorted(
                    path
                    for path in set(before) | set(after)
                    if before.get(path) != after.get(path)
                )
                git_changed = sorted(
                    path
                    for path in set(before_git) | set(after_git)
                    if before_git.get(path) != after_git.get(path)
                )
                if reason == "timeout":
                    status = "uncertain_execution"
                    requires_human = True
                    summary_text = "Execution timed out; outcome is uncertain and requires human reconciliation."
                elif reason == "stopped":
                    if changed or git_changed:
                        status = "uncertain_execution"
                        requires_human = True
                        summary_text = (
                            "Execution stopped after modifying workspace or Git metadata; human reconciliation required: "
                            + ", ".join(changed + git_changed)
                        )
                    else:
                        status = "canceled"
                        requires_human = False
                        summary_text = "Execution canceled before modifying workspace files."
                elif reason:
                    status = "uncertain_execution"
                    requires_human = True
                    summary_text = f"Execution terminated with reason '{reason}'; human reconciliation required."
                else:
                    if wb["write_mode"] == "read_only" and (changed or git_changed):
                        status = "failed"
                        requires_human = True
                        if changed and git_changed:
                            summary_text = (
                                "Read-only boundary violated; files and Git metadata modified without write permission: "
                                + ", ".join(changed + git_changed)
                            )
                        elif git_changed:
                            summary_text = (
                                "Read-only boundary violated; Git metadata modified without write permission: "
                                + ", ".join(git_changed)
                            )
                        else:
                            summary_text = (
                                "Read-only boundary violated; files modified without write permission: "
                                + ", ".join(changed)
                            )
                    elif wb["write_mode"] == "scoped_write":
                        outside = [path for path in changed if not _path_allowed(path, wb["allowed_paths"])]
                        if outside or git_changed:
                            status = "failed"
                            requires_human = True
                            if outside and git_changed:
                                summary_text = (
                                    "Scoped-write boundary violated; modified paths outside allowed_paths and Git metadata: "
                                    + ", ".join(outside + git_changed)
                                )
                            elif git_changed:
                                summary_text = (
                                    "Scoped-write boundary violated; Git metadata modified: "
                                    + ", ".join(git_changed)
                                )
                            else:
                                summary_text = (
                                    "Scoped-write boundary violated; modified paths outside allowed_paths: "
                                    + ", ".join(outside)
                                )
                        elif exit_code != 0:
                            status = "failed"
                            requires_human = False
                            summary_text = f"Client exited with non-zero status {exit_code}."
                        else:
                            status = "completed"
                            requires_human = False
                            summary_text = f"Scoped-write execution completed within allowed_paths ({len(changed)} changed files)."
                    elif exit_code != 0:
                        status = "failed"
                        requires_human = False
                        summary_text = f"Read-only client exited with non-zero status {exit_code}."
                    else:
                        status = "completed"
                        requires_human = False
                        summary_text = "Read-only execution completed with clean workspace."

            changed_after = sorted(
                path
                for path in set(before) | set(after)
                if before.get(path) != after.get(path)
            )
            git_changed_after = sorted(
                path
                for path in set(before_git) | set(after_git)
                if before_git.get(path) != after_git.get(path)
            )
            artifacts = []
            for path in changed_after:
                if path in after:
                    file_sha, byte_len = after[path]
                    artifacts.append(
                        {
                            "kind": "workspace_file",
                            "ref": path,
                            "sha256": f"sha256:{file_sha}",
                            "byte_length": byte_len,
                        }
                    )
                else:
                    artifacts.append(
                        {
                            "kind": "workspace_file_deleted",
                            "ref": path,
                            "sha256": f"sha256:{sha256_hex(b'')}",
                            "byte_length": 0,
                        }
                    )
            for path in git_changed_after:
                if path in after_git:
                    file_sha, byte_len = after_git[path]
                    artifacts.append(
                        {
                            "kind": "git_metadata",
                            "ref": path,
                            "sha256": f"sha256:{file_sha}",
                            "byte_length": byte_len,
                        }
                    )
                else:
                    artifacts.append(
                        {
                            "kind": "git_metadata_deleted",
                            "ref": path,
                            "sha256": f"sha256:{sha256_hex(b'')}",
                            "byte_length": 0,
                        }
                    )

            receipt = {
                "contract_type": "execution-receipt",
                "contract_version": "1.0",
                "receipt_id": receipt_id,
                "request_id": request_id,
                "task_ref": {
                    "repository": task_ref["repository"],
                    "issue_number": task_ref["issue_number"],
                    "task_digest": task_ref["task_digest"],
                },
                "executor": dict(validated["executor"]),
                "status": status,
                "requires_human_reconciliation": requires_human,
                "replay_permitted": replay_permitted,
                "artifacts": artifacts,
                "knowledge_ref_used": validated.get("knowledge_ref"),
                "summary": _sanitize_summary(summary_text, workspace_path),
                "finished_at": _utc_now(),
            }
            recorded = self.receipts.record_receipt(receipt)
            finalized = True
            return recorded
        finally:
            self.receipts.unregister_active_attempt(receipt_id)
            if not finalized:
                try:
                    self.receipts.mark_attempt_interrupted(receipt_id)
                except Exception:
                    pass
