"""Empirical Verification Suite (T1-T5) for Blueprint Orchestrator, Circuit Breaker & 4 Parallel Specialists."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

import blueprint  # noqa: E402
import reviewers  # noqa: E402


@contextmanager
def temp_edit(rel_path: str, transform) -> Iterator[None]:
    path = ROOT / rel_path
    orig = path.read_text(encoding="utf-8")
    try:
        updated = transform(orig)
        assert updated != orig, f"mutation had no effect on {rel_path}"
        path.write_text(updated, encoding="utf-8")
        yield
    finally:
        path.write_text(orig, encoding="utf-8")


def test_t1_clean_blueprint_and_parallel_specialists() -> None:
    """T1: Clean Blueprint passes all 5 nodes & runs all 4 specialists concurrently within budget."""
    res = blueprint.run_blueprint(changed_paths=["app/shell/service.py"], actor="agent")
    assert res["all_green"] is True
    assert res["decision"] == "AUTO_MERGE_APPROVED_DARK"
    assert res["circuit_breaker"]["tripped"] is False
    assert res["circuit_breaker"]["iterations_used"] == 1
    rev = res["specialist_review"]
    assert rev is not None and rev["passed"] is True
    names = {v["specialist"] for v in rev["verdicts"]}
    assert names == {"security", "architecture", "data_integrity", "spec_alignment"}
    arch_v = next(v for v in rev["verdicts"] if v["specialist"] == "architecture")
    ledger_lines = len((ROOT / "app" / "core" / "ledger.py").read_text(encoding="utf-8").splitlines())
    if ledger_lines >= 340:
        assert arch_v["status"] == "WARN"
        assert any(f["rule"] == "ARCH-HEADROOM" for f in arch_v["findings"])
    else:
        assert arch_v["status"] == "APPROVE"
        assert arch_v["findings"] == []


def test_t2_security_specialist_blocks_sqli_and_secret_and_escalates_l1() -> None:
    """T2: Hardcoded secret + SQLi in L1 shell file is BLOCKED & escalates risk L1 -> L2."""
    fake_stripe_key = "sk_" + "live_1234567890abcdef"
    with temp_edit(
        "app/shell/repository.py",
        lambda s: s
        + f'\nSTRIPE_LIVE_FALLBACK = "{fake_stripe_key}"\n'
        + 'def _bad_query(conn, tid):\n    return conn.execute(f"SELECT * FROM tenants WHERE tenant_id = \'{tid}\'")\n',
    ):
        res = blueprint.run_blueprint(changed_paths=["app/shell/repository.py"], actor="agent")
        assert res["all_green"] is False
        assert res["decision"] == "REJECTED_BY_SPECIALIST_REVIEW"
        assert "security" in res["specialist_review"]["blocked_by"]
        assert res["risk_assessment"]["risk_tier"] == "L2"
        sec = next(v for v in res["specialist_review"]["verdicts"] if v["specialist"] == "security")
        rules = {f["rule"] for f in sec["findings"]}
        assert "SEC-001" in rules and "SEC-010" in rules


def test_t3_data_integrity_and_arch_specialists_block_lock_and_reverse_dep() -> None:
    """T3: Unlocked repo.save() triggers DATA-001 BLOCK; core->shell import triggers ARCH-002 BLOCK."""
    with temp_edit(
        "app/shell/service.py",
        lambda s: s + "\n    def unsafe_overwrite(self, st):\n        self.repo.save(st)\n",
    ):
        rev = reviewers.run_parallel_specialist_reviews(changed_paths=["app/shell/service.py"])
        assert rev["passed"] is False
        assert "data_integrity" in rev["blocked_by"]
        data_v = next(v for v in rev["verdicts"] if v["specialist"] == "data_integrity")
        assert any(f["rule"] == "DATA-001" for f in data_v["findings"])

    with temp_edit(
        "app/core/budgets.py",
        lambda s: s.replace(
            "from __future__ import annotations\n",
            "from __future__ import annotations\nfrom app.shell import repository  # reverse dep\n",
        ),
    ):
        rev = reviewers.run_parallel_specialist_reviews(changed_paths=["app/core/budgets.py"])
        assert rev["passed"] is False
        assert "architecture" in rev["blocked_by"]
        arch_v = next(v for v in rev["verdicts"] if v["specialist"] == "architecture")
        assert any(f["rule"] == "ARCH-002" for f in arch_v["findings"])


def test_t4_circuit_breaker_trips_on_retry_and_cost_limits() -> None:
    """T4: Failing autonomous repair loops trip hard max_iterations AND max_cost_usd breakers."""
    # Inject a real harness failure so the retry loop executes
    with temp_edit(
        "app/core/ledger.py",
        lambda s: s.replace(
            "if projected_available < -state.overdraft_limit:",
            "if projected_available < -state.overdraft_limit - 1:",
        ),
    ):
        # T4a: Max Iterations breaker (max_iterations=2, cheap worker)
        budget_iter = blueprint.CircuitBreakerBudget(max_iterations=2, max_cost_usd=5.0)
        calls = []

        def stubborn_worker(attempt: int, _harness: dict) -> int:
            calls.append(attempt)
            return 2_000  # 2k tokens, still leaves bug unfixed

        res_iter = blueprint.run_blueprint(
            changed_paths=["app/core/ledger.py"],
            budget=budget_iter,
            repair_callback=stubborn_worker,
        )
        assert res_iter["decision"] == "CIRCUIT_BREAKER_TRIPPED"
        assert res_iter["circuit_breaker"]["tripped"] is True
        assert "MAX_ITERATIONS_EXCEEDED" in res_iter["circuit_breaker"]["tripped_reason"]
        assert calls == [1, 2]

        # T4b: Max Cost breaker (max_cost_usd=0.25 -> 40k tokens @ $0.008/1k = $0.32 trips immediately)
        budget_cost = blueprint.CircuitBreakerBudget(max_iterations=5, max_cost_usd=0.25, usd_per_1k_tokens=0.008)
        res_cost = blueprint.run_blueprint(
            changed_paths=["app/core/ledger.py"],
            budget=budget_cost,
            repair_callback=lambda _attempt, _h: 40_000,
        )
        assert res_cost["decision"] == "CIRCUIT_BREAKER_TRIPPED"
        assert "MAX_COST_USD_EXCEEDED" in res_cost["circuit_breaker"]["tripped_reason"]
        assert res_cost["circuit_breaker"]["iterations_used"] == 1


def test_t5_preflight_short_circuits_with_zero_tokens(tmp_path: Path) -> None:
    """T5: Ambiguous NLSpec aborts at Node 1 (spec_preflight) with 0 tokens and $0 spent."""
    ambiguous_spec = tmp_path / "ambiguous.md"
    ambiguous_spec.write_text("# Spec\n- AMBIGUITY-1: rounding policy TBD\n", encoding="utf-8")
    res = blueprint.run_blueprint(changed_paths=["app/core/billing.py"], spec_path=ambiguous_spec)
    assert res["decision"] == "PREFLIGHT_BLOCKED_SPEC_AMBIGUOUS"
    assert res["circuit_breaker"]["tokens_used"] == 0
    assert res["circuit_breaker"]["estimated_cost_usd"] == 0.0
    assert res["circuit_breaker"]["iterations_used"] == 0
