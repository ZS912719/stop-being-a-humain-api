"""Offline tests for bounded local scheduler, OpenCode config generation, and static import boundaries."""

import ast
import json
import os
from pathlib import Path

from agent_knowledge_contracts.digest import sha256_hex
from agent_knowledge_local.opencode import build_config
from agent_knowledge_local.scheduler import Scheduler

from conftest import init_git_repo, make_document, make_service

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_managed_scheduler_bounded_round_with_local_stubs(tmp_path):
    db_path = tmp_path / "sched.sqlite"
    source_repo = tmp_path / "source_repo"
    source_head = init_git_repo(source_repo)

    operator = make_service(db_path, operator=True)
    space = operator.create_space("demo", str(tmp_path / "knowledge.git"), "core", "demo")
    operator.configure_team("demo", "Bounded local advisory run")

    author = make_service(db_path, operator=False, agent_id="sched-author")
    reviewer = make_service(db_path, operator=False, agent_id="sched-reviewer")
    a_req = author.request_membership("demo", "Author", "Draft notes", ["src"], ["develop"])
    r_req = reviewer.request_membership("demo", "Reviewer", "Review notes", ["src"], ["review"])
    operator.confirm_membership("demo", "sched-author", a_req["input_digest"])
    operator.confirm_membership("demo", "sched-reviewer", r_req["input_digest"])

    unattended = operator.configure_unattended("demo", True, 0, "Approved bounded test run")
    revision = unattended["unattended"]["revision"]

    config = {
        "state": str(db_path),
        "space_id": "demo",
        "source": str(source_repo),
        "task": "Audit src/app.py and submit advisory proposal",
        "feature_key": "sched-audit",
        "scope": ["src"],
        "unattended_revision": revision,
        "max_rounds": 2,
        "max_attempts": 2,
        "poll_interval": 1,
        "lease_seconds": 30,
        "author_timeout": 60,
        "reviewer_timeout": 60,
        "total_timeout": 300,
        "author": {
            "kind": "codex",
            "agent_id": "sched-author",
            "command": ["stub-author"],
            "args": [],
            "cwd": str(source_repo),
            "environment": {},
        },
        "reviewer": {
            "kind": "claude",
            "agent_id": "sched-reviewer",
            "command": ["stub-reviewer"],
            "args": [],
            "cwd": str(source_repo),
            "environment": {},
        },
    }

    run_dir = tmp_path / "run"

    def stub_runner(argv, cwd, stdin, timeout, poll, on_started=None, env=None):
        if on_started:
            on_started(os.getpid())
        current_run = operator.mailbox_run(scheduler.run_id)
        phase = current_run["state"]["phase"]
        prop_id = f"{scheduler.run_id}-r1-proposal"
        fb_id = f"{scheduler.run_id}-r1-feedback"
        if phase == "author":
            worker = make_service(db_path, operator=False, agent_id="sched-author")
            ev = worker.evidence(
                "demo",
                "Stub author observation",
                {
                    "repository": "ZS912719/stop-being-a-humain-api",
                    "commit": source_head,
                    "path": "src/app.py",
                    "sha256": sha256_hex(b"print('ok')\n"),
                },
                "Stub check",
                ["Stub only"],
                evidence_id="ev-sched-1",
            )
            doc = make_document("doc-sched-1", [ev["id"]], commit=source_head, body="Stub scheduler finding.")
            worker.propose(
                "demo",
                space["accepted_head"],
                [{"action": "upsert", "path": "notes/sched.md", "document": doc}],
                "Initial stub proposal",
                proposal_id=prop_id,
            )
        else:
            worker = make_service(db_path, operator=False, agent_id="sched-reviewer")
            packet = worker.review_packet(prop_id)
            prop = packet["proposal"]
            worker.submit_feedback(
                fb_id,
                prop_id,
                prop["candidate"],
                prop["approval_digest"],
                "accept",
                [],
                ["Offline stub review only"],
            )
        return {
            "stdout": json.dumps({"session_id": f"stub-{phase}", "usage": {"input_tokens": 10, "output_tokens": 5}}),
            "stderr": "",
            "exit_code": 0,
            "pid": os.getpid(),
            "reason": None,
            "duration_seconds": 0.01,
        }

    scheduler = Scheduler.create(run_dir, config, runner=stub_runner)
    dry = scheduler.step(dry_run=True)
    assert dry["dry_run"] is True
    assert dry["status"] == "ready"

    after_author = scheduler.step()
    assert after_author["phase"] == "reviewer"
    assert after_author["status"] == "ready"

    after_reviewer = scheduler.step()
    assert after_reviewer["status"] == "awaiting_operator_review"

    # Accepted knowledge baseline must remain untouched until explicit human review/grant/publish.
    assert operator.space("demo")["accepted_head"] == space["accepted_head"]
    team_view = operator.team_status("demo")
    assert team_view["active_work"] == []
    feedback = operator.get_feedback(f"{scheduler.run_id}-r1-proposal")
    assert feedback["feedback"][0]["recommendation"] == "accept"


def test_opencode_config_does_not_create_database(tmp_path):
    missing_db = tmp_path / "never_created.sqlite"
    v2 = build_config(str(missing_db), "oc-dev", "ak-local", 2, module="agent_knowledge_local")
    v1 = build_config(str(missing_db), "oc-dev", "ak-local", 1, module="agent_knowledge_local")
    assert not missing_db.exists()
    assert v2["mcp"]["servers"]["ak-local"]["codemode"] is False
    assert v2["mcp"]["servers"]["ak-local"]["environment"]["AK_DATABASE_URL"] == str(missing_db.resolve())
    assert v1["mcp"]["ak-local"]["enabled"] is True


def test_static_package_import_boundaries():
    contracts_dir = REPO_ROOT / "packages" / "shared-contracts" / "agent_knowledge_contracts"
    local_dir = REPO_ROOT / "packages" / "local-execution" / "agent_knowledge_local"

    for path in contracts_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in {"agent_knowledge_local", "agent_knowledge", "yaml", "psycopg", "pytest"}, (
                        f"Forbidden import {alias.name} in {path}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in {"agent_knowledge_local", "agent_knowledge", "yaml", "psycopg", "pytest"}, (
                    f"Forbidden from-import {node.module} in {path}"
                )

    for path in local_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root != "agent_knowledge", f"Forbidden legacy import {alias.name} in {path}"
                    assert "github" not in root.lower(), f"Forbidden GitHub import {alias.name} in {path}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root != "agent_knowledge", f"Forbidden legacy import {node.module} in {path}"
                assert "github" not in root.lower(), f"Forbidden GitHub import {node.module} in {path}"
