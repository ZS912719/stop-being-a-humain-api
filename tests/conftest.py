"""Shared offline isolation helpers and fixtures for ak-local regression tests."""

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys

import pytest

import agent_knowledge_contracts
import agent_knowledge_local
from agent_knowledge_contracts.digest import sha256_hex
from agent_knowledge_local.service import Identity, Service
from agent_knowledge_local.store import RecordStore

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True, scope="session")
def verify_in_repo_packages():
    """Ensure tests import packages from this checkout rather than an external editable install."""
    expected_root = (REPO_ROOT / "packages").resolve()
    for module in (agent_knowledge_contracts, agent_knowledge_local):
        module_path = Path(module.__file__).resolve()
        assert expected_root in module_path.parents, (
            f"Expected {module.__name__} to import from {expected_root}, got {module_path}"
        )


def clean_offline_env(extra=None):
    """Return a clean environment dictionary with GitHub tokens stripped."""
    env = dict(os.environ)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "AK_DATABASE_URL", "AK_AGENT_ID"):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def git_run(repo_path, *args, check=True):
    """Run a local git command inside an isolated temporary repository."""
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=15,
    )


def init_git_repo(repo_path, files=None):
    """Initialize a temporary Git repository with an initial commit and return its HEAD SHA."""
    repo_path = Path(repo_path)
    repo_path.mkdir(parents=True, exist_ok=True)
    git_run(repo_path, "init")
    git_run(repo_path, "config", "user.email", "test@example.invalid")
    git_run(repo_path, "config", "user.name", "Local Test")
    initial_files = files or {"README.md": "fixture\n", "src/app.py": "print('ok')\n"}
    for rel_path, content in initial_files.items():
        target = repo_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    git_run(repo_path, "add", ".")
    git_run(repo_path, "commit", "-m", "chore: initial fixture")
    return git_run(repo_path, "rev-parse", "HEAD").stdout.strip()


def make_service(db_path, *, operator=False, adapter=False, agent_id=None, owner_name=None):
    """Create an isolated Service backed by a temporary SQLite database."""
    base_identity = Identity.local(operator=operator, adapter=adapter)
    identity = replace(
        base_identity,
        name=owner_name or base_identity.name,
        agent_id=agent_id,
    )
    return Service(RecordStore(str(db_path)), identity)


def make_document(
    doc_id,
    evidence_ids,
    *,
    body="Verified local observation.",
    doc_type="observation",
    access=None,
    level="team",
    conditions=None,
    commit="a" * 40,
    paths=None,
    relations=None,
    validity="valid",
):
    """Build a valid knowledge document dictionary for proposal tests."""
    owner = Identity.local().name
    return {
        "id": doc_id,
        "type": doc_type,
        "body": body,
        "scope": {
            "team": "core",
            "project": "demo",
            "visibility": "shared",
            "access": access or [owner],
            "level": level,
            "conditions": conditions or {},
        },
        "source": {
            "repository": "ZS912719/stop-being-a-humain-api",
            "branch": "main",
            "commit": commit,
            "paths": paths or ["src/app.py"],
            "implementation_version": "0.2.0",
        },
        "evidence": list(evidence_ids),
        "limitations": ["Offline test fixture only."],
        "created_at": "2026-12-09T00:00:00Z",
        "modified_at": "2026-12-09T00:00:00Z",
        "reviewed_at": None,
        "relations": relations or [],
        "validity": validity,
    }


def make_execution_request(
    *,
    request_id,
    base_commit,
    write_mode="read_only",
    allowed_paths=None,
    client_kind="codex",
    issue_number=10,
    approval_mode="explicit_operator_grant",
):
    """Build a valid v1 execution-request payload targeting an isolated fixture commit."""
    return {
        "contract_type": "execution-request",
        "contract_version": "1.0",
        "request_id": request_id,
        "task_ref": {
            "repository": "ZS912719/stop-being-a-humain-api",
            "issue_number": issue_number,
            "issue_updated_at": "2026-12-09T00:00:00Z",
            "task_digest": f"sha256:{sha256_hex(request_id.encode('utf-8'))}",
        },
        "accountable_github_user": "ZS912719",
        "executor": {
            "worker_id": "local-test-worker",
            "device_id": "local-test-workstation",
        },
        "workspace_boundary": {
            "workspace_scope": "repo-branch:test",
            "base_commit": base_commit,
            "allowed_paths": list(allowed_paths or ([] if write_mode == "read_only" else ["src/"])),
            "write_mode": write_mode,
        },
        "permission_boundary": {
            "role": "author",
            "client_kind": client_kind,
            "approval_mode": approval_mode,
            "network_required_for_local_run": False,
        },
        "knowledge_ref": None,
        "authorized_at": "2026-12-09T00:01:00Z",
    }


def python_stub_client(code, *, kind="codex"):
    """Return a client configuration executing a local Python snippet without shell wrapping."""
    return {
        "kind": kind,
        "command": [sys.executable, "-c", code],
        "args": [],
    }
