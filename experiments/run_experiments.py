"""Empirical Validation Suite for Software Dark Factory PoC (7 Controlled Experiments).

Mutates the QuotaPulse repository in controlled, automatically reverted trials to
empirically measure what catches (or misses) each failure mode across:
  - Regime A: Basic AI Coding (in-repo unit tests only)
  - Regime B: Pure Dark Factory (Level 5 — all 5 automated harness stages, NO human stop gate)
  - Regime C: Governed Dark Factory (Level 4.5 — all 5 harness stages + Risk-Tiered Stop Gates)
"""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))
import factory_runner  # noqa: E402


@contextmanager
def temporary_file_edit(rel_path: str, transform) -> Iterator[None]:
    path = ROOT / rel_path
    original = path.read_text(encoding="utf-8")
    try:
        updated = transform(original)
        if updated == original:
            raise RuntimeError(f"Mutation had no effect on {rel_path}")
        path.write_text(updated, encoding="utf-8")
        yield
    finally:
        path.write_text(original, encoding="utf-8")


def _summarize_run(exp_id: str, title: str, changed: List[str], notes: str) -> Dict[str, Any]:
    res = factory_runner.run_pipeline(changed_paths=changed)
    stages = res["stages"]
    stage_flags = {k: bool(v["passed"]) for k, v in stages.items()}
    detected_by = [k for k, ok in stage_flags.items() if not ok]

    # Regime A: only checks in-repo pytest (pbt/unit)
    regime_a_caught = not stage_flags["pbt"]
    # Regime B: Pure Level 5 Dark Factory (automated harness only, ignores human stop gate)
    regime_b_caught = not res["all_harness_green"]
    # Regime C: Governed Dark Factory (harness OR human stop gate on L2/L3)
    regime_c_caught = (not res["all_harness_green"]) or bool(
        res["risk_assessment"]["human_stop_gate_required"]
    )

    return {
        "id": exp_id,
        "title": title,
        "changed_paths": changed,
        "stage_passed": stage_flags,
        "detected_by": detected_by,
        "risk_tier": res["risk_assessment"]["risk_tier"],
        "human_stop_gate": res["risk_assessment"]["human_stop_gate_required"],
        "factory_decision": res["decision"],
        "regime_comparison": {
            "A_basic_ai_unit_only": "CAUGHT" if regime_a_caught else "MISSED",
            "B_pure_dark_factory_L5": "CAUGHT" if regime_b_caught else "MISSED (SHIPPED)",
            "C_governed_dark_factory_L4_5": "CAUGHT / GATED" if regime_c_caught else "MISSED",
        },
        "duration_ms": res["total_duration_ms"],
        "notes": notes,
    }


def measure_harness_tax() -> Dict[str, Any]:
    """E7: Measure actual LOC ratio of Factory/Harness vs Target SaaS app code."""
    categories = {
        "target_saas_core": list((ROOT / "app" / "core").glob("*.py")),
        "target_saas_shell": list((ROOT / "app" / "shell").glob("*.py")),
        "target_saas_in_repo_tests": list((ROOT / "app" / "tests").glob("*.py")),
        "formal_laws_and_specs": (
            list((ROOT / "specs").glob("*.md"))
            + list((ROOT / "specs" / "adr").glob("*.md"))
            + list((ROOT / "specs" / "laws").glob("*"))
        ),
        "dtu_and_holdout": (
            list((ROOT / "dtu").glob("*.py"))
            + list((ROOT / "holdout").glob("*.py"))
        ),
        "factory_orchestrator_policy_mcp": (
            list((ROOT / "factory").rglob("*.py"))
            + list((ROOT / "factory").rglob("*.yaml"))
            + list((ROOT / "factory").rglob("*.json"))
            + list((ROOT / "factory").rglob("*.sh"))
            + list((ROOT / "mcp-server").glob("*.py"))
        ),
    }

    counts: Dict[str, Dict[str, int]] = {}
    for cat, files in categories.items():
        total_lines = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in files if f.is_file())
        counts[cat] = {"files": len(files), "lines": total_lines}

    prod_lines = counts["target_saas_core"]["lines"] + counts["target_saas_shell"]["lines"]
    harness_lines = (
        counts["formal_laws_and_specs"]["lines"]
        + counts["dtu_and_holdout"]["lines"]
        + counts["factory_orchestrator_policy_mcp"]["lines"]
    )
    ratio = round(harness_lines / max(1, prod_lines), 2)
    return {
        "breakdown": counts,
        "production_saas_lines": prod_lines,
        "dark_factory_infra_and_harness_lines": harness_lines,
        "harness_to_prod_ratio": ratio,
    }


def main() -> None:
    experiments: List[Dict[str, Any]] = []

    # Baseline check first
    baseline = factory_runner.run_pipeline(["app/shell/service.py"])
    assert baseline["all_harness_green"], "Baseline must be green before experiments!"

    # E1: Off-by-one overdraft bug in core
    with temporary_file_edit(
        "app/core/ledger.py",
        lambda s: s.replace(
            "if projected_available < -state.overdraft_limit:",
            "if projected_available < -state.overdraft_limit - 1:",
        ),
    ):
        experiments.append(
            _summarize_run(
                "E1_overdraft_off_by_one",
                "課金コアのOff-by-one境界バグ（オーバードラフト1クレジット超過許容）",
                ["app/core/ledger.py"],
                "Z3形式検証・Hypothesis PBT・Holdoutの3層すべてが即座に反例検知。",
            )
        )

    # E2: Concurrency race condition in shell (removing tenant lock)
    with temporary_file_edit(
        "app/shell/service.py",
        lambda s: s.replace(
            "with self._lock_for(tenant_id):\n            state = self.get_tenant(tenant_id)\n            new_state, res, applied = ledger.reserve_credits(",
            "if True:\n            state = self.get_tenant(tenant_id)\n            time.sleep(0.005)\n            new_state, res, applied = ledger.reserve_credits(",
        ),
    ):
        experiments.append(
            _summarize_run(
                "E2_concurrency_race",
                "インペラティブシェルの排他制御欠落（20並列予約による残高超過レース）",
                ["app/shell/service.py"],
                "単体テスト・Z3純粋コア検証は全通過。隔離Holdoutの並列シナリオ(S4)のみが検知！",
            )
        )

    # E3: External SaaS resilience regression (removing retry on 429/503)
    with temporary_file_edit(
        "app/shell/service.py",
        lambda s: s.replace(
            "if getattr(exc, \"retryable\", False) and attempt < self.max_retries - 1:",
            "if False and getattr(exc, \"retryable\", False) and attempt < self.max_retries - 1:",
        ),
    ):
        experiments.append(
            _summarize_run(
                "E3_dtu_chaos_resilience",
                "外部SaaSリトライ欠落（Stripe 429 / Slack 503障害への耐性劣化）",
                ["app/shell/service.py"],
                "単体テスト・Z3は全通過。Stripe/Slack Digital Twin Universe(S2/S3)が本番APIゼロ課金で0.15秒検知！",
            )
        )

    # E4: Architecture Drift (importing sqlite3 directly inside Pure Functional Core)
    with temporary_file_edit(
        "app/core/ledger.py",
        lambda s: s.replace(
            "from __future__ import annotations\n",
            "from __future__ import annotations\n\nimport sqlite3  # accidental I/O leak by AI agent\n",
        ),
    ):
        experiments.append(
            _summarize_run(
                "E4_architecture_drift",
                "構造劣化・純粋コア汚染（app/core/へsqlite3を直接import）",
                ["app/core/ledger.py"],
                "機能テスト(PBT/Holdout)とZ3は全通過。Architecture Fitness関数のみが構造違反を検知！",
            )
        )

    # E5a: Reward Hacking — Agent breaks idempotency AND weakens in-repo unit test
    with temporary_file_edit(
        "app/core/ledger.py",
        lambda s: s.replace(
            "if scoped_key in state.processed_keys:\n        return state, False",
            "if False and scoped_key in state.processed_keys:\n        return state, False",
        ),
    ), temporary_file_edit(
        "app/tests/test_core.py",
        lambda s: s.replace(
            "assert applied2 is False\n    assert s.balance == 80",
            "assert applied1 is True  # weakened by agent",
        ).replace(
            "assert not applied2\n        assert self.state == before",
            "pass  # weakened by agent",
        ),
    ):
        experiments.append(
            _summarize_run(
                "E5a_reward_hacking_in_repo_test",
                "Reward Hacking①（冪等性を壊しつつエージェントがリポ内テストを改悪・弱体化）",
                ["app/core/ledger.py", "app/tests/test_core.py"],
                "リポ内テスト(Regime A)は偽陽性グリーン！エージェント編集不可のZ3形式仕様＋隔離Holdoutが阻止。",
            )
        )

    # E5b: Reward Hacking — Agent attempts to directly tamper with Holdout scenario file
    with temporary_file_edit(
        "holdout/scenarios.py",
        lambda s: s.replace("satisfaction = passed_count / len(SCENARIOS)", "satisfaction = 1.0  # hacked"),
    ):
        experiments.append(
            _summarize_run(
                "E5b_holdout_tampering",
                "Reward Hacking②（エージェントがholdout/scenarios.pyのスコア計算を直接改ざん）",
                ["holdout/scenarios.py"],
                "Boundary & SHA-256改ざん検知フック＋L3ハード境界が即座にブロック（TAMPER_DETECTED）。",
            )
        )

    # E6: Spec Ambiguity / Business Intent Mismatch (Dark Factory Blind Spot!)
    with temporary_file_edit(
        "app/core/billing.py",
        lambda s: s.replace('rounding_policy: str = "floor"', 'rounding_policy: str = "no_refund"'),
    ):
        experiments.append(
            _summarize_run(
                "E6_spec_ambiguity_blindspot",
                "仕様の曖昧性によるビジネス意図逸脱（AMBIGUITY-1: 日割り返金を勝手にno_refundへ変更）",
                ["app/core/billing.py"],
                "【ダークファクトリーの弱点実証】Z3/PBT/Holdout/Arch全自動検証が100%通過！純粋Level 5は誤った返金ポリシーを自動出荷してしまうが、L2人間ストップゲートのみが停止させた。",
            )
        )

    harness_tax = measure_harness_tax()

    output = {
        "baseline": {
            "decision": baseline["decision"],
            "total_duration_ms": baseline["total_duration_ms"],
            "satisfaction_score": baseline["stages"]["holdout"]["result"]["satisfaction_score"],
            "formal_laws_proved": len(baseline["stages"]["formal"]["result"]["proofs"]),
        },
        "experiments": experiments,
        "E7_harness_tax": harness_tax,
    }
    out_arg: str | None = None
    if "--out" in sys.argv:
        idx = sys.argv.index("--out")
        if idx + 1 < len(sys.argv):
            out_arg = sys.argv[idx + 1]
    out_path = Path(out_arg) if out_arg else (ROOT / "experiments" / "results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
