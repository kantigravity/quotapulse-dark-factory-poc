"""Pure functional team sub-budget management for QuotaPulse.

Every function in this module is pure:
- Takes an immutable TenantState and returns a new TenantState + pure domain outputs.
- ZERO I/O, ZERO mutation of inputs, deterministic for identical arguments.
- Enforces LAW-7 (Team Budget Allocation Cap) and LAW-8 (Team Spend & Reservation Bound)
  while preserving LAW-1 through LAW-6.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Optional, Tuple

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


def capture_team_reservation(
    state: TenantState,
    reservation_id: str,
    actual_amount: int,
    idempotency_key: str,
) -> Tuple[TenantState, Tuple[AlertEvent, ...], bool]:
    """Capture an open reservation and update its linked team sub-budget & 90% alert."""
    return ledger.capture_reservation(
        state=state,
        reservation_id=reservation_id,
        actual_amount=actual_amount,
        idempotency_key=idempotency_key,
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
