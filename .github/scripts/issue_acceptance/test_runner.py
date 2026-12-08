"""Isolated, Issue-authorized candidate test runner."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

from .models import ImmutablePacket, ReviewPolicy, TestCheckResult, TestEvidenceBundle, TestSpec

SAFE_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")


def _command_matches_allowlist(argv: list[str], allowed_prefixes: list[list[str]]) -> bool:
    for prefix in allowed_prefixes:
        if len(argv) >= len(prefix) and argv[: len(prefix)] == prefix:
            return True
    return False


def _resolve_working_dir(candidate_root: Path, relative_workdir: str) -> Path | None:
    if Path(relative_workdir).is_absolute():
        return None
    resolved = (candidate_root / relative_workdir).resolve()
    root_resolved = candidate_root.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        return None
    return resolved


def _build_isolated_env(temp_root: Path) -> dict[str, str]:
    """Construct a minimal subprocess environment stripped of tokens, secrets, and Actions caches."""
    env: dict[str, str] = {}
    for key in SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            env[key] = val
    env["HOME"] = str(temp_root)
    env["USERPROFILE"] = str(temp_root)
    env["TMP"] = str(temp_root)
    env["TEMP"] = str(temp_root)
    env["TMPDIR"] = str(temp_root)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PIP_NO_CACHE_DIR"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def _validate_test_spec(spec: TestSpec, candidate_root: Path, policy: ReviewPolicy) -> tuple[Path | None, str | None]:
    tp = policy.test_policy
    if spec.environment not in tp.allowed_environments:
        return None, f"Environment '{spec.environment}' is not in allowed_environments"
    if spec.network.lower() != "none" and not tp.allow_network:
        return None, f"Network '{spec.network}' is not permitted by policy"
    if spec.paid_calls and not tp.allow_paid_calls:
        return None, "Paid test calls are not permitted by policy"
    if spec.secret_names:
        return None, "Candidate tests cannot request repository secrets"
    if spec.setup_steps:
        return None, "Custom setup_steps are not permitted in isolated offline runner"
    if spec.timeout_seconds <= 0 or spec.timeout_seconds > tp.max_timeout_seconds:
        return None, f"Timeout {spec.timeout_seconds}s exceeds max_timeout_seconds={tp.max_timeout_seconds}"
    if not _command_matches_allowlist(spec.argv, tp.allowed_command_prefixes):
        return None, f"Command prefix {spec.argv[:3]!r} is not in allowed_command_prefixes"
    workdir = _resolve_working_dir(candidate_root, spec.working_directory)
    if workdir is None or not workdir.is_dir():
        return None, f"Invalid working_directory '{spec.working_directory}'"
    return workdir, None


def run_authorized_tests(
    packet: ImmutablePacket,
    candidate_dir: str | Path,
    policy: ReviewPolicy,
) -> TestEvidenceBundle:
    """Execute ONLY maintainer-approved tests bound to the exact test_plan_digest."""
    if not packet.authorized_for_paid_review:
        return TestEvidenceBundle(
            executed=False,
            skip_reason="Actor is not authorized for candidate test execution",
            test_plan_digest=packet.test_plan.digest,
            approver=None,
        )

    if packet.candidate.status != "resolved":
        return TestEvidenceBundle(
            executed=False,
            skip_reason=f"Candidate revision status is '{packet.candidate.status}'",
            test_plan_digest=packet.test_plan.digest,
            approver=None,
        )

    if packet.test_plan.status != "valid" or not packet.test_plan.tests:
        return TestEvidenceBundle(
            executed=False,
            skip_reason=f"Test plan status is '{packet.test_plan.status}'",
            test_plan_digest=packet.test_plan.digest,
            approver=None,
        )

    if policy.test_policy.require_maintainer_plan_approval and not packet.approvals.test_plan_approved:
        return TestEvidenceBundle(
            executed=False,
            skip_reason="Missing verified maintainer approval bound to current test_plan_digest",
            test_plan_digest=packet.test_plan.digest,
            approver=None,
            results=[
                TestCheckResult(
                    test_id=spec.test_id,
                    acceptance_ids=spec.acceptance_ids,
                    environment=spec.environment,
                    mode="offline_isolated",
                    status="unrun",
                    required=spec.required,
                    exit_code=None,
                    duration_seconds=0.0,
                    proves=spec.proves,
                    does_not_prove=spec.does_not_prove,
                    output_excerpt="",
                    reason="Test plan lacks verified maintainer approval",
                )
                for spec in packet.test_plan.tests
            ],
        )

    candidate_root = Path(candidate_dir)
    results: list[TestCheckResult] = []
    for spec in packet.test_plan.tests:
        workdir, rejection = _validate_test_spec(spec, candidate_root, policy)
        if rejection or workdir is None:
            results.append(
                TestCheckResult(
                    test_id=spec.test_id,
                    acceptance_ids=spec.acceptance_ids,
                    environment=spec.environment,
                    mode="offline_isolated",
                    status="unavailable",
                    required=spec.required,
                    exit_code=None,
                    duration_seconds=0.0,
                    proves=spec.proves,
                    does_not_prove=spec.does_not_prove,
                    output_excerpt="",
                    reason=rejection,
                )
            )
            continue

        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="ak-issue-test-") as tmp_dir:
            isolated_env = _build_isolated_env(Path(tmp_dir))
            try:
                proc = subprocess.run(
                    spec.argv,
                    cwd=str(workdir),
                    env=isolated_env,
                    shell=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=spec.timeout_seconds,
                )
                duration = round(time.monotonic() - start, 3)
                combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:2000]
                status = "pass" if proc.returncode == 0 else "fail"
                results.append(
                    TestCheckResult(
                        test_id=spec.test_id,
                        acceptance_ids=spec.acceptance_ids,
                        environment=spec.environment,
                        mode="offline_isolated",
                        status=status,
                        required=spec.required,
                        exit_code=proc.returncode,
                        duration_seconds=duration,
                        proves=spec.proves,
                        does_not_prove=spec.does_not_prove,
                        output_excerpt=combined,
                    )
                )
            except subprocess.TimeoutExpired as exc:
                duration = round(time.monotonic() - start, 3)
                out = (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                results.append(
                    TestCheckResult(
                        test_id=spec.test_id,
                        acceptance_ids=spec.acceptance_ids,
                        environment=spec.environment,
                        mode="offline_isolated",
                        status="timeout",
                        required=spec.required,
                        exit_code=None,
                        duration_seconds=duration,
                        proves=spec.proves,
                        does_not_prove=spec.does_not_prove,
                        output_excerpt=out[:2000],
                        reason=f"Timed out after {spec.timeout_seconds}s",
                    )
                )
            except OSError as exc:
                duration = round(time.monotonic() - start, 3)
                results.append(
                    TestCheckResult(
                        test_id=spec.test_id,
                        acceptance_ids=spec.acceptance_ids,
                        environment=spec.environment,
                        mode="offline_isolated",
                        status="unavailable",
                        required=spec.required,
                        exit_code=None,
                        duration_seconds=duration,
                        proves=spec.proves,
                        does_not_prove=spec.does_not_prove,
                        output_excerpt="",
                        reason=f"Execution error: {exc}",
                    )
                )

    return TestEvidenceBundle(
        executed=True,
        skip_reason=None,
        test_plan_digest=packet.test_plan.digest,
        approver=packet.approvals.test_plan_approver,
        results=results,
    )
