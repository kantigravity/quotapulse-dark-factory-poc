"""In-repo Unit Tests + Hypothesis Stateful Property-Based Tests for QuotaPulse."""
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from app.core import budgets, ledger
from app.core.types import (
    InsufficientCreditsError,
    InvalidAmountError,
    InvoiceStatus,
    InvoiceTransitionError,
    PlanTier,
    ReservationStatus,
    TeamBudgetError,
)
from app.shell.repository import TenantRepository
from app.shell.service import QuotaPulseService
from dtu.twins import SlackDigitalTwin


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


def test_team_budget_allocation_cap_and_resize() -> None:
    s = ledger.create_tenant("t_team", PlanTier.PRO, initial_credits=200)
    s, tb_a, applied1 = budgets.allocate_team_budget(s, "eng", 120, idempotency_key="a1")
    assert applied1 is True
    assert tb_a.cap_credits == 120

    # Idempotent replay
    s2, tb_a2, applied2 = budgets.allocate_team_budget(s, "eng", 120, idempotency_key="a1")
    assert applied2 is False
    assert s2 == s
    assert tb_a2 == tb_a

    # Exceeding total_granted raises TeamBudgetError (LAW-7)
    with pytest.raises(TeamBudgetError):
        budgets.allocate_team_budget(s, "ml", 81, idempotency_key="a2")

    s, tb_b, applied3 = budgets.allocate_team_budget(s, "ml", 80, idempotency_key="a3")
    assert applied3 is True
    assert tb_b.cap_credits == 80

    # Reserve on eng then try shrinking below reserved
    s, res, _ = budgets.reserve_team_credits(s, "eng", "tr1", 50, idempotency_key="rk1")
    assert res.team_id == "eng"
    with pytest.raises(TeamBudgetError):
        budgets.allocate_team_budget(s, "eng", 49, idempotency_key="a4")

    # Shrinking to exact reserved + spent succeeds
    s, tb_a3, applied4 = budgets.allocate_team_budget(s, "eng", 50, idempotency_key="a5")
    assert applied4 is True
    assert tb_a3.cap_credits == 50
    assert budgets.verify_team_budget_invariants(s) is None


def test_team_reserve_capture_alert_and_release() -> None:
    s = ledger.create_tenant("t_team2", PlanTier.FREE, initial_credits=200)
    with pytest.raises(TeamBudgetError):
        budgets.reserve_team_credits(s, "unknown", "r0", 10, idempotency_key="k0")

    s, _, _ = budgets.allocate_team_budget(s, "core", 100, idempotency_key="a1")
    s, res1, applied1 = budgets.reserve_team_credits(s, "core", "r1", 95, idempotency_key="k1")
    assert applied1 is True
    assert res1.team_id == "core"

    # Idempotent replay even when remaining budget (5) < requested (95)
    s_dup, res1_dup, applied_dup = budgets.reserve_team_credits(
        s, "core", "r1", 95, idempotency_key="k1"
    )
    assert applied_dup is False
    assert s_dup == s
    assert res1_dup == res1

    # Exceeding team cap raises TeamBudgetError (LAW-8)
    with pytest.raises(TeamBudgetError):
        budgets.reserve_team_credits(s, "core", "r2", 6, idempotency_key="k2")

    # Capture 90 triggers 90% team alert exactly once
    s, alerts, cap_applied = budgets.capture_team_reservation(s, "r1", 90, idempotency_key="c1")
    assert cap_applied is True
    team_alerts = [a for a in alerts if a.threshold_pct == 90]
    assert len(team_alerts) == 1
    assert team_alerts[0].period_key == f"{s.billing_period}:team:core"
    assert team_alerts[0].usage_pct == 90.0

    # Reserve and capture remaining 10 -> no second 90% team alert in same billing period
    s, _, _ = budgets.reserve_team_credits(s, "core", "r3", 10, idempotency_key="k3")
    s, alerts2, _ = budgets.capture_team_reservation(s, "r3", 5, idempotency_key="c3")
    assert [a for a in alerts2 if a.threshold_pct == 90] == []

    # Reserve and release restores team and tenant reserved
    s, _, _ = budgets.reserve_team_credits(s, "core", "r4", 5, idempotency_key="k4")
    assert s.reserved == 5
    s, rel_applied = budgets.release_team_reservation(s, "r4", idempotency_key="rel4")
    assert rel_applied is True
    assert s.reserved == 0
    core_team = next(t for t in s.team_budgets if t.team_id == "core")
    assert core_team.reserved == 0
    assert core_team.spent == 95
    assert budgets.verify_team_budget_invariants(s) is None


def test_team_budget_service_persistence_and_slack_dtu() -> None:
    repo = TenantRepository(":memory:")
    slack = SlackDigitalTwin(fail_first_n_503=2)
    svc = QuotaPulseService(repo=repo, slack_client=slack, max_retries=3)

    svc.create_tenant("t_svc", PlanTier.PRO, initial_credits=100)
    _, tb, applied = svc.allocate_team_budget("t_svc", "data", 100, idempotency_key="alloc1")
    assert applied is True
    assert tb.cap_credits == 100

    _, res, _ = svc.reserve_team_credits("t_svc", "data", "r_svc_1", 95, idempotency_key="rk1")
    assert res.team_id == "data"

    # Reload from SQLite repository to verify persistence
    reloaded = svc.get_tenant("t_svc")
    assert len(reloaded.team_budgets) == 1
    assert reloaded.team_budgets[0].reserved == 95
    assert reloaded.reservations[0].team_id == "data"

    # Capture >= 90% triggers team alert (and tenant 80% alert) with Slack 503 retries
    state_after, cap_applied = svc.capture_team_reservation(
        "t_svc", "r_svc_1", 92, idempotency_key="ck1"
    )
    assert cap_applied is True
    assert budgets.verify_team_budget_invariants(state_after) is None
    assert any(
        m["threshold_pct"] == 90 and ":team:data:" in m["dedupe_key"] for m in slack.messages
    )
    assert slack.telemetry["duplicate_alerts"] == 0

    # Release flow via service
    svc.reserve_team_credits("t_svc", "data", "r_svc_2", 5, idempotency_key="rk2")
    state_rel, rel_applied = svc.release_team_reservation("t_svc", "r_svc_2", idempotency_key="rel2")
    assert rel_applied is True
    assert state_rel.reserved == 0
    assert budgets.verify_team_budget_invariants(state_rel) is None
    repo.close()


def test_cross_api_plain_capture_and_release_team_reservation() -> None:
    """Regression test: plain capture/release must keep linked team_budgets consistent."""
    repo = TenantRepository(":memory:")
    slack = SlackDigitalTwin()
    svc = QuotaPulseService(repo=repo, slack_client=slack)

    svc.create_tenant("t_cross", PlanTier.PRO, initial_credits=200)
    svc.allocate_team_budget("t_cross", "ml", 100, idempotency_key="alloc_ml")

    # Team reserve 60, then settle 40 via plain capture_reservation
    svc.reserve_team_credits("t_cross", "ml", "r_cross_1", 60, idempotency_key="rk_c1")
    s1, applied1 = svc.capture_reservation("t_cross", "r_cross_1", 40, idempotency_key="ck_c1")
    assert applied1 is True
    ml = next(t for t in s1.team_budgets if t.team_id == "ml")
    assert ml.reserved == 0
    assert ml.spent == 40
    assert ledger.verify_state_invariants(s1) is None

    # Team reserve 60, then settle 55 via plain capture_reservation -> hits 95% team alert
    svc.reserve_team_credits("t_cross", "ml", "r_cross_2", 60, idempotency_key="rk_c2")
    s2, applied2 = svc.capture_reservation("t_cross", "r_cross_2", 55, idempotency_key="ck_c2")
    assert applied2 is True
    ml2 = next(t for t in s2.team_budgets if t.team_id == "ml")
    assert ml2.reserved == 0
    assert ml2.spent == 95
    assert any(
        m["threshold_pct"] == 90 and ":team:ml:" in m["dedupe_key"] for m in slack.messages
    )
    assert ledger.verify_state_invariants(s2) is None

    # Team reserve 5, then release via plain release_reservation -> team reserved returns to 0
    svc.reserve_team_credits("t_cross", "ml", "r_cross_3", 5, idempotency_key="rk_c3")
    s3, rel_applied = svc.release_reservation("t_cross", "r_cross_3", idempotency_key="rel_c3")
    assert rel_applied is True
    ml3 = next(t for t in s3.team_budgets if t.team_id == "ml")
    assert ml3.reserved == 0
    assert ml3.spent == 95
    assert ledger.verify_state_invariants(s3) is None
    repo.close()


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


class TeamBudgetStateMachine(RuleBasedStateMachine):
    """Stateful Hypothesis model verifying LAW-1..4 and LAW-6..8 for team sub-budgets."""

    def __init__(self) -> None:
        super().__init__()
        self.state = ledger.create_tenant("t_tb_sm", PlanTier.PRO, initial_credits=200)
        self.seq = 0
        self.open_team_res: list[str] = []

    @initialize(
        plan=st.sampled_from(list(PlanTier)),
        init_credits=st.integers(min_value=0, max_value=500),
    )
    def init_tenant(self, plan: PlanTier, init_credits: int) -> None:
        self.state = ledger.create_tenant("t_tb_sm", plan, initial_credits=init_credits)
        self.seq = 0
        self.open_team_res = []

    @rule(amount=st.integers(min_value=1, max_value=300))
    def do_grant(self, amount: int) -> None:
        self.seq += 1
        self.state, applied = ledger.grant_credits(self.state, amount, f"tg_{self.seq}")
        assert applied

    @rule(
        team_id=st.sampled_from(["alpha", "beta", "gamma"]),
        cap=st.integers(min_value=1, max_value=400),
    )
    def do_allocate(self, team_id: str, cap: int) -> None:
        self.seq += 1
        key = f"alloc_{self.seq}"
        existing = next((t for t in self.state.team_budgets if t.team_id == team_id), None)
        other_caps = sum(t.cap_credits for t in self.state.team_budgets if t.team_id != team_id)
        min_required = (existing.spent + existing.reserved) if existing is not None else 0
        if other_caps + cap > self.state.total_granted or cap < min_required:
            with pytest.raises(TeamBudgetError):
                budgets.allocate_team_budget(self.state, team_id, cap, key)
        else:
            self.state, _, applied = budgets.allocate_team_budget(self.state, team_id, cap, key)
            assert applied
            before = self.state
            self.state, _, applied2 = budgets.allocate_team_budget(self.state, team_id, cap, key)
            assert not applied2
            assert self.state == before

    @rule(
        team_id=st.sampled_from(["alpha", "beta", "gamma"]),
        amount=st.integers(min_value=1, max_value=200),
    )
    def do_team_reserve(self, team_id: str, amount: int) -> None:
        self.seq += 1
        rid = f"tr_{self.seq}"
        key = f"trk_{self.seq}"
        team = next((t for t in self.state.team_budgets if t.team_id == team_id), None)
        if team is None or team.spent + team.reserved + amount > team.cap_credits:
            with pytest.raises(TeamBudgetError):
                budgets.reserve_team_credits(self.state, team_id, rid, amount, key)
        elif self.state.available_credits - amount < -self.state.overdraft_limit:
            with pytest.raises(InsufficientCreditsError):
                budgets.reserve_team_credits(self.state, team_id, rid, amount, key)
        else:
            self.state, res, applied = budgets.reserve_team_credits(
                self.state, team_id, rid, amount, key
            )
            assert applied
            assert res.team_id == team_id
            self.open_team_res.append(rid)

    @rule(frac=st.floats(min_value=0.0, max_value=1.0))
    def do_team_capture(self, frac: float) -> None:
        if not self.open_team_res:
            return
        rid = self.open_team_res.pop(0)
        res = next(r for r in self.state.reservations if r.reservation_id == rid)
        actual = int(res.amount * frac)
        self.seq += 1
        key = f"tck_{self.seq}"
        self.state, _, applied = budgets.capture_team_reservation(self.state, rid, actual, key)
        assert applied
        before = self.state
        self.state, alerts2, applied2 = budgets.capture_team_reservation(
            self.state, rid, actual, key
        )
        assert not applied2
        assert alerts2 == ()
        assert self.state == before

    @rule()
    def do_team_release(self) -> None:
        if not self.open_team_res:
            return
        rid = self.open_team_res.pop(0)
        self.seq += 1
        key = f"trel_{self.seq}"
        self.state, applied = budgets.release_team_reservation(self.state, rid, key)
        assert applied
        before = self.state
        self.state, applied2 = budgets.release_team_reservation(self.state, rid, key)
        assert not applied2
        assert self.state == before

    @invariant()
    def check_all_laws_including_teams(self) -> None:
        err = budgets.verify_team_budget_invariants(self.state)
        assert err is None, err


TestLedgerStateful = LedgerStateMachine.TestCase
TestTeamBudgetStateful = TeamBudgetStateMachine.TestCase


def test_rollover_fifo_expiry_and_open_reservation_guard() -> None:
    from app.core import rollover
    from app.core.types import RolloverError

    s = ledger.create_tenant("t_roll", PlanTier.FREE, initial_credits=50)
    s, b1, app1 = rollover.grant_rollover_credits(s, "rb_1", 30, 1000, "rg1")
    s, b2, app2 = rollover.grant_rollover_credits(s, "rb_2", 40, 2000, "rg2")
    assert app1 and app2 and b1.remaining == 30 and b2.remaining == 40 and s.balance == 120

    # FIFO consumption across buckets
    s, _, _ = ledger.reserve_credits(s, "r1", 50, "rk1")
    s, _, _ = ledger.capture_reservation(s, "r1", 45, "ck1", now_utc=500)
    bmap = {b.bucket_id: b for b in s.rollover_buckets}
    assert bmap["rb_1"].remaining == 0 and bmap["rb_2"].remaining == 25
    assert ledger.verify_state_invariants(s) is None

    # Open reservation blocks unsafe expiry (LAW-2)
    s, _, _ = ledger.reserve_credits(s, "r2", 60, "rk2")
    with pytest.raises(RolloverError):
        rollover.expire_rollover_buckets(s, now_utc=2000, idempotency_key="exp_block")

    # Release then expire cleanly preserving LAW-1
    s, _ = ledger.release_reservation(s, "r2", "rel2")
    s, forfeited, applied = rollover.expire_rollover_buckets(s, now_utc=2000, idempotency_key="exp_ok")
    assert applied and forfeited == 25 and s.balance == 50
    assert ledger.verify_state_invariants(s) is None


@given(
    g1=st.integers(min_value=1, max_value=500),
    g2=st.integers(min_value=1, max_value=500),
    actual=st.integers(min_value=0, max_value=1000),
)
@settings(max_examples=80)
def test_pbt_rollover_fifo_and_expiry_invariants(g1: int, g2: int, actual: int) -> None:
    from app.core import rollover

    s = ledger.create_tenant("t_pbt_roll", PlanTier.PRO, initial_credits=100)
    s, _, _ = rollover.grant_rollover_credits(s, "b1", g1, 1000, "k1")
    s, _, _ = rollover.grant_rollover_credits(s, "b2", g2, 2000, "k2")
    cap = min(actual, g1 + g2)
    if cap > 0:
        s, _, _ = ledger.reserve_credits(s, "r1", cap, "rk1")
        s, _, _ = ledger.capture_reservation(s, "r1", cap, "ck1", now_utc=500)
    assert ledger.verify_state_invariants(s) is None
    s, forfeited, _ = rollover.expire_rollover_buckets(s, now_utc=2000, idempotency_key="ek1")
    assert forfeited == (g1 + g2) - cap
    assert s.balance == 100
    assert ledger.verify_state_invariants(s) is None
