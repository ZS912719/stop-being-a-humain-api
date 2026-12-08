"""Static security invariants for GitHub Actions workflow and repository policy config."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_workflow_enforces_cache_isolation_permissions_and_injection_safety() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "issue-acceptance.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_text)

    assert wf["cache-mode"] == "none"
    assert wf["permissions"] == {}
    on_section = wf.get("on") if "on" in wf else wf.get(True)
    assert isinstance(on_section, dict)
    assert "issues" in on_section
    assert "issue_comment" in on_section
    assert "workflow_dispatch" in on_section
    assert wf["concurrency"]["cancel-in-progress"] is True

    jobs = wf["jobs"]
    assert set(jobs.keys()) == {"collect", "test", "review", "publish"}

    for job_name, job in jobs.items():
        assert job["cache-mode"] == "none", f"{job_name} must enforce cache-mode: none"
        perms = job.get("permissions", {})
        assert "write" not in str(perms.get("contents", "")), f"{job_name} cannot have contents: write"
        assert "write" not in str(perms.get("pull-requests", "")), f"{job_name} cannot have pull-requests: write"
        if job_name != "publish":
            assert perms.get("issues") != "write", f"{job_name} must not have issues: write"

        for step in job.get("steps", []):
            uses = str(step.get("uses", ""))
            if uses.startswith("actions/checkout@"):
                assert step.get("with", {}).get("persist-credentials") is False
            if uses.startswith("actions/setup-python@"):
                assert "cache" not in step.get("with", {})
            run_script = str(step.get("run", ""))
            assert "${{" not in run_script, f"Disallowed expression interpolation in {job_name} run step"

    assert "DEEPSEEK_API_KEY" not in yaml.safe_dump(jobs["collect"])
    assert "DEEPSEEK_API_KEY" not in yaml.safe_dump(jobs["test"])
    assert "DEEPSEEK_API_KEY" not in yaml.safe_dump(jobs["publish"])
    assert "secrets.DEEPSEEK_API_KEY" in yaml.safe_dump(jobs["review"])


def test_policy_config_matches_confirmed_boundaries() -> None:
    cfg = json.loads((REPO_ROOT / ".github" / "issue-acceptance-config.json").read_text(encoding="utf-8"))
    assert cfg["repository"] == "ZS912719/stop-being-a-humain-api"
    assert cfg["default_branch"] == "main"
    assert cfg["scope"]["all_issues"] is True
    assert cfg["scope"]["initial_issue_duplicate_check"] is True
    assert cfg["scope"]["all_followup_comments"] is True
    assert cfg["label_policy"]["review_label"] == "acceptance-review"
    assert cfg["provider"]["name"] == "deepseek"
    assert cfg["provider"]["model"] == "deepseek-v4.1-flash"
    assert cfg["provider"]["secret_name"] == "DEEPSEEK_API_KEY"
    assert cfg["provider"]["allow_redirects"] is False
    assert cfg["budget"]["aggregate_budget_cny"] == 2.0
    assert cfg["budget"]["max_calls_per_review"] == 2
    assert cfg["budget"]["max_input_tokens_per_review"] == 50000
    assert cfg["budget"]["max_output_tokens_per_review"] == 8000
    assert cfg["budget"]["request_timeout_seconds"] == 180
    assert cfg["budget"]["max_retries"] == 1
    assert cfg["test_policy"]["cache_mode"] == "none"
    assert cfg["publication"]["auto_close_completed"] is False
    assert cfg["publication"]["auto_close_duplicate"] is False
    assert not re.search(r"(sk-|ghp_|github_pat_)", json.dumps(cfg))
