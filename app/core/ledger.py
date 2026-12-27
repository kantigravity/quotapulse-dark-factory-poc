"""Pure functional credit ledger & billing state transitions for QuotaPulse.

Every function in this module is pure:
- Takes an immutable TenantState and returns a new TenantState + pure domain outputs.
- Zero I/O, zero mutation of inputs, deterministic for identical arguments.
"""
from __future__ import annotations

from dataclasses import replace
from typing import List, Optional, Tuple

from app.core.types import (
    ALLOWED_INVOICE_TRANSITIONS,
    AlertEvent,
    InsufficientCreditsError,
    InvalidAmountError,
    Invoice,
    InvoiceStatus,
    InvoiceTransitionError,
    LedgerEntry,
    PlanTier,
    Reservation,
    ReservationError,
    ReservationStatus,
    TeamBudgetError,
    TenantIsolationError,
    TenantState,
)


def create_tenant(
    tenant_id: str,
    plan: PlanTier,
    initial_credits: int = 0,
    idempotency_key: str = "init",
    billing_period: str = "2026-12",
) -> TenantState:
    if not tenant_id or not tenant_id.strip():
        raise ValueError("tenant_id must be non-empty")
    if initial_credits < 0:
        raise InvalidAmountError("initial_credits must be >= 0")

    state = TenantState(
        tenant_id=tenant_id,
        plan=plan,
        billing_period=billing_period,
    )
    if initial_credits > 0:
        state, _ = grant_credits(
            state=state,
            amount=initial_credits,
            idempotency_key=f"init:{idempotency_key}",
            reason="initial_grant",
        )
    return state


def grant_credits(
    state: TenantState,
    amount: int,
    idempotency_key: str,
    reason: str = "manual_grant",
) -> Tuple[TenantState, bool]:
    """Grant credits to a tenant. Returns (new_state, applied)."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if amount <= 0:
        raise InvalidAmountError("grant amount must be strictly positive")

    scoped_key = f"grant:{idempotency_key}"
    if scoped_key in state.processed_keys:
        return state, False

    entry = LedgerEntry(
        entry_id=f"ent_{len(state.entries) + 1}",
        tenant_id=state.tenant_id,
        kind="grant",
        delta=amount,
        idempotency_key=scoped_key,
        reason=reason,
    )
    new_state = replace(
        state,
        balance=state.balance + amount,
        total_granted=state.total_granted + amount,
        entries=state.entries + (entry,),
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, True


def reserve_credits(
    state: TenantState,
    reservation_id: str,
    amount: int,
    idempotency_key: str,
) -> Tuple[TenantState, Reservation, bool]:
    """Reserve credits prior to async API execution."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if amount <= 0:
        raise InvalidAmountError("reservation amount must be strictly positive")

    scoped_key = f"reserve:{idempotency_key}"
    if scoped_key in state.processed_keys:
        existing = next(
            (r for r in state.reservations if r.idempotency_key == scoped_key),
            None,
        )
        if existing is None:
            raise ReservationError("idempotency key recorded but reservation missing")
        return state, existing, False

    if any(r.reservation_id == reservation_id for r in state.reservations):
        raise ReservationError(f"duplicate reservation_id: {reservation_id}")

    projected_available = state.balance - (state.reserved + amount)
    if projected_available < -state.overdraft_limit:
        raise InsufficientCreditsError(
            f"available={state.available_credits}, requested={amount}, overdraft={state.overdraft_limit}"
        )

    res = Reservation(
        reservation_id=reservation_id,
        tenant_id=state.tenant_id,
        amount=amount,
        status=ReservationStatus.OPEN,
        idempotency_key=scoped_key,
    )
    new_state = replace(
        state,
        reserved=state.reserved + amount,
        reservations=state.reservations + (res,),
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, res, True


def capture_reservation(
    state: TenantState,
    reservation_id: str,
    actual_amount: int,
    idempotency_key: str,
) -> Tuple[TenantState, Tuple[AlertEvent, ...], bool]:
    """Settle an open reservation with actual_amount in [0, reserved_amount]."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")

    scoped_key = f"capture:{reservation_id}:{idempotency_key}"
    if scoped_key in state.processed_keys:
        return state, (), False

    idx = next(
        (i for i, r in enumerate(state.reservations) if r.reservation_id == reservation_id),
        None,
    )
    if idx is None:
        raise ReservationError(f"reservation not found: {reservation_id}")

    target = state.reservations[idx]
    if target.tenant_id != state.tenant_id:
        raise TenantIsolationError("cross-tenant reservation capture forbidden")
    if target.status != ReservationStatus.OPEN:
        raise ReservationError(f"reservation {reservation_id} is not open (status={target.status.value})")
    if actual_amount < 0 or actual_amount > target.amount:
        raise InvalidAmountError(
            f"actual_amount={actual_amount} must be within [0, {target.amount}]"
        )

    updated_res = replace(
        target,
        status=ReservationStatus.CAPTURED,
        captured_amount=actual_amount,
    )
    new_reservations = (
        state.reservations[:idx] + (updated_res,) + state.reservations[idx + 1 :]
    )

    new_entries = state.entries
    if actual_amount > 0:
        entry = LedgerEntry(
            entry_id=f"ent_{len(state.entries) + 1}",
            tenant_id=state.tenant_id,
            kind="capture",
            delta=-actual_amount,
            idempotency_key=scoped_key,
            reason=f"capture:{reservation_id}",
        )
        new_entries = state.entries + (entry,)

    new_balance = state.balance - actual_amount
    new_reserved = state.reserved - target.amount
    new_total_captured = state.total_captured + actual_amount

    # Compute pure quota threshold alert events (80%, 100%)
    alerts: List[AlertEvent] = []
    emitted = set(state.emitted_alerts)
    if state.total_granted > 0:
        usage_pct = (new_total_captured / state.total_granted) * 100.0
        for threshold in (80, 100):
            alert_key = f"{state.billing_period}:{threshold}"
            if usage_pct >= threshold and alert_key not in emitted:
                emitted.add(alert_key)
                alerts.append(
                    AlertEvent(
                        tenant_id=state.tenant_id,
                        threshold_pct=threshold,
                        usage_pct=round(usage_pct, 2),
                        period_key=state.billing_period,
                    )
                )

    new_team_budgets = state.team_budgets
    if target.team_id:
        team_idx = next(
            (i for i, t in enumerate(state.team_budgets) if t.team_id == target.team_id),
            None,
        )
        if team_idx is None:
            raise TeamBudgetError(f"team budget not found: {target.team_id}")
        team = state.team_budgets[team_idx]
        if team.reserved < target.amount:
            raise TeamBudgetError(
                f"team {team.team_id} reserved ({team.reserved}) < reservation ({target.amount})"
            )
        new_team_reserved = team.reserved - target.amount
        new_team_spent = team.spent + actual_amount
        if new_team_spent + new_team_reserved > team.cap_credits:
            raise TeamBudgetError(
                f"team {team.team_id} bound exceeded after capture: "
                f"spent={new_team_spent}, reserved={new_team_reserved}, cap={team.cap_credits}"
            )
        updated_team = replace(team, reserved=new_team_reserved, spent=new_team_spent)
        new_team_budgets = (
            state.team_budgets[:team_idx]
            + (updated_team,)
            + state.team_budgets[team_idx + 1 :]
        )
        if updated_team.cap_credits > 0:
            team_usage_pct = (updated_team.spent / updated_team.cap_credits) * 100.0
            team_period_key = f"{state.billing_period}:team:{updated_team.team_id}"
            team_alert_key = f"{team_period_key}:90"
            if team_usage_pct >= 90.0 and team_alert_key not in emitted:
                emitted.add(team_alert_key)
                alerts.append(
                    AlertEvent(
                        tenant_id=state.tenant_id,
                        threshold_pct=90,
                        usage_pct=round(team_usage_pct, 2),
                        period_key=team_period_key,
                    )
                )

    new_state = replace(
        state,
        balance=new_balance,
        reserved=new_reserved,
        total_captured=new_total_captured,
        entries=new_entries,
        reservations=new_reservations,
        team_budgets=new_team_budgets,
        processed_keys=state.processed_keys | {scoped_key},
        emitted_alerts=frozenset(emitted),
    )
    return new_state, tuple(alerts), True


def release_reservation(
    state: TenantState,
    reservation_id: str,
    idempotency_key: str,
) -> Tuple[TenantState, bool]:
    """Release an open reservation back to available credits."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")

    scoped_key = f"release:{reservation_id}:{idempotency_key}"
    if scoped_key in state.processed_keys:
        return state, False

    idx = next(
        (i for i, r in enumerate(state.reservations) if r.reservation_id == reservation_id),
        None,
    )
    if idx is None:
        raise ReservationError(f"reservation not found: {reservation_id}")

    target = state.reservations[idx]
    if target.tenant_id != state.tenant_id:
        raise TenantIsolationError("cross-tenant reservation release forbidden")
    if target.status != ReservationStatus.OPEN:
        raise ReservationError(f"reservation {reservation_id} is not open (status={target.status.value})")

    new_team_budgets = state.team_budgets
    if target.team_id:
        team_idx = next(
            (i for i, t in enumerate(state.team_budgets) if t.team_id == target.team_id),
            None,
        )
        if team_idx is None:
            raise TeamBudgetError(f"team budget not found: {target.team_id}")
        team = state.team_budgets[team_idx]
        if team.reserved < target.amount:
            raise TeamBudgetError(
                f"team {team.team_id} reserved ({team.reserved}) < reservation ({target.amount})"
            )
        updated_team = replace(team, reserved=team.reserved - target.amount)
        new_team_budgets = (
            state.team_budgets[:team_idx]
            + (updated_team,)
            + state.team_budgets[team_idx + 1 :]
        )

    updated_res = replace(target, status=ReservationStatus.RELEASED)
    new_reservations = (
        state.reservations[:idx] + (updated_res,) + state.reservations[idx + 1 :]
    )
    new_state = replace(
        state,
        reserved=state.reserved - target.amount,
        reservations=new_reservations,
        team_budgets=new_team_budgets,
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, True


from app.core.billing import (  # noqa: E402, F401
    calculate_downgrade_proration_refund_cents,
    create_invoice,
    issue_invoice,
    mark_invoice_paid,
    void_invoice,
)


def verify_state_invariants(state: TenantState) -> Optional[str]:
    """Runtime invariant checker mirroring Formal Laws 1-3 & 6-8."""
    if state.balance != state.total_granted - state.total_captured:
        return (
            f"LAW-1 violation: balance={state.balance} != "
            f"granted({state.total_granted}) - captured({state.total_captured})"
        )
    if state.reserved < 0:
        return f"LAW-2 violation: reserved={state.reserved} < 0"
    if state.balance - state.reserved < -state.overdraft_limit:
        return (
            f"LAW-2 violation: available={state.balance - state.reserved} < "
            f"-overdraft_limit({-state.overdraft_limit})"
        )
    open_sum = sum(r.amount for r in state.reservations if r.status == ReservationStatus.OPEN)
    if state.reserved != open_sum:
        return f"LAW-3 violation: reserved={state.reserved} != open_sum={open_sum}"
    for r in state.reservations:
        if r.tenant_id != state.tenant_id:
            return f"LAW-6 violation: foreign reservation tenant={r.tenant_id}"
        if r.captured_amount < 0 or r.captured_amount > r.amount:
            return f"LAW-3 violation: captured={r.captured_amount} outside [0, {r.amount}]"
    for inv in state.invoices:
        if inv.tenant_id != state.tenant_id:
            return f"LAW-6 violation: foreign invoice tenant={inv.tenant_id}"

    seen_teams = set()
    total_caps = 0
    for team in state.team_budgets:
        if team.team_id in seen_teams:
            return f"LAW-7 violation: duplicate team_id={team.team_id}"
        seen_teams.add(team.team_id)
        if team.cap_credits <= 0:
            return f"LAW-7 violation: team {team.team_id} cap_credits={team.cap_credits} <= 0"
        if team.spent < 0:
            return f"LAW-8 violation: team {team.team_id} spent={team.spent} < 0"
        if team.reserved < 0:
            return f"LAW-8 violation: team {team.team_id} reserved={team.reserved} < 0"
        if team.spent + team.reserved > team.cap_credits:
            return (
                f"LAW-8 violation: team {team.team_id} spent({team.spent}) + "
                f"reserved({team.reserved}) > cap({team.cap_credits})"
            )
        team_open_sum = sum(
            r.amount
            for r in state.reservations
            if r.status == ReservationStatus.OPEN and r.team_id == team.team_id
        )
        if team.reserved != team_open_sum:
            return (
                f"LAW-8 violation: team {team.team_id} reserved={team.reserved} "
                f"!= open_sum={team_open_sum}"
            )
        total_caps += team.cap_credits
    if total_caps > state.total_granted:
        return (
            f"LAW-7 violation: sum(team caps)={total_caps} > "
            f"total_granted={state.total_granted}"
        )
    return None
