"""Pure functional Credit Rollover & Expiration management for QuotaPulse.

Every function in this module is pure:
- Takes immutable domain objects and returns new immutable objects.
- ZERO I/O, ZERO system clock (`time`), ZERO randomness, deterministic for identical inputs.
- Enforces LAW-9 (Rollover Non-Negativity & Cap Bound) and LAW-10 (Expiry Monotonicity & LAW-2 Safety)
  while preserving LAW-1 (Conservation) and LAW-7 (Monotonic total_granted).
"""
from __future__ import annotations

from dataclasses import replace
from typing import List, Optional, Tuple

from app.core.types import (
    InvalidAmountError,
    LedgerEntry,
    RolloverBucket,
    RolloverError,
    TenantState,
)


def grant_rollover_credits(
    state: TenantState,
    bucket_id: str,
    amount: int,
    expires_at_utc: int,
    idempotency_key: str,
) -> Tuple[TenantState, RolloverBucket, bool]:
    """Grant expiring rollover credits idempotently, keeping balance & total_granted synced."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if not bucket_id or not bucket_id.strip():
        raise ValueError("bucket_id must be non-empty")
    if amount <= 0:
        raise InvalidAmountError("rollover amount must be strictly positive")
    if expires_at_utc <= 0:
        raise InvalidAmountError("expires_at_utc must be strictly positive UTC epoch seconds")

    scoped_key = f"rollover_grant:{bucket_id}:{idempotency_key}"
    existing = next((b for b in state.rollover_buckets if b.bucket_id == bucket_id), None)
    if scoped_key in state.processed_keys:
        if existing is None:
            raise RolloverError(f"idempotency key recorded but rollover bucket missing: {bucket_id}")
        return state, existing, False
    if existing is not None:
        raise RolloverError(f"duplicate rollover bucket_id: {bucket_id}")

    from app.core import ledger

    next_state, applied = ledger.grant_credits(
        state,
        amount=amount,
        idempotency_key=f"rg:{bucket_id}:{idempotency_key}",
        reason=f"rollover_grant:{bucket_id}",
    )
    if not applied:
        raise RolloverError(f"underlying grant already applied for bucket {bucket_id}")

    bucket = RolloverBucket(
        bucket_id=bucket_id,
        initial_amount=amount,
        remaining=amount,
        expires_at_utc=expires_at_utc,
        expired=False,
    )
    final_state = replace(
        next_state,
        rollover_buckets=next_state.rollover_buckets + (bucket,),
        processed_keys=next_state.processed_keys | {scoped_key},
    )
    return final_state, bucket, True


def consume_rollover_fifo(
    buckets: Tuple[RolloverBucket, ...],
    actual_amount: int,
    now_utc: int = 0,
) -> Tuple[Tuple[RolloverBucket, ...], int]:
    """Consume active rollover buckets (`not expired` and `expires_at_utc > now_utc`) in FIFO order."""
    if actual_amount <= 0 or not buckets:
        return buckets, 0

    # Rank active buckets by (expires_at_utc, bucket_id) ascending
    indexed = list(buckets)
    order = sorted(
        range(len(indexed)),
        key=lambda i: (indexed[i].expires_at_utc, indexed[i].bucket_id),
    )

    rem_to_consume = actual_amount
    total_consumed = 0
    for i in order:
        if rem_to_consume <= 0:
            break
        b = indexed[i]
        if b.expired or b.expires_at_utc <= now_utc or b.remaining <= 0:
            continue
        take = min(b.remaining, rem_to_consume)
        indexed[i] = replace(b, remaining=b.remaining - take)
        rem_to_consume -= take
        total_consumed += take

    return tuple(indexed), total_consumed


def expire_rollover_buckets(
    state: TenantState,
    now_utc: int,
    idempotency_key: str,
) -> Tuple[TenantState, int, bool]:
    """Irreversibly expire all buckets with `expires_at_utc <= now_utc` while preserving LAW-1/LAW-2/LAW-7."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if now_utc <= 0:
        raise InvalidAmountError("now_utc must be strictly positive UTC epoch seconds")

    scoped_key = f"rollover_expire:{idempotency_key}"
    if scoped_key in state.processed_keys:
        return state, 0, False

    due_indices = [
        i
        for i, b in enumerate(state.rollover_buckets)
        if not b.expired and b.expires_at_utc <= now_utc
    ]
    if not due_indices:
        new_state = replace(state, processed_keys=state.processed_keys | {scoped_key})
        return new_state, 0, True

    total_forfeit = sum(state.rollover_buckets[i].remaining for i in due_indices)
    new_balance = state.balance - total_forfeit
    if new_balance - state.reserved < -state.overdraft_limit:
        raise RolloverError(
            f"cannot expire {total_forfeit} rollover credits while open reservations depend on them: "
            f"post_available={new_balance - state.reserved} < -overdraft_limit({-state.overdraft_limit})"
        )

    due_set = set(due_indices)
    updated_buckets = tuple(
        replace(b, remaining=0, expired=True) if i in due_set else b
        for i, b in enumerate(state.rollover_buckets)
    )

    new_entries = state.entries
    if total_forfeit > 0:
        entry = LedgerEntry(
            entry_id=f"ent_{len(state.entries) + 1}",
            tenant_id=state.tenant_id,
            kind="expire",
            delta=-total_forfeit,
            idempotency_key=scoped_key,
            reason=f"rollover_expire:{now_utc}",
        )
        new_entries = state.entries + (entry,)

    new_state = replace(
        state,
        balance=new_balance,
        total_captured=state.total_captured + total_forfeit,
        entries=new_entries,
        rollover_buckets=updated_buckets,
        processed_keys=state.processed_keys | {scoped_key},
    )
    return new_state, total_forfeit, True


def verify_rollover_invariants(state: TenantState) -> Optional[str]:
    """Runtime invariant checker mirroring Formal Laws 9 and 10."""
    seen: set[str] = set()
    active_sum = 0
    for b in state.rollover_buckets:
        if b.bucket_id in seen:
            return f"LAW-9 violation: duplicate rollover bucket_id={b.bucket_id}"
        seen.add(b.bucket_id)
        if b.initial_amount <= 0:
            return f"LAW-9 violation: bucket {b.bucket_id} initial_amount={b.initial_amount} <= 0"
        if b.remaining < 0 or b.remaining > b.initial_amount:
            return (
                f"LAW-9 violation: bucket {b.bucket_id} remaining={b.remaining} "
                f"outside [0, {b.initial_amount}]"
            )
        if b.expired and b.remaining != 0:
            return f"LAW-10 violation: expired bucket {b.bucket_id} has remaining={b.remaining}"
        if not b.expired:
            active_sum += b.remaining
    if active_sum > max(0, state.balance):
        return f"LAW-9 violation: active rollover sum={active_sum} > max(0, balance={state.balance})"
    return None
