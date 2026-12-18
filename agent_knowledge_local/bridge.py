"""Core Peer-Bridge orchestrator combining peer policies, SQLite ledger, and runner."""

import inspect
from pathlib import Path
import threading
import time
import uuid

from .errors import Conflict, ProcessNotStarted, ValidationError
from .runner import check_recursion_guard, execute_peer, redact


class PeerBridge:
    """Single-hop agy/codex Peer-Bridge with read_only direct dispatch and write gating."""

    def __init__(self, ledger, peers, *, runner=execute_peer):
        self.ledger = ledger
        self.peers = {peer.peer_id: peer for peer in peers.values()}
        self.runner = runner
        self._lock = threading.Lock()
        self._workers = {}
        self._cancel_event = threading.Event()

    def list_peers(self):
        return {"peers": [peer.public_summary() for peer in self.peers.values()]}

    def ask_peer(self, *, peer_id, mode, prompt, cwd=None, timeout_seconds=None, wait_seconds=10):
        check_recursion_guard()
        if not isinstance(peer_id, str) or peer_id not in self.peers:
            raise ValidationError(f"Unknown peer_id: {peer_id}")
        peer = self.peers[peer_id]

        if mode not in {"read_only", "write"}:
            raise ValidationError("mode must be 'read_only' or 'write'")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValidationError("prompt must be a non-empty string")

        if cwd is None:
            resolved_cwd = peer.cwd or str(Path.cwd().resolve())
        else:
            if not isinstance(cwd, str) or not cwd.strip():
                raise ValidationError("cwd must be a non-empty directory path")
            cwd_path = Path(cwd)
            if not cwd_path.is_dir():
                raise ValidationError(f"Working directory does not exist: {cwd}")
            resolved_cwd = str(cwd_path.resolve())

        effective_timeout = peer.default_timeout_seconds if timeout_seconds is None else timeout_seconds
        if type(effective_timeout) is not int or effective_timeout < 1 or effective_timeout > 3600:
            raise ValidationError("timeout_seconds must be an integer between 1 and 3600")

        effective_wait = 10 if wait_seconds is None else wait_seconds
        if type(effective_wait) is not int or effective_wait < 0:
            raise ValidationError("wait_seconds must be a non-negative integer")
        bounded_wait = min(effective_wait, 30)

        call_id = f"call-{uuid.uuid4().hex[:12]}"
        now = time.time()
        if mode == "write" or not peer.allow_direct_read_only:
            self.ledger.create_awaiting_approval(
                call_id=call_id,
                peer_id=peer.peer_id,
                kind=peer.kind,
                mode=mode,
                prompt=prompt,
                cwd=resolved_cwd,
                timeout_seconds=effective_timeout,
                created_at=now,
            )
            return {
                "call_id": call_id,
                "status": "awaiting_approval",
                "approve_command": f"ak-local approve {call_id}",
            }

        self.ledger.create_running(
            call_id=call_id,
            peer_id=peer.peer_id,
            kind=peer.kind,
            mode=mode,
            prompt=prompt,
            cwd=resolved_cwd,
            timeout_seconds=effective_timeout,
            created_at=now,
            started_at=now,
        )
        done = threading.Event()
        worker = threading.Thread(
            target=self._run_worker,
            args=(call_id, peer, mode, prompt, resolved_cwd, effective_timeout, done),
            daemon=True,
        )
        with self._lock:
            self._workers[call_id] = worker
        worker.start()
        if done.wait(timeout=bounded_wait):
            return self.ledger.get_call(call_id)
        return {"call_id": call_id, "status": "running"}

    def _run_worker(self, call_id, peer, mode, prompt, cwd, timeout_seconds, done):
        try:
            self._execute_and_finalize(call_id, peer, mode, prompt, cwd, timeout_seconds)
        finally:
            with self._lock:
                self._workers.pop(call_id, None)
            done.set()

    def _invoke_runner(self, peer, *, mode, prompt, cwd, timeout_seconds):
        kwargs = {
            "mode": mode,
            "prompt": prompt,
            "cwd": cwd,
            "timeout_seconds": timeout_seconds,
        }
        if "cancel_event" in inspect.signature(self.runner).parameters:
            kwargs["cancel_event"] = self._cancel_event
        return self.runner(peer, **kwargs)

    def _execute_and_finalize(self, call_id, peer, mode, prompt, cwd, timeout_seconds):
        status = "uncertain"
        exit_code = None
        output = None
        error = None
        denied_actions = []
        interrupted = None
        try:
            result = self._invoke_runner(
                peer,
                mode=mode,
                prompt=prompt,
                cwd=cwd,
                timeout_seconds=timeout_seconds,
            )
            if not isinstance(result, dict) or result.get("status") not in {"completed", "failed", "timeout", "uncertain"}:
                status = "uncertain"
                error = "Runner returned invalid or incomplete result payload"
            else:
                status = result["status"]
                exit_code = result.get("exit_code")
                output = redact(result.get("output") or "") if result.get("output") is not None else None
                error = redact(result.get("error") or "") if result.get("error") else None
                denied_actions = result.get("denied_actions") or []
        except ProcessNotStarted as error_exc:
            status = "failed"
            error = redact(str(error_exc))
        except BaseException as error_exc:
            status = "uncertain"
            error = redact(f"{type(error_exc).__name__}: {error_exc}")
            if isinstance(error_exc, (KeyboardInterrupt, SystemExit)):
                interrupted = error_exc
        finally:
            self.ledger.finish_call(
                call_id,
                status=status,
                exit_code=exit_code,
                output=output,
                error=error,
                denied_actions=denied_actions,
                finished_at=time.time(),
            )
        if interrupted is not None:
            raise interrupted

    def get_call(self, call_id):
        return self.ledger.get_call(call_id)

    def list_calls(self, *, status=None, limit=50):
        return {"calls": self.ledger.list_calls(status=status, limit=limit)}

    def approve_call(self, call_id):
        check_recursion_guard()
        existing = self.ledger.get_call(call_id)
        peer = self.peers.get(existing["peer_id"])
        if peer is None:
            raise ValidationError(f"Unknown peer_id '{existing['peer_id']}' for call '{call_id}'")
        if peer.kind != existing["kind"]:
            raise Conflict(
                f"Configured peer '{peer.peer_id}' has kind '{peer.kind}', expected '{existing['kind']}'"
            )
        now = time.time()
        claimed = self.ledger.claim_for_approval(call_id, approved_at=now, started_at=now)
        self._execute_and_finalize(
            call_id,
            peer,
            claimed["mode"],
            claimed["prompt"],
            claimed["cwd"],
            claimed["timeout_seconds"],
        )
        return self.ledger.get_call(call_id)

    def reject_call(self, call_id, *, reason=None):
        reason_text = reason.strip() if isinstance(reason, str) and reason.strip() else "Rejected by operator"
        return self.ledger.reject_call(call_id, reason=redact(reason_text), finished_at=time.time())

    def wait_idle(self, timeout=10.0):
        with self._lock:
            workers = list(self._workers.values())
        deadline = None if timeout is None else time.monotonic() + timeout
        for worker in workers:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            worker.join(timeout=remaining)
        return not any(worker.is_alive() for worker in workers)

    def shutdown(self, *, cancel=False, timeout=5.0):
        if cancel:
            self._cancel_event.set()
        return self.wait_idle(timeout=timeout)
