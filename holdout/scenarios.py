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

        # Reserve 60, release 60 -> full 100 still available for ai-research
        svc.reserve_team_credits("team_co", "ai-research", "tr-rel", 60, "trk-rel")
        svc.release_team_reservation("team_co", "tr-rel", "trel-1")

        # Reserve 95, capture 92 -> 92% of team cap -> must emit single 90% team Slack alert!
        svc.reserve_team_credits("team_co", "ai-research", "tr-1", 95, "trk-1")
        svc.capture_team_reservation("team_co", "tr-1", 92, "tck-1")

        # Additional capture 3 (total 95%) must NOT re-emit 90% team alert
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
        return True, f"S7 passed (team spent=95/100, single 90% Slack alert after 503 retry)"
    finally:
        repo.close()


def scenario_s8_team_budget_concurrent_cap_race() -> Tuple[bool, str]:
    """S8: 20 concurrent threads reserve 20 credits each against a 100-credit team cap (tenant has 1000).

    Exactly 5 must succeed and 15 must fail with TeamBudgetError!
    """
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
    """S9 (Post-Incident Feedback): Calling plain capture_reservation/release_reservation on a
    team-tagged reservation MUST NOT silently leak team.reserved (either synchronize team state
    or reject cleanly with TeamBudgetError).
    """
    from app.core.types import TeamBudgetError

    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("cross_api_co", PlanTier.PRO, initial_credits=200)
        svc.allocate_team_budget("cross_api_co", "core-ai", 100, "alloc-1")
        svc.reserve_team_credits("cross_api_co", "core-ai", "tr-cross-1", 60, "rk-1")

        # Call plain capture_reservation (not capture_team_reservation) on a team-tagged reservation
        try:
            svc.capture_reservation("cross_api_co", "tr-cross-1", 40, "ck-1")
            # If permitted, team.reserved MUST drop to 0 and team.spent MUST become 40!
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 0 or tb.spent != 40:
                return False, (
                    f"CROSS_API_LEAK: plain capture_reservation left team_budget inconsistent: "
                    f"reserved={tb.reserved} (expected 0), spent={tb.spent} (expected 40)"
                )
        except TeamBudgetError:
            # Clean explicit rejection preserving state is also invariant-safe
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 60 or st.reserved != 60:
                return False, f"state partially mutated after TeamBudgetError: {tb}"
            # Verify team-specific API still succeeds afterward
            svc.capture_team_reservation("cross_api_co", "tr-cross-1", 40, "ck-team-1")

        # Also test plain release_reservation on a team-tagged reservation
        svc.reserve_team_credits("cross_api_co", "core-ai", "tr-cross-2", 30, "rk-2")
        try:
            svc.release_reservation("cross_api_co", "tr-cross-2", "rel-1")
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 0:
                return False, f"CROSS_API_LEAK: plain release_reservation left team.reserved={tb.reserved} != 0"
        except TeamBudgetError:
            st = svc.get_tenant("cross_api_co")
            tb = next(t for t in st.team_budgets if t.team_id == "core-ai")
            if tb.reserved != 30:
                return False, f"state mutated on release rejection: {tb}"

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
    ("S7_team_budget_lifecycle_and_alert", scenario_s7_team_budget_lifecycle_and_alert),
    ("S8_team_budget_concurrent_cap_race", scenario_s8_team_budget_concurrent_cap_race),
    ("S9_cross_api_team_reservation_integrity", scenario_s9_cross_api_team_reservation_integrity),
]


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
