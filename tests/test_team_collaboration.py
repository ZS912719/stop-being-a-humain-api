"""Regression tests for team onboarding, preflight, leases, broadcasts, and Issues #4 and #5."""

import os
from pathlib import Path
import time

import pytest

from agent_knowledge_local.errors import Conflict, Denied, KnowledgeError
from agent_knowledge_local.team import MARKER, covers, overlap

from conftest import make_service


def _setup_team_with_members(tmp_path):
    db_path = tmp_path / "team.sqlite"
    operator = make_service(db_path, operator=True)
    operator.create_space("demo", str(tmp_path / "knowledge.git"), "core", "demo")
    operator.configure_team("demo", "Coordinate local plugin work safely")

    author = make_service(db_path, operator=False, agent_id="author")
    reviewer = make_service(db_path, operator=False, agent_id="reviewer")

    auth_req = author.request_membership("demo", "Developer", "Edit src", ["src"], ["develop"])
    rev_req = reviewer.request_membership("demo", "Reviewer", "Review src", ["src"], ["develop", "review"])

    operator.confirm_membership("demo", "author", auth_req["input_digest"])
    operator.confirm_membership("demo", "reviewer", rev_req["input_digest"])
    return db_path, operator, author, reviewer


def test_onboarding_preflight_concurrency_leases_broadcast_and_record_recovery(tmp_path):
    db_path, operator, author, reviewer = _setup_team_with_members(tmp_path)

    unconfirmed = make_service(db_path, operator=False, agent_id="unconfirmed")
    with pytest.raises(Denied):
        unconfirmed.preflight_work("demo", "feat-x", "Title", ["src"], "Accept")

    with pytest.raises(Denied):
        author.preflight_work("demo", "feat-x", "Title", ["docs"], "Accept", "develop")

    with pytest.raises(Denied):
        author.preflight_work("demo", "feat-x", "Title", ["src"], "Accept", "review")

    check1 = author.preflight_work("demo", "feat-a", "Feature A", ["src/a.py"], "Tests pass")
    check2 = author.preflight_work("demo", "feat-b", "Feature B", ["src/b.py"], "Tests pass")

    operator.decide_work(check1["id"], check1["input_digest"], "approve", "Approved A")
    operator.decide_work(check2["id"], check2["input_digest"], "approve", "Approved B")

    started = author.begin_work(check1["id"], seconds=60)
    assert started["already_started"] is False
    assert started["fence"] == 1

    # Second concurrent preflight on the same snapshot cannot start once team state changed.
    with pytest.raises(Conflict):
        author.begin_work(check2["id"], seconds=60)

    renewed = author.renew_work("demo", check1["id"], fence=1, seconds=120)
    assert renewed["fence"] == 2

    with pytest.raises(Conflict):
        author.finish_work(
            "demo",
            check1["id"],
            fence=1,
            outcome="delivered",
            summary="Done",
            artifact={"repository": "ZS912719/stop-being-a-humain-api", "commit": "a" * 40},
            checks=["pytest passed"],
            limitations=["offline only"],
        )

    finished = author.finish_work(
        "demo",
        check1["id"],
        fence=2,
        outcome="delivered",
        summary="Done",
        artifact={"repository": "ZS912719/stop-being-a-humain-api", "commit": "a" * 40},
        checks=["pytest passed"],
        limitations=["offline only"],
    )
    assert finished["status"] == "delivered"

    # Idempotent retry does not rebroadcast.
    retried = author.finish_work(
        "demo",
        check1["id"],
        fence=2,
        outcome="delivered",
        summary="Done",
        artifact={"repository": "ZS912719/stop-being-a-humain-api", "commit": "a" * 40},
        checks=["pytest passed"],
        limitations=["offline only"],
    )
    assert retried["completion_digest"] == finished["completion_digest"]

    # Sender is excluded; reviewer receives persisted broadcast.
    assert author.team_inbox("demo")["messages"] == []
    reviewer_inbox = reviewer.team_inbox("demo")["messages"]
    assert len(reviewer_inbox) == 1
    assert reviewer_inbox[0]["type"] == "information"
    assert reviewer_inbox[0]["sender"] == "author"
    reviewer.acknowledge_team_message("demo", reviewer_inbox[0]["id"])

    # Unmanaged TEAM_KNOWLEDGE.md is preserved and recovers when removed.
    record_path = Path(finished["record"]["path"])
    assert record_path.read_text(encoding="utf-8").startswith(MARKER)
    record_path.write_text("# User manual note\n", encoding="utf-8")
    status_blocked = author.team_status("demo")
    assert status_blocked["record"]["current"] is False
    assert record_path.read_text(encoding="utf-8") == "# User manual note\n"

    record_path.unlink()
    status_recovered = author.team_status("demo")
    assert status_recovered["record"]["current"] is True
    assert record_path.read_text(encoding="utf-8").startswith(MARKER)

    # Reconcile work cancels unresolved running work.
    check3 = author.preflight_work("demo", "feat-c", "Feature C", ["src/c.py"], "Tests pass")
    operator.decide_work(check3["id"], check3["input_digest"], "approve", "Approved C")
    author.begin_work(check3["id"], seconds=60)
    reconciled = operator.reconcile_work("demo", check3["id"], "Inspected interrupted run")
    assert reconciled["record"]["current"] is True
    assert author.team_status("demo")["active_work"] == []


def test_overlap_case_sensitivity_and_strict_covers_issue_4(tmp_path):
    assert overlap(["src/Foo.py"], ["src/foo.py"], case_sensitive=False) is True
    assert overlap(["src/Foo.py"], ["src/foo.py"], case_sensitive=True) is False
    assert overlap(["src/Foo.py"], ["src/foo.py"]) is (os.name == "nt")

    assert overlap(["src/App"], ["src/app/main.py"], case_sensitive=False) is True
    assert overlap(["src/App"], ["src/app/main.py"], case_sensitive=True) is False
    assert overlap(["src/a.py"], ["src/ab.py"], case_sensitive=False) is False
    assert overlap(["*"], ["src/anything.py"], case_sensitive=True) is True

    # Membership boundary covers() remains strictly case-sensitive on all platforms.
    assert covers(["src/App"], ["src/app/main.py"]) is False
    assert covers(["src/App"], ["src/App/main.py"]) is True

    if os.name == "nt":
        case_probe = tmp_path / "case_probe"
        case_probe.mkdir()
        (case_probe / "Foo.py").write_text("fixture", encoding="utf-8")
        assert (case_probe / "foo.py").exists()

        _, operator, author, reviewer = _setup_team_with_members(tmp_path)
        first = author.preflight_work("demo", "feat-upper", "Upper", ["src/Foo.py"], "Pass")
        operator.decide_work(first["id"], first["input_digest"], "approve", "Ok")
        author.begin_work(first["id"], seconds=60)

        second = reviewer.preflight_work(
            "demo", "feat-lower", "Lower", ["src/foo.py"], "Review", capability="review"
        )
        assert len(second["conflicts"]) == 1
        assert second["conflicts"][0]["feature_key"] == "feat-upper"
        with pytest.raises(KnowledgeError):
            operator.decide_work(second["id"], second["input_digest"], "approve", "Missing override", "")
        approved = operator.decide_work(
            second["id"], second["input_digest"], "approve", "Intentional", "Reviewed case alias"
        )
        assert approved["decision"] == "approve"


def test_padded_business_key_idempotency_and_approval_gating_issue_5(tmp_path):
    _, operator, author, reviewer = _setup_team_with_members(tmp_path)

    args = (
        "demo",
        "reviewer",
        " instruction-key ",
        "audit-feature",
        "Audit feature",
        ["src/file.py"],
        "Verify isolated fixture",
    )
    first = author.send_team_instruction(*args)
    second = author.send_team_instruction(*args)
    third = author.send_team_instruction(
        "demo", "reviewer", "instruction-key", "audit-feature", "Audit feature", ["src/file.py"], "Verify isolated fixture"
    )

    assert first["business_key"] == "instruction-key"
    assert first["id"] == second["id"] == third["id"]
    inbox = reviewer.team_inbox("demo")["messages"]
    assert len(inbox) == 1
    assert inbox[0]["status"] == "awaiting_approval"

    with pytest.raises(Conflict):
        author.send_team_instruction(
            "demo",
            "reviewer",
            " instruction-key ",
            "audit-feature",
            "Different title",
            ["src/file.py"],
            "Verify isolated fixture",
        )

    with pytest.raises(KnowledgeError):
        author.send_team_instruction(
            "demo", "reviewer", "   ", "audit-feature", "Title", ["src/file.py"], "Accept"
        )

    # Distinct sender can use the same logical business key independently.
    peer_msg = reviewer.send_team_instruction(
        "demo", "author", " instruction-key ", "peer-feature", "Peer task", ["src/other.py"], "Verify peer"
    )
    assert peer_msg["id"] != first["id"]

    # Reading/acknowledging an instruction cannot approve or start it.
    with pytest.raises(Denied):
        reviewer.acknowledge_team_message("demo", first["id"])

    check = reviewer.preflight_work(
        "demo",
        "audit-feature",
        "Audit feature",
        ["src/file.py"],
        "Verify isolated fixture",
        capability="develop",
        message_id=first["id"],
    )
    operator.decide_work(check["id"], check["input_digest"], "approve", "Approved by operator")
    work = reviewer.begin_work(check["id"], seconds=60)
    assert work["message_id"] == first["id"]
