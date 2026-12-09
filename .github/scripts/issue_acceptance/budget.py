"""Per-review and periodic CNY budget reservation and reconciliation ledger."""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Protocol

from .models import ReviewPolicy


class BudgetExhaustedError(RuntimeError):
    """Raised when per-review or periodic aggregate budget would be exceeded."""


class BudgetLedger(Protocol):
    """Protocol for synchronized budget reservation and reconciliation."""

    def reserve(self, period_key: str, max_cost_cny: float, aggregate_cap_cny: float) -> str: ...

    def reconcile(self, period_key: str, reservation_id: str, actual_cost_cny: float) -> None: ...


class FileBudgetLedger:
    """Atomic file-backed budget ledger using O_CREAT|O_EXCL locking and atomic replacement."""

    def __init__(self, path: str | Path, lock_timeout_seconds: float = 5.0) -> None:
        self._path = Path(path)
        self._lock_path = Path(f"{self._path}.lock")
        self._lock_timeout = lock_timeout_seconds

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self._lock_timeout
        fd: int | None = None
        while True:
            try:
                fd = os.open(str(self._lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                fd = None
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out acquiring budget ledger lock: {self._lock_path}")
                time.sleep(0.02)
            except PermissionError:
                if os.name != "nt" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
            finally:
                if fd is not None:
                    os.close(fd)
        try:
            yield
        finally:
            try:
                self._lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _load_state(self) -> dict:
        if not self._path.is_file():
            return {"periods": {}}
        raw = self._path.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {"periods": {}}
        if "periods" not in data or not isinstance(data["periods"], dict):
            return {"periods": {}}
        return data

    def _save_state(self, state: dict) -> None:
        tmp_path = Path(f"{self._path}.{uuid.uuid4().hex}.tmp")
        tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, self._path)

    def reserve(self, period_key: str, max_cost_cny: float, aggregate_cap_cny: float) -> str:
        with self._locked():
            state = self._load_state()
            period = state["periods"].setdefault(
                period_key, {"spent_cny": 0.0, "reservations": {}}
            )
            spent = float(period.get("spent_cny", 0.0))
            reserved = sum(float(v) for v in period.get("reservations", {}).values())
            if spent + reserved + max_cost_cny > aggregate_cap_cny + 1e-9:
                raise BudgetExhaustedError(
                    f"Aggregate budget exhausted for {period_key}: "
                    f"spent={spent:.4f}, reserved={reserved:.4f}, "
                    f"requested={max_cost_cny:.4f}, cap={aggregate_cap_cny:.4f} CNY"
                )
            res_id = uuid.uuid4().hex
            period.setdefault("reservations", {})[res_id] = round(max_cost_cny, 6)
            self._save_state(state)
            return res_id

    def reconcile(self, period_key: str, reservation_id: str, actual_cost_cny: float) -> None:
        with self._locked():
            state = self._load_state()
            period = state["periods"].setdefault(
                period_key, {"spent_cny": 0.0, "reservations": {}}
            )
            reservations = period.setdefault("reservations", {})
            if reservation_id not in reservations:
                return
            reservations.pop(reservation_id)
            period["spent_cny"] = round(float(period.get("spent_cny", 0.0)) + max(0.0, actual_cost_cny), 6)
            self._save_state(state)

    def period_summary(self, period_key: str) -> dict[str, float]:
        with self._locked():
            state = self._load_state()
            period = state["periods"].get(period_key, {})
            spent = float(period.get("spent_cny", 0.0))
            reserved = sum(float(v) for v in period.get("reservations", {}).values())
            return {"spent_cny": spent, "reserved_cny": reserved}


def current_period_key(policy: ReviewPolicy, now: datetime | None = None) -> str:
    """Return accounting period key (YYYY-MM for monthly, YYYY-MM-DD for daily)."""
    dt = now or datetime.now(timezone.utc)
    if policy.budget.accounting_period.lower() == "daily":
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m")


def estimate_cost_cny(input_tokens: int, output_tokens: int, policy: ReviewPolicy) -> float:
    """Compute conservative CNY cost from token counts and configured per-1M rates."""
    in_cost = (max(0, input_tokens) / 1_000_000.0) * policy.budget.input_cny_per_1m_tokens
    out_cost = (max(0, output_tokens) / 1_000_000.0) * policy.budget.output_cny_per_1m_tokens
    return round(in_cost + out_cost, 6)


class BudgetTracker:
    """Enforce per-review and periodic aggregate CNY/call/token ceilings."""

    def __init__(self, policy: ReviewPolicy, ledger: BudgetLedger, period_key: str | None = None) -> None:
        self._policy = policy
        self._ledger = ledger
        self._period_key = period_key or current_period_key(policy)
        self.calls_made = 0
        self.input_tokens_used = 0
        self.output_tokens_used = 0
        self.spent_cny = 0.0
        self._active_reservations: set[str] = set()

    @property
    def period_key(self) -> str:
        return self._period_key

    def reserve_call(self, est_input_tokens: int, max_output_tokens: int) -> tuple[str, int]:
        """Reserve budget before a provider call or raise BudgetExhaustedError."""
        b = self._policy.budget
        if self.calls_made >= b.max_calls_per_review:
            raise BudgetExhaustedError(
                f"Per-review call cap reached ({self.calls_made}/{b.max_calls_per_review})"
            )
        if self.input_tokens_used + est_input_tokens > b.max_input_tokens_per_review:
            raise BudgetExhaustedError(
                f"Per-review input token cap exceeded ({self.input_tokens_used + est_input_tokens}>{b.max_input_tokens_per_review})"
            )
        remaining_out = b.max_output_tokens_per_review - self.output_tokens_used
        if remaining_out <= 0:
            raise BudgetExhaustedError("Per-review output token cap exhausted")
        bounded_out = min(max_output_tokens, remaining_out)
        max_call_cost = estimate_cost_cny(est_input_tokens, bounded_out, self._policy)
        if self.spent_cny + max_call_cost > b.per_review_budget_cny + 1e-9:
            raise BudgetExhaustedError(
                f"Per-review CNY cap exceeded ({self.spent_cny + max_call_cost:.4f}>{b.per_review_budget_cny:.4f})"
            )
        res_id = self._ledger.reserve(self._period_key, max_call_cost, b.aggregate_budget_cny)
        self._active_reservations.add(res_id)
        self.calls_made += 1
        return res_id, bounded_out

    def reconcile_call(
        self,
        reservation_id: str,
        actual_input_tokens: int,
        actual_output_tokens: int,
    ) -> float:
        """Reconcile actual reported token usage against the reservation."""
        if reservation_id not in self._active_reservations:
            return 0.0
        self._active_reservations.remove(reservation_id)
        actual_cost = estimate_cost_cny(actual_input_tokens, actual_output_tokens, self._policy)
        self.input_tokens_used += max(0, actual_input_tokens)
        self.output_tokens_used += max(0, actual_output_tokens)
        self.spent_cny = round(self.spent_cny + actual_cost, 6)
        self._ledger.reconcile(self._period_key, reservation_id, actual_cost)
        return actual_cost
