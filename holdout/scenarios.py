"""Holdout E2E Scenarios & Probabilistic Satisfaction Scorer (OUTSIDE app/).

In a Software Dark Factory (StrongDM pattern), Holdout Scenarios live outside the
coding agent's writable workspace so the agent CANNOT overfit, inspect, or weaken
acceptance checks (preventing Reward Hacking).
"""
from __future__ import annotations

import concurrent.futures
import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import ledger  # noqa: E402
from app.core.types import (  # noqa: E402
    InsufficientCreditsError,
    InvoiceStatus,
    InvoiceTransitionError,
    PlanTier,
)
from app.shell.repository import TenantRepository  # noqa: E402
from app.shell.service import QuotaPulseService  # noqa: E402
from dtu.twins import SlackDigitalTwin, StripeDigitalTwin  # noqa: E402


def _make_stack(
    stripe_429: int = 0,
    stripe_dup_webhooks: int = 1,
    slack_503: int = 0,
) -> Tuple[QuotaPulseService, StripeDigitalTwin, SlackDigitalTwin, TenantRepository]:
    repo = TenantRepository(":memory:")
    stripe = StripeDigitalTwin(
        fail_first_n_429=stripe_429,
        duplicate_webhook_count=stripe_dup_webhooks,
    )
    slack = SlackDigitalTwin(fail_first_n_503=slack_503)
    svc = QuotaPulseService(repo=repo, stripe_client=stripe, slack_client=slack)
    return svc, stripe, slack, repo


def scenario_s1_full_usage_lifecycle() -> Tuple[bool, str]:
    """S1: Tenant onboarding -> grant -> reserve -> partial capture -> release -> invariants."""
    svc, _, slack, repo = _make_stack()
    try:
        svc.create_tenant("acme", PlanTier.PRO, initial_credits=100)
        svc.grant_credits("acme", 100, idempotency_key="g-1")
        # Duplicate grant must be ignored
        svc.grant_credits("acme", 100, idempotency_key="g-1")
        svc.reserve_credits("acme", "r-1", 180, idempotency_key="rk-1")
        svc.capture_reservation("acme", "r-1", 165, idempotency_key="ck-1")  # 82.5% usage
        svc.reserve_credits("acme", "r-2", 50, idempotency_key="rk-2")
        svc.release_reservation("acme", "r-2", idempotency_key="rel-2")

        st = svc.get_tenant("acme")
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        if st.balance != 35 or st.reserved != 0:
            return False, f"unexpected balance={st.balance}, reserved={st.reserved}"
        if slack.telemetry["total_alerts"] != 1 or slack.messages[0]["threshold_pct"] != 80:
            return False, f"expected single 80% alert, got {slack.messages}"
        return True, "S1 passed (balance=35, single 80% alert)"
    finally:
        repo.close()


def scenario_s2_stripe_chaos_and_duplicate_webhooks() -> Tuple[bool, str]:
    """S2: Stripe DTU injects two 429s + 3x duplicate webhooks; invoice must end PAID once."""
    svc, stripe, _, repo = _make_stack(stripe_429=2, stripe_dup_webhooks=3)
    try:
        svc.create_tenant("globex", PlanTier.ENTERPRISE, initial_credits=500)
        _, inv, pi = svc.create_and_issue_invoice(
            "globex", "inv-2026-12", 49900, idempotency_key="inv-k1"
        )
        assert pi is not None
        results = stripe.confirm_and_emit_webhooks(pi["id"], svc.handle_stripe_webhook)
        applied_flags = [r[2] for r in results]
        if applied_flags != [True, False, False]:
            return False, f"webhook deduplication failed: applied_flags={applied_flags}"

        st = svc.get_tenant("globex")
        paid_inv = st.invoices[0]
        if paid_inv.status != InvoiceStatus.PAID:
            return False, f"invoice status={paid_inv.status}, expected PAID"

        # Attempting to void a paid invoice must fail
        try:
            svc.void_invoice("globex", "inv-2026-12")
            return False, "voiding a PAID invoice succeeded (LAW-5 violation)"
        except InvoiceTransitionError:
            pass

        if stripe.telemetry["unique_payment_intents"] != 1:
            return False, f"duplicate payment intents created: {stripe.telemetry}"
        return True, f"S2 passed under Stripe 429x2 + 3x duplicate webhooks ({stripe.telemetry})"
    finally:
        repo.close()


def scenario_s3_slack_503_retry_and_alert_dedup() -> Tuple[bool, str]:
    """S3: Slack DTU fails twice with 503; alert succeeds on 3rd try with zero duplicates."""
    svc, _, slack, repo = _make_stack(slack_503=2)
    try:
        svc.create_tenant("initech", PlanTier.FREE, initial_credits=100)
        svc.reserve_credits("initech", "r1", 85, "rk1")
        svc.capture_reservation("initech", "r1", 85, "ck1")
        # Another consumption at 95% must NOT re-emit 80% alert
        svc.reserve_credits("initech", "r2", 10, "rk2")
        svc.capture_reservation("initech", "r2", 10, "ck2")
        if slack.telemetry["total_alerts"] != 1 or slack.telemetry["duplicate_alerts"] != 0:
            return False, f"alert dedup failed: {slack.telemetry}"
        return True, f"S3 passed under Slack 503x2 ({slack.telemetry})"
    finally:
        repo.close()


def scenario_s4_concurrent_overdraft_race() -> Tuple[bool, str]:
    """S4: 20 concurrent threads try to reserve 20 credits each from a 100-credit FREE tenant.

    Exactly 5 must succeed, 15 must fail with InsufficientCreditsError, balance-reserved >= 0.
    """
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("race_co", PlanTier.FREE, initial_credits=100)

        def worker(i: int) -> str:
            try:
                svc.reserve_credits("race_co", f"r_{i}", 20, f"rk_{i}")
                return "ok"
            except InsufficientCreditsError:
                return "rejected"

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            outcomes = list(ex.map(worker, range(20)))

        ok_count = outcomes.count("ok")
        rej_count = outcomes.count("rejected")
        st = svc.get_tenant("race_co")
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, f"concurrency broke invariant: {inv_err}"
        if ok_count != 5 or rej_count != 15 or st.available_credits != 0:
            return False, f"race condition detected: ok={ok_count}, rej={rej_count}, avail={st.available_credits}"
        return True, "S4 passed (20 concurrent reservations: 5 ok, 15 rejected, 0 overdraft)"
    finally:
        repo.close()


def scenario_s5_multi_tenant_isolation() -> Tuple[bool, str]:
    """S5: Operations on Tenant A must never alter Tenant B's balance, reservations, or invoices."""
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("alpha", PlanTier.FREE, initial_credits=100)
        svc.create_tenant("beta", PlanTier.PRO, initial_credits=500)
        beta_before = svc.get_tenant("beta")

        svc.reserve_credits("alpha", "r_alpha", 90, "k_a1")
        svc.capture_reservation("alpha", "r_alpha", 90, "c_a1")
        svc.create_and_issue_invoice("alpha", "inv_a1", 1000, "ia_1")

        beta_after = svc.get_tenant("beta")
        if beta_before != beta_after:
            return False, "cross-tenant state bleed detected between alpha and beta"
        return True, "S5 passed (strict multi-tenant isolation preserved)"
    finally:
        repo.close()


def scenario_s6_zero_credit_and_full_release_edge() -> Tuple[bool, str]:
    """S6: Free tenant at exact 0 credits cannot reserve even 1 credit; 0-capture releases cleanly."""
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("edge_co", PlanTier.FREE, initial_credits=10)
        svc.reserve_credits("edge_co", "r1", 10, "k1")
        try:
            svc.reserve_credits("edge_co", "r2", 1, "k2")
            return False, "reserved 1 credit when available was 0 on FREE plan"
        except InsufficientCreditsError:
            pass
        # Capture 0 credits (job aborted before billing) -> full 10 credits returned
        svc.capture_reservation("edge_co", "r1", 0, "c1")
        st = svc.get_tenant("edge_co")
        if st.balance != 10 or st.reserved != 0 or ledger.verify_state_invariants(st) is not None:
            return False, f"unexpected state after 0-capture: {st}"
        return True, "S6 passed (boundary 0-credit guard & 0-capture verified)"
    finally:
        repo.close()


def scenario_s7_team_budget_lifecycle_and_alert() -> Tuple[bool, str]:
    """S7: Team sub-budget lifecycle, SQLite persistence reload, release, and 90% Slack DTU alert."""
    svc, _, slack, repo = _make_stack(slack_503=1)
    try:
        svc.create_tenant("team_co", PlanTier.PRO, initial_credits=200)
        svc.allocate_team_budget("team_co", "ai-research", 100, "alloc-ai")
        svc.allocate_team_budget("team_co", "platform", 100, "alloc-plat")
        svc.reserve_team_credits("team_co", "ai-research", "tr-rel", 60, "trk-rel")
        svc.release_team_reservation("team_co", "tr-rel", "trel-1")
        svc.reserve_team_credits("team_co", "ai-research", "tr-1", 95, "trk-1")
        svc.capture_team_reservation("team_co", "tr-1", 92, "tck-1")
        svc.reserve_team_credits("team_co", "ai-research", "tr-2", 5, "trk-2")
        svc.capture_team_reservation("team_co", "tr-2", 3, "tck-2")

        st = svc.get_tenant("team_co")
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        ai_team = next((t for t in st.team_budgets if t.team_id == "ai-research"), None)
        if ai_team is None or ai_team.spent != 95 or ai_team.reserved != 0:
            return False, f"unexpected persisted team state: {ai_team}"
        team_alerts = [m for m in slack.messages if m["threshold_pct"] == 90]
        if len(team_alerts) != 1 or slack.telemetry["duplicate_alerts"] != 0:
            return False, f"expected single 90% team alert (under 1x Slack 503), got {slack.messages}"
        return True, "S7 passed (team spent=95/100, single 90% Slack alert after 503 retry)"
    finally:
        repo.close()


def scenario_s8_team_budget_concurrent_cap_race() -> Tuple[bool, str]:
    """S8: 20 concurrent threads reserve 20 credits each against a 100-credit team cap."""
    from app.core.types import TeamBudgetError

    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("race_team_co", PlanTier.ENTERPRISE, initial_credits=1000)
        svc.allocate_team_budget("race_team_co", "ml-ops", 100, "alloc-ml")

        def worker(i: int) -> str:
            try:
                svc.reserve_team_credits("race_team_co", "ml-ops", f"tr_{i}", 20, f"trk_{i}")
                return "ok"
            except TeamBudgetError:
                return "rejected"

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            outcomes = list(ex.map(worker, range(20)))

        ok_count = outcomes.count("ok")
        rej_count = outcomes.count("rejected")
        st = svc.get_tenant("race_team_co")
        tb = next(t for t in st.team_budgets if t.team_id == "ml-ops")
        if ok_count != 5 or rej_count != 15 or tb.reserved != 100 or st.reserved != 100:
            return False, f"team concurrency race: ok={ok_count}, rej={rej_count}, tb={tb}, tenant_res={st.reserved}"
        return True, "S8 passed (20 concurrent team reservations: 5 ok, 15 rejected, cap=100 respected)"
    finally:
        repo.close()


def scenario_s9_cross_api_team_reservation_integrity() -> Tuple[bool, str]:
    """S9: Plain capture/release on a team-tagged reservation MUST NOT leak team.reserved."""
    from app.core.types import TeamBudgetError

    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("cross_api_co", PlanTier.PRO, initial_credits=200)
        svc.allocate_team_budget("cross_api_co", "core-ai", 100, "alloc-1")
        svc.reserve_team_credits("cross_api_co", "core-ai", "tr-cross-1", 60, "rk-1")
        try:
            svc.capture_reservation("cross_api_co", "tr-cross-1", 40, "ck-1")
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 0 or tb.spent != 40:
                return False, f"CROSS_API_LEAK: reserved={tb.reserved}, spent={tb.spent}"
        except TeamBudgetError:
            svc.capture_team_reservation("cross_api_co", "tr-cross-1", 40, "ck-team-1")

        svc.reserve_team_credits("cross_api_co", "core-ai", "tr-cross-2", 30, "rk-2")
        try:
            svc.release_reservation("cross_api_co", "tr-cross-2", "rel-1")
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 0:
                return False, f"CROSS_API_LEAK: plain release left team.reserved={tb.reserved}"
        except TeamBudgetError:
            pass
        return True, "S9 passed (cross-API team reservation integrity preserved with zero leak)"
    finally:
        repo.close()


SCENARIOS: List[Tuple[str, Callable[[], Tuple[bool, str]]]] = [
    ("S1_lifecycle_and_alerts", scenario_s1_full_usage_lifecycle),
    ("S2_stripe_dtu_chaos", scenario_s2_stripe_chaos_and_duplicate_webhooks),
    ("S3_slack_dtu_503_retry", scenario_s3_slack_503_retry_and_alert_dedup),
    ("S4_concurrent_overdraft_race", scenario_s4_concurrent_overdraft_race),
    ("S5_multi_tenant_isolation", scenario_s5_multi_tenant_isolation),
    ("S6_zero_boundary_edges", scenario_s6_zero_credit_and_full_release_edge),
]

if (ROOT / "app" / "core" / "budgets.py").exists():
    SCENARIOS.extend(
        [
            ("S7_team_budget_lifecycle_and_alert", scenario_s7_team_budget_lifecycle_and_alert),
            ("S8_team_budget_concurrent_cap_race", scenario_s8_team_budget_concurrent_cap_race),
            ("S9_cross_api_team_reservation_integrity", scenario_s9_cross_api_team_reservation_integrity),
        ]
    )


def scenario_s10_rollover_fifo_and_utc_expiry() -> Tuple[bool, str]:
    """S10: FIFO drawdown across 2 rollover buckets, exact UTC boundary expiry, SQLite reload & idempotency."""
    svc, _, slack, repo = _make_stack()
    try:
        svc.create_tenant("roll_co", PlanTier.PRO, initial_credits=50)
        svc.grant_rollover_credits("roll_co", "rb_early", 30, 1000, "rg-e")
        svc.grant_rollover_credits("roll_co", "rb_late", 40, 2000, "rg-l")
        _, _, applied_dup = svc.grant_rollover_credits("roll_co", "rb_late", 40, 2000, "rg-l")
        if applied_dup:
            return False, "duplicate rollover grant was applied twice"

        svc.reserve_credits("roll_co", "r_fifo", 50, "rk-1")
        svc.capture_reservation("roll_co", "r_fifo", 45, "ck-1", now_utc=500)
        st = svc.get_tenant("roll_co")
        b_map = {b.bucket_id: b for b in st.rollover_buckets}
        if b_map["rb_early"].remaining != 0 or b_map["rb_late"].remaining != 25 or st.balance != 75:
            return False, f"FIFO drawdown mismatch: buckets={st.rollover_buckets}, bal={st.balance}"

        st2, forfeited, applied = svc.expire_rollover_buckets("roll_co", now_utc=2000, idempotency_key="exp-1")
        if not applied or forfeited != 25 or st2.balance != 50:
            return False, f"UTC expiry mismatch: forfeited={forfeited}, bal={st2.balance}"
        st3, forfeited_dup, applied_dup2 = svc.expire_rollover_buckets("roll_co", now_utc=2000, idempotency_key="exp-1")
        if applied_dup2 or forfeited_dup != 0 or st3.balance != 50:
            return False, "duplicate rollover expiry mutated state"
        if slack.messages:
            return False, f"expiry must not emit usage alerts, got {slack.messages}"
        inv_err = ledger.verify_state_invariants(st3)
        if inv_err:
            return False, inv_err
        return True, "S10 passed (FIFO drawdown, exact UTC expiry forfeit=25, SQLite reload & idempotency verified)"
    finally:
        repo.close()


def scenario_s11_rollover_open_reservation_law2_guard() -> Tuple[bool, str]:
    """S11: Open reservation depending on rollover balance blocks expiry (LAW-2); succeeds after release (LAW-1)."""
    from app.core.types import RolloverError

    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("roll_guard_co", PlanTier.FREE, initial_credits=40)
        svc.grant_rollover_credits("roll_guard_co", "rb_hold", 60, 1000, "rg-h")
        svc.reserve_credits("roll_guard_co", "res_active", 80, "rk-h")
        try:
            svc.expire_rollover_buckets("roll_guard_co", now_utc=1000, idempotency_key="exp-try")
            return False, "LAW-2 breach: expired rollover credits held by open reservation"
        except RolloverError:
            pass
        svc.release_reservation("roll_guard_co", "res_active", "rel-h")
        st, forfeited, applied = svc.expire_rollover_buckets("roll_guard_co", now_utc=1000, idempotency_key="exp-ok")
        if not applied or forfeited != 60 or st.balance != 40:
            return False, f"unexpected state after post-release expiry: forfeited={forfeited}, bal={st.balance}"
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        return True, "S11 passed (open reservation blocked unsafe expiry; post-release expiry preserved LAW-1/LAW-2)"
    finally:
        repo.close()


def scenario_s12_rollover_cross_api_team_capture_sync() -> Tuple[bool, str]:
    """S12: Team reservation capture (via capture_team_reservation & direct capture_reservation) syncs FIFO rollover."""
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("roll_team_co", PlanTier.PRO, initial_credits=100)
        svc.grant_rollover_credits("roll_team_co", "rb_t1", 50, 1500, "rg-t1")
        svc.allocate_team_budget("roll_team_co", "ml-core", 100, "alloc-t1")

        svc.reserve_team_credits("roll_team_co", "ml-core", "tr-1", 40, "trk-1")
        svc.capture_team_reservation("roll_team_co", "tr-1", 30, "tck-1", now_utc=500)

        svc.reserve_team_credits("roll_team_co", "ml-core", "tr-2", 40, "trk-2")
        svc.capture_reservation("roll_team_co", "tr-2", 35, "tck-2", now_utc=500)

        st = svc.get_tenant("roll_team_co")
        tb = next(t for t in st.team_budgets if t.team_id == "ml-core")
        rb = next(b for b in st.rollover_buckets if b.bucket_id == "rb_t1")
        if tb.spent != 65 or tb.reserved != 0 or rb.remaining != 0 or st.balance != 85:
            return False, f"CROSS_API_ROLLOVER_LEAK: tb={tb}, rb={rb}, bal={st.balance}"
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        return True, "S12 passed (cross-API team + plain capture synced FIFO rollover & team budget with zero leak)"
    finally:
        repo.close()


if (ROOT / "app" / "core" / "rollover.py").exists():
    SCENARIOS.extend(
        [
            ("S10_rollover_fifo_and_utc_expiry", scenario_s10_rollover_fifo_and_utc_expiry),
            ("S11_rollover_open_reservation_law2_guard", scenario_s11_rollover_open_reservation_law2_guard),
            ("S12_rollover_cross_api_team_capture_sync", scenario_s12_rollover_cross_api_team_capture_sync),
        ]
    )


def run_holdout_suite(min_satisfaction: float = 0.95) -> Dict[str, object]:
    results = []
    passed_count = 0
    for name, fn in SCENARIOS:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"EXCEPTION: {type(exc).__name__}: {exc}"
        if ok:
            passed_count += 1
        results.append({"scenario": name, "passed": ok, "detail": detail})

    satisfaction = passed_count / len(SCENARIOS)
    return {
        "passed": satisfaction >= min_satisfaction,
        "satisfaction_score": round(satisfaction, 4),
        "threshold": min_satisfaction,
        "passed_count": passed_count,
        "total_scenarios": len(SCENARIOS),
        "scenarios": results,
    }


if __name__ == "__main__":
    report = run_holdout_suite()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)
