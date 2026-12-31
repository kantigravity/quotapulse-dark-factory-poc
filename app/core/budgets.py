"""Pure functional team sub-budget management for QuotaPulse.

Every function in this module is pure:
- Takes an immutable TenantState and returns a new TenantState + pure domain outputs.
- ZERO I/O, ZERO mutation of inputs, deterministic for identical arguments.
- Enforces LAW-7 (Team Budget Allocation Cap) and LAW-8 (Team Spend & Reservation Bound)
  while preserving LAW-1 through LAW-6.
"""
from __future__ import annotations

from dataclasses import replace
from typing import List, Optional, Set, Tuple

from app.core import ledger
from app.core.types import (
    AlertEvent,
    InvalidAmountError,
    Reservation,
    ReservationError,
    TeamBudget,
    TeamBudgetError,
    TenantState,
)


def _find_team(state: TenantState, team_id: str) -> Tuple[Optional[int], Optional[TeamBudget]]:
    for idx, team in enumerate(state.team_budgets):
        if team.team_id == team_id:
            return idx, team
    return None, None


def allocate_team_budget(
    state: TenantState,
    team_id: str,
    cap_credits: int,
    idempotency_key: str,
) -> Tuple[TenantState, TeamBudget, bool]:
    """Allocate or resize a named team sub-budget within the tenant's total_granted cap."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if not team_id or not team_id.strip():
        raise ValueError("team_id must be non-empty")
    if cap_credits <= 0:
        raise InvalidAmountError("cap_credits must be strictly positive")

    scoped_key = f"team_alloc:{team_id}:{idempotency_key}"
    idx, existing = _find_team(state, team_id)
    if scoped_key in state.processed_keys:
        if existing is None:
            raise TeamBudgetError(f"idempotency key recorded but team budget missing: {team_id}")
        return state, existing, False

    if existing is not None and idx is not None:
        if cap_credits < existing.spent + existing.reserved:
            raise TeamBudgetError(
                f"cap_credits={cap_credits} < spent({existing.spent}) + "
                f"reserved({existing.reserved}) for team {team_id}"
            )
        other_caps = sum(t.cap_credits for i, t in enumerate(state.team_budgets) if i != idx)
        if other_caps + cap_credits > state.total_granted:
            raise TeamBudgetError(
                f"total team caps ({other_caps + cap_credits}) exceed "
                f"total_granted ({state.total_granted})"
            )
        updated_team = replace(existing, cap_credits=cap_credits)
        new_teams = (
            state.team_budgets[:idx] + (updated_team,) + state.team_budgets[idx + 1 :]
        )
    else:
        current_caps = sum(t.cap_credits for t in state.team_budgets)
        if current_caps + cap_credits > state.total_granted:
            raise TeamBudgetError(
                f"total team caps ({current_caps + cap_credits}) exceed "
                f"total_granted ({state.total_granted})"
            )
        updated_team = TeamBudget(team_id=team_id, cap_credits=cap_credits, reserved=0, spent=0)
        new_teams = state.team_budgets + (updated_team,)

    new_state = replace(
        state,
        team_budgets=new_teams,
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, updated_team, True


def reserve_team_credits(
    state: TenantState,
    team_id: str,
    reservation_id: str,
    amount: int,
    idempotency_key: str,
) -> Tuple[TenantState, Reservation, bool]:
    """Reserve credits against both a registered team's sub-budget and the tenant ledger."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if not team_id or not team_id.strip():
        raise ValueError("team_id must be non-empty")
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

    team_idx, team = _find_team(state, team_id)
    if team is None or team_idx is None:
        raise TeamBudgetError(f"team budget not found: {team_id}")

    if team.spent + team.reserved + amount > team.cap_credits:
        raise TeamBudgetError(
            f"team {team_id} budget exceeded: spent={team.spent}, "
            f"reserved={team.reserved}, requested={amount}, cap={team.cap_credits}"
        )

    next_state, res, applied = ledger.reserve_credits(
        state=state,
        reservation_id=reservation_id,
        amount=amount,
        idempotency_key=idempotency_key,
    )
    if not applied:
        return next_state, res, False

    tagged_res = replace(res, team_id=team_id)
    new_reservations = next_state.reservations[:-1] + (tagged_res,)
    updated_team = replace(team, reserved=team.reserved + amount)
    new_teams = (
        next_state.team_budgets[:team_idx]
        + (updated_team,)
        + next_state.team_budgets[team_idx + 1 :]
    )
    final_state = replace(
        next_state,
        reservations=new_reservations,
        team_budgets=new_teams,
    )
    return final_state, tagged_res, True


def settle_team_on_capture(
    state: TenantState,
    team_id: str,
    reserved_amount: int,
    actual_amount: int,
    emitted: Set[str],
) -> Tuple[Tuple[TeamBudget, ...], List[AlertEvent], Set[str]]:
    """Pure team-budget settlement & 90% team alert helper called from ledger.capture_reservation."""
    team_idx, team = _find_team(state, team_id)
    if team is None or team_idx is None:
        raise TeamBudgetError(f"team budget not found: {team_id}")
    if team.reserved < reserved_amount:
        raise TeamBudgetError(
            f"team {team.team_id} reserved ({team.reserved}) < reservation ({reserved_amount})"
        )
    new_team_reserved = team.reserved - reserved_amount
    new_team_spent = team.spent + actual_amount
    if new_team_spent + new_team_reserved > team.cap_credits:
        raise TeamBudgetError(
            f"team {team.team_id} bound exceeded after capture: "
            f"spent={new_team_spent}, reserved={new_team_reserved}, cap={team.cap_credits}"
        )
    updated_team = replace(team, reserved=new_team_reserved, spent=new_team_spent)
    new_teams = (
        state.team_budgets[:team_idx]
        + (updated_team,)
        + state.team_budgets[team_idx + 1 :]
    )
    alerts: List[AlertEvent] = []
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
    return new_teams, alerts, emitted


def settle_team_on_release(
    state: TenantState,
    team_id: str,
    reserved_amount: int,
) -> Tuple[TeamBudget, ...]:
    """Pure team-budget release helper called from ledger.release_reservation."""
    team_idx, team = _find_team(state, team_id)
    if team is None or team_idx is None:
        raise TeamBudgetError(f"team budget not found: {team_id}")
    if team.reserved < reserved_amount:
        raise TeamBudgetError(
            f"team {team.team_id} reserved ({team.reserved}) < reservation ({reserved_amount})"
        )
    updated_team = replace(team, reserved=team.reserved - reserved_amount)
    return (
        state.team_budgets[:team_idx]
        + (updated_team,)
        + state.team_budgets[team_idx + 1 :]
    )


def verify_team_only_invariants(state: TenantState) -> Optional[str]:
    """Verify LAW-7 and LAW-8 team sub-budget invariants."""
    from app.core.types import ReservationStatus

    seen_teams: Set[str] = set()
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


def capture_team_reservation(
    state: TenantState,
    reservation_id: str,
    actual_amount: int,
    idempotency_key: str,
    now_utc: int = 0,
) -> Tuple[TenantState, Tuple[AlertEvent, ...], bool]:
    """Capture an open reservation and update its linked team sub-budget & 90% alert."""
    return ledger.capture_reservation(
        state=state,
        reservation_id=reservation_id,
        actual_amount=actual_amount,
        idempotency_key=idempotency_key,
        now_utc=now_utc,
    )


def release_team_reservation(
    state: TenantState,
    reservation_id: str,
    idempotency_key: str,
) -> Tuple[TenantState, bool]:
    """Release an open reservation and restore its linked team sub-budget reserved credits."""
    return ledger.release_reservation(
        state=state,
        reservation_id=reservation_id,
        idempotency_key=idempotency_key,
    )


def verify_team_budget_invariants(state: TenantState) -> Optional[str]:
    """Runtime invariant checker mirroring Formal Laws 1-3, 6, 7, and 8."""
    return ledger.verify_state_invariants(state)
