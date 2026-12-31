"""Imperative Shell service integrating Pure Core, SQLite Repository, and DTU Twins."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from app.core import budgets, ledger, rollover
from app.core.types import Invoice, PlanTier, Reservation, RolloverBucket, TeamBudget, TenantState
from app.shell.repository import TenantRepository


class QuotaPulseService:
    """Orchestrates pure domain transitions, storage, and external DTU twins."""

    def __init__(
        self,
        repo: TenantRepository,
        stripe_client: Optional[Any] = None,
        slack_client: Optional[Any] = None,
        max_retries: int = 3,
    ) -> None:
        self.repo = repo
        self.stripe = stripe_client
        self.slack = slack_client
        self.max_retries = max_retries
        self._tenant_locks: Dict[str, threading.RLock] = {}
        self._global_lock = threading.RLock()

    def _lock_for(self, tenant_id: str) -> threading.RLock:
        with self._global_lock:
            if tenant_id not in self._tenant_locks:
                self._tenant_locks[tenant_id] = threading.RLock()
            return self._tenant_locks[tenant_id]

    def _with_retry(self, fn: Callable[[], Any]) -> Any:
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries):
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if getattr(exc, "retryable", False) and attempt < self.max_retries - 1:
                    time.sleep(0.001 * (attempt + 1))
                    continue
                raise
        raise last_err  # pragma: no cover

    def create_tenant(
        self,
        tenant_id: str,
        plan: PlanTier,
        initial_credits: int = 0,
        idempotency_key: str = "init",
    ) -> TenantState:
        with self._lock_for(tenant_id):
            existing = self.repo.get(tenant_id)
            if existing is not None:
                return existing
            state = ledger.create_tenant(
                tenant_id=tenant_id,
                plan=plan,
                initial_credits=initial_credits,
                idempotency_key=idempotency_key,
            )
            self.repo.save(state)
            return state

    def get_tenant(self, tenant_id: str) -> TenantState:
        state = self.repo.get(tenant_id)
        if state is None:
            raise KeyError(f"tenant not found: {tenant_id}")
        return state

    def grant_credits(
        self, tenant_id: str, amount: int, idempotency_key: str, reason: str = "grant"
    ) -> Tuple[TenantState, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, applied = ledger.grant_credits(state, amount, idempotency_key, reason)
            if applied:
                self.repo.save(new_state)
            return new_state, applied

    def reserve_credits(
        self, tenant_id: str, reservation_id: str, amount: int, idempotency_key: str
    ) -> Tuple[TenantState, Reservation, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, res, applied = ledger.reserve_credits(
                state, reservation_id, amount, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, res, applied

    def capture_reservation(
        self,
        tenant_id: str,
        reservation_id: str,
        actual_amount: int,
        idempotency_key: str,
        now_utc: int = 0,
    ) -> Tuple[TenantState, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, alerts, applied = ledger.capture_reservation(
                state, reservation_id, actual_amount, idempotency_key, now_utc=now_utc
            )
            if applied:
                self.repo.save(new_state)
                if self.slack is not None:
                    for alert in alerts:
                        self._with_retry(
                            lambda a=alert: self.slack.post_quota_alert(
                                tenant_id=a.tenant_id,
                                threshold_pct=a.threshold_pct,
                                usage_pct=a.usage_pct,
                                dedupe_key=f"{a.tenant_id}:{a.period_key}:{a.threshold_pct}",
                            )
                        )
            return new_state, applied

    def release_reservation(
        self, tenant_id: str, reservation_id: str, idempotency_key: str
    ) -> Tuple[TenantState, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, applied = ledger.release_reservation(state, reservation_id, idempotency_key)
            if applied:
                self.repo.save(new_state)
            return new_state, applied

    def allocate_team_budget(
        self,
        tenant_id: str,
        team_id: str,
        cap_credits: int,
        idempotency_key: str,
    ) -> Tuple[TenantState, TeamBudget, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, team_budget, applied = budgets.allocate_team_budget(
                state, team_id, cap_credits, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, team_budget, applied

    def reserve_team_credits(
        self,
        tenant_id: str,
        team_id: str,
        reservation_id: str,
        amount: int,
        idempotency_key: str,
    ) -> Tuple[TenantState, Reservation, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, res, applied = budgets.reserve_team_credits(
                state, team_id, reservation_id, amount, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, res, applied

    def capture_team_reservation(
        self,
        tenant_id: str,
        reservation_id: str,
        actual_amount: int,
        idempotency_key: str,
        now_utc: int = 0,
    ) -> Tuple[TenantState, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, alerts, applied = budgets.capture_team_reservation(
                state, reservation_id, actual_amount, idempotency_key, now_utc=now_utc
            )
            if applied:
                self.repo.save(new_state)
                if self.slack is not None:
                    for alert in alerts:
                        self._with_retry(
                            lambda a=alert: self.slack.post_quota_alert(
                                tenant_id=a.tenant_id,
                                threshold_pct=a.threshold_pct,
                                usage_pct=a.usage_pct,
                                dedupe_key=f"{a.tenant_id}:{a.period_key}:{a.threshold_pct}",
                            )
                        )
            return new_state, applied

    def release_team_reservation(
        self,
        tenant_id: str,
        reservation_id: str,
        idempotency_key: str,
    ) -> Tuple[TenantState, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, applied = budgets.release_team_reservation(
                state, reservation_id, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, applied

    def grant_rollover_credits(
        self,
        tenant_id: str,
        bucket_id: str,
        amount: int,
        expires_at_utc: int,
        idempotency_key: str,
    ) -> Tuple[TenantState, RolloverBucket, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, bucket, applied = rollover.grant_rollover_credits(
                state, bucket_id, amount, expires_at_utc, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, bucket, applied

    def expire_rollover_buckets(
        self,
        tenant_id: str,
        now_utc: int,
        idempotency_key: str,
    ) -> Tuple[TenantState, int, bool]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, forfeited, applied = rollover.expire_rollover_buckets(
                state, now_utc, idempotency_key
            )
            if applied:
                self.repo.save(new_state)
            return new_state, forfeited, applied

    def create_and_issue_invoice(
        self, tenant_id: str, invoice_id: str, amount_cents: int, idempotency_key: str
    ) -> Tuple[TenantState, Invoice, Optional[Dict[str, Any]]]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            state, inv, created = ledger.create_invoice(
                state, invoice_id, amount_cents, idempotency_key
            )
            if created:
                state, inv, _ = ledger.issue_invoice(state, invoice_id)
                self.repo.save(state)
            payment_intent = None
            if self.stripe is not None:
                payment_intent = self._with_retry(
                    lambda: self.stripe.create_payment_intent(
                        tenant_id=tenant_id,
                        invoice_id=inv.invoice_id,
                        amount_cents=inv.amount_cents,
                        idempotency_key=f"pi:{idempotency_key}",
                    )
                )
            return state, inv, payment_intent

    def handle_stripe_webhook(self, event: Dict[str, Any]) -> Tuple[TenantState, Invoice, bool]:
        if event.get("type") != "invoice.payment_succeeded":
            raise ValueError(f"unsupported webhook type: {event.get('type')}")
        data = event["data"]
        tenant_id = data["tenant_id"]
        invoice_id = data["invoice_id"]
        event_id = event["id"]
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, inv, applied = ledger.mark_invoice_paid(state, invoice_id, event_id)
            if applied:
                self.repo.save(new_state)
            return new_state, inv, applied

    def void_invoice(self, tenant_id: str, invoice_id: str) -> Tuple[TenantState, Invoice]:
        with self._lock_for(tenant_id):
            state = self.get_tenant(tenant_id)
            new_state, inv, _ = ledger.void_invoice(state, invoice_id)
            self.repo.save(new_state)
            return new_state, inv
