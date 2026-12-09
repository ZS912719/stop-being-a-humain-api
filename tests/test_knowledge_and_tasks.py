"""Offline tests for knowledge lifecycle, tasks, backup/restore, and legacy inspection/migration."""

from contextlib import closing
import hashlib
import sqlite3

import pytest

from agent_knowledge_contracts.digest import sha256_hex
from agent_knowledge_local.backup import backup, restore
from agent_knowledge_local.errors import Conflict, Denied, KnowledgeError
from agent_knowledge_local.legacy import inspect_legacy_state, migrate_legacy_state

from conftest import make_document, make_service


def test_knowledge_lifecycle_tasks_feedback_and_offers(tmp_path):
    db_path = tmp_path / "state.sqlite"
    operator = make_service(db_path, operator=True)
    agent = make_service(db_path, operator=False)
    adapter = make_service(db_path, operator=False, adapter=True)

    space = operator.create_space("demo", str(tmp_path / "knowledge.git"), "core", "demo")
    base_head = space["accepted_head"]

    # Task idempotency, lease fencing, and restart epoch.
    t1 = agent.start_task("demo", "Audit task", task_id="task-1")
    t1_retry = agent.start_task("demo", "Audit task", task_id="task-1")
    assert t1["id"] == t1_retry["id"]
    with pytest.raises(Conflict):
        agent.start_task("demo", "Different title", task_id="task-1")

    claimed = agent.claim_task("task-1", t1["version"], seconds=60)
    assert claimed["fence"] == 1
    with pytest.raises(Conflict):
        agent.update_task("task-1", claimed["version"], "in_progress", "bad fence", fence=0)
    updated = agent.update_task("task-1", claimed["version"], "in_progress", "working", fence=1)
    restarted = agent.restart_task("task-1", updated["version"])
    assert restarted["epoch"] != t1["epoch"]

    # Evidence + proposal + advisory feedback + separate review/grant/publish.
    ev = agent.evidence(
        "demo",
        "Observed behavior",
        {
            "repository": "ZS912719/stop-being-a-humain-api",
            "commit": "a" * 40,
            "path": "src/app.py",
            "sha256": sha256_hex(b"print('ok')\n"),
        },
        "Offline unit check",
        ["Fixture only"],
        evidence_id="ev-1",
    )
    doc = make_document("doc-1", [ev["id"]], body="Local execution stores receipts in SQLite.")
    proposal = agent.propose(
        "demo",
        base_head,
        [{"action": "upsert", "path": "notes/doc-1.md", "document": doc}],
        "Record storage rule",
        proposal_id="prop-1",
    )

    fb1 = agent.submit_feedback(
        "fb-1",
        proposal["id"],
        proposal["candidate"],
        proposal["approval_digest"],
        "request_changes",
        [
            {
                "issue_id": "clarity-1",
                "location": "notes/doc-1.md:1",
                "problem": "Clarify scope",
                "impact": "Minor ambiguity",
                "suggested_fix": "Add note",
                "evidence_refs": [ev["id"]],
            }
        ],
        ["Static check"],
    )
    fb2 = agent.submit_feedback(
        "fb-2",
        proposal["id"],
        proposal["candidate"],
        proposal["approval_digest"],
        "accept",
        [],
        ["Static check"],
        supersedes=fb1["id"],
    )
    feedback_view = agent.get_feedback(proposal["id"])
    assert [item["effective"] for item in feedback_view["feedback"]] == [False, True]
    assert feedback_view["feedback"][0]["superseded"] is True
    assert fb2["id"] == "fb-2"

    # Agents cannot review, grant, or publish.
    with pytest.raises(Denied):
        agent.review(proposal["id"], proposal["version"], proposal["approval_digest"], "approve", "No")

    reviewed = operator.review(proposal["id"], proposal["version"], proposal["approval_digest"], "approve", "Verified")
    with pytest.raises(Denied):
        operator.publish(proposal["id"], "pub-attempt-no-grant")

    granted = operator.grant(proposal["id"], reviewed["version"], target="local")
    assert granted["grant"]["target"] == "local"

    published = operator.publish(proposal["id"], "pub-attempt-1")
    published_retry = operator.publish(proposal["id"], "pub-attempt-1")
    assert published["state"] == "verified"
    assert published_retry["actual_head"] == published["actual_head"]

    # Search, impact, offer announce/load, and evidence invalidation.
    found = agent.search("demo", published["actual_head"], "receipts")
    assert len(found) == 1 and found[0]["effective_validity"] == "valid"
    impacted = agent.impact("demo", published["actual_head"], ["src/app.py"])
    assert "doc-1" in impacted

    code_snapshot = {"repository": "ZS912719/stop-being-a-humain-api", "commit": "b" * 40}
    offer = agent.announce("task-1", restarted["epoch"], code_snapshot, {"branch": "main"}, required_ids=["doc-1"])
    loaded_offer, payloads = agent.load_offer(offer["id"])
    assert loaded_offer["delivered_commit"] == published["actual_head"]
    assert len(payloads) == 1

    # Adapter acknowledgement records model-input manifest.
    receipt = adapter.acknowledge(
        offer["id"],
        restarted["epoch"],
        offer["manifest_digest"],
        f"sha256:{sha256_hex(b'req')}",
        "ack-1",
        offer["manifest"],
    )
    assert receipt["assurance"] == "adapter_recorded_request_input_only"

    # Invalidating evidence marks published doc as needs_review and blocks stale offer loading.
    operator.invalidate(ev["id"], ev["version"], "Superseded evidence")
    found_after = agent.search("demo", published["actual_head"], "receipts")
    assert found_after[0]["effective_validity"] == "needs_review"
    with pytest.raises(Conflict):
        agent.load_offer(offer["id"])


def test_backup_restore_and_readonly_legacy_inspect_migrate(tmp_path):
    db_path = tmp_path / "source.sqlite"
    operator = make_service(db_path, operator=True)
    agent = make_service(db_path, operator=False)
    space = operator.create_space("demo", str(tmp_path / "knowledge.git"), "core", "demo")
    ev = agent.evidence(
        "demo",
        "Obs",
        {
            "repository": "ZS912719/stop-being-a-humain-api",
            "commit": "a" * 40,
            "path": "src/a.py",
            "sha256": sha256_hex(b"a"),
        },
        "Check",
        ["None"],
    )
    doc = make_document("doc-unpublished", [ev["id"]], body="Unpublished candidate preserved by backup.")
    prop = agent.propose(
        "demo",
        space["accepted_head"],
        [{"action": "upsert", "path": "notes/unpublished.md", "document": doc}],
        "Draft",
        proposal_id="prop-draft",
    )

    backup_dir = tmp_path / "backup"
    restore_dir = tmp_path / "restored"
    backup(operator, backup_dir)
    restored = restore(backup_dir, restore_dir)
    assert restored["spaces"] == 1

    restored_op = make_service(restore_dir / "state.sqlite", operator=True)
    assert restored_op.proposal(prop["id"])["candidate"] == prop["candidate"]

    # Checkpoint WAL and switch to DELETE journal mode before closing so no WAL/SHM exists prior to inspect.
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()

    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    report = inspect_legacy_state(db_path)
    after_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert report["read_only"] is True
    assert before_sha == after_sha
    assert not (tmp_path / "source.sqlite-wal").exists()
    assert not (tmp_path / "source.sqlite-shm").exists()

    migrated_db = tmp_path / "migrated" / "local.sqlite"
    migration = migrate_legacy_state(db_path, migrated_db)
    assert migration["record_counts"] == report["record_counts"]
    assert migrated_db.is_file()
    with pytest.raises(Conflict):
        migrate_legacy_state(db_path, migrated_db)
