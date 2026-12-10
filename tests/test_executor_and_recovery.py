"""Offline tests for LocalExecutor, Git metadata auditing (#3), recovery, and provider adapters."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from agent_knowledge_contracts.contracts import validate_execution_receipt
from agent_knowledge_local.adapters import invocation, reject_session_switches
from agent_knowledge_local.errors import Conflict, Denied, KnowledgeError, ProcessNotStarted
from agent_knowledge_local.executor import LocalExecutor
from agent_knowledge_local.receipts import ReceiptStore
from agent_knowledge_local.reconcile import ReconcileService
from agent_knowledge_local.store import RecordStore

from conftest import git_run, init_git_repo, make_execution_request, python_stub_client


def test_scoped_write_violation_drift_timeout_and_stop(tmp_path):
    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    store = RecordStore(str(tmp_path / "exec.sqlite"))
    handoff = tmp_path / "handoff"
    executor = LocalExecutor(store, handoff_dir=handoff)

    # 1. Authorized scoped_write succeeds and emits handoff receipt.
    req1 = make_execution_request(request_id="req-ok", base_commit=head, write_mode="scoped_write", allowed_paths=["src/"])
    client1 = python_stub_client("from pathlib import Path; Path('src/new.py').write_text('x = 1\\n', encoding='utf-8')")
    r1 = executor.execute(req1, client1, repo, "write inside src")
    assert r1["status"] == "completed"
    assert r1["requires_human_reconciliation"] is False
    assert r1["replay_permitted"] is False
    assert [a["ref"] for a in r1["artifacts"]] == ["src/new.py"]
    assert (handoff / f"{r1['receipt_id']}.json").is_file()

    # Replaying the same request_id is forbidden.
    with pytest.raises(Conflict):
        executor.execute(req1, client1, repo, "replay")

    # 2. Outside-scope write fails and requires human reconciliation.
    req2 = make_execution_request(request_id="req-outside", base_commit=head, write_mode="scoped_write", allowed_paths=["src/"], issue_number=11)
    client2 = python_stub_client("from pathlib import Path; Path('README.md').write_text('tampered\\n', encoding='utf-8')")
    r2 = executor.execute(req2, client2, repo, "escape src")
    assert r2["status"] == "failed"
    assert r2["requires_human_reconciliation"] is True
    assert [a["ref"] for a in r2["artifacts"]] == ["README.md"]
    assert (repo / "README.md").read_text(encoding="utf-8") == "tampered\n"

    # Reconcile issue 11 before running another request on the same issue.
    ReconcileService(store).resolve(r2["receipt_id"], "confirmed_failed", "Inspected README edit", "operator")

    # 3. Read-only application file modification fails with reconciliation required.
    req3 = make_execution_request(request_id="req-ro-fail", base_commit=head, write_mode="read_only", issue_number=12)
    client3 = python_stub_client("from pathlib import Path; Path('src/app.py').write_text('mutated\\n', encoding='utf-8')")
    r3 = executor.execute(req3, client3, repo, "read only")
    assert r3["status"] == "failed"
    assert r3["requires_human_reconciliation"] is True

    # 4. Timeout yields uncertain_execution.
    req4 = make_execution_request(request_id="req-timeout", base_commit=head, write_mode="read_only", issue_number=13)
    client4 = python_stub_client("import time; time.sleep(5)")
    r4 = executor.execute(req4, client4, repo, "slow", timeout=0.3)
    assert r4["status"] == "uncertain_execution"
    assert r4["requires_human_reconciliation"] is True
    assert r4["replay_permitted"] is False

    # 5. Stopped before modifications yields canceled; stopped after modifications yields uncertain_execution.
    req5 = make_execution_request(request_id="req-cancel", base_commit=head, write_mode="read_only", issue_number=14)
    r5 = executor.execute(req5, python_stub_client("import time; time.sleep(5)"), repo, "cancel", stopped=lambda: True)
    assert r5["status"] == "canceled"
    assert r5["requires_human_reconciliation"] is False

    # 6. ProcessNotStarted fails cleanly without reconciliation.
    req6 = make_execution_request(request_id="req-no-exe", base_commit=head, write_mode="read_only", issue_number=15)
    r6 = executor.execute(req6, {"kind": "codex", "command": [str(tmp_path / "missing-exe")], "args": []}, repo, "missing")
    assert r6["status"] == "failed"
    assert r6["requires_human_reconciliation"] is False

    # 7. Approval mode and base_commit drift enforcement.
    unapproved = make_execution_request(
        request_id="req-unapproved", base_commit=head, write_mode="read_only", issue_number=16, approval_mode="none"
    )
    with pytest.raises(Denied):
        executor.execute(unapproved, python_stub_client("pass"), repo, "unapproved")

    drifted = make_execution_request(request_id="req-drift", base_commit="0" * 40, write_mode="read_only", issue_number=17)
    with pytest.raises(Conflict):
        executor.execute(drifted, python_stub_client("pass"), repo, "drift")


def test_git_metadata_audit_and_worktree_detection_issue_3(tmp_path):
    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    store = RecordStore(str(tmp_path / "git-audit.sqlite"))
    executor = LocalExecutor(store)

    # 1. read_only child mutating .git/config must fail with reconciliation and preserve evidence.
    req1 = make_execution_request(request_id="git-cfg-ro", base_commit=head, write_mode="read_only", issue_number=101)
    c1 = python_stub_client("import subprocess; subprocess.run(['git', 'config', 'audit.fixture', 'modified'], check=True)")
    r1 = executor.execute(req1, c1, repo, "mutate git config")
    assert r1["status"] == "failed"
    assert r1["requires_human_reconciliation"] is True
    assert r1["replay_permitted"] is False
    assert any(a["kind"] == "git_metadata" and a["ref"] == ".git/config" for a in r1["artifacts"])
    assert git_run(repo, "config", "audit.fixture").stdout.strip() == "modified"
    validate_execution_receipt(r1)

    # 2. scoped_write child mutating .git/config must also fail even when workspace edits are in allowed_paths.
    req2 = make_execution_request(
        request_id="git-cfg-scoped", base_commit=head, write_mode="scoped_write", allowed_paths=["src/"], issue_number=102
    )
    c2 = python_stub_client(
        "from pathlib import Path; import subprocess; "
        "Path('src/ok.py').write_text('x=1\\n', encoding='utf-8'); "
        "subprocess.run(['git', 'config', 'audit.scoped', 'yes'], check=True)"
    )
    r2 = executor.execute(req2, c2, repo, "scoped plus git config")
    assert r2["status"] == "failed"
    assert r2["requires_human_reconciliation"] is True
    refs2 = {(a["kind"], a["ref"]) for a in r2["artifacts"]}
    assert ("workspace_file", "src/ok.py") in refs2
    assert ("git_metadata", ".git/config") in refs2

    # 3. Hooks and refs mutations in read_only mode are detected.
    req3 = make_execution_request(request_id="git-hook-ref", base_commit=head, write_mode="read_only", issue_number=103)
    c3 = python_stub_client(
        "from pathlib import Path; import subprocess; "
        "Path('.git/hooks/pre-commit').write_text('#!/bin/sh\\nexit 0\\n', encoding='utf-8'); "
        "subprocess.run(['git', 'branch', 'audit-side-branch'], check=True)"
    )
    r3 = executor.execute(req3, c3, repo, "hook and branch")
    assert r3["status"] == "failed"
    assert r3["requires_human_reconciliation"] is True
    refs3 = {a["ref"] for a in r3["artifacts"]}
    assert ".git/hooks/pre-commit" in refs3
    assert ".git/refs/heads/audit-side-branch" in refs3

    # 4. Benign read-only git status completes cleanly without index stat-cache false positives.
    req4 = make_execution_request(request_id="git-status-clean", base_commit=head, write_mode="read_only", issue_number=104)
    c4 = python_stub_client("import subprocess; subprocess.run(['git', 'status'], check=True, capture_output=True)")
    r4 = executor.execute(req4, c4, repo, "benign git status")
    assert r4["status"] == "completed"
    assert r4["requires_human_reconciliation"] is False
    assert r4["artifacts"] == []

    # 5. Staging mutation (git rm --cached) is caught via .git/index:staged-entries.
    req5 = make_execution_request(request_id="git-index-stage", base_commit=head, write_mode="read_only", issue_number=105)
    c5 = python_stub_client("import subprocess; subprocess.run(['git', 'rm', '--cached', 'README.md'], check=True, capture_output=True)")
    r5 = executor.execute(req5, c5, repo, "mutate staged index")
    assert r5["status"] == "failed"
    assert r5["requires_human_reconciliation"] is True
    assert any(a["kind"] == "git_metadata" and a["ref"] == ".git/index:staged-entries" for a in r5["artifacts"])

    # 6. Linked git worktree (.git file pointing to external gitdir + commondir) is audited safely.
    wt = tmp_path / "worktree"
    git_run(repo, "worktree", "add", str(wt), "-b", "wt-branch")
    wt_head = git_run(wt, "rev-parse", "HEAD").stdout.strip()
    req6 = make_execution_request(request_id="git-worktree", base_commit=wt_head, write_mode="read_only", issue_number=106)
    c6 = python_stub_client("import subprocess; subprocess.run(['git', 'config', 'audit.worktree', 'changed'], check=True)")
    r6 = executor.execute(req6, c6, wt, "worktree config")
    assert r6["status"] == "failed"
    assert r6["requires_human_reconciliation"] is True
    assert any(a["kind"] == "git_metadata" and a["ref"] == ".git/common/config" for a in r6["artifacts"])
    validate_execution_receipt(r6)


def test_simultaneous_reservation_live_preservation_and_host_death(tmp_path):
    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    db_path = tmp_path / "race.sqlite"
    store = RecordStore(str(db_path))

    # Concurrent starts on the same issue serialize so exactly 1 launches and 1 gets Conflict.
    barrier = threading.Barrier(2)
    entered = threading.Event()
    release = threading.Event()

    def slow_runner(argv, cwd, stdin, timeout, stop_fn, on_started=None, env=None):
        if on_started:
            on_started(os.getpid())
        entered.set()
        release.wait(timeout=10)
        return {"stdout": "", "stderr": "", "exit_code": 0, "pid": os.getpid(), "reason": None, "duration_seconds": 0.05}

    outcomes = []
    errors = []

    def run_worker(req_id):
        try:
            req = make_execution_request(request_id=req_id, base_commit=head, write_mode="read_only", issue_number=201)
            barrier.wait(timeout=5)
            outcomes.append(LocalExecutor(RecordStore(str(db_path)), runner=slow_runner).execute(req, python_stub_client("pass"), repo, "p"))
        except Conflict as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_worker, args=("race-1",))
    t2 = threading.Thread(target=run_worker, args=("race-2",))
    t1.start()
    t2.start()
    assert entered.wait(timeout=5)

    # While live attempt runs, reconcile list and export_handoff must preserve it without materializing uncertain_execution.
    assert ReconcileService(store).list_pending()["execution_receipts"] == []
    exported = ReceiptStore(store).export_handoff(tmp_path / "handoff-live")
    assert exported["count"] == 0

    release.set()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert len(outcomes) == 1
    assert len(errors) == 1

    # Simulated abrupt host termination via a real subprocess that dies before finalizing.
    script = (
        "import json, sys, time; "
        "from pathlib import Path; "
        "from agent_knowledge_local.store import RecordStore; "
        "from agent_knowledge_local.receipts import ReceiptStore, safe_process_identity; "
        "import os; "
        "store = RecordStore(sys.argv[1]); "
        "req = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8')); "
        "pid = os.getpid(); "
        "ReceiptStore(store).reserve_attempt(req, {"
        "'id': 'exec-hostdeath1', 'request_id': req['request_id'], 'task_ref': {"
        "'repository': req['task_ref']['repository'], 'issue_number': req['task_ref']['issue_number'], "
        "'task_digest': req['task_ref']['task_digest']}, 'executor': req['executor'], "
        "'knowledge_ref_used': None, 'owner_pid': pid, 'owner_process_identity': safe_process_identity(pid), "
        "'status': 'launched', 'started_at': '2026-12-09T00:00:00Z'}); "
        "print('READY', flush=True); "
        "time.sleep(30)"
    )
    req_file = tmp_path / "host-death-req.json"
    req_death = make_execution_request(request_id="req-host-death", base_commit=head, write_mode="read_only", issue_number=202)
    req_file.write_text(json.dumps(req_death), encoding="utf-8")

    env = dict(os.environ)
    repo_root = Path(__file__).resolve().parent.parent
    env["PYTHONPATH"] = os.pathsep.join(
        [str(repo_root / "packages" / "shared-contracts"), str(repo_root / "packages" / "local-execution")]
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(db_path), str(req_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        ready_line = proc.stdout.readline().strip()
        assert ready_line == "READY"
        # While child owner is alive, reconcile must NOT materialize it.
        assert ReconcileService(store).list_pending()["execution_receipts"] == []
    finally:
        proc.kill()
        proc.wait(timeout=10)

    pending = ReconcileService(store).list_pending()["execution_receipts"]
    assert len(pending) == 1
    assert pending[0]["receipt_id"] == "exec-hostdeath1"
    assert pending[0]["status"] == "uncertain_execution"
    assert pending[0]["replay_permitted"] is False

    # Replay or new request on issue 202 is blocked until human reconciliation.
    with pytest.raises(Conflict):
        LocalExecutor(store).execute(
            make_execution_request(request_id="req-after-death", base_commit=head, write_mode="read_only", issue_number=202),
            python_stub_client("pass"),
            repo,
            "blocked",
        )

    resolved = ReconcileService(store).resolve("exec-hostdeath1", "confirmed_abandoned", "Verified host died", "operator")
    assert resolved["preserved_receipt_status"] == "uncertain_execution"

    # Replaying exact same request_id remains forbidden even after reconciliation.
    with pytest.raises(Conflict):
        LocalExecutor(store).execute(req_death, python_stub_client("pass"), repo, "replay")

    # A new request_id on issue 202 is now unblocked.
    fresh = LocalExecutor(store).execute(
        make_execution_request(request_id="req-fresh-202", base_commit=head, write_mode="read_only", issue_number=202),
        python_stub_client("pass"),
        repo,
        "fresh",
    )
    assert fresh["status"] == "completed"


def test_provider_adapters_argv_and_forbidden_switches():
    expected_ro = {
        "codex": ("--sandbox", "read-only"),
        "claude": ("--permission-mode", "dontAsk"),
        "deepseek": ("--approval-policy", "never"),
        "antigravity": ("--output-format", "json"),
        "opencode": ("run", "--standalone"),
    }
    expected_sw = {
        "codex": ("--sandbox", "workspace-write"),
        "claude": ("--permission-mode", "acceptEdits"),
        "deepseek": ("--approval-policy", "on-request"),
        "antigravity": ("--output-format", "json"),
        "opencode": ("run", "--standalone"),
    }
    for kind, tokens in expected_ro.items():
        client = {"kind": kind, "command": ["stub"], "args": []}
        reject_session_switches(client)
        argv_ro, _ = invocation(client, "prompt", write_mode="read_only")
        argv_sw, _ = invocation(client, "prompt", write_mode="scoped_write")
        for token in tokens:
            assert token in argv_ro
        for token in expected_sw[kind]:
            assert token in argv_sw

    for bad_client in [
        {"kind": "codex", "command": ["codex"], "args": ["--dangerously-bypass-approvals-and-sandbox"]},
        {"kind": "codex", "command": ["codex"], "args": ["resume"]},
        {"kind": "claude", "command": ["claude"], "args": ["--permission-mode", "bypassPermissions"]},
        {"kind": "claude", "command": ["claude"], "args": ["-r"]},
        {"kind": "deepseek", "command": ["dsh"], "args": ["--remote"]},
        {"kind": "antigravity", "command": ["agy"], "args": ["--resume"]},
        {"kind": "opencode", "command": ["opencode"], "args": ["--auto"]},
    ]:
        with pytest.raises(KnowledgeError):
            reject_session_switches(bad_client)
