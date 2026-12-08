"""One application service for CLI, MCP and instrumented hosts."""

import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .errors import Conflict, Denied, KnowledgeError
from .knowledge import KnowledgeRepo, digest, render, validate
from .store import encode
from .locking import serialized
from .mailbox import MailboxService
from .team import TeamService

POLICY = {"version": 1, "review_transport": "local_os_operator", "separate_publication_grant": True, "scope": "single_workstation", "evidence_change_revokes_approval": True}


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier():
    return str(uuid.uuid4())


@dataclass(frozen=True)
class Identity:
    name: str
    operator: bool = False
    adapter: bool = False
    agent_id: str | None = None

    @classmethod
    def local(cls, operator=False, adapter=False):
        if os.name == "nt":
            import ctypes
            size = ctypes.c_ulong(257)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not ctypes.windll.advapi32.GetUserNameW(buffer, ctypes.byref(size)):
                raise OSError("Cannot resolve Windows process identity")
            name = buffer.value
        else:
            import pwd
            name = pwd.getpwuid(os.getuid()).pw_name
        return cls(name, operator, adapter, os.environ.get("AK_AGENT_ID"))


class Service(MailboxService, TeamService):
    def __init__(self, store, identity):
        self.store = store
        self.identity = identity

    def operator(self):
        if not self.identity.operator:
            raise Denied("This operation requires the local OS operator transport; MCP cannot approve or grant publication")

    def space(self, space_id, write=False):
        space = self.store.get("space", space_id)
        roles = space["members"].get(self.identity.name, [])
        if ("write" if write else "read") not in roles:
            raise Denied("Space access denied before retrieval")
        if write:
            self.require_team_work(space_id)
        return space

    @serialized
    def create_space(self, space_id, repository, team, project, members=None, connect=False):
        self.operator()
        repo = KnowledgeRepo(repository)
        if not connect:
            repo.initialize()
        repo.check()
        if repo.documents(repo.head()):
            raise KnowledgeError("Connect requires an empty knowledge baseline; import existing Markdown through reviewed proposals")
        members = members or {self.identity.name: ["read", "write"]}
        return self.store.put("space", space_id, {"id": space_id, "repository": str(repo.path), "team": team, "project": project, "members": members, "accepted_head": repo.head(), "created_at": now()})

    def visible(self, document, space):
        scope = document["scope"]
        return scope["project"] == space["project"] and scope["team"] == space["team"] and self.identity.name in scope["access"]

    def documents(self, space_id, commit):
        space = self.space(space_id)
        repo = KnowledgeRepo(space["repository"])
        repo.resolve(commit)
        if not repo.contains(commit, space["accepted_head"]):
            raise Denied("Snapshot is not in the accepted knowledge history")
        return {key: item for key, item in repo.documents(commit).items() if self.visible(item["document"], space)}

    @serialized
    def start_task(self, space_id, title, task_id=None):
        self.space(space_id, True)
        key = task_id or identifier()
        value = {"id": key, "space_id": space_id, "title": title, "owner": self.identity.name, "status": "open", "epoch": identifier(), "fence": 0, "lease_until": 0, "handoffs": [], "created_at": now()}
        if task_id:
            for existing in self.store.list("task"):
                if existing["id"] == key:
                    self.task(key)
                    if existing["title"] != title or existing["space_id"] != space_id:
                        raise Conflict("Task idempotency key reused with different inputs")
                    return existing
        return self.store.put("task", key, value)

    def task(self, task_id):
        task = self.store.get("task", task_id)
        self.space(task["space_id"])
        if task["owner"] != self.identity.name:
            raise Denied("Task is private to its OS identity")
        return task

    @serialized
    def update_task(self, task_id, expected, status, handoff="", fence=None):
        task = self.task(task_id)
        self.space(task["space_id"], True)
        if status not in {"open", "in_progress", "delivered", "blocked"}:
            raise KnowledgeError("Invalid task status")
        if task["lease_until"] > 0 and (task["lease_until"] <= time.time() or fence != task["fence"]):
            raise Conflict("Expired lease or stale fencing token")
        task["status"] = status
        task["handoffs"].append({"at": now(), "text": handoff})
        return self.store.put("task", task_id, task, expected)

    @serialized
    def claim_task(self, task_id, expected, seconds=300):
        task = self.task(task_id)
        self.space(task["space_id"], True)
        if not 1 <= seconds <= 3600 or task["lease_until"] > time.time():
            raise Conflict("Task lease is active or duration is invalid")
        task.update(fence=task["fence"] + 1, lease_until=time.time() + seconds)
        return self.store.put("task", task_id, task, expected)

    @serialized
    def restart_task(self, task_id, expected):
        task = self.task(task_id)
        self.space(task["space_id"], True)
        task["epoch"] = identifier()
        return self.store.put("task", task_id, task, expected)

    @serialized
    def evidence(self, space_id, statement, reference, verification, limitations, evidence_id=None):
        self.space(space_id, True)
        if not statement or not reference or not verification:
            raise KnowledgeError("Evidence requires statement, reference and verification scope")
        import re
        if not isinstance(reference, dict) or not re.fullmatch(r"[0-9a-f]{64}", reference.get("sha256", "")):
            raise KnowledgeError("Evidence reference requires a SHA-256 content digest")
        if not ({"repository", "commit", "path"} <= reference.keys() or {"url", "captured_at"} <= reference.keys()):
            raise KnowledgeError("Evidence reference requires a repository snapshot or captured URL")
        key = evidence_id or identifier()
        value = {"id": key, "space_id": space_id, "statement": statement, "reference": reference, "verification": verification, "limitations": limitations, "validity": "valid", "created_at": now(), "origin": "program_observation", "owner": self.identity.name}
        return self.store.put("evidence", key, value)

    @serialized
    def invalidate(self, evidence_id, expected, reason):
        evidence = self.store.get("evidence", evidence_id)
        self.space(evidence["space_id"], True)
        if not reason:
            raise KnowledgeError("Invalidation reason required")
        evidence.update(validity="invalid", invalidated_at=now(), reason=reason)
        saved = self.store.put("evidence", evidence_id, evidence, expected)
        team = self._team(evidence["space_id"])
        if team is not None:
            saved = dict(saved, record=self._sync_team(team))
        return saved

    def evidence_set(self, space_id, documents):
        result = {}
        for item in documents.values():
            for key in item["document"]["evidence"]:
                evidence = self.store.get("evidence", key)
                if evidence["space_id"] != space_id:
                    raise Denied("Cross-space evidence needs an explicit sharing proposal; direct access refused")
                result[key] = evidence
        return result

    def warnings(self, documents, evidence):
        invalid = {key for key, value in evidence.items() if value["validity"] != "valid"}
        affected = {key for key, item in documents.items() if item["document"]["validity"] != "valid" or invalid.intersection(item["document"]["evidence"])}
        while True:
            more = {key for key, item in documents.items() if any(r["target"] in affected | invalid and r["type"] in {"depends_on", "derived_from", "supported_by"} for r in item["document"]["relations"])}
            if more <= affected:
                break
            affected |= more
        return affected

    def search(self, space_id, commit, query, limit=10, code_snapshot=None, scope=None, task_id=None):
        documents = self.documents(space_id, commit)
        if code_snapshot is not None:
            documents = {key: item for key, item in documents.items() if self.applicable(item["document"], code_snapshot, scope or {}, task_id)}
        evidence = self.evidence_set(space_id, documents)
        affected = self.warnings(documents, evidence)
        if not 1 <= limit <= 100:
            raise KnowledgeError("Limit must be between 1 and 100")
        with sqlite3.connect(":memory:") as index:
            index.execute("CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED, body)")
            index.executemany("INSERT INTO search VALUES (?,?)", [(key, item["document"]["body"]) for key, item in documents.items()])
            try:
                rows = index.execute("SELECT id FROM search WHERE search MATCH ? ORDER BY rank LIMIT ?", (query, limit)).fetchall() if query.strip() else [(key,) for key in list(documents)[:limit]]
            except sqlite3.OperationalError as error:
                raise KnowledgeError(f"Invalid FTS5 query: {error}") from error
        results = []
        for (key,) in rows:
            item = documents[key]
            result = dict(item, knowledge_commit=commit)
            result["evidence"] = [evidence[ref] for ref in item["document"]["evidence"]]
            result["effective_validity"] = "needs_review" if key in affected else "valid"
            for relation_type, field in (("supersedes", "superseded_by"), ("contradicts", "contradicted_by")):
                result[field] = [other for other, value in documents.items() if any(relation["type"] == relation_type and relation["target"] == key for relation in value["document"]["relations"])]
            results.append(result)
        return results

    def impact(self, space_id, commit, targets):
        documents = self.documents(space_id, commit)
        selected = set(targets)
        result = {}
        while True:
            added = False
            for key, item in documents.items():
                doc = item["document"]
                if key in selected or selected.intersection(doc["evidence"]) or selected.intersection(doc["source"]["paths"]) or any(r["target"] in selected for r in doc["relations"]):
                    if key not in result:
                        result[key] = item
                        selected.add(key)
                        added = True
            if not added:
                return result

    @serialized
    def propose(self, space_id, base, changes, rationale, proposal_id=None):
        space = self.space(space_id, True)
        repo = KnowledgeRepo(space["repository"])
        old = repo.documents(base)
        visible = self.documents(space_id, base)
        hidden_paths = {item["path"] for key, item in old.items() if key not in visible}
        for change in changes:
            if change["path"] in hidden_paths:
                raise Denied("Cannot change inaccessible knowledge")
            if change["action"] == "upsert":
                doc = change["document"]
                validate(doc)
                if not self.visible(doc, space) or not set(doc["scope"]["access"]) <= space["members"].keys():
                    raise Denied("Proposal scope exceeds space membership")
        content_hash = digest({"space_id": space_id, "base": base, "changes": changes, "rationale": rationale})
        key = proposal_id or identifier()
        for existing in self.store.list("proposal"):
            if existing["id"] == key:
                self.space(existing["space_id"])
                if existing["input_digest"] != content_hash:
                    raise Conflict("Proposal idempotency key reused")
                return existing
        candidate = repo.candidate(base, changes)
        docs = repo.documents(candidate)
        # A proposal cannot introduce a private document ID collision or hidden references.
        for item in docs.values():
            doc = item["document"]
            if item["path"] in {c["path"] for c in changes}:
                for relation in doc["relations"]:
                    target = relation["target"]
                    if target in docs and not self.visible(docs[target]["document"], space):
                        raise Denied("Relation target is inaccessible")
        evidence = self.evidence_set(space_id, docs)
        if any(e["validity"] != "valid" for e in evidence.values()):
            raise KnowledgeError("Candidate contains invalid evidence; repair or remove dependent knowledge")
        value = {"id": key, "space_id": space_id, "base": base, "candidate": candidate, "changes": changes, "rationale": rationale, "input_digest": content_hash, "evidence_digest": digest(evidence), "diff": repo.diff(base, candidate), "review_status": "pending", "publication_status": "pending", "created_at": now(), "author": self.identity.name}
        value["policy_digest"] = digest(POLICY)
        value["approval_digest"] = digest({k: value[k] for k in ("candidate", "input_digest", "evidence_digest", "policy_digest")})
        repo.git("update-ref", f"refs/candidates/{key}", candidate)
        return self.store.put("proposal", key, value)

    def proposal(self, proposal_id):
        proposal = self.store.get("proposal", proposal_id)
        self.space(proposal["space_id"])
        if proposal["author"] != self.identity.name and not self.identity.operator:
            raise Denied("Proposal access requires author or operator")
        return proposal

    def review_packet(self, proposal_id):
        proposal = self.proposal(proposal_id)
        space = self.space(proposal["space_id"])
        docs = KnowledgeRepo(space["repository"]).documents(proposal["candidate"])
        visible = {key: value for key, value in docs.items() if self.visible(value["document"], space)}
        return {"proposal": proposal, "documents": visible, "evidence": self.evidence_set(space["id"], visible), "current_evidence_digest": self.current_evidence_digest(proposal), "policy": {"identity_assurance": "local OS account; not independent human authentication", "review_and_publication_are_separate": True, "remote_publication_requires_explicit_target_grant": True}}

    def feedback_current(self, proposal):
        space = self.space(proposal["space_id"])
        return (proposal["base"] == space["accepted_head"] == KnowledgeRepo(space["repository"]).head()
                and proposal["policy_digest"] == digest(POLICY)
                and proposal["evidence_digest"] == self.current_evidence_digest(proposal))

    @serialized
    def submit_feedback(self, feedback_id, proposal_id, candidate_commit, approval_digest,
                        recommendation, issues, limitations, supersedes=None):
        """Append advisory feedback without granting operator capabilities."""
        from .feedback import validate_feedback
        proposal = self.proposal(proposal_id)
        self.space(proposal["space_id"], True)
        inputs = dict(feedback_id=feedback_id, proposal_id=proposal_id, candidate_commit=candidate_commit,
                      approval_digest=approval_digest, recommendation=recommendation,
                      issues=issues, limitations=limitations, supersedes=supersedes)
        validate_feedback(inputs)
        if candidate_commit != proposal["candidate"] or approval_digest != proposal["approval_digest"]:
            raise Conflict("Feedback must bind the exact proposal candidate and approval digest")
        records = self.store.list("feedback")
        for old in records:
            if old["id"] == feedback_id:
                if old["input_digest"] != digest(inputs) or old["caller"] != self.identity.name:
                    raise Conflict("Feedback idempotency key reused with different inputs or caller")
                return old
        if not self.feedback_current(proposal):
            raise Conflict("Candidate baseline, evidence or policy changed; create a fresh proposal")
        for issue in issues:
            for evidence_id in issue["evidence_refs"]:
                evidence = self.store.get("evidence", evidence_id)
                if evidence["space_id"] != proposal["space_id"]:
                    raise Denied("Cross-space feedback evidence refused")
        if supersedes:
            previous = self.store.get("feedback", supersedes)
            if previous["proposal_id"] != proposal_id or previous["caller"] != self.identity.name:
                raise Denied("Corrections require the same proposal and caller")
            if any(item.get("supersedes") == supersedes for item in records):
                raise Conflict("Feedback already superseded; correct the latest record")
        return self.store.put("feedback", feedback_id, dict(inputs, id=feedback_id,
                              input_digest=digest(inputs), caller=self.identity.name, created_at=now()))

    def get_feedback(self, proposal_id):
        """Return only this accessible proposal's feedback, including correction history."""
        proposal = self.proposal(proposal_id)
        records = [item for item in self.store.list("feedback") if item["proposal_id"] == proposal_id]
        replaced = {item["supersedes"] for item in records if item.get("supersedes")}
        current = self.feedback_current(proposal)
        return {"proposal_id": proposal_id, "candidate_commit": proposal["candidate"],
                "approval_digest": proposal["approval_digest"], "candidate_current": current,
                "feedback": [dict(item, effective=(current and item["id"] not in replaced),
                                  superseded=item["id"] in replaced) for item in records]}

    def current_evidence_digest(self, proposal):
        space = self.space(proposal["space_id"])
        docs = KnowledgeRepo(space["repository"]).documents(proposal["candidate"])
        return digest(self.evidence_set(space["id"], docs))

    @serialized
    def review(self, proposal_id, expected, approval_digest, decision, reason):
        self.operator()
        proposal = self.proposal(proposal_id)
        self.space(proposal["space_id"], True)
        if proposal["publication_status"] == "published":
            raise Conflict("Published proposals cannot be reviewed again")
        if decision not in {"approve", "reject", "narrow_scope", "request_evidence"} or not reason:
            raise KnowledgeError("Review requires a supported decision and explanation")
        if proposal["policy_digest"] != digest(POLICY) or approval_digest != proposal["approval_digest"] or self.current_evidence_digest(proposal) != proposal["evidence_digest"]:
            raise Conflict("Review inputs changed; create a fresh proposal")
        proposal.update(review_status={"approve": "accepted", "reject": "rejected", "narrow_scope": "changes_requested", "request_evidence": "changes_requested"}[decision], review={"reviewer": self.identity.name, "identity_assurance": "local_os_operator_only", "at": now(), "digest": approval_digest, "decision": decision, "reason": reason})
        # Re-review always revokes publication authorization.
        proposal.pop("grant", None)
        return self.store.put("proposal", proposal_id, proposal, expected)

    @serialized
    def grant(self, proposal_id, expected, target="local"):
        self.operator()
        proposal = self.proposal(proposal_id)
        if proposal["policy_digest"] != digest(POLICY) or proposal["review_status"] != "accepted" or self.current_evidence_digest(proposal) != proposal["evidence_digest"]:
            raise Conflict("An exact, current approval is required before granting publication")
        import re
        if target != "local" and not re.fullmatch(r"remote:[A-Za-z0-9][A-Za-z0-9_-]*", target):
            raise KnowledgeError("Target must be local or remote:<configured-remote-name>")
        proposal["grant"] = {"target": target, "digest": proposal["approval_digest"], "by": self.identity.name, "at": now()}
        return self.store.put("proposal", proposal_id, proposal, expected)

    @serialized
    def publish(self, proposal_id, attempt_id):
        self.operator()
        proposal = self.proposal(proposal_id)
        space = self.space(proposal["space_id"], True)
        repo = KnowledgeRepo(space["repository"])
        if proposal["policy_digest"] != digest(POLICY) or proposal["review_status"] != "accepted" or proposal.get("grant", {}).get("digest") != proposal["approval_digest"]:
            raise Denied("Approval and a separate local publication grant are required")
        if self.current_evidence_digest(proposal) != proposal["evidence_digest"]:
            raise Conflict("Evidence changed after review")
        existing = next((a for a in self.store.list("attempt") if a["id"] == attempt_id), None)
        target = proposal["grant"]["target"]
        if existing and (existing["proposal_id"] != proposal_id or existing["target"] != target):
            raise Conflict("Publication idempotency key reused")
        attempt = existing or self.store.put("attempt", attempt_id, {"id": attempt_id, "proposal_id": proposal_id, "space_id": space["id"], "base": proposal["base"], "candidate": proposal["candidate"], "target": target, "state": "prepared", "at": now()})
        local_head = repo.head()
        if local_head != proposal["base"] and not repo.contains(proposal["candidate"], local_head):
            raise Conflict("Local baseline advanced; refuse external effects until a new proposal is reviewed")
        if target.startswith("remote:"):
            remote = target.split(":", 1)[1]
            tracking = f"refs/remotes/{remote}/knowledge"
            refs = repo.git("ls-remote", "--refs", remote, "refs/heads/knowledge").decode().strip()
            if refs:
                repo.git("fetch", "--no-tags", remote, f"+refs/heads/knowledge:{tracking}")
                remote_head = repo.git("rev-parse", tracking).decode().strip()
                if not repo.contains(proposal["candidate"], remote_head) and remote_head != proposal["base"]:
                    raise Conflict("Remote baseline advanced; a fresh proposal and review are required")
            if not refs or not repo.contains(proposal["candidate"], remote_head):
                repo.git("push", remote, f"{proposal['candidate']}:refs/heads/knowledge")
            # Never infer delivery from the push exit code; query and fetch the actual ref.
            actual_remote = repo.git("ls-remote", "--refs", remote, "refs/heads/knowledge").decode().split()[0]
            repo.git("fetch", "--no-tags", remote, f"+refs/heads/knowledge:{tracking}")
            if not repo.contains(proposal["candidate"], actual_remote):
                raise Conflict("Remote verification failed")
            for change in proposal["changes"]:
                expected_tree = repo.git("ls-tree", proposal["candidate"], "--", change["path"])
                actual_tree = repo.git("ls-tree", actual_remote, "--", change["path"])
                if expected_tree != actual_tree:
                    raise Conflict("Remote ancestry contains candidate but expected changed content differs")
            attempt["remote_head"] = actual_remote
        head = repo.head()
        # Reconcile Git before retrying: Git may have advanced before the receipt was saved.
        if not repo.contains(proposal["candidate"], head):
            if head != proposal["base"]:
                raise Conflict("Knowledge branch advanced; rebase as a new proposal and review again")
            repo.publish(proposal["base"], proposal["candidate"])
        actual = repo.head()
        if not repo.contains(proposal["candidate"], actual) or repo.documents(proposal["candidate"]) != repo.documents(attempt["candidate"]):
            raise Conflict("Published ancestry or content verification failed")
        attempt.update(state="verified", verified_at=now(), actual_head=actual)
        attempt = self.store.put("attempt", attempt_id, attempt, attempt["version"])
        if space["accepted_head"] == proposal["base"]:
            space["accepted_head"] = proposal["candidate"]
            self.store.put("space", space["id"], space, space["version"])
        if proposal["publication_status"] != "published":
            proposal.update(publication_status="published", published_commit=proposal["candidate"])
            self.store.put("proposal", proposal_id, proposal, proposal["version"])
        team = self._team(space["id"])
        if team is not None:
            attempt = dict(attempt, record=self._sync_team(team))
        return attempt

    @serialized
    def announce(self, task_id, epoch, code_snapshot, scope, previous_commit=None, required_ids=None, offer_id=None):
        task = self.task(task_id)
        self.space(task["space_id"], True)
        if epoch != task["epoch"]:
            raise Conflict("Wrong task session epoch")
        if not isinstance(code_snapshot, dict) or not {"repository", "commit"} <= code_snapshot.keys():
            raise KnowledgeError("Code snapshot requires repository and immutable commit")
        import re
        if not re.fullmatch(r"[0-9a-f]{40,64}", code_snapshot["commit"]):
            raise KnowledgeError("Code snapshot commit must be immutable")
        if "uncommitted" in code_snapshot and not {"base_commit", "paths", "content_digest"} <= code_snapshot["uncommitted"].keys():
            raise KnowledgeError("Incomplete uncommitted code snapshot")
        space = self.space(task["space_id"])
        repo = KnowledgeRepo(space["repository"])
        key = offer_id or identifier()
        inputs = digest({"task_id": task_id, "epoch": epoch, "code_snapshot": code_snapshot, "scope": scope, "previous_commit": previous_commit, "required_ids": required_ids})
        for old in self.store.list("offer"):
            if old["id"] == key:
                if old["input_digest"] != inputs:
                    raise Conflict("Offer idempotency key reused")
                return old
        commit = space["accepted_head"]
        docs = self.documents(space["id"], commit)
        required_ids = required_ids or []
        if not set(required_ids) <= docs.keys():
            raise KnowledgeError("Required context is missing or inaccessible")
        evidence = self.evidence_set(space["id"], docs)
        affected = self.warnings(docs, evidence)
        if set(required_ids) & affected:
            raise KnowledgeError("Required context needs revalidation")
        selected = {key: value for key, value in docs.items() if key in required_ids or (key not in affected and self.applicable(value["document"], code_snapshot, scope, task_id))}
        # Required rules are still subject to applicability; a mismatch must block loading.
        if any(not self.applicable(docs[key]["document"], code_snapshot, scope, task_id) for key in required_ids):
            raise KnowledgeError("Required context does not apply to this task snapshot")
        manifest = [{"id": key, "version": commit, "path": item["path"], "fragment": "whole_document", "sha256": item["sha256"], "bytes": item["bytes"]} for key, item in sorted(selected.items())]
        return self.store.put("offer", key, {"id": key, "task_id": task_id, "epoch": epoch, "space_id": space["id"], "observed_commit": commit, "knowledge_commit": commit, "delivered_commit": None, "previous_commit": previous_commit, "code_snapshot": code_snapshot, "scope": scope, "manifest": manifest, "manifest_digest": digest(manifest), "encoding": "UTF-8", "normalization": "Exact committed bytes; canonical documents use LF, no BOM", "created_at": now(), "input_digest": inputs})

    @staticmethod
    def applicable(document, snapshot, scope, task_id):
        metadata = document["scope"]
        conditions = metadata["conditions"]
        if metadata["level"] == "task" and conditions.get("task_id") != task_id:
            return False
        for key in ("branch", "environment"):
            if key in conditions and scope.get(key) != conditions[key]:
                return False
        if "commit" in conditions and conditions["commit"] != snapshot["commit"]:
            return False
        # Unknown applicability predicates fail closed instead of silently matching.
        return set(conditions) <= {"branch", "environment", "commit", "task_id"}

    def load_offer(self, offer_id):
        offer = self.store.get("offer", offer_id)
        task = self.task(offer["task_id"])
        if task["epoch"] != offer["epoch"]:
            raise Conflict("Offer belongs to an old session; announce again")
        if digest(offer["manifest"]) != offer["manifest_digest"]:
            raise Conflict("Offer manifest digest is corrupt")
        documents = self.documents(task["space_id"], offer["knowledge_commit"])
        evidence = self.evidence_set(task["space_id"], documents)
        affected = self.warnings(documents, evidence)
        payloads = []
        for entry in offer["manifest"]:
            item = documents.get(entry["id"])
            if entry["id"] in affected:
                raise Conflict("Offered knowledge now needs revalidation")
            if not item or entry["version"] != offer["knowledge_commit"] or any(item[field] != entry[field] for field in ("path", "sha256", "bytes")):
                raise Conflict("Context content missing or manifest corrupt")
            space = self.space(task["space_id"])
            payloads.append(KnowledgeRepo(space["repository"]).git("show", f"{offer['knowledge_commit']}:{entry['path']}").decode("utf-8"))
        if offer["delivered_commit"] is None:
            offer["delivered_commit"] = offer["knowledge_commit"]
            offer["delivered_at"] = now()
            try:
                offer = self.store.put("offer", offer_id, offer, offer["version"])
            except Conflict:
                offer = self.store.get("offer", offer_id)
        return offer, payloads

    @serialized
    def acknowledge(self, offer_id, epoch, manifest_digest, request_digest, receipt_id, model_manifest):
        if not self.identity.adapter:
            raise Denied("Only a trusted host adapter can record actual model input")
        offer, _ = self.load_offer(offer_id)
        if epoch != offer["epoch"] or manifest_digest != offer["manifest_digest"] or model_manifest != offer["manifest"]:
            raise Conflict("Wrong session, knowledge version or model input manifest")
        value = {"id": receipt_id, "offer_id": offer_id, "task_id": offer["task_id"], "space_id": offer["space_id"], "epoch": epoch, "manifest": model_manifest, "manifest_digest": manifest_digest, "request_digest": request_digest, "knowledge_commit": offer["delivered_commit"], "assurance": "adapter_recorded_request_input_only"}
        for old in self.store.list("receipt"):
            if old["id"] == receipt_id:
                if any(old.get(key) != val for key, val in value.items()):
                    raise Conflict("Receipt idempotency key reused")
                return old
        return self.store.put("receipt", receipt_id, value)
