"""Verification tests for isolated test runner, budget ledger concurrency, and DeepSeek adapter."""

from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from issue_acceptance.budget import BudgetExhaustedError, BudgetTracker, FileBudgetLedger, estimate_cost_cny
from issue_acceptance.models import ParsedTestPlan, TestSpec
from issue_acceptance.parser import canonical_sha256
from issue_acceptance.provider import RedirectBlockedError, run_deepseek_review
from issue_acceptance.test_runner import run_authorized_tests

from conftest import make_sample_packet


def _valid_spec(argv: list[str], **overrides) -> TestSpec:
    data = {
        "test_id": "offline-unit",
        "acceptance_ids": ["AC-1"],
        "argv": argv,
        "working_directory": ".",
        "environment": "linux-python",
        "setup_steps": [],
        "timeout_seconds": 30,
        "network": "none",
        "secret_names": [],
        "paid_calls": False,
        "proves": "Runs isolated offline command",
        "does_not_prove": "Live API calls",
        "required": True,
    }
    data.update(overrides)
    return TestSpec(**data)


def test_runner_blocks_unapproved_or_forbidden_plans_and_strips_env(tmp_path: Path, repo_policy, monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-should-not-leak")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_should_not_leak")
    monkeypatch.setenv("ACTIONS_RUNTIME_TOKEN", "cache-token-should-not-leak")

    spec = _valid_spec([sys.executable, "-c", "import os; print('LEAK' if 'DEEPSEEK_API_KEY' in os.environ or 'GITHUB_TOKEN' in os.environ else 'CLEAN')"])
    # Adjust allowlist in local test policy copy to accept sys.executable when testing in venv
    local_policy = replace(
        repo_policy,
        test_policy=replace(
            repo_policy.test_policy,
            allowed_command_prefixes=[[sys.executable, "-c"], *repo_policy.test_policy.allowed_command_prefixes],
        ),
    )

    # 1. Unapproved test plan must not execute
    unapproved_packet = make_sample_packet(authorized=True, has_artifacts=True, plan_approved=False)
    unapproved_packet = replace(
        unapproved_packet,
        test_plan=ParsedTestPlan(status="valid", tests=[spec], digest=canonical_sha256({"t": 1})),
    )
    res_unapproved = run_authorized_tests(unapproved_packet, tmp_path, local_policy)
    assert res_unapproved.executed is False
    assert res_unapproved.results[0].status == "unrun"

    # 2. Approved test plan executes cleanly with stripped env
    approved_packet = replace(
        unapproved_packet,
        approvals=replace(unapproved_packet.approvals, test_plan_approved=True),
    )
    res_ok = run_authorized_tests(approved_packet, tmp_path, local_policy)
    assert res_ok.executed is True
    assert res_ok.all_required_passed is True
    assert res_ok.results[0].output_excerpt.strip() == "CLEAN"

    # 3. Forbidden network, secret_names, path traversal, or unlisted command are blocked
    bad_specs = [
        _valid_spec([sys.executable, "-c", "print(1)"], network="full"),
        _valid_spec([sys.executable, "-c", "print(1)"], secret_names=["DEEPSEEK_API_KEY"]),
        _valid_spec([sys.executable, "-c", "print(1)"], working_directory="../outside"),
        _valid_spec(["bash", "-c", "echo pwn"]),
    ]
    bad_packet = replace(
        approved_packet,
        test_plan=ParsedTestPlan(status="valid", tests=bad_specs, digest=approved_packet.test_plan.digest),
    )
    res_bad = run_authorized_tests(bad_packet, tmp_path, local_policy)
    assert all(r.status == "unavailable" for r in res_bad.results)
    assert res_bad.all_required_passed is False


def test_concurrent_budget_ledger_prevents_overspend_past_2_cny(tmp_path: Path) -> None:
    ledger = FileBudgetLedger(tmp_path / "ledger.json")
    period = "2026-12"

    def try_reserve(_: int) -> bool:
        try:
            ledger.reserve(period, 0.75, 2.00)
            return True
        except BudgetExhaustedError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(try_reserve, range(6)))

    # At most 2 reservations of 0.75 CNY fit inside 2.00 CNY (1.50 <= 2.00; 2.25 > 2.00)
    assert sum(1 for x in outcomes if x) == 2
    assert ledger.period_summary(period)["reserved_cny"] == 1.5


def test_provider_blocks_redirects_and_enforces_budget_and_schema(tmp_path: Path, repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    ledger = FileBudgetLedger(tmp_path / "ledger.json")
    tracker = BudgetTracker(repo_policy, ledger, period_key="2026-12")

    def redirect_transport(req, timeout):
        raise RedirectBlockedError("Blocked HTTP 302 redirect")

    res_redir = run_deepseek_review(packet, None, repo_policy, "sk-test-fake", tracker, transport_fn=redirect_transport)
    assert res_redir.status == "unavailable"
    assert "302" in (res_redir.error or "")

    # Pre-exhaust the 2.00 CNY aggregate ledger and confirm provider stops without calling transport
    ledger.reserve("2026-12", 1.99, 2.00)
    called = {"count": 0}

    def should_not_be_called(req, timeout):
        called["count"] += 1
        return 200, json.dumps({})

    res_exhausted = run_deepseek_review(packet, None, repo_policy, "sk-test-fake", tracker, transport_fn=should_not_be_called)
    assert res_exhausted.status == "budget_exhausted"
    assert called["count"] == 0


@pytest.mark.parametrize(
    "raw_body",
    [
        "[]",
        "null",
        json.dumps({"choices": [{"message": "bad"}]}),
        json.dumps({"choices": "bad"}),
        json.dumps({"choices": [{"message": {"content": 123}}]}),
    ],
)
def test_provider_rejects_malformed_envelopes_as_unavailable_without_leaking_exceptions(
    tmp_path: Path, repo_policy, raw_body: str
) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    ledger = FileBudgetLedger(tmp_path / "ledger.json")
    tracker = BudgetTracker(repo_policy, ledger, period_key="2026-12")
    attempts = {"count": 0}

    def malformed_envelope_transport(req, timeout):
        attempts["count"] += 1
        return 200, raw_body

    res = run_deepseek_review(
        packet, None, repo_policy, "sk-test-fake", tracker, transport_fn=malformed_envelope_transport
    )
    assert res.status == "unavailable"
    assert res.calls_made == 2
    assert attempts["count"] == 2
    assert ledger.period_summary("2026-12")["reserved_cny"] == 0.0


def test_provider_malformed_model_json_charges_each_attempt_once(tmp_path: Path, repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    ledger = FileBudgetLedger(tmp_path / "ledger.json")
    tracker = BudgetTracker(repo_policy, ledger, period_key="2026-12")
    payload = json.dumps(
        {
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": {"content": "{}"}}],
        }
    )

    def bad_schema_transport(req, timeout):
        return 200, payload

    res = run_deepseek_review(
        packet, None, repo_policy, "sk-test-fake", tracker, transport_fn=bad_schema_transport
    )
    expected_cost = round(2 * estimate_cost_cny(100, 20, repo_policy), 6)
    assert res.status == "malformed_output"
    assert res.calls_made == 2
    assert res.input_tokens == 200
    assert res.output_tokens == 40
    assert tracker.input_tokens_used == 200
    assert tracker.output_tokens_used == 40
    assert res.cost_cny == expected_cost
    summary = ledger.period_summary("2026-12")
    assert summary["spent_cny"] == expected_cost
    assert summary["reserved_cny"] == 0.0


def test_runner_reports_fail_timeout_and_unavailable_deterministically(tmp_path: Path, repo_policy) -> None:
    local_policy = replace(
        repo_policy,
        test_policy=replace(
            repo_policy.test_policy,
            allowed_command_prefixes=[[sys.executable, "-c"], *repo_policy.test_policy.allowed_command_prefixes],
        ),
    )
    specs = [
        _valid_spec([sys.executable, "-c", "import sys; sys.exit(2)"], test_id="t-fail"),
        _valid_spec([sys.executable, "-c", "import time; time.sleep(5)"], test_id="t-timeout", timeout_seconds=1),
        _valid_spec(["nonexistent-command-xyz", "--version"], test_id="t-unavailable"),
    ]
    packet = make_sample_packet(authorized=True, has_artifacts=True, plan_approved=True)
    packet = replace(
        packet,
        test_plan=ParsedTestPlan(status="valid", tests=specs, digest=canonical_sha256({"t": "statuses"})),
    )
    bundle = run_authorized_tests(packet, tmp_path, local_policy)
    assert bundle.executed is True
    assert bundle.all_required_passed is False
    by_id = {r.test_id: r for r in bundle.results}
    assert by_id["t-fail"].status == "fail"
    assert by_id["t-fail"].exit_code == 2
    assert by_id["t-timeout"].status == "timeout"
    assert by_id["t-unavailable"].status == "unavailable"


def test_provider_timeout_returns_unavailable_with_conservative_reconciliation(tmp_path: Path, repo_policy) -> None:
    packet = make_sample_packet(authorized=True, has_artifacts=True)
    ledger = FileBudgetLedger(tmp_path / "ledger.json")
    tracker = BudgetTracker(repo_policy, ledger, period_key="2026-12")

    def timeout_transport(req, timeout):
        raise TimeoutError("simulated read timeout")

    res = run_deepseek_review(
        packet, None, repo_policy, "sk-test-fake", tracker, transport_fn=timeout_transport
    )
    assert res.status == "unavailable"
    assert res.calls_made == 2
    assert res.input_tokens > 0
    assert res.output_tokens == 0
    assert ledger.period_summary("2026-12")["reserved_cny"] == 0.0
