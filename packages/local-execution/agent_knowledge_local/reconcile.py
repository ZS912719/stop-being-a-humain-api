"""Human reconciliation service for uncertain execution outcomes."""

from datetime import datetime, timezone

from agent_knowledge_contracts.contracts import RECONCILIATION_DECISIONS

from .errors import Conflict, KnowledgeError
from .locking import serialized
from .receipts import ReceiptStore


class ReconcileService:
    """List, inspect, and explicitly resolve uncertain execution receipts without auto-replay."""

    def __init__(self, store):
        self.store = store
        self.receipts = ReceiptStore(store)

    def list_pending(self):
        self.receipts.materialize_unfinished_attempts()
        pending_receipts = self.receipts.list_receipts(unresolved_only=True)
        legacy_uncertain = []
        for run in self.store.list("mailbox_run"):
            state = run.get("state", {})
            if state.get("status") == "uncertain":
                legacy_uncertain.append(
                    {
                        "run_id": state.get("id"),
                        "task_id": run.get("task_id"),
                        "status": state.get("status"),
                        "phase": state.get("phase"),
                        "detail": state.get("detail"),
                    }
                )
        return {
            "execution_receipts": pending_receipts,
            "legacy_uncertain_mailbox_runs": legacy_uncertain,
        }

    def show(self, receipt_id):
        self.receipts.materialize_unfinished_attempts()
        receipt = self.receipts.get_receipt(receipt_id)
        try:
            request = self.receipts.get_request(receipt["request_id"])
        except KnowledgeError:
            request = None
        return {
            "receipt": receipt,
            "request": request,
            "reconciliation": self.receipts.get_reconciliation(receipt_id),
        }

    @serialized
    def resolve(self, receipt_id, decision, note, operator_name):
        self.receipts._materialize_unfinished_attempts_unlocked()
        if decision not in RECONCILIATION_DECISIONS:
            raise KnowledgeError(
                f"Invalid reconciliation decision '{decision}'; allowed: {sorted(RECONCILIATION_DECISIONS)}. "
                "Human reconciliation never converts uncertain executions to completed or authorizes replay."
            )
        if not isinstance(note, str) or not note.strip():
            raise KnowledgeError("A human reconciliation note is required")
        if not isinstance(operator_name, str) or not operator_name.strip():
            raise KnowledgeError("Operator identity is required for reconciliation")

        receipt = self.receipts.get_receipt(receipt_id)
        if not receipt.get("requires_human_reconciliation"):
            raise Conflict(f"Receipt '{receipt_id}' does not require human reconciliation")
        if self.receipts.get_reconciliation(receipt_id) is not None:
            raise Conflict(f"Receipt '{receipt_id}' has already been reconciled")

        record = {
            "receipt_id": receipt_id,
            "request_id": receipt["request_id"],
            "decision": decision,
            "note": note.strip(),
            "resolved_by": operator_name.strip(),
            "resolved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "preserved_receipt_status": receipt["status"],
        }
        return self.store.put("reconciliation_record", receipt_id, record)
