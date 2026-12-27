"""In-repo Unit Tests + Hypothesis Stateful Property-Based Tests for QuotaPulse."""
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from app.core import ledger
from app.core.types import (
    InsufficientCreditsError,
    InvalidAmountError,
    InvoiceStatus,
    InvoiceTransitionError,
    PlanTier,
    ReservationStatus,
)


def test_grant_and_idempotency() -> None:
    s = ledger.create_tenant("t1", PlanTier.FREE, initial_credits=50)
    s, applied1 = ledger.grant_credits(s, 30, idempotency_key="g1")
    s, applied2 = ledger.grant_credits(s, 30, idempotency_key="g1")
    assert applied1 is True
    assert applied2 is False
    assert s.balance == 80
    assert ledger.verify_state_invariants(s) is None


def test_reserve_capture_release_and_overdraft() -> None:
    s = ledger.create_tenant("t1", PlanTier.PRO, initial_credits=50)  # overdraft=100
    s, res1, _ = ledger.reserve_credits(s, "r1", 120, idempotency_key="k1")
    assert res1.status == ReservationStatus.OPEN
    assert s.available_credits == -70

    with pytest.raises(InsufficientCreditsError):
        ledger.reserve_credits(s, "r2", 31, idempotency_key="k2")  # would hit -101 < -100

    s, alerts, applied = ledger.capture_reservation(s, "r1", 50, idempotency_key="c1")
    assert applied is True
    assert s.balance == 0
    assert s.reserved == 0
    assert {a.threshold_pct for a in alerts} == {80, 100}
    assert ledger.verify_state_invariants(s) is None


def test_invoice_state_machine() -> None:
    s = ledger.create_tenant("t1", PlanTier.ENTERPRISE, initial_credits=100)
    s, inv, _ = ledger.create_invoice(s, "inv1", 5000, idempotency_key="ik1")
    assert inv.status == InvoiceStatus.DRAFT
    s, inv, _ = ledger.issue_invoice(s, "inv1")
    assert inv.status == InvoiceStatus.ISSUED
    s, inv, _ = ledger.mark_invoice_paid(s, "inv1", payment_event_id="evt_1")
    assert inv.status == InvoiceStatus.PAID

    # Replaying same webhook is idempotent
    s, inv, applied = ledger.mark_invoice_paid(s, "inv1", payment_event_id="evt_1")
    assert applied is False
    assert inv.status == InvoiceStatus.PAID

    # Cannot void a paid invoice
    with pytest.raises(InvoiceTransitionError):
        ledger.void_invoice(s, "inv1")


@given(
    amount=st.integers(min_value=1, max_value=10_000),
    actual=st.integers(min_value=0, max_value=10_000),
)
@settings(max_examples=100)
def test_pbt_capture_bounds(amount: int, actual: int) -> None:
    s = ledger.create_tenant("t_pbt", PlanTier.ENTERPRISE, initial_credits=amount)
    s, _, _ = ledger.reserve_credits(s, "r1", amount, idempotency_key="k1")
    if actual > amount:
        with pytest.raises(InvalidAmountError):
            ledger.capture_reservation(s, "r1", actual, idempotency_key="c1")
    else:
        s, _, _ = ledger.capture_reservation(s, "r1", actual, idempotency_key="c1")
        assert s.balance == amount - actual
        assert s.reserved == 0
        assert ledger.verify_state_invariants(s) is None


class LedgerStateMachine(RuleBasedStateMachine):
    """Stateful Hypothesis model checking arbitrary sequences of ledger operations."""

    def __init__(self) -> None:
        super().__init__()
        self.state = ledger.create_tenant("t_sm", PlanTier.PRO, initial_credits=100)
        self.seq = 0
        self.open_ids: list[str] = []

    @initialize(
        plan=st.sampled_from(list(PlanTier)),
        init_credits=st.integers(min_value=0, max_value=500),
    )
    def init_tenant(self, plan: PlanTier, init_credits: int) -> None:
        self.state = ledger.create_tenant("t_sm", plan, initial_credits=init_credits)
        self.seq = 0
        self.open_ids = []

    @rule(amount=st.integers(min_value=1, max_value=300))
    def do_grant(self, amount: int) -> None:
        self.seq += 1
        key = f"g_{self.seq}"
        self.state, applied = ledger.grant_credits(self.state, amount, key)
        assert applied
        # Replay idempotency check
        before = self.state
        self.state, applied2 = ledger.grant_credits(self.state, amount, key)
        assert not applied2
        assert self.state == before

    @rule(amount=st.integers(min_value=1, max_value=300))
    def do_reserve(self, amount: int) -> None:
        self.seq += 1
        rid = f"r_{self.seq}"
        key = f"rk_{self.seq}"
        if self.state.available_credits - amount < -self.state.overdraft_limit:
            with pytest.raises(InsufficientCreditsError):
                ledger.reserve_credits(self.state, rid, amount, key)
        else:
            self.state, _, applied = ledger.reserve_credits(self.state, rid, amount, key)
            assert applied
            self.open_ids.append(rid)

    @rule(frac=st.floats(min_value=0.0, max_value=1.0))
    def do_capture(self, frac: float) -> None:
        if not self.open_ids:
            return
        rid = self.open_ids.pop(0)
        res = next(r for r in self.state.reservations if r.reservation_id == rid)
        actual = int(res.amount * frac)
        self.seq += 1
        self.state, _, applied = ledger.capture_reservation(
            self.state, rid, actual, f"ck_{self.seq}"
        )
        assert applied

    @rule()
    def do_release(self) -> None:
        if not self.open_ids:
            return
        rid = self.open_ids.pop(0)
        self.seq += 1
        self.state, applied = ledger.release_reservation(self.state, rid, f"rel_{self.seq}")
        assert applied

    @invariant()
    def check_all_laws(self) -> None:
        err = ledger.verify_state_invariants(self.state)
        assert err is None, err


TestLedgerStateful = LedgerStateMachine.TestCase
