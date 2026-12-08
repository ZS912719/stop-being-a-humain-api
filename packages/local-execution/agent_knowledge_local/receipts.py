"""Immutable local v1 execution-request and execution-receipt persistence & handoff."""

import copy
import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import threading

from agent_knowledge_contracts.contracts import (
    validate_execution_receipt,
    validate_execution_request,
)
from agent_knowledge_contracts.digest import canonical_json

from .coordinator import write_json
from .errors import Conflict, KnowledgeError
from .locking import serialized
from .scheduler import process_identity

_ACTIVE_ATTEMPTS_LOCK = threading.Lock()
_ACTIVE_ATTEMPTS = set()


def safe_process_identity(pid):
    """Return kernel process identity token, or None if inaccessible/unavailable."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        return process_identity(pid)
    except (KnowledgeError, OSError):
        return None


def is_process_alive(pid, expected_identity):
    """Return True only if pid is live and matches its recorded creation identity."""
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or not isinstance(expected_identity, str)
        or not expected_identity
    ):
        return False
    if safe_process_identity(pid) != expected_identity:
        return False
    if os.name == "nt":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259
        finally:
            kernel.CloseHandle(handle)
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            state = stat_path.read_text(encoding="utf-8", errors="ignore").rsplit(")", 1)[1].split()[0]
            if state in {"Z", "X"}:
                return False
        except (IndexError, OSError):
            return False
    return True


class ReceiptStore:
    """Persist v1 execution requests/receipts in SQLite and optional read-only handoff files."""

    def __init__(self, store, handoff_dir=None):
        self.store = store
        self.handoff_dir = Path(handoff_dir).resolve() if handoff_dir is not None else None

    def _store_key(self):
        return os.path.normcase(str(self.store.location))

    def register_active_attempt(self, receipt_id):
        with _ACTIVE_ATTEMPTS_LOCK:
            _ACTIVE_ATTEMPTS.add((self._store_key(), receipt_id))

    def unregister_active_attempt(self, receipt_id):
        with _ACTIVE_ATTEMPTS_LOCK:
            _ACTIVE_ATTEMPTS.discard((self._store_key(), receipt_id))

    def is_attempt_live(self, attempt):
        """Return True while an in-flight prepared/launched attempt is still actively owned."""
        if attempt.get("status") not in {"prepared", "launched"}:
            return False
        with _ACTIVE_ATTEMPTS_LOCK:
            if (self._store_key(), attempt["id"]) in _ACTIVE_ATTEMPTS:
                return True
        owner_pid = attempt.get("owner_pid")
        if (
            isinstance(owner_pid, int)
            and not isinstance(owner_pid, bool)
            and owner_pid != os.getpid()
            and is_process_alive(owner_pid, attempt.get("owner_process_identity"))
        ):
            return True
        return False

    def _active_attempts_for_unlocked(self, request_id, repository, issue_number):
        matches = []
        for attempt in self.store.list("execution_attempt"):
            if not self.is_attempt_live(attempt):
                continue
            task = attempt.get("task_ref") or {}
            if attempt.get("request_id") == request_id or (
                task.get("repository") == repository and task.get("issue_number") == issue_number
            ):
                matches.append(attempt)
        return matches

    def active_attempts_for(self, request_id, repository, issue_number):
        """Return any actively running execution_attempt for the same request or issue."""
        return self._active_attempts_for_unlocked(request_id, repository, issue_number)

    def _unresolved_uncertain_for_unlocked(self, request_id, repository, issue_number):
        matches = []
        for receipt in self.list_receipts(unresolved_only=True):
            task = receipt["task_ref"]
            if receipt["request_id"] == request_id or (
                task["repository"] == repository and task["issue_number"] == issue_number
            ):
                matches.append(receipt)
        return matches

    def unresolved_uncertain_for(self, request_id, repository, issue_number):
        """Return any unresolved receipt requiring human reconciliation for the same request or issue."""
        return self._unresolved_uncertain_for_unlocked(request_id, repository, issue_number)

    def _has_receipt_for_request_unlocked(self, request_id):
        return any(item["request_id"] == request_id for item in self.store.list("execution_receipt"))

    def has_receipt_for_request(self, request_id):
        return self._has_receipt_for_request_unlocked(request_id)

    def _record_request_unlocked(self, validated):
        request_id = validated["request_id"]
        try:
            existing = self.store.get("execution_request", request_id)
        except KnowledgeError:
            return self.store.put("execution_request", request_id, validated)
        existing_payload = {k: v for k, v in existing.items() if k != "version"}
        if canonical_json(existing_payload) != canonical_json(validated):
            raise Conflict(f"Execution request '{request_id}' reused with different content")
        return existing

    def _check_launch_preconditions_unlocked(self, request_id, repository, issue_number):
        self._materialize_unfinished_attempts_unlocked()
        unresolved = self._unresolved_uncertain_for_unlocked(request_id, repository, issue_number)
        if unresolved:
            raise Conflict(
                f"Task has unresolved execution receipt '{unresolved[0]['receipt_id']}' "
                "requiring human reconciliation; automatic replay is forbidden"
            )
        active = self._active_attempts_for_unlocked(request_id, repository, issue_number)
        if active:
            raise Conflict(
                f"Task already has an active execution attempt '{active[0]['id']}'; "
                "concurrent execution is forbidden"
            )
        if self._has_receipt_for_request_unlocked(request_id):
            raise Conflict(f"Execution request '{request_id}' already has an execution receipt; replay is forbidden")

    @serialized
    def reserve_attempt(self, request, attempt_meta):
        """Atomically materialize orphans, enforce duplicate/replay guards, record request, and reserve attempt."""
        validated = validate_execution_request(copy.deepcopy(request))
        task_ref = validated["task_ref"]
        request_id = validated["request_id"]
        self._check_launch_preconditions_unlocked(
            request_id, task_ref["repository"], task_ref["issue_number"]
        )
        self._record_request_unlocked(validated)
        receipt_id = attempt_meta["id"]
        self.register_active_attempt(receipt_id)
        try:
            return self.store.put("execution_attempt", receipt_id, copy.deepcopy(attempt_meta))
        except BaseException:
            self.unregister_active_attempt(receipt_id)
            raise

    @serialized
    def begin_attempt(self, attempt_meta):
        task_ref = attempt_meta.get("task_ref") or {}
        if task_ref.get("repository") is not None and task_ref.get("issue_number") is not None:
            self._check_launch_preconditions_unlocked(
                attempt_meta["request_id"], task_ref["repository"], task_ref["issue_number"]
            )
        return self.store.put("execution_attempt", attempt_meta["id"], copy.deepcopy(attempt_meta))

    @serialized
    def mark_attempt_launched(self, receipt_id, pid):
        attempt = self.store.get("execution_attempt", receipt_id)
        updated_meta = {k: v for k, v in attempt.items() if k != "version"}
        updated_meta.update(
            pid=pid,
            process_identity=safe_process_identity(pid),
            status="launched",
        )
        return self.store.put("execution_attempt", receipt_id, updated_meta, attempt["version"])

    @serialized
    def mark_attempt_interrupted(self, receipt_id):
        try:
            self.store.get("execution_receipt", receipt_id)
            return None
        except KnowledgeError:
            pass
        try:
            attempt = self.store.get("execution_attempt", receipt_id)
        except KnowledgeError:
            return None
        if attempt.get("status") not in {"prepared", "launched"}:
            return attempt
        updated_meta = {k: v for k, v in attempt.items() if k != "version"}
        updated_meta["status"] = "interrupted"
        return self.store.put("execution_attempt", receipt_id, updated_meta, attempt["version"])

    @serialized
    def record_request(self, request):
        validated = validate_execution_request(copy.deepcopy(request))
        return self._record_request_unlocked(validated)

    def get_request(self, request_id):
        return self.store.get("execution_request", request_id)

    def get_receipt(self, receipt_id):
        return self.store.get("execution_receipt", receipt_id)

    def get_reconciliation(self, receipt_id):
        try:
            return self.store.get("reconciliation_record", receipt_id)
        except KnowledgeError:
            return None

    def list_receipts(self, status=None, unresolved_only=False):
        receipts = self.store.list("execution_receipt")
        results = []
        for receipt in receipts:
            if status is not None and receipt["status"] != status:
                continue
            if unresolved_only:
                if not receipt["requires_human_reconciliation"]:
                    continue
                if self.get_reconciliation(receipt["receipt_id"]) is not None:
                    continue
            results.append(receipt)
        return results

    def _materialize_unfinished_attempts_unlocked(self):
        attempts = self.store.list("execution_attempt")
        unfinished = [
            a
            for a in attempts
            if a.get("status") in {"prepared", "launched", "interrupted"}
            and not self.is_attempt_live(a)
        ]
        if not unfinished:
            return []

        materialized = []
        finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for attempt in unfinished:
            receipt_id = attempt["id"]
            try:
                self.store.get("execution_receipt", receipt_id)
                updated_meta = {k: v for k, v in attempt.items() if k != "version"}
                updated_meta["status"] = "finalized"
                self.store.put("execution_attempt", receipt_id, updated_meta, attempt["version"])
                continue
            except KnowledgeError:
                pass

            task_ref = attempt.get("task_ref")
            executor = attempt.get("executor")
            knowledge_ref_used = attempt.get("knowledge_ref_used")
            if task_ref is None or executor is None:
                req = self.get_request(attempt["request_id"])
                req_task = req["task_ref"]
                task_ref = {
                    "repository": req_task["repository"],
                    "issue_number": req_task["issue_number"],
                    "task_digest": req_task["task_digest"],
                }
                executor = dict(req["executor"])
                knowledge_ref_used = req.get("knowledge_ref")

            receipt = {
                "contract_type": "execution-receipt",
                "contract_version": "1.0",
                "receipt_id": receipt_id,
                "request_id": attempt["request_id"],
                "task_ref": task_ref,
                "executor": executor,
                "status": "uncertain_execution",
                "requires_human_reconciliation": True,
                "replay_permitted": False,
                "artifacts": [],
                "knowledge_ref_used": knowledge_ref_used,
                "summary": (
                    f"Execution attempt '{receipt_id}' was interrupted in state '{attempt.get('status')}' "
                    "before final receipt persistence; human reconciliation required."
                ),
                "finished_at": finished_at,
            }
            validated = validate_execution_receipt(receipt)
            stored = self.store.put("execution_receipt", receipt_id, validated)
            if self.handoff_dir is not None:
                self.handoff_dir.mkdir(parents=True, exist_ok=True)
                write_json(self.handoff_dir / f"{receipt_id}.json", validated)

            updated_meta = {k: v for k, v in attempt.items() if k != "version"}
            updated_meta["status"] = "materialized_uncertain"
            self.store.put("execution_attempt", receipt_id, updated_meta, attempt["version"])
            materialized.append(stored)
        return materialized

    @serialized
    def materialize_unfinished_attempts(self):
        """Convert any interrupted prepared/launched execution_attempt into an immutable uncertain_execution receipt."""
        return self._materialize_unfinished_attempts_unlocked()

    @serialized
    def record_receipt(self, receipt):
        validated = validate_execution_receipt(copy.deepcopy(receipt))
        receipt_id = validated["receipt_id"]
        stored = self.store.put("execution_receipt", receipt_id, validated)
        try:
            attempt = self.store.get("execution_attempt", receipt_id)
            if attempt.get("status") != "finalized":
                updated_meta = {k: v for k, v in attempt.items() if k != "version"}
                updated_meta["status"] = "finalized"
                self.store.put("execution_attempt", receipt_id, updated_meta, attempt["version"])
        except KnowledgeError:
            pass
        if self.handoff_dir is not None:
            self.handoff_dir.mkdir(parents=True, exist_ok=True)
            write_json(self.handoff_dir / f"{receipt_id}.json", validated)
        return stored

    def export_handoff(self, destination_dir):
        """Write immutable v1 execution-receipt JSON files for read-only sync-coordinator consumption."""
        self.materialize_unfinished_attempts()
        target = Path(destination_dir).resolve()
        target.mkdir(parents=True, exist_ok=True)
        index = []
        for receipt in self.store.list("execution_receipt"):
            payload = {k: v for k, v in receipt.items() if k != "version"}
            validate_execution_receipt(payload)
            filename = f"{payload['receipt_id']}.json"
            write_json(target / filename, payload)
            index.append(
                {
                    "receipt_id": payload["receipt_id"],
                    "request_id": payload["request_id"],
                    "status": payload["status"],
                    "requires_human_reconciliation": payload["requires_human_reconciliation"],
                    "finished_at": payload["finished_at"],
                    "file": filename,
                }
            )
        manifest = {"schema_version": "1.0", "receipts": index}
        write_json(target / "index.json", manifest)
        return {"directory": str(target), "count": len(index), "receipts": index}
