"""Pure functional invoice state machine & proration helpers for QuotaPulse."""
from __future__ import annotations

from dataclasses import replace
from typing import Tuple

from app.core.types import (
    ALLOWED_INVOICE_TRANSITIONS,
    InvalidAmountError,
    Invoice,
    InvoiceStatus,
    InvoiceTransitionError,
    TenantIsolationError,
    TenantState,
)


def create_invoice(
    state: TenantState,
    invoice_id: str,
    amount_cents: int,
    idempotency_key: str,
) -> Tuple[TenantState, Invoice, bool]:
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if amount_cents <= 0:
        raise InvalidAmountError("invoice amount_cents must be > 0")

    scoped_key = f"invoice:{idempotency_key}"
    if scoped_key in state.processed_keys:
        existing = next(i for i in state.invoices if i.idempotency_key == scoped_key)
        return state, existing, False

    if any(i.invoice_id == invoice_id for i in state.invoices):
        raise InvoiceTransitionError(f"duplicate invoice_id: {invoice_id}")

    inv = Invoice(
        invoice_id=invoice_id,
        tenant_id=state.tenant_id,
        amount_cents=amount_cents,
        status=InvoiceStatus.DRAFT,
        idempotency_key=scoped_key,
    )
    new_state = replace(
        state,
        invoices=state.invoices + (inv,),
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, inv, True


def _transition_invoice(
    state: TenantState,
    invoice_id: str,
    target_status: InvoiceStatus,
    payment_event_id: str = "",
) -> Tuple[TenantState, Invoice, bool]:
    idx = next(
        (i for i, inv in enumerate(state.invoices) if inv.invoice_id == invoice_id),
        None,
    )
    if idx is None:
        raise InvoiceTransitionError(f"invoice not found: {invoice_id}")

    inv = state.invoices[idx]
    if inv.tenant_id != state.tenant_id:
        raise TenantIsolationError("cross-tenant invoice mutation forbidden")

    if (
        target_status == InvoiceStatus.PAID
        and inv.status == InvoiceStatus.PAID
        and payment_event_id
        and inv.payment_event_id == payment_event_id
    ):
        return state, inv, False

    allowed = ALLOWED_INVOICE_TRANSITIONS[inv.status]
    if target_status not in allowed:
        raise InvoiceTransitionError(
            f"illegal invoice transition: {inv.status.value} -> {target_status.value}"
        )

    updated = replace(
        inv,
        status=target_status,
        payment_event_id=payment_event_id or inv.payment_event_id,
    )
    new_invoices = state.invoices[:idx] + (updated,) + state.invoices[idx + 1 :]
    return replace(state, invoices=new_invoices), updated, True


def issue_invoice(state: TenantState, invoice_id: str) -> Tuple[TenantState, Invoice, bool]:
    return _transition_invoice(state, invoice_id, InvoiceStatus.ISSUED)


def mark_invoice_paid(
    state: TenantState,
    invoice_id: str,
    payment_event_id: str,
) -> Tuple[TenantState, Invoice, bool]:
    if not payment_event_id:
        raise ValueError("payment_event_id is required")
    return _transition_invoice(
        state, invoice_id, InvoiceStatus.PAID, payment_event_id=payment_event_id
    )


def void_invoice(state: TenantState, invoice_id: str) -> Tuple[TenantState, Invoice, bool]:
    return _transition_invoice(state, invoice_id, InvoiceStatus.VOIDED)


def calculate_downgrade_proration_refund_cents(
    monthly_price_diff_cents: int,
    remaining_days: int,
    total_days: int,
    rounding_policy: str = "floor",
) -> int:
    """Compute pro-rata refund on mid-cycle downgrade (AMBIGUITY-1 demo)."""
    if monthly_price_diff_cents < 0 or remaining_days < 0 or total_days <= 0:
        raise InvalidAmountError("invalid proration inputs")
    if remaining_days > total_days:
        raise InvalidAmountError("remaining_days cannot exceed total_days")

    if rounding_policy not in ("floor", "ceil", "no_refund"):
        raise InvalidAmountError(f"unsupported rounding_policy: {rounding_policy}")
    if rounding_policy == "no_refund":
        return 0
    numerator = monthly_price_diff_cents * remaining_days
    if rounding_policy == "ceil":
        return (numerator + total_days - 1) // total_days
    return numerator // total_days
