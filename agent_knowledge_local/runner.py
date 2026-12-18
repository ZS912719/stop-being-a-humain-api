"""Subprocess runner, process-tree cleanup, Git read-only audit, and output sanitization."""

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from .errors import Denied, KnowledgeError, ProcessNotStarted
from .peers import build_invocation

_ENV_SECRET_KEY_RE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+")
_KNOWN_TOKEN_RE = re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,})\b")
_JSON_SECRET_RE = re.compile(
    r'(?i)("(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)"\s*:\s*")[^"]*'
)


def redact(text):
    """Scrub secret-looking env values and token literals from stored strings."""
    if not text:
        return ""
    cleaned = str(text)
    for key, value in os.environ.items():
        if value and len(value) >= 4 and _ENV_SECRET_KEY_RE.search(key):
            cleaned = cleaned.replace(value, "[REDACTED]")
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub("[REDACTED]", cleaned)
    return _JSON_SECRET_RE.sub(r'\1[REDACTED]', cleaned)


def current_call_depth():
    """Return non-negative call depth from AK_CALL_DEPTH, failing closed on malformed values."""
    raw = os.environ.get("AK_CALL_DEPTH", "").strip()
    if not raw:
        return 0
    try:
        depth = int(raw)
    except ValueError as error:
        raise Denied("recursion_blocked: invalid AK_CALL_DEPTH environment value") from error
    if depth < 0:
        raise Denied("recursion_blocked: negative AK_CALL_DEPTH is not permitted")
    return depth


def check_recursion_guard():
    """Fail closed before creating ledger state or launching a nested peer process."""
    if current_call_depth() >= 1:
        raise Denied("recursion_blocked: nested peer call refused at AK_CALL_DEPTH >= 1")


def build_child_env(peer):
    """Prepare child process environment with AK_CALL_DEPTH incremented and mapped vars."""
    depth = current_call_depth()
    env = dict(os.environ)
    for target, source in (peer.environment or {}).items():
        if source not in os.environ:
            raise KnowledgeError(f"Missing environment variable '{source}' for peer '{peer.peer_id}'")
        env[target] = os.environ[source]
    env["AK_CALL_DEPTH"] = str(depth + 1)
    return env


def _communicate_peer(argv, stdin_bytes, cwd, env, timeout_seconds, cancel_event, start_error):
    job = None
    process = None
    attached = False
    completed = False
    reason = None
    stdout = stderr = b""
    try:
        try:
            if os.name == "nt":
                from ._windows_job import WindowsPeerJob

                job = WindowsPeerJob()
                command = job.launcher(argv, start_error)
                pending = b"G" + (stdin_bytes or b"")
                options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            else:
                command, pending = argv, stdin_bytes
                options = {"start_new_session": True}
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE if pending is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                **options,
            )
            if job is not None:
                job.attach(process.pid)
                attached = True
        except OSError as error:
            raise ProcessNotStarted(f"Failed to start peer executable '{argv[0]}': {error}") from error

        deadline = time.monotonic() + timeout_seconds
        while True:
            remaining = deadline - time.monotonic()
            if cancel_event is not None and cancel_event.is_set():
                reason = "canceled"
                break
            if remaining <= 0:
                reason = "timeout"
                break
            try:
                stdout, stderr = process.communicate(input=pending, timeout=min(0.2, remaining))
                completed = True
                break
            except subprocess.TimeoutExpired:
                pending = None
    finally:
        try:
            if attached:
                job.terminate()
            elif process is not None and not completed:
                if job is not None:
                    process.kill()
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if process is not None and not completed:
                stdout, stderr = process.communicate(timeout=5)
        finally:
            if job is not None:
                job.close()
    if start_error.is_file():
        raise ProcessNotStarted(
            f"Failed to start peer executable '{argv[0]}': {start_error.read_text(encoding='utf-8')}"
        )
    return reason, process.returncode, stdout, stderr


def _git_capture(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        timeout=15,
        shell=False,
    )


def _snapshot_git_state(cwd):
    """Snapshot Git HEAD, status, and diff digest when cwd is inside a Git worktree."""
    try:
        root_result = _git_capture(cwd, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.SubprocessError):
        return None
    if root_result.returncode != 0:
        return None
    root = Path(os.fsdecode(root_result.stdout.rstrip(b"\r\n")))
    head_res = _git_capture(root, "rev-parse", "HEAD")
    head = head_res.stdout.decode("utf-8", errors="replace").strip() if head_res.returncode == 0 else ""
    status_res = _git_capture(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    if status_res.returncode != 0:
        raise KnowledgeError("Unable to inspect Git working tree status")
    status_lines = tuple(os.fsdecode(entry) for entry in status_res.stdout.split(b"\0") if entry)
    diff_res = _git_capture(root, "diff", "HEAD", "--binary") if head else _git_capture(root, "diff", "--binary")
    if diff_res.returncode != 0:
        raise KnowledgeError("Unable to inspect Git working tree diff")
    diff_digest = hashlib.sha256(diff_res.stdout).hexdigest()
    untracked = {}
    for line in status_lines:
        if line.startswith("?? "):
            rel = line[3:]
            candidate = root / rel
            if candidate.is_symlink():
                untracked[rel] = ("link", os.readlink(candidate))
            elif candidate.is_file():
                with candidate.open("rb") as stream:
                    untracked[rel] = ("file", hashlib.file_digest(stream, "sha256").hexdigest())
    return {
        "head": head,
        "status": status_lines,
        "diff_digest": diff_digest,
        "untracked": untracked,
    }


def _extract_codex_output(stdout_text, out_file_path):
    if out_file_path.is_file():
        file_text = out_file_path.read_text(encoding="utf-8", errors="replace").strip()
        if file_text:
            return file_text, True

    messages = []
    saw_json = False
    saw_turn_completed = False
    for line in stdout_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        saw_json = True
        event_type = event.get("type")
        if event_type == "turn.completed":
            saw_turn_completed = True
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                messages.append(item["text"].strip())
    if messages:
        return messages[-1], True
    if saw_turn_completed:
        return "", True
    if not saw_json and stdout_text.strip():
        return stdout_text.strip(), True
    return stdout_text.strip(), False


def _parse_agy_output(stdout_text):
    stripped = stdout_text.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    denied = payload.get("denied_actions")
    denied_actions = denied if isinstance(denied, list) else []
    response = payload.get("response")
    response_text = response if isinstance(response, str) else ""
    return {
        "status": payload.get("status"),
        "response": response_text,
        "denied_actions": denied_actions,
    }


def execute_peer(peer, *, mode, prompt, cwd, timeout_seconds, cancel_event=None):
    """Execute one single-hop child CLI run with process-tree cleanup and read-only audit."""
    if cancel_event is not None and cancel_event.is_set():
        return {"status": "uncertain", "error": "Peer call interrupted during bridge shutdown"}
    env = build_child_env(peer)
    before_git = _snapshot_git_state(cwd) if mode == "read_only" else None

    with tempfile.TemporaryDirectory(prefix="ak_peer_") as tmp_dir:
        out_file = Path(tmp_dir) / "codex_last.txt"
        argv, stdin_text = build_invocation(peer, mode, prompt, timeout_seconds, output_file=out_file)
        stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
        reason, exit_code, raw_out, raw_err = _communicate_peer(
            argv, stdin_bytes, cwd, env, timeout_seconds, cancel_event, Path(tmp_dir) / "start_error.txt"
        )

        stdout_text = raw_out.decode("utf-8", errors="replace")
        stderr_text = raw_err.decode("utf-8", errors="replace")

        dirty_note = None
        git_audit_error = None
        if before_git is not None:
            try:
                after_git = _snapshot_git_state(cwd)
                if after_git != before_git:
                    changed_items = sorted(set(after_git["status"]) - set(before_git["status"])) if after_git else []
                    detail = ", ".join(changed_items) if changed_items else "repository state/diff changed"
                    dirty_note = f"read_only boundary violated; workspace modified: {detail}"
            except (KnowledgeError, OSError, subprocess.SubprocessError) as error:
                git_audit_error = f"Unable to verify read_only Git workspace integrity: {error}"

        if reason == "timeout":
            err_msg = stderr_text.strip() or f"Peer timed out after {timeout_seconds}s"
            if dirty_note:
                err_msg = f"{err_msg}; {dirty_note}"
            return {
                "status": "timeout",
                "exit_code": exit_code,
                "output": redact(stdout_text.strip()),
                "error": redact(err_msg),
                "denied_actions": [],
            }

        if reason == "canceled":
            return {
                "status": "uncertain",
                "exit_code": exit_code,
                "output": redact(stdout_text.strip()),
                "error": redact(dirty_note or "Peer call interrupted during bridge shutdown"),
                "denied_actions": [],
            }

        if peer.kind == "agy":
            parsed = _parse_agy_output(stdout_text)
            denied_actions = parsed["denied_actions"] if parsed else []
            output_text = parsed["response"] if parsed else stdout_text.strip()
            if exit_code != 0:
                err_msg = stderr_text.strip() or f"agy exited with code {exit_code}"
                if dirty_note:
                    err_msg = f"{dirty_note}; {err_msg}"
                return {
                    "status": "failed",
                    "exit_code": exit_code,
                    "output": redact(output_text),
                    "error": redact(err_msg),
                    "denied_actions": denied_actions,
                }
            if dirty_note:
                return {
                    "status": "failed",
                    "exit_code": exit_code,
                    "output": redact(output_text),
                    "error": redact(dirty_note),
                    "denied_actions": denied_actions,
                }
            if git_audit_error:
                return {
                    "status": "uncertain",
                    "exit_code": exit_code,
                    "output": redact(output_text),
                    "error": redact(git_audit_error),
                    "denied_actions": denied_actions,
                }
            if parsed is None:
                return {
                    "status": "uncertain",
                    "exit_code": exit_code,
                    "output": redact(stdout_text.strip()),
                    "error": "agy exited 0 with invalid or non-JSON output",
                    "denied_actions": [],
                }
            agy_status = parsed["status"]
            if agy_status is not None and str(agy_status).upper() not in {"SUCCESS", "OK"}:
                return {
                    "status": "uncertain",
                    "exit_code": exit_code,
                    "output": redact(output_text),
                    "error": redact(f"agy exited 0 with non-success status: {agy_status}"),
                    "denied_actions": denied_actions,
                }
            return {
                "status": "completed",
                "exit_code": exit_code,
                "output": redact(output_text),
                "error": None,
                "denied_actions": denied_actions,
            }

        output_text, codex_complete = _extract_codex_output(stdout_text, out_file)
        if exit_code != 0:
            err_msg = stderr_text.strip() or f"codex exited with code {exit_code}"
            if dirty_note:
                err_msg = f"{dirty_note}; {err_msg}"
            return {
                "status": "failed",
                "exit_code": exit_code,
                "output": redact(output_text),
                "error": redact(err_msg),
                "denied_actions": [],
            }
        if dirty_note:
            return {
                "status": "failed",
                "exit_code": exit_code,
                "output": redact(output_text),
                "error": redact(dirty_note),
                "denied_actions": [],
            }
        if git_audit_error:
            return {
                "status": "uncertain",
                "exit_code": exit_code,
                "output": redact(output_text),
                "error": redact(git_audit_error),
                "denied_actions": [],
            }
        if not codex_complete:
            return {
                "status": "uncertain",
                "exit_code": exit_code,
                "output": redact(output_text),
                "error": "codex exited 0 without completed message or output file",
                "denied_actions": [],
            }
        return {
            "status": "completed",
            "exit_code": exit_code,
            "output": redact(output_text),
            "error": None,
            "denied_actions": [],
        }
