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


def kill_process_tree(proc):
    """Terminate child process and all spawned descendants cleanly across Windows and POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=15,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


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
        inside = _git_capture(cwd, "rev-parse", "--is-inside-work-tree")
    except (OSError, subprocess.SubprocessError):
        return None
    if inside.returncode != 0 or inside.stdout.strip().lower() != b"true":
        return None
    head_res = _git_capture(cwd, "rev-parse", "HEAD")
    head = head_res.stdout.decode("utf-8", errors="replace").strip() if head_res.returncode == 0 else ""
    status_res = _git_capture(cwd, "status", "--porcelain=v1")
    if status_res.returncode != 0:
        raise KnowledgeError("Unable to inspect Git working tree status")
    status_lines = tuple(status_res.stdout.decode("utf-8", errors="replace").splitlines())
    diff_res = _git_capture(cwd, "diff", "HEAD", "--binary") if head else _git_capture(cwd, "diff", "--binary")
    if diff_res.returncode != 0:
        raise KnowledgeError("Unable to inspect Git working tree diff")
    diff_digest = hashlib.sha256(diff_res.stdout).hexdigest()
    untracked = {}
    for line in status_lines:
        if line.startswith("?? "):
            rel = line[3:].strip()
            candidate = Path(cwd) / rel
            if candidate.is_file():
                untracked[rel] = hashlib.sha256(candidate.read_bytes()).hexdigest()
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
    env = build_child_env(peer)
    before_git = _snapshot_git_state(cwd) if mode == "read_only" else None

    with tempfile.TemporaryDirectory(prefix="ak_peer_") as tmp_dir:
        out_file = Path(tmp_dir) / "codex_last.txt"
        argv, stdin_text = build_invocation(peer, mode, prompt, timeout_seconds, output_file=out_file)
        stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
        popen_kwargs = {
            "cwd": cwd,
            "stdin": subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": env,
            "shell": False,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(argv, **popen_kwargs)
        except OSError as error:
            raise ProcessNotStarted(f"Failed to start {peer.kind} executable '{argv[0]}': {error}") from error

        reason = None
        raw_out = b""
        raw_err = b""
        deadline = time.monotonic() + timeout_seconds
        pending = stdin_bytes
        try:
            while True:
                remaining = deadline - time.monotonic()
                if cancel_event is not None and cancel_event.is_set():
                    reason = "canceled"
                    break
                if remaining <= 0:
                    reason = "timeout"
                    break
                try:
                    raw_out, raw_err = proc.communicate(input=pending, timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pending = None
                    if cancel_event is not None and cancel_event.is_set():
                        reason = "canceled"
                        break
                    if time.monotonic() >= deadline:
                        reason = "timeout"
                        break
        finally:
            if proc.poll() is None:
                kill_process_tree(proc)
                try:
                    tail_out, tail_err = proc.communicate(timeout=5)
                    raw_out = raw_out or tail_out
                    raw_err = raw_err or tail_err
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.wait(timeout=2)
                    except (OSError, subprocess.SubprocessError):
                        pass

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
                "exit_code": proc.returncode,
                "output": redact(stdout_text.strip()),
                "error": redact(err_msg),
                "denied_actions": [],
            }

        if reason == "canceled":
            return {
                "status": "uncertain",
                "exit_code": proc.returncode,
                "output": redact(stdout_text.strip()),
                "error": redact(dirty_note or "Peer call interrupted during bridge shutdown"),
                "denied_actions": [],
            }

        if peer.kind == "agy":
            parsed = _parse_agy_output(stdout_text)
            denied_actions = parsed["denied_actions"] if parsed else []
            output_text = parsed["response"] if parsed else stdout_text.strip()
            if proc.returncode != 0:
                err_msg = stderr_text.strip() or f"agy exited with code {proc.returncode}"
                if dirty_note:
                    err_msg = f"{dirty_note}; {err_msg}"
                return {
                    "status": "failed",
                    "exit_code": proc.returncode,
                    "output": redact(output_text),
                    "error": redact(err_msg),
                    "denied_actions": denied_actions,
                }
            if dirty_note:
                return {
                    "status": "failed",
                    "exit_code": proc.returncode,
                    "output": redact(output_text),
                    "error": redact(dirty_note),
                    "denied_actions": denied_actions,
                }
            if git_audit_error:
                return {
                    "status": "uncertain",
                    "exit_code": proc.returncode,
                    "output": redact(output_text),
                    "error": redact(git_audit_error),
                    "denied_actions": denied_actions,
                }
            if parsed is None:
                return {
                    "status": "uncertain",
                    "exit_code": proc.returncode,
                    "output": redact(stdout_text.strip()),
                    "error": "agy exited 0 with invalid or non-JSON output",
                    "denied_actions": [],
                }
            agy_status = parsed["status"]
            if agy_status is not None and str(agy_status).upper() not in {"SUCCESS", "OK"}:
                return {
                    "status": "uncertain",
                    "exit_code": proc.returncode,
                    "output": redact(output_text),
                    "error": redact(f"agy exited 0 with non-success status: {agy_status}"),
                    "denied_actions": denied_actions,
                }
            return {
                "status": "completed",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": None,
                "denied_actions": denied_actions,
            }

        output_text, codex_complete = _extract_codex_output(stdout_text, out_file)
        if proc.returncode != 0:
            err_msg = stderr_text.strip() or f"codex exited with code {proc.returncode}"
            if dirty_note:
                err_msg = f"{dirty_note}; {err_msg}"
            return {
                "status": "failed",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": redact(err_msg),
                "denied_actions": [],
            }
        if dirty_note:
            return {
                "status": "failed",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": redact(dirty_note),
                "denied_actions": [],
            }
        if git_audit_error:
            return {
                "status": "uncertain",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": redact(git_audit_error),
                "denied_actions": [],
            }
        if not codex_complete:
            return {
                "status": "uncertain",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": "codex exited 0 without completed message or output file",
                "denied_actions": [],
            }
        return {
            "status": "completed",
            "exit_code": proc.returncode,
            "output": redact(output_text),
            "error": None,
            "denied_actions": [],
        }
