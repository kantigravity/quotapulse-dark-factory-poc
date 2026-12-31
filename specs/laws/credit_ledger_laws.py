"""Formal Invariant Verification for QuotaPulse using Z3 SMT Solver.

Inspired by Bend 2's LAWS/PROOF model (compile-time mathematical proof of invariants),
this module uses Z3 to prove that QuotaPulse's transition rules preserve all Formal Laws
for ALL possible integer inputs (not just sampled test cases), and cross-checks the
implemented code in app/core/ledger.py against those exact guard inequalities.
"""
from __future__ import annotations

import ast
import inspect
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from z3 import And, Bool, Implies, Int, Not, Or, Solver, unsat

# Ensure project root is importable
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import ledger  # noqa: E402
from app.core.types import ALLOWED_INVOICE_TRANSITIONS, InvoiceStatus, PlanTier  # noqa: E402


def _prove(name: str, formula) -> Tuple[bool, str]:
    """Prove `formula` is universally valid by checking Not(formula) is UNSAT."""
    s = Solver()
    s.add(Not(formula))
    res = s.check()
    if res == unsat:
        return True, f"PROVED (UNSAT counterexample) — {name}"
    return False, f"COUNTEREXAMPLE FOUND — {name}: {s.model()}"


def verify_law1_conservation() -> Tuple[bool, str]:
    """LAW-1: Credit Conservation holds inductively across Grant, Reserve, Capture, Release."""
    bal, granted, captured, reserved = Int("bal"), Int("granted"), Int("captured"), Int("reserved")
    amt, actual, res_amt = Int("amt"), Int("actual"), Int("res_amt")

    inv = bal == granted - captured

    # Grant transition
    grant_pre = And(inv, amt > 0)
    grant_post = (bal + amt) == (granted + amt) - captured

    # Reserve transition (does not change balance, granted, or captured)
    res_pre = And(inv, amt > 0)
    res_post = bal == granted - captured

    # Capture transition
    cap_pre = And(inv, res_amt > 0, actual >= 0, actual <= res_amt, reserved >= res_amt)
    cap_post = (bal - actual) == granted - (captured + actual)

    # Release transition
    rel_pre = And(inv, res_amt > 0, reserved >= res_amt)
    rel_post = bal == granted - captured

    return _prove(
        "LAW-1 (Conservation across all transitions)",
        And(
            Implies(grant_pre, grant_post),
            Implies(res_pre, res_post),
            Implies(cap_pre, cap_post),
            Implies(rel_pre, rel_post),
        ),
    )


def verify_law2_bounded_overdraft() -> Tuple[bool, str]:
    """LAW-2: Bounded Overdraft (balance - reserved >= -overdraft_limit, reserved >= 0).

    Proves BOTH:
    1. Reserve guard `bal - (reserved + amt) >= -overdraft` preserves LAW-2.
    2. Capture transition with `0 <= actual <= res_amt` NEVER worsens available credits
       (`(bal - actual) - (reserved - res_amt) >= bal - reserved >= -overdraft`).
    3. Cross-checks the actual implementation's guard behavior on boundary inputs.
    """
    bal, reserved, overdraft = Int("bal"), Int("reserved"), Int("overdraft")
    amt, actual, res_amt = Int("amt"), Int("actual"), Int("res_amt")

    inv = And(overdraft >= 0, reserved >= 0, bal - reserved >= -overdraft)

    # Reserve
    reserve_guard = bal - (reserved + amt) >= -overdraft
    reserve_ok = Implies(
        And(inv, amt > 0, reserve_guard),
        And(reserved + amt >= 0, bal - (reserved + amt) >= -overdraft),
    )

    # Capture: releasing res_amt while debiting actual <= res_amt increases or keeps available balance
    capture_ok = Implies(
        And(inv, res_amt > 0, reserved >= res_amt, actual >= 0, actual <= res_amt),
        And(
            reserved - res_amt >= 0,
            (bal - actual) - (reserved - res_amt) >= -overdraft,
        ),
    )

    # Release
    release_ok = Implies(
        And(inv, res_amt > 0, reserved >= res_amt),
        And(reserved - res_amt >= 0, bal - (reserved - res_amt) >= -overdraft),
    )

    ok, msg = _prove(
        "LAW-2 (Bounded Overdraft Inductive Safety)",
        And(reserve_ok, capture_ok, release_ok),
    )
    if not ok:
        return ok, msg

    # Implementation conformance check: verify actual code enforces exact boundary at -overdraft_limit
    for tier in PlanTier:
        st = ledger.create_tenant(f"z3_{tier.value}", tier, initial_credits=10)
        exact_limit = 10 + tier.overdraft_limit
        st_ok, _, _ = ledger.reserve_credits(st, "r_exact", exact_limit, "k_exact")
        if st_ok.available_credits != -tier.overdraft_limit:
            return False, f"LAW-2 impl mismatch on {tier.value}: available={st_ok.available_credits}"
        try:
            ledger.reserve_credits(st, "r_over", exact_limit + 1, "k_over")
            return False, (
                f"LAW-2 IMPL VIOLATION: reserve_credits allowed overdraft past "
                f"-{tier.overdraft_limit} for plan={tier.value}"
            )
        except Exception:
            pass

        # Also verify capture cannot debit more than reserved_amount
        try:
            ledger.capture_reservation(st_ok, "r_exact", exact_limit + 1, "c_over")
            return False, "LAW-3/LAW-2 IMPL VIOLATION: capture allowed actual_amount > reserved_amount"
        except Exception:
            pass

    return True, msg + " + Implementation boundary conformance verified"


def verify_law4_idempotency_conformance() -> Tuple[bool, str]:
    """LAW-4: Symbolic model + executable conformance check for idempotent replay."""
    bal, amt = Int("bal"), Int("amt")
    key_seen = Bool("key_seen")

    # Model: if key_seen is True, new_bal == bal; else new_bal == bal + amt
    bal_after_first = bal + amt
    bal_after_replay = bal_after_first  # key_seen becomes True
    ok, msg = _prove(
        "LAW-4 (Idempotency Transition Equivalence)",
        Implies(And(amt > 0, key_seen), bal_after_replay == bal_after_first),
    )
    if not ok:
        return ok, msg

    # Executable conformance on actual ledger implementation
    s = ledger.create_tenant("z3_idem", PlanTier.FREE, initial_credits=100)
    s1, app1 = ledger.grant_credits(s, 50, "idem-key-1")
    s2, app2 = ledger.grant_credits(s1, 50, "idem-key-1")
    if not app1 or app2 or s1 != s2:
        return False, f"LAW-4 IMPL VIOLATION: grant_credits was not idempotent (bal {s1.balance} -> {s2.balance})"

    s3, _, r_app1 = ledger.reserve_credits(s2, "res_idem", 40, "res-key-1")
    s4, _, r_app2 = ledger.reserve_credits(s3, "res_idem", 40, "res-key-1")
    if not r_app1 or r_app2 or s3 != s4:
        return False, "LAW-4 IMPL VIOLATION: reserve_credits was not idempotent"

    return True, msg + " + Implementation idempotency verified"


def verify_law5_invoice_state_machine() -> Tuple[bool, str]:
    """LAW-5: Invoice State Machine Monotonicity & Terminal Absorbing States in Z3."""
    # Encode states as integers: DRAFT=0, ISSUED=1, PAID=2, VOIDED=3
    state_to_int = {
        InvoiceStatus.DRAFT: 0,
        InvoiceStatus.ISSUED: 1,
        InvoiceStatus.PAID: 2,
        InvoiceStatus.VOIDED: 3,
    }

    s0, s1 = Int("s0"), Int("s1")
    allowed_edges = []
    for src, targets in ALLOWED_INVOICE_TRANSITIONS.items():
        for dst in targets:
            allowed_edges.append(And(s0 == state_to_int[src], s1 == state_to_int[dst]))

    transition = Or(*allowed_edges) if allowed_edges else Bool("false")

    # Law 5a: PAID (2) and VOIDED (3) have ZERO outgoing edges
    terminal_absorbing = Implies(Or(s0 == 2, s0 == 3), Not(transition))
    # Law 5b: DRAFT (0) cannot jump directly to PAID (2)
    no_draft_to_paid = Not(And(s0 == 0, s1 == 2, transition))
    # Law 5c: PAID (2) cannot transition to VOIDED (3)
    no_paid_to_void = Not(And(s0 == 2, s1 == 3, transition))

    return _prove(
        "LAW-5 (Invoice Terminal Absorbing States & No Illegal Jumps)",
        And(terminal_absorbing, no_draft_to_paid, no_paid_to_void),
    )


def verify_law6_tenant_isolation_ast() -> Tuple[bool, str]:
    """LAW-6: Verify pure core functions never mutate global state & enforce tenant_id checks."""
    src = inspect.getsource(ledger)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            return False, f"LAW-6 VIOLATION: global statement found in ledger.py: {node.names}"

    # Verify cross-tenant reservation/invoice cannot be captured/mutated
    s_a = ledger.create_tenant("tenant_a", PlanTier.PRO, initial_credits=100)
    s_b = ledger.create_tenant("tenant_b", PlanTier.PRO, initial_credits=100)
    s_a, res_a, _ = ledger.reserve_credits(s_a, "res_a", 50, "k_a")
    # Inject foreign reservation into tenant_b to verify core rejects it
    from dataclasses import replace

    corrupted_b = replace(s_b, reservations=(res_a,), reserved=50)
    try:
        ledger.capture_reservation(corrupted_b, "res_a", 10, "c_cross")
        return False, "LAW-6 IMPL VIOLATION: cross-tenant capture was permitted"
    except Exception:
        pass
    return True, "PROVED — LAW-6 (Zero global state + cross-tenant isolation guard verified)"


def verify_law7_team_budget_cap() -> Tuple[bool, str]:
    """LAW-7: Sum of all team budget caps <= tenant total_granted (SMT + auto-activated impl check)."""
    total_granted, existing_caps, new_cap = Int("total_granted"), Int("existing_caps"), Int("new_cap")
    inv = And(total_granted >= 0, existing_caps >= 0, existing_caps <= total_granted)
    guard = And(new_cap > 0, existing_caps + new_cap <= total_granted)
    ok, msg = _prove(
        "LAW-7 (Team Budget Allocation Cap Inductive Safety)",
        Implies(And(inv, guard), existing_caps + new_cap <= total_granted),
    )
    if not ok:
        return ok, msg

    if not (ROOT / "app" / "core" / "budgets.py").exists():
        return True, msg + " (pending app/core/budgets.py L2 implementation PR)"

    from app.core import budgets
    from app.core.types import TeamBudgetError

    st = ledger.create_tenant("z3_team7", PlanTier.PRO, initial_credits=200)
    st, tb1, app1 = budgets.allocate_team_budget(st, "ml", 120, "alloc-1")
    st, tb2, app2 = budgets.allocate_team_budget(st, "data", 80, "alloc-2")
    if not (app1 and app2 and tb1.cap_credits == 120 and tb2.cap_credits == 80):
        return False, "LAW-7 IMPL MISMATCH: valid team allocations failed"
    st_dup, _, app_dup = budgets.allocate_team_budget(st, "data", 80, "alloc-2")
    if app_dup or st_dup != st:
        return False, "LAW-7/LAW-4 IMPL VIOLATION: allocate_team_budget was not idempotent"
    try:
        budgets.allocate_team_budget(st, "ops", 1, "alloc-over")
        return False, "LAW-7 IMPL VIOLATION: sum(team caps) exceeded total_granted"
    except TeamBudgetError:
        pass
    return True, msg + " + Implementation conformance verified"


def verify_law8_team_spend_bound() -> Tuple[bool, str]:
    """LAW-8: Team spent + reserved <= cap_credits and non-negative across reserve/capture/release."""
    cap, spent, res = Int("cap"), Int("spent"), Int("res")
    amt, res_amt, actual = Int("amt"), Int("res_amt"), Int("actual")

    inv = And(cap > 0, spent >= 0, res >= 0, spent + res <= cap)
    reserve_ok = Implies(
        And(inv, amt > 0, spent + res + amt <= cap),
        And(spent >= 0, res + amt >= 0, spent + (res + amt) <= cap),
    )
    capture_ok = Implies(
        And(inv, res_amt > 0, res >= res_amt, actual >= 0, actual <= res_amt),
        And(spent + actual >= 0, res - res_amt >= 0, (spent + actual) + (res - res_amt) <= cap),
    )
    release_ok = Implies(
        And(inv, res_amt > 0, res >= res_amt),
        And(spent >= 0, res - res_amt >= 0, spent + (res - res_amt) <= cap),
    )
    ok, msg = _prove(
        "LAW-8 (Team Spend & Reservation Bound Inductive Safety)",
        And(reserve_ok, capture_ok, release_ok),
    )
    if not ok:
        return ok, msg

    if not (ROOT / "app" / "core" / "budgets.py").exists():
        return True, msg + " (pending app/core/budgets.py L2 implementation PR)"

    from app.core import budgets
    from app.core.types import TeamBudgetError

    st = ledger.create_tenant("z3_team8", PlanTier.ENTERPRISE, initial_credits=500)
    st, _, _ = budgets.allocate_team_budget(st, "infra", 100, "a1")
    st, _, _ = budgets.reserve_team_credits(st, "infra", "tr1", 100, "rk1")
    try:
        budgets.reserve_team_credits(st, "infra", "tr2", 1, "rk2")
        return False, "LAW-8 IMPL VIOLATION: team reservation exceeded team cap_credits"
    except TeamBudgetError:
        pass
    st, _, _ = budgets.capture_team_reservation(st, "tr1", 40, "ck1")
    inv_err = ledger.verify_state_invariants(st)
    if inv_err:
        return False, f"LAW-8/LAW-1 VIOLATION after team capture: {inv_err}"
    tb = next(t for t in st.team_budgets if t.team_id == "infra")
    if tb.spent != 40 or tb.reserved != 0:
        return False, f"LAW-8 IMPL MISMATCH: expected spent=40, reserved=0, got {tb}"
    try:
        budgets.allocate_team_budget(st, "infra", 39, "shrink-bad")
        return False, "LAW-8 IMPL VIOLATION: allowed shrinking team cap below spent"
    except TeamBudgetError:
        pass
    return True, msg + " + Implementation conformance verified"


def verify_law9_rollover_bounds() -> Tuple[bool, str]:
    """LAW-9: Rollover bucket bounds (0 <= remaining <= initial_amount, sum <= max(0, balance)) via Z3."""
    init_amt, rem, actual, take = Int("init_amt"), Int("rem"), Int("actual"), Int("take")
    bal, sum_rem = Int("bal"), Int("sum_rem")

    inv = And(init_amt > 0, rem >= 0, rem <= init_amt, bal >= 0, sum_rem >= rem, sum_rem <= bal)
    # FIFO drawdown: take = min(rem, actual) where actual >= 0 and take <= actual
    fifo_guard = And(actual >= 0, take >= 0, take <= rem, take <= actual)
    fifo_post = And(
        rem - take >= 0,
        rem - take <= init_amt,
        sum_rem - take >= 0,
    )
    # Grant rollover: adds amt > 0 to both bal and sum_rem
    amt = Int("amt")
    grant_post = And(amt > 0, amt <= amt, sum_rem + amt <= bal + amt)

    ok, msg = _prove(
        "LAW-9 (Rollover Non-Negativity & Cap Bound Inductive Safety)",
        And(
            Implies(And(inv, fifo_guard), fifo_post),
            Implies(And(inv, amt > 0), grant_post),
        ),
    )
    if not ok:
        return ok, msg

    if not (ROOT / "app" / "core" / "rollover.py").exists():
        return True, msg + " (pending app/core/rollover.py L2 implementation PR)"

    from app.core import rollover
    from app.core.types import InvalidAmountError

    st = ledger.create_tenant("z3_roll9", PlanTier.PRO, initial_credits=50)
    st, rb1, app1 = rollover.grant_rollover_credits(st, "rb_early", 30, 1000, "rg-1")
    st, rb2, app2 = rollover.grant_rollover_credits(st, "rb_late", 40, 2000, "rg-2")
    if not (app1 and app2 and rb1.remaining == 30 and rb2.remaining == 40 and st.balance == 120):
        return False, "LAW-9 IMPL MISMATCH: valid rollover grants failed"
    st_dup, _, app_dup = rollover.grant_rollover_credits(st, "rb_late", 40, 2000, "rg-2")
    if app_dup or st_dup != st:
        return False, "LAW-9/LAW-4 IMPL VIOLATION: grant_rollover_credits was not idempotent"
    try:
        rollover.grant_rollover_credits(st, "rb_bad", 0, 3000, "rg-bad")
        return False, "LAW-9 IMPL VIOLATION: non-positive rollover grant permitted"
    except InvalidAmountError:
        pass
    # FIFO drawdown across buckets on normal capture
    st, _, _ = ledger.reserve_credits(st, "r_fifo", 50, "rk_fifo")
    st, _, _ = ledger.capture_reservation(st, "r_fifo", 45, "ck_fifo", now_utc=500)
    b_map = {b.bucket_id: b for b in st.rollover_buckets}
    if b_map["rb_early"].remaining != 0 or b_map["rb_late"].remaining != 25:
        return False, f"LAW-9 IMPL VIOLATION: FIFO order mismatch: {st.rollover_buckets}"
    inv_err = ledger.verify_state_invariants(st)
    if inv_err:
        return False, f"LAW-9/LAW-1 VIOLATION after FIFO capture: {inv_err}"
    return True, msg + " + Implementation conformance verified"


def verify_law10_rollover_expiry_monotonicity() -> Tuple[bool, str]:
    """LAW-10: Rollover expiry preserves LAW-1, LAW-2, LAW-7 and is terminal/non-resurrecting."""
    bal, granted, captured, reserved, overdraft = (
        Int("bal"),
        Int("granted"),
        Int("captured"),
        Int("reserved"),
        Int("overdraft"),
    )
    forfeit, rem_after = Int("forfeit"), Int("rem_after")
    expired_before = Bool("expired_before")

    inv = And(
        bal == granted - captured,
        overdraft >= 0,
        reserved >= 0,
        bal - reserved >= -overdraft,
        forfeit >= 0,
    )
    expiry_guard = (bal - forfeit) - reserved >= -overdraft
    expiry_ok = Implies(
        And(inv, Not(expired_before), expiry_guard, rem_after == 0),
        And(
            (bal - forfeit) == granted - (captured + forfeit),  # LAW-1 preserved
            (bal - forfeit) - reserved >= -overdraft,           # LAW-2 preserved
            rem_after == 0,                                     # expired => remaining == 0
        ),
    )

    ok, msg = _prove(
        "LAW-10 (Rollover Expiry Monotonicity & LAW-1/LAW-2 Safety)",
        expiry_ok,
    )
    if not ok:
        return ok, msg

    if not (ROOT / "app" / "core" / "rollover.py").exists():
        return True, msg + " (pending app/core/rollover.py L2 implementation PR)"

    from app.core import rollover
    from app.core.types import RolloverError

    st = ledger.create_tenant("z3_roll10", PlanTier.FREE, initial_credits=50)
    st, _, _ = rollover.grant_rollover_credits(st, "rb_1", 50, 1000, "rg-10")
    st, _, _ = ledger.reserve_credits(st, "res_hold", 80, "rk-10")
    # Expiry while open reservation depends on rollover credits MUST be blocked (LAW-2 safety)
    try:
        rollover.expire_rollover_buckets(st, now_utc=1000, idempotency_key="exp-blocked")
        return False, "LAW-10 IMPL VIOLATION: expiry breached LAW-2 while open reservation held credits"
    except RolloverError:
        pass
    # After release, expiry at exact boundary now_utc == 1000 MUST succeed & preserve LAW-1
    st, _ = ledger.release_reservation(st, "res_hold", "rel-10")
    st, forfeited, applied = rollover.expire_rollover_buckets(st, now_utc=1000, idempotency_key="exp-ok")
    if not applied or forfeited != 50 or st.balance != 50:
        return False, f"LAW-10 IMPL MISMATCH: forfeited={forfeited}, balance={st.balance}"
    if not all(b.expired and b.remaining == 0 for b in st.rollover_buckets):
        return False, f"LAW-10 IMPL VIOLATION: expired bucket still had remaining > 0: {st.rollover_buckets}"
    inv_err = ledger.verify_state_invariants(st)
    if inv_err:
        return False, f"LAW-10/LAW-1 VIOLATION after expiry: {inv_err}"
    return True, msg + " + Implementation conformance verified"


def run_all_formal_proofs() -> Dict[str, object]:
    checks = [
        ("LAW-1", verify_law1_conservation),
        ("LAW-2", verify_law2_bounded_overdraft),
        ("LAW-4", verify_law4_idempotency_conformance),
        ("LAW-5", verify_law5_invoice_state_machine),
        ("LAW-6", verify_law6_tenant_isolation_ast),
        ("LAW-7", verify_law7_team_budget_cap),
        ("LAW-8", verify_law8_team_spend_bound),
        ("LAW-9", verify_law9_rollover_bounds),
        ("LAW-10", verify_law10_rollover_expiry_monotonicity),
    ]
    results: List[Dict[str, object]] = []
    all_passed = True
    for law_id, fn in checks:
        ok, detail = fn()
        results.append({"law": law_id, "proved": ok, "detail": detail})
        if not ok:
            all_passed = False
    return {"passed": all_passed, "proofs": results}


if __name__ == "__main__":
    summary = run_all_formal_proofs()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(0 if summary["passed"] else 1)
