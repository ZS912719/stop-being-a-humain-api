"""Subprocess runner and output sanitization for agy and codex peers."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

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


def _extract_codex_output(stdout_text, out_file_path):
    if out_file_path.is_file():
        file_text = out_file_path.read_text(encoding="utf-8", errors="replace").strip()
        if file_text:
            return file_text
    messages = []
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
        if event.get("type") == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                messages.append(item["text"].strip())
    if messages:
        return messages[-1]
    return stdout_text.strip()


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
    agy_status = payload.get("status")
    return {
        "status": agy_status,
        "response": response_text,
        "denied_actions": denied_actions,
    }


def execute_peer(peer, *, mode, prompt, cwd, timeout_seconds):
    """Execute one single-hop child CLI run without shell wrapping."""
    env = build_child_env(peer)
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

        try:
            raw_out, raw_err = proc.communicate(input=stdin_bytes, timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            raw_out, raw_err = proc.communicate(timeout=5)
            stdout_text = raw_out.decode("utf-8", errors="replace")
            stderr_text = raw_err.decode("utf-8", errors="replace")
            return {
                "status": "timeout",
                "exit_code": proc.returncode,
                "output": redact(stdout_text.strip()),
                "error": redact(stderr_text.strip() or f"Peer timed out after {timeout_seconds}s"),
                "denied_actions": [],
            }

        stdout_text = raw_out.decode("utf-8", errors="replace")
        stderr_text = raw_err.decode("utf-8", errors="replace")
        if peer.kind == "agy":
            parsed = _parse_agy_output(stdout_text)
            denied_actions = parsed["denied_actions"] if parsed else []
            output_text = parsed["response"] if parsed else stdout_text.strip()
            if proc.returncode != 0:
                return {
                    "status": "failed",
                    "exit_code": proc.returncode,
                    "output": redact(output_text),
                    "error": redact(stderr_text.strip() or f"agy exited with code {proc.returncode}"),
                    "denied_actions": denied_actions,
                }
            return {
                "status": "completed",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": None,
                "denied_actions": denied_actions,
            }

        output_text = _extract_codex_output(stdout_text, out_file)
        if proc.returncode != 0:
            return {
                "status": "failed",
                "exit_code": proc.returncode,
                "output": redact(output_text),
                "error": redact(stderr_text.strip() or f"codex exited with code {proc.returncode}"),
                "denied_actions": [],
            }
        return {
            "status": "completed",
            "exit_code": proc.returncode,
            "output": redact(output_text),
            "error": None,
            "denied_actions": [],
        }
