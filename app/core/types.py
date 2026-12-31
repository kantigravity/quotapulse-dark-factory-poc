"""Immutable domain types and state machines for QuotaPulse.

STRICT RULE (enforced by Architecture Fitness Harness):
- ZERO I/O, ZERO network, ZERO DB, ZERO system clock, ZERO randomness.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, FrozenSet, Tuple


class DomainError(Exception):
    """Base error for domain invariant violations."""


class InvalidAmountError(DomainError):
    """Raised when an amount violates positivity or bounds."""


class InsufficientCreditsError(DomainError):
    """Raised when available credits would fall below -overdraft_limit."""


class ReservationError(DomainError):
    """Raised on illegal reservation lookup or state transition."""


class InvoiceTransitionError(DomainError):
    """Raised on illegal invoice state machine transition."""


class TenantIsolationError(DomainError):
    """Raised when a cross-tenant operation is attempted."""


class TeamBudgetError(DomainError):
    """Raised on team sub-budget lookup, cap, or bound violations."""


class RolloverError(DomainError):
    """Raised on rollover bucket lookup, expiry guard, or invariant violations."""


class PlanTier(str, Enum):
    FREE = "free"
    PRO = "pro"
    ENTERPRISE = "enterprise"

    @property
    def overdraft_limit(self) -> int:
        return {
            PlanTier.FREE: 0,
            PlanTier.PRO: 100,
            PlanTier.ENTERPRISE: 1000,
        }[self]

    @property
    def monthly_included_credits(self) -> int:
        return {
            PlanTier.FREE: 100,
            PlanTier.PRO: 1_000,
            PlanTier.ENTERPRISE: 10_000,
        }[self]


class ReservationStatus(str, Enum):
    OPEN = "open"
    CAPTURED = "captured"
    RELEASED = "released"


class InvoiceStatus(str, Enum):
    DRAFT = "draft"
    ISSUED = "issued"
    PAID = "paid"
    VOIDED = "voided"


ALLOWED_INVOICE_TRANSITIONS: Dict[InvoiceStatus, FrozenSet[InvoiceStatus]] = {
    InvoiceStatus.DRAFT: frozenset({InvoiceStatus.ISSUED, InvoiceStatus.VOIDED}),
    InvoiceStatus.ISSUED: frozenset({InvoiceStatus.PAID, InvoiceStatus.VOIDED}),
    InvoiceStatus.PAID: frozenset(),
    InvoiceStatus.VOIDED: frozenset(),
}


@dataclass(frozen=True)
class LedgerEntry:
    entry_id: str
    tenant_id: str
    kind: str  # "grant" | "capture" | "refund" | "expire"
    delta: int  # positive for grant/refund, negative for capture
    idempotency_key: str
    reason: str = ""


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    tenant_id: str
    amount: int
    status: ReservationStatus = ReservationStatus.OPEN
    captured_amount: int = 0
    idempotency_key: str = ""
    team_id: str = ""


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    tenant_id: str
    amount_cents: int
    status: InvoiceStatus = InvoiceStatus.DRAFT
    idempotency_key: str = ""
    payment_event_id: str = ""


@dataclass(frozen=True)
class AlertEvent:
    tenant_id: str
    threshold_pct: int  # 80, 90, or 100
    usage_pct: float
    period_key: str


@dataclass(frozen=True)
class TeamBudget:
    team_id: str
    cap_credits: int
    reserved: int = 0
    spent: int = 0

    @property
    def available_credits(self) -> int:
        return self.cap_credits - self.spent - self.reserved


@dataclass(frozen=True)
class RolloverBucket:
    bucket_id: str
    initial_amount: int
    remaining: int
    expires_at_utc: int
    expired: bool = False


@dataclass(frozen=True)
class TenantState:
    tenant_id: str
    plan: PlanTier
    balance: int = 0
    reserved: int = 0
    total_granted: int = 0
    total_captured: int = 0
    entries: Tuple[LedgerEntry, ...] = ()
    reservations: Tuple[Reservation, ...] = ()
    invoices: Tuple[Invoice, ...] = ()
    team_budgets: Tuple[TeamBudget, ...] = ()
    rollover_buckets: Tuple[RolloverBucket, ...] = ()
    processed_keys: FrozenSet[str] = field(default_factory=frozenset)
    emitted_alerts: FrozenSet[str] = field(default_factory=frozenset)
    billing_period: str = "2026-12"

    @property
    def overdraft_limit(self) -> int:
        return self.plan.overdraft_limit

    @property
    def available_credits(self) -> int:
        return self.balance - self.reserved
