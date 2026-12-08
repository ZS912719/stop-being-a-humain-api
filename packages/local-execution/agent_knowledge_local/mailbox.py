"""SQLite queue and workflow share one versioned, atomically updated run aggregate."""

import time

from .errors import Conflict, KnowledgeError
from .knowledge import digest
from .locking import serialized
from .adapters import CLIENT_KINDS

ROLES = CLIENT_KINDS
ACTIVE = {"pending", "retry_wait", "claimed", "running", "uncertain"}


def role_check(role):
    if not isinstance(role, str) or role not in ROLES:
        raise KnowledgeError("Unknown mailbox role")


def enqueue(run, **inputs):
    role_check(inputs["recipient_role"])
    state = run["state"]
    key = f"{state['id']}:r{state['round']}:{state['phase']}"
    inputs = dict(inputs, run_id=state["id"], correlation_id=state["id"],
                  task_id=run["task_id"], round=state["round"])
    for old in run["messages"]:
        if old["business_key"] == key:
            if old["input_digest"] != digest(inputs):
                raise Conflict("Message idempotency key reused with different content")
            return old
    stamp = time.time()
    message = dict(inputs, message_id=key, business_key=key, input_digest=digest(inputs),
                   status="pending", attempts=0, available_at=stamp, lease_owner=None,
                   lease_until=0, fencing_token=0, created_at=stamp, updated_at=stamp,
                   result=None, error=None)
    run["messages"].append(message)
    return message


class MailboxService:
    def list_mailbox_runs(self, space_id, recipient_role=None):
        """Discover only runs owned by this OS identity, after the space ACL check."""
        self.space(space_id)
        if recipient_role is not None:
            role_check(recipient_role)
        result = []
        for run in self.store.list("mailbox_run"):
            task = self.store.get("task", run["task_id"])
            if task["space_id"] != space_id or task["owner"] != self.identity.name:
                continue
            self.mailbox_run(run["state"]["id"])
            roles = sorted({m["recipient_role"] for m in run["messages"]} | {
                run["state"]["config"][p]["kind"] for p in ("author", "reviewer")})
            if recipient_role is None or recipient_role in roles:
                result.append({"run_id": run["state"]["id"], "task_id": run["task_id"],
                               "status": run["state"]["status"], "roles": roles})
        return result

    def mailbox_run(self, run_id, write=False):
        run = self.store.get("mailbox_run", run_id)
        if run.get("schema") != 1:
            raise KnowledgeError("Unsupported mailbox aggregate schema")
        task = self.task(run["task_id"])
        self.space(task["space_id"], write)
        return run

    def get_message(self, run_id, message_id):
        return self._message(self.mailbox_run(run_id), message_id)

    @staticmethod
    def _message(run, message_id):
        for message in run["messages"]:
            if message["message_id"] == message_id:
                return message
        raise KnowledgeError("Missing mailbox message")

    def list_mailbox(self, run_id, recipient_role):
        role_check(recipient_role)
        return [m for m in self.mailbox_run(run_id)["messages"]
                if m["recipient_role"] == recipient_role and m["status"] in ACTIVE]

    @serialized
    def send_message(self, run_id, recipient_role, message_type, proposal_id,
                     candidate_commit=None, candidate_digest=None, feedback_id=None,
                     causation_id=None, business_key=None):
        """Idempotently send only the current reserved workflow instruction."""
        run = self.mailbox_run(run_id, True)
        role_check(recipient_role)
        args = dict(recipient_role=recipient_role, message_type=message_type,
                    proposal_id=proposal_id, candidate_commit=candidate_commit,
                    candidate_digest=candidate_digest, feedback_id=feedback_id,
                    causation_id=causation_id)
        if business_key:
            old = next((m for m in run["messages"] if m["business_key"] == business_key), None)
            if old:
                if any(old[k] != v for k, v in args.items()):
                    raise Conflict("Message idempotency key reused with different content")
                return old
            raise Conflict("Unknown reserved message business key")
        if args != run["instruction"]:
            raise Conflict("Message must match the reserved candidate-bound instruction")
        self._validate_binding(run, args)
        if run["cancelled"]:
            raise Conflict("Run cancelled")
        message = enqueue(run, **args)
        self.store.put("mailbox_run", run_id, run, run["version"])
        return message

    def _validate_binding(self, run, instruction):
        if instruction["candidate_commit"] is None:
            return
        proposal = self.proposal(instruction["proposal_id"])
        task = self.task(run["task_id"])
        if (proposal["space_id"] != task["space_id"] or not self.feedback_current(proposal)
                or proposal["review_status"] != "pending" or proposal["publication_status"] != "pending"
                or "grant" in proposal
                or proposal["candidate"] != instruction["candidate_commit"]
                or proposal["approval_digest"] != instruction["candidate_digest"]):
            raise Conflict("Stale or unrelated message candidate")
        if instruction["feedback_id"] and instruction["message_type"] == "revision":
            feedback = self.get_feedback(proposal["id"])["feedback"]
            if not any(f["id"] == instruction["feedback_id"] and f["effective"] for f in feedback):
                raise Conflict("Stale or unrelated feedback")

    @serialized
    def message_lease(self, run_id, message_id, owner, action, token=None, seconds=30,
                      result=None, error=None):
        """Scheduler-only Python API; deliberately absent from transport dispatch."""
        if not owner or not 1 <= seconds <= 3600:
            raise KnowledgeError("Invalid lease owner or duration")
        run = self.mailbox_run(run_id, True)
        message = self._message(run, message_id)
        stamp = time.time()
        if action == "claim":
            if (run.get("cancelled") or run.get("paused") or message["status"] not in {"pending", "retry_wait"}
                    or message["available_at"] > stamp or message["lease_until"] > stamp):
                raise Conflict("Message is not claimable")
            if message["attempts"] >= run["max_attempts"]:
                message.update(status="manual", error={"code": "attempt_limit"})
            else:
                message.update(status="claimed", lease_owner=owner, lease_until=stamp + seconds,
                               fencing_token=message["fencing_token"] + 1, attempts=message["attempts"] + 1)
        else:
            if (message["lease_owner"] != owner or token != message["fencing_token"]
                    or message["lease_until"] <= stamp or message["status"] not in {"claimed", "running"}):
                raise Conflict("Expired lease or stale message fencing token")
            if action == "renew":
                message["lease_until"] = stamp + seconds
            elif action == "start":
                message["status"] = "running"
            elif action in {"succeeded", "uncertain", "manual", "retry_wait", "cancelled"}:
                message.update(status=action, result=result, error=error, lease_until=0)
                if action == "retry_wait":
                    message["available_at"] = stamp + seconds
                    if message["attempts"] >= run["max_attempts"]:
                        message["status"] = "manual"
            else:
                raise KnowledgeError("Unsupported lease operation")
        message["updated_at"] = stamp
        run["last_event"] = {"type": action, "message_id": message_id, "at": stamp}
        self.store.put("mailbox_run", run_id, run, run["version"])
        return message
