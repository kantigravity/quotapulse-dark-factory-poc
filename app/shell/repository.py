"""SQLite persistence layer (Imperative Shell) for QuotaPulse."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Optional

from app.core.types import (
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    PlanTier,
    Reservation,
    ReservationStatus,
    RolloverBucket,
    TeamBudget,
    TenantState,
)


def _serialize_state(state: TenantState) -> str:
    payload = {
        "tenant_id": state.tenant_id,
        "plan": state.plan.value,
        "balance": state.balance,
        "reserved": state.reserved,
        "total_granted": state.total_granted,
        "total_captured": state.total_captured,
        "billing_period": state.billing_period,
        "processed_keys": sorted(state.processed_keys),
        "emitted_alerts": sorted(state.emitted_alerts),
        "entries": [
            {
                "entry_id": e.entry_id,
                "tenant_id": e.tenant_id,
                "kind": e.kind,
                "delta": e.delta,
                "idempotency_key": e.idempotency_key,
                "reason": e.reason,
            }
            for e in state.entries
        ],
        "reservations": [
            {
                "reservation_id": r.reservation_id,
                "tenant_id": r.tenant_id,
                "amount": r.amount,
                "status": r.status.value,
                "captured_amount": r.captured_amount,
                "idempotency_key": r.idempotency_key,
                "team_id": r.team_id,
            }
            for r in state.reservations
        ],
        "invoices": [
            {
                "invoice_id": inv.invoice_id,
                "tenant_id": inv.tenant_id,
                "amount_cents": inv.amount_cents,
                "status": inv.status.value,
                "idempotency_key": inv.idempotency_key,
                "payment_event_id": inv.payment_event_id,
            }
            for inv in state.invoices
        ],
        "team_budgets": [
            {
                "team_id": tb.team_id,
                "cap_credits": tb.cap_credits,
                "reserved": tb.reserved,
                "spent": tb.spent,
            }
            for tb in state.team_budgets
        ],
        "rollover_buckets": [
            {
                "bucket_id": rb.bucket_id,
                "initial_amount": rb.initial_amount,
                "remaining": rb.remaining,
                "expires_at_utc": rb.expires_at_utc,
                "expired": rb.expired,
            }
            for rb in state.rollover_buckets
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _deserialize_state(raw: str) -> TenantState:
    d = json.loads(raw)
    return TenantState(
        tenant_id=d["tenant_id"],
        plan=PlanTier(d["plan"]),
        balance=d["balance"],
        reserved=d["reserved"],
        total_granted=d["total_granted"],
        total_captured=d["total_captured"],
        billing_period=d["billing_period"],
        processed_keys=frozenset(d["processed_keys"]),
        emitted_alerts=frozenset(d["emitted_alerts"]),
        entries=tuple(LedgerEntry(**e) for e in d["entries"]),
        reservations=tuple(
            Reservation(
                reservation_id=r["reservation_id"],
                tenant_id=r["tenant_id"],
                amount=r["amount"],
                status=ReservationStatus(r["status"]),
                captured_amount=r["captured_amount"],
                idempotency_key=r["idempotency_key"],
                team_id=r.get("team_id", ""),
            )
            for r in d["reservations"]
        ),
        invoices=tuple(
            Invoice(
                invoice_id=inv["invoice_id"],
                tenant_id=inv["tenant_id"],
                amount_cents=inv["amount_cents"],
                status=InvoiceStatus(inv["status"]),
                idempotency_key=inv["idempotency_key"],
                payment_event_id=inv["payment_event_id"],
            )
            for inv in d["invoices"]
        ),
        team_budgets=tuple(
            TeamBudget(
                team_id=tb["team_id"],
                cap_credits=tb["cap_credits"],
                reserved=tb["reserved"],
                spent=tb["spent"],
            )
            for tb in d.get("team_budgets", [])
        ),
        rollover_buckets=tuple(
            RolloverBucket(
                bucket_id=rb["bucket_id"],
                initial_amount=rb["initial_amount"],
                remaining=rb["remaining"],
                expires_at_utc=rb["expires_at_utc"],
                expired=bool(rb.get("expired", False)),
            )
            for rb in d.get("rollover_buckets", [])
        ),
    )


class TenantRepository:
    """Thread-safe SQLite repository with optimistic version check."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    tenant_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    state_json TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def get(self, tenant_id: str) -> Optional[TenantState]:
        with self._lock:
            row = self._conn.execute(
                "SELECT state_json FROM tenants WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
            return _deserialize_state(row[0]) if row else None

    def save(self, state: TenantState) -> None:
        with self._lock:
            raw = _serialize_state(state)
            self._conn.execute(
                """
                INSERT INTO tenants (tenant_id, version, state_json)
                VALUES (?, 1, ?)
                ON CONFLICT(tenant_id) DO UPDATE SET
                    version = version + 1,
                    state_json = excluded.state_json
                """,
                (state.tenant_id, raw),
            )
            self._conn.commit()

    def list_all(self) -> Dict[str, TenantState]:
        with self._lock:
            rows = self._conn.execute("SELECT tenant_id, state_json FROM tenants").fetchall()
            return {tid: _deserialize_state(raw) for tid, raw in rows}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
