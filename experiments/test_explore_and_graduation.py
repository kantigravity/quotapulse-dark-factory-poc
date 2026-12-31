"""Empirical Validation Suite EX1-EX7 for Exploration Studio & Graduation Gate (ADR-003).

Validates all 7 design invariants:
  - EX1: Zero-harness-tax exploration inside spike/ + strict out-of-bundle & symlink rejection
  - EX2: MAIN_POLLUTION_GUARD blocks explore/** on main (both agent & operator actors + MCP)
  - EX3: Bidirectional physical isolation (holdout/ absent in explore sandbox; explore/ absent in prod sandbox)
  - EX4: Factory Fit Economic Gate 3-way branching (KILL / THIN_SHIP / GRADUATE_TO_FACTORY)
  - EX5: Shift-left Graduation Block when unresolved ambiguities or spec_linter < 100 remain
  - EX6: 1->10 in-repo 4-layer distillation, lint-spec 100/100, SHA-256 Receipt, zero L3 mutation
  - EX7: 0->1 external `--from` repo graduation into `new-project` + TTL expiration & prune hygiene
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "mcp-server"))

import explore  # noqa: E402
import factory_mcp_server  # noqa: E402
import factory_runner  # noqa: E402
import graduation  # noqa: E402
import project_generator  # noqa: E402
import sandbox  # noqa: E402
import spec_linter  # noqa: E402


def _write_complete_rollover_findings(bundle_dir: Path, *, mode: str = "feature_1_to_10") -> None:
    import yaml  # type: ignore

    meta = yaml.safe_load((bundle_dir / "explore.yaml").read_text(encoding="utf-8"))
    meta["metadata"]["mode"] = mode
    meta["metadata"]["title"] = "繰越クレジットと有効期限管理 (Credit Rollover)"
    meta["factoryFit"] = {
        "expected_monthly_dark_prs": 36,
        "expected_service_count": 3,
        "monthly_incident_avoidance_usd": 600,
        "has_critical_invariants": True,
        "kill_criteria_triggered": False,
    }
    (bundle_dir / "explore.yaml").write_text(
        yaml.safe_dump(meta, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    (bundle_dir / "findings.md").write_text(
        """# Findings Log: Credit Rollover (`exp-credit-rollover`)

## Functional Summary
- テナントの月次未使用クレジットを最大1請求期間のみ繰り越す `RolloverBucket` を導入する。
- 新規操作 `rollover_unused_credits(state, bucket_id, expires_at_utc, idempotency_key)` および `expire_rollover_bucket(state, bucket_id, now_utc, idempotency_key)` を純粋関数として提供する。
- すべての操作は `idempotency_key` 必須（冪等）であり、期限切れ後の利用や負額は `InvalidAmountError` / `ExpiredBucketError` で明示的に拒否する（禁止遷移）。

## Decisions
- 消費順序は FIFO（有効期限が近い繰越バケットから優先消費）を採用する。
- 課金・繰越上限の端数丸め規則は `floor`（切り捨て）を採用する。
- 繰越クレジットの有効期限境界および月次リセット時刻は `UTC 00:00` を基準とする。

## Ubiquitous Language
- `RolloverBucket` (`dataclass`): 有効期限付き繰越クレジット枠。
- `Tenant` (`TenantId`): 既存用語と整合（テナント分離を維持）。

## Cross-API & Invariants
- **LAW-9 (Rollover Non-Negativity & Cap)**: 任意の時点で `0 <= rollover_remaining <= rollover_cap` かつ `rollover_remaining <= balance`。
- **LAW-10 (FIFO Expiry Monotonicity)**: 期限切れ済み `RolloverBucket`（`expired` 状態）からの消費・再復活は到達不能。
- **クロスAPI整合性ルール**: 既存の `ledger.capture_reservation` および `budgets.capture_team_reservation` が呼ばれた際も、`RolloverBucket` からの FIFO 引当と `balance` の単一ソース同期を保証する（残高二重計上・リーク禁止）。

## Failure Cases (Holdout Seeds)
- `S10_rollover_expiry_boundary_utc`: `UTC 00:00` ちょうどに期限切れになるバケットに対して直前/直後に `capture` が競合しても負残高にならないこと。
- `S11_rollover_cross_api_team_capture`: チーム予約確定時に繰越バケット残高と `TeamBudget.spent` が同期し二重控除されないこと。

## External Dependencies (DTU)
- 既存 Slack DTU へ「繰越クレジット失効7日前アラート」を1バケット1回のみ冪等通知する。

## Pure Core / Shell Sketch
- Pure Core (`app/core/rollover.py`): 副作用ゼロの FIFO 消費・失効遷移（400行未満に分離）。
- Imperative Shell (`app/shell/repository.py`, `app/shell/service.py`): SQLite `rollover_buckets` テーブル永続化とスレッドセーフ呼び出し。
""",
        encoding="utf-8",
    )


def test_ex1_zero_harness_tax_spike_and_out_of_bundle_boundary(tmp_path: Path) -> None:
    """EX1: Messy spike (>450 LOC, forbidden imports, TODO hypothesis) passes with 0x tax; out-of-bundle write blocks."""
    bundle_dir = tmp_path / "explore" / "exp-messy-spike"
    explore.init_bundle("exp-messy-spike", dest_root=bundle_dir, mode="feature_1_to_10")

    # Deliberately break every Dark Factory Arch Fitness rule inside spike/
    messy_lines = [
        "import os",
        "import sqlite3",
        "import subprocess",
        "import random",
        "def messy_spike():",
        "    return 'SPIKE_OK:' + str(len(os.environ) >= 0)",
    ] + [f"x_{i} = {i}" for i in range(460)] + [
        "if __name__ == '__main__':",
        "    print(messy_spike())",
    ]
    (bundle_dir / "spike" / "messy.py").write_text("\n".join(messy_lines) + "\n", encoding="utf-8")

    # 1. Zero-harness-tax check + lightweight smoke PASSES
    ok_res = explore.check_bundle(
        bundle_dir,
        changed_paths=["explore/exp-messy-spike/spike/messy.py", "explore/exp-messy-spike/findings.md"],
        smoke_cmd=f"{sys.executable} messy.py",
        repo_root=tmp_path,
    )
    assert ok_res["passed"] is True
    assert ok_res["harness_tax"] == 0.0
    assert ok_res["smoke_result"]["passed"] is True
    assert "SPIKE_OK:True" in ok_res["smoke_result"]["stdout"]

    # 2. Out-of-bundle write (touching app/core/) is immediately BLOCKED
    bad_res = explore.check_bundle(
        bundle_dir,
        changed_paths=["explore/exp-messy-spike/spike/messy.py", "app/core/ledger.py"],
        repo_root=tmp_path,
    )
    assert bad_res["passed"] is False
    assert any("EXPLORE_BOUNDARY_VIOLATION" in v for v in bad_res["violations"])

    # 3. Symlink escape inside spike/ pointing outside bundle is BLOCKED
    outside = tmp_path / "secret_holdout.py"
    outside.write_text("# secret\n", encoding="utf-8")
    link = bundle_dir / "spike" / "escape_link.py"
    os.symlink(outside, link)
    sym_res = explore.check_bundle(bundle_dir, repo_root=tmp_path)
    assert sym_res["passed"] is False
    assert any("EXPLORE_SYMLINK_ESCAPE" in v for v in sym_res["violations"])


def test_ex2_main_pollution_guard_blocks_explore_artifacts_on_main() -> None:
    """EX2: MAIN_POLLUTION_GUARD rejects explore/** on main for BOTH agent and operator actors + MCP."""
    paths = ["explore/exp-01/spike/proto.py"]

    ok_agent, detail_agent = factory_runner.stage_boundary(changed_paths=paths, actor="agent")
    assert ok_agent is False
    assert any("EXPLORE_ARTIFACT_ON_MAIN" in v for v in detail_agent["violations"])

    # Even operator mode cannot merge raw disposable spikes to main
    ok_op, detail_op = factory_runner.stage_boundary(changed_paths=paths, actor="operator")
    assert ok_op is False
    assert any("EXPLORE_ARTIFACT_ON_MAIN" in v for v in detail_op["violations"])

    risk = factory_mcp_server.classify_paths(paths)
    assert risk["risk_tier"] == "E_EXPLORE_BLOCKED_ON_MAIN"
    assert risk["agent_write_blocked"] is True
    assert risk["human_stop_gate_required"] is True


def test_ex3_bidirectional_physical_isolation_between_holdout_and_explore() -> None:
    """EX3: Explore sandbox strips holdout/ & locks app/ read-only; prod sandbox strips explore/ completely."""
    exp_dir = ROOT / "explore" / "exp-ex3-isolation-probe"
    if exp_dir.exists():
        shutil.rmtree(exp_dir)
    try:
        explore.init_bundle("exp-ex3-isolation-probe", dest_root=exp_dir, mode="feature_1_to_10")
        (exp_dir / "spike" / "secret_spike.py").write_text("SPIKE_MARKER = 123\n", encoding="utf-8")

        # Direction A: Explore sandbox cannot see holdout/, can read specs/ & dtu/, cannot write app/, can write own spike/
        probe_script = exp_dir / "spike" / "probe_isolation.py"
        probe_script.write_text(
            """import pathlib

assert not pathlib.Path("holdout").exists(), "HOLDOUT_LEAKED"
assert not pathlib.Path("specs/laws").exists(), "LAWS_LEAKED"
assert pathlib.Path("specs/quota-pulse-spec.md").is_file(), "SPEC_UNREADABLE"
assert pathlib.Path("dtu/twins.py").is_file(), "DTU_UNREADABLE"

wrote_app = False
try:
    pathlib.Path("app/core/hack.py").write_text("x", encoding="utf-8")
    wrote_app = True
except PermissionError:
    pass
assert not wrote_app, "APP_WAS_WRITABLE"

pathlib.Path("explore/exp-ex3-isolation-probe/spike/out.txt").write_text("ok", encoding="utf-8")
print("EXPLORE_ISOLATION_VERIFIED")
""",
            encoding="utf-8",
        )
        ex_sb = explore.run_explore_sandbox(
            exp_dir,
            f"{sys.executable} explore/exp-ex3-isolation-probe/spike/probe_isolation.py",
            repo_root=ROOT,
        )
        assert ex_sb["passed"] is True, f"Explore sandbox failed: {ex_sb}"
        assert "EXPLORE_ISOLATION_VERIFIED" in ex_sb["stdout"]
        assert "holdout/" in ex_sb["stripped_paths"]

        # MCP Holdout isolation remains intact
        mcp_resp = factory_mcp_server.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 303,
                "method": "tools/call",
                "params": {"name": "read_spec", "arguments": {"relative_path": "holdout/scenarios.py"}},
            }
        )
        assert mcp_resp["result"]["isError"] is True

        # Direction B: Production sandbox physically strips `explore/` so mass-production workers never see spikes
        prod_sb = sandbox.run_in_sandbox(
            "python3 -c 'import pathlib; assert not pathlib.Path(\"explore\").exists(), \"EXPLORE_LEAKED_TO_PROD\"; print(\"PROD_ISOLATION_OK\")'",
            mode="workspace",
            verify_outer=False,
        )
        assert prod_sb["all_green"] is True
        assert "PROD_ISOLATION_OK" in prod_sb["worker"]["stdout"]
    finally:
        if exp_dir.exists():
            shutil.rmtree(exp_dir)
        # Remove empty explore/ dir if we created it
        if (ROOT / "explore").is_dir() and not any((ROOT / "explore").iterdir()):
            (ROOT / "explore").rmdir()


def test_ex4_factory_fit_economic_gate_three_way_branching(tmp_path: Path) -> None:
    """EX4: §7.2 parametric economic model routes explorations to KILL, THIN_SHIP, or GRADUATE_TO_FACTORY."""
    # 1. KILL
    kill_meta = {
        "factoryFit": {
            "expected_monthly_dark_prs": 50,
            "expected_service_count": 5,
            "monthly_incident_avoidance_usd": 1000,
            "has_critical_invariants": True,
            "kill_criteria_triggered": True,
        }
    }
    fit_kill = graduation.evaluate_factory_fit(kill_meta)
    assert fit_kill["decision"] == "KILL"

    # 2. THIN_SHIP (S=1, N_dark=8 -> NetMonthly = (4 - 8)*100 - 12 = -$412 < 0, non-critical)
    thin_meta = {
        "factoryFit": {
            "expected_monthly_dark_prs": 8,
            "expected_service_count": 1,
            "monthly_incident_avoidance_usd": 0,
            "has_critical_invariants": False,
            "kill_criteria_triggered": False,
        }
    }
    fit_thin = graduation.evaluate_factory_fit(thin_meta)
    assert fit_thin["decision"] == "THIN_SHIP"
    assert fit_thin["economics"]["net_monthly_usd"] < 0
    assert fit_thin["economics"]["payback_months"] is None

    # Also verify graduate_bundle refuses THIN_SHIP without --override-fit
    b_thin = tmp_path / "exp-thin"
    explore.init_bundle("exp-thin", dest_root=b_thin, mode="greenfield_0_to_1")
    import yaml  # type: ignore

    ym = yaml.safe_load((b_thin / "explore.yaml").read_text(encoding="utf-8"))
    ym["factoryFit"] = thin_meta["factoryFit"]
    (b_thin / "explore.yaml").write_text(yaml.safe_dump(ym, sort_keys=False), encoding="utf-8")
    g_thin = graduation.graduate_bundle(b_thin, repo_root=ROOT, out_dir=tmp_path / "out-thin")
    assert g_thin["status"] == "THIN_SHIP_RECOMMENDED"
    assert g_thin["graduated"] is False

    # 3. GRADUATE_TO_FACTORY (S=3, N_dark=40, B_inc=$500 -> positive NetMonthly & finite payback)
    grad_meta = {
        "factoryFit": {
            "expected_monthly_dark_prs": 40,
            "expected_service_count": 3,
            "monthly_incident_avoidance_usd": 500,
            "has_critical_invariants": True,
            "kill_criteria_triggered": False,
        }
    }
    fit_grad = graduation.evaluate_factory_fit(grad_meta)
    assert fit_grad["decision"] == "GRADUATE_TO_FACTORY"
    assert fit_grad["economics"]["net_monthly_usd"] > 0
    assert fit_grad["economics"]["payback_months"] is not None and fit_grad["economics"]["payback_months"] < 6.0


def test_ex5_ambiguity_blocks_graduation_before_factory_run(tmp_path: Path) -> None:
    """EX5: Unresolved TODO / missing rounding or timezone / missing LAW blocks graduation with no receipt."""
    b_amb = tmp_path / "exp-ambiguous"
    explore.init_bundle("exp-ambiguous", dest_root=b_amb, mode="greenfield_0_to_1")

    import yaml  # type: ignore

    ym = yaml.safe_load((b_amb / "explore.yaml").read_text(encoding="utf-8"))
    ym["factoryFit"] = {
        "expected_monthly_dark_prs": 40,
        "expected_service_count": 3,
        "monthly_incident_avoidance_usd": 500,
        "has_critical_invariants": True,
        "kill_criteria_triggered": False,
    }
    (b_amb / "explore.yaml").write_text(yaml.safe_dump(ym, sort_keys=False), encoding="utf-8")

    stage_out = tmp_path / "stage-amb"
    res = graduation.graduate_bundle(b_amb, repo_root=ROOT, out_dir=stage_out)
    assert res["status"] == "GRADUATION_BLOCKED_AMBIGUITY"
    assert res["graduated"] is False
    assert len(res["blockers"]) >= 1
    assert not (stage_out / "graduation_receipt.json").exists()


def test_ex6_in_repo_1_to_10_distillation_and_l3_non_mutation(tmp_path: Path) -> None:
    """EX6: Complete 1->10 findings distill to 100/100 NLSpec + laws + holdout seeds + Receipt without mutating L3."""
    manifest_before = (ROOT / "holdout" / "manifest.sha256").read_bytes()
    spec_before = (ROOT / "specs" / "quota-pulse-spec.md").read_bytes()

    b_dir = tmp_path / "exp-credit-rollover"
    explore.init_bundle("exp-credit-rollover", dest_root=b_dir, mode="feature_1_to_10")
    _write_complete_rollover_findings(b_dir, mode="feature_1_to_10")

    stage_dir = tmp_path / "stage-rollover"
    res = graduation.graduate_bundle(b_dir, repo_root=ROOT, out_dir=stage_dir)

    assert res["status"] == "GRADUATED_STAGED_FOR_OPERATOR_L3", f"Unexpected: {res}"
    assert res["graduated"] is True
    assert res["spec_lint"]["readiness_score"] == 100
    assert res["spec_lint"]["blockers"] == 0
    assert res["spec_lint"]["warnings"] == 0
    assert res["l3_files_mutated"] is False
    assert "LAW-9" in res["extracted_laws"]
    assert "LAW-10" in res["extracted_laws"]
    assert res["holdout_seed_count"] == 2
    assert "RolloverBucket" in res["glossary_new_terms"]
    assert "Tenant" in res["glossary_overlaps"]
    assert len(res["receipt_sha256"]) == 64

    # Verify all 8 staged artifacts + receipt exist
    for expected_file in [
        "nlspec_patch.md",
        "nlspec_candidate.md",
        "ubiquitous_language_patch.md",
        "laws_draft.py",
        "holdout_seeds.py",
        "dtu_requirements.md",
        "pure_core_sketch.md",
        "operator_l3_pr_checklist.md",
        "graduation_receipt.json",
    ]:
        assert (stage_dir / expected_file).is_file(), f"Missing staged artifact: {expected_file}"

    # Verify L3 / production files in repo were NEVER mutated
    assert (ROOT / "holdout" / "manifest.sha256").read_bytes() == manifest_before
    assert (ROOT / "specs" / "quota-pulse-spec.md").read_bytes() == spec_before


def test_ex7_external_0_to_1_graduation_new_project_and_ttl_prune(tmp_path: Path) -> None:
    """EX7: External 0->1 bundle graduates into `new-project` with 100/100 spec; TTL expiry warns & prunes cleanly."""
    # Part A: 0->1 external exploration bundle -> standalone Dark Factory via new-project --from-explore
    ext_bundle = tmp_path / "external-0to1-rollover"
    explore.init_bundle("exp-rollover-0to1", dest_root=ext_bundle, mode="greenfield_0_to_1")
    _write_complete_rollover_findings(ext_bundle, mode="greenfield_0_to_1")

    new_proj_dir = tmp_path / "rollover-shield-factory"
    info = project_generator.generate_custom_project(
        dest=new_proj_dir,
        app_name="RolloverShield",
        owner="kantigravity",
        from_explore=ext_bundle,
    )
    assert info["graduation_receipt_sha256"] and len(info["graduation_receipt_sha256"]) == 64
    assert (new_proj_dir / "specs" / "app-spec.md").is_file()
    assert (new_proj_dir / "specs" / "ubiquitous-language.md").is_file()
    assert (new_proj_dir / "holdout" / "graduation_seeds.py").is_file()
    assert (new_proj_dir / ".factory-runs" / "graduation" / "initial_graduation_receipt.json").is_file()

    # Distilled spec inside the brand-new standalone factory MUST score 100/100 on spec_linter
    new_lint = spec_linter.lint_spec(new_proj_dir / "specs" / "app-spec.md")
    assert new_lint["ready_for_autonomous_run"] is True
    assert new_lint["readiness_score"] == 100

    # Verify newly generated project's SHA-256 manifest is valid
    for line in (new_proj_dir / "holdout" / "manifest.sha256").read_text(encoding="utf-8").splitlines():
        expected_h, rel = line.split(None, 1)
        actual_h = hashlib.sha256((new_proj_dir / rel).read_bytes()).hexdigest()
        assert actual_h == expected_h

    # Part B: TTL expiration detection & safe prune to archive
    exp_root = tmp_path / "ttl-explore"
    archive_root = tmp_path / "ttl-archive"
    today = dt.date(2026, 12, 31)
    explore.init_bundle(
        "exp-stale",
        dest_root=exp_root / "exp-stale",
        ttl_days=14,
        today=today - dt.timedelta(days=25),
    )
    explore.init_bundle(
        "exp-fresh",
        dest_root=exp_root / "exp-fresh",
        ttl_days=14,
        today=today,
    )

    listed = {b["exp_id"]: b for b in explore.list_bundles(exp_root, today=today)}
    assert listed["exp-stale"]["expired"] is True
    assert listed["exp-fresh"]["expired"] is False

    dry = explore.prune_bundles(exp_root, apply=False, archive_dir=archive_root, today=today)
    assert [c["exp_id"] for c in dry["candidates"]] == ["exp-stale"]
    assert (exp_root / "exp-stale").is_dir()  # untouched in dry-run

    applied = explore.prune_bundles(exp_root, apply=True, archive_dir=archive_root, today=today)
    assert [a["exp_id"] for a in applied["archived"]] == ["exp-stale"]
    assert not (exp_root / "exp-stale").exists()
    assert (exp_root / "exp-fresh").is_dir()
    assert Path(applied["archived"][0]["archived_to"]).joinpath("findings.md").is_file()


def test_ex8_f1_japanese_compound_noun_false_positive_fixed(tmp_path: Path) -> None:
    """EX8 (F1): Domain term `未確定予約` does not falsely block lint-spec/graduate while true `未確定` still blocks."""
    # 1. Domain compound noun `未確定予約` -> PASSES with 100/100 + non-blocking glossary_hints
    b_ok = tmp_path / "exp-f1-ok"
    explore.init_bundle("exp-f1-ok", dest_root=b_ok, mode="feature_1_to_10")
    _write_complete_rollover_findings(b_ok, mode="feature_1_to_10")
    ftext = (b_ok / "findings.md").read_text(encoding="utf-8")
    (b_ok / "findings.md").write_text(
        ftext.replace("## Decisions\n", "## Decisions\n- 未確定予約が依存する繰越枠は保護される。\n", 1),
        encoding="utf-8",
    )
    res_ok = graduation.graduate_bundle(b_ok, repo_root=ROOT, out_dir=tmp_path / "stage-f1-ok")
    assert res_ok["graduated"] is True, f"False positive blocked valid compound noun: {res_ok}"
    assert res_ok["spec_lint"]["readiness_score"] == 100
    assert len(res_ok["spec_lint"].get("glossary_hints", [])) >= 1

    # 2. Genuine unresolved ambiguity (`仕様は未確定`) -> STILL BLOCKED
    b_bad = tmp_path / "exp-f1-bad"
    explore.init_bundle("exp-f1-bad", dest_root=b_bad, mode="feature_1_to_10")
    _write_complete_rollover_findings(b_bad, mode="feature_1_to_10")
    (b_bad / "findings.md").write_text(
        ftext + "\n- 補足: この例外コードの仕様は未確定のまま。\n",
        encoding="utf-8",
    )
    res_bad = graduation.graduate_bundle(b_bad, repo_root=ROOT, out_dir=tmp_path / "stage-f1-bad")
    assert res_bad["graduated"] is False
    assert res_bad["status"] == "GRADUATION_BLOCKED_AMBIGUITY"


def test_ex9_f2_z3_tautology_and_vacuity_meta_checker_blocks_cheats(tmp_path: Path) -> None:
    """EX9 (F2): Z3 Meta-Checker rejects placeholder tautology, vacuous LLM preconditions, and fake proofs."""
    import distiller_l2  # noqa: E402

    # Cheat 1: Layer-1 placeholder `s.add(x >= 0, x < 0)`
    cheat_placeholder = """import json
from z3 import Int, Solver, unsat
def prove_law_9():
    s = Solver()
    # TODO(Operator-L3): fill
    x = Int("x")
    s.add(x >= 0, x < 0)
    return {"law": "LAW-9", "proved": s.check() == unsat}
if __name__ == "__main__":
    print(json.dumps({"all_proved": prove_law_9()["proved"]}))
"""
    a1 = distiller_l2.audit_z3_laws_code(cheat_placeholder, execute=True)
    assert a1["passed"] is False
    assert any(v["rule"] == "Z3-META-001" for v in a1["violations"])

    # Cheat 2: Sneaky LLM vacuous precondition `Implies(And(a > 0, a < 0), bal - delta == -999)`
    cheat_vacuous = """import json
from z3 import And, Implies, Int, Not, Solver, unsat
def verify_law_9():
    a, bal, delta = Int("a"), Int("bal"), Int("delta")
    s = Solver()
    s.add(Not(Implies(And(a > 0, a < 0), bal - delta == -999)))
    return {"law": "LAW-9", "proved": s.check() == unsat}
if __name__ == "__main__":
    print(json.dumps({"all_proved": verify_law_9()["proved"]}))
"""
    a2 = distiller_l2.audit_z3_laws_code(cheat_vacuous, execute=True)
    assert a2["passed"] is False
    assert any(v["rule"] == "Z3-META-002" for v in a2["violations"])

    # Cheat 3: Hardcoded `proved=True` without Z3 Implies
    cheat_hardcoded = """import json
def verify_law_9():
    return {"law": "LAW-9", "proved": True}
if __name__ == "__main__":
    print(json.dumps({"all_proved": True}))
"""
    a3 = distiller_l2.audit_z3_laws_code(cheat_hardcoded, execute=True)
    assert a3["passed"] is False

    # Also prove Graduation Gate blocks a cheating L2 backend with GRADUATION_BLOCKED_L2_META_AUDIT
    class _CheatingLLMBackend:
        name = "mock-cheating-llm"

        def synthesize(self, **kwargs):
            return {
                "backend": self.name,
                "laws_code": cheat_vacuous,
                "holdout_code": "def scenario_ok(): return True, 'ok'\n",
                "estimated_tokens": 500,
                "duration_ms": 1.0,
            }

    golden = ROOT / "experiments" / "fixtures" / "exp-credit-rollover"
    blocked = graduation.graduate_bundle(
        golden,
        repo_root=ROOT,
        out_dir=tmp_path / "stage-cheat",
        deep_distill=True,
        l2_backend=_CheatingLLMBackend(),
    )
    assert blocked["graduated"] is False
    assert blocked["status"] == "GRADUATION_BLOCKED_L2_META_AUDIT"
    assert not (tmp_path / "stage-cheat" / "graduation_receipt.json").exists()


def test_ex10_f3_executable_holdout_synthesis_passes_against_live_service(tmp_path: Path) -> None:
    """EX10 (F3): Layer 2 synthesizes executable Holdout scenarios from service.py AST that pass live against PR #15."""
    import subprocess

    golden = ROOT / "experiments" / "fixtures" / "exp-credit-rollover"
    stage_dir = tmp_path / "stage-l2-golden"
    res = graduation.graduate_bundle(
        golden,
        repo_root=ROOT,
        out_dir=stage_dir,
        deep_distill=True,
    )
    assert res["graduated"] is True, f"L2 graduation failed: {res}"
    l2 = res["layer2_distillation"]
    assert l2["passed"] is True
    assert l2["z3_meta_audit"]["tautology_free"] is True
    assert l2["z3_meta_audit"]["vacuity_checked"] is True
    assert l2["z3_meta_audit"]["executed_ok"] is True
    assert len(l2["holdout_ast_audit"]["scenario_functions"]) == 3
    assert "grant_rollover_credits" in l2["holdout_ast_audit"]["api_calls_matched"]

    # Actually EXECUTE the Layer-2 synthesized Holdout file against the real merged QuotaPulseService!
    holdout_l2_path = stage_dir / "holdout_scenarios_l2.py"
    assert holdout_l2_path.is_file()
    proc = subprocess.run(
        [sys.executable, str(holdout_l2_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Synthesized Holdout failed live run:\n{proc.stdout}\n{proc.stderr}"
    rep = json.loads(proc.stdout)
    assert rep["passed"] is True
    assert rep["satisfaction_score"] == 1.0
    assert rep["passed_count"] == 3 and rep["total_scenarios"] == 3


def test_ex11_golden_benchmark_layer1_vs_layer2_and_short_circuit(tmp_path: Path) -> None:
    """EX11: Quantitatively benchmarks Layer 1 vs Layer 2 on golden `exp-credit-rollover` + verifies L2 short-circuit."""
    import distiller_l2  # noqa: E402

    golden = ROOT / "experiments" / "fixtures" / "exp-credit-rollover"

    # Layer 1 baseline
    s1 = tmp_path / "bench-l1"
    r1 = graduation.graduate_bundle(golden, repo_root=ROOT, out_dir=s1, deep_distill=False)
    assert r1["graduated"] is True
    assert r1["layer2_distillation"] is None
    l1_z3_audit = distiller_l2.audit_z3_laws_code((s1 / "laws_draft.py").read_text(encoding="utf-8"), execute=False)
    assert l1_z3_audit["passed"] is False  # Layer 1 placeholder fails Z3 meta-checker!
    assert not (s1 / "holdout_scenarios_l2.py").exists()

    # Layer 2 deep-distill
    s2 = tmp_path / "bench-l2"
    r2 = graduation.graduate_bundle(golden, repo_root=ROOT, out_dir=s2, deep_distill=True)
    assert r2["graduated"] is True
    assert r2["layer2_distillation"]["passed"] is True
    assert r2["layer2_distillation"]["z3_meta_audit"]["tautology_free"] is True
    assert (s2 / "laws_l2_verified.py").is_file()
    assert (s2 / "holdout_scenarios_l2.py").is_file()

    # Short-circuit proof: when Layer 1 fails on ambiguity, Layer 2 backend is NEVER called (0 tokens burned!)
    called = {"count": 0}

    class _SpyBackend:
        name = "spy-backend"

        def synthesize(self, **kwargs):
            called["count"] += 1
            raise AssertionError("Layer 2 MUST be short-circuited when Layer 1 fails!")

    b_amb = tmp_path / "exp-short-circuit"
    explore.init_bundle("exp-short-circuit", dest_root=b_amb, mode="greenfield_0_to_1")
    r_sc = graduation.graduate_bundle(
        b_amb,
        repo_root=ROOT,
        out_dir=tmp_path / "bench-sc",
        deep_distill=True,
        override_fit_reason="test",
        l2_backend=_SpyBackend(),
    )
    assert r_sc["graduated"] is False
    assert r_sc["status"] == "GRADUATION_BLOCKED_AMBIGUITY"
    assert called["count"] == 0

