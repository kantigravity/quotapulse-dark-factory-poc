"""Regression & Governance Tests for Level 4.5 Auto-Merge & L2 Factory Guard.

Verifies the 3 fixes preventing L0/L1 approval friction and factory-harness classification gaps:
  1. `classify_paths()` enforces L2 Human Stop Gate on `factory/`, `mcp-server/`, `.github/`, `specs/adr/`,
     while keeping `docs/`, `app/tests/` (L0) and `app/shell/` (L1) auto-merge eligible.
  2. `.github/CODEOWNERS` covers every L2/L3 directory so `required_approving_review_count=0` +
     `require_code_owner_reviews=True` enforces human review strictly on L2/L3 and 0 reviews on L0/L1.
  3. `setup-github --dry-run` emits Level 4.5 protection (`required_approving_review_count: 0`,
     `require_code_owner_reviews: true`).
  4. `.github/workflows/dark-factory-harness.yml` wires Job 2 (`dark-auto-merge`) strictly behind
     `needs: harness`, same-repo check, `!draft`, `auto_merge_eligible == 'true'`, and head SHA pinning.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))
sys.path.insert(0, str(ROOT / "factory"))

import factory_mcp_server  # noqa: E402


def test_risk_classification_blocks_factory_and_mcp_from_l0_automerge() -> None:
    # True L0 (docs, tests) -> auto-merge eligible
    r_l0 = factory_mcp_server.classify_paths(["README.md", "docs/reproducibility-guide.md", "app/tests/test_core.py"])
    assert r_l0["risk_tier"] == "L0"
    assert r_l0["human_stop_gate_required"] is False
    assert r_l0["agent_write_blocked"] is False

    # True L1 (imperative shell) -> auto-merge eligible
    r_l1 = factory_mcp_server.classify_paths(["app/shell/service.py"])
    assert r_l1["risk_tier"] == "L1"
    assert r_l1["human_stop_gate_required"] is False
    assert r_l1["agent_write_blocked"] is False

    # L2 (core domain, specs, factory harness, MCP server, GitHub workflows) -> MUST trigger Human Stop Gate
    for path in [
        "app/core/rollover.py",
        "specs/quota-pulse-spec.md",
        "specs/adr/003-exploration-lane-and-graduation-gate.md",
        "factory/spec_linter.py",
        "factory/graduation.py",
        "mcp-server/factory_mcp_server.py",
        ".github/workflows/dark-factory-harness.yml",
    ]:
        r = factory_mcp_server.classify_paths([path])
        assert r["risk_tier"] == "L2", f"Expected L2 for {path}, got {r}"
        assert r["human_stop_gate_required"] is True
        assert r["agent_write_blocked"] is False

    # L3 (agent-immutable boundaries) -> MUST block agent writes
    for path in [
        "holdout/scenarios.py",
        "specs/laws/credit_ledger_laws.py",
        "factory/policies/boundary-policy.json",
        "factory/hooks/pre-commit-gate.sh",
    ]:
        r = factory_mcp_server.classify_paths([path])
        assert r["risk_tier"] == "L3", f"Expected L3 for {path}, got {r}"
        assert r["agent_write_blocked"] is True
        assert r["human_stop_gate_required"] is True


def test_codeowners_and_setup_github_enforce_level45_split() -> None:
    co_text = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    for required_prefix in [
        "/holdout/",
        "/specs/laws/",
        "/factory/policies/",
        "/factory/hooks/",
        "/.github/",
        "/app/core/",
        "/specs/quota-pulse-spec.md",
        "/specs/adr/",
        "/factory/",
        "/mcp-server/",
    ]:
        assert required_prefix in co_text, f"Missing CODEOWNERS entry for {required_prefix}"

    # Verify setup-github --dry-run sets required_approving_review_count=0 + require_code_owner_reviews=True
    proc = subprocess.run(
        [str(ROOT / "factory-ctl"), "setup-github", "--owner", "kantigravity", "--repo", "quotapulse-dark-factory-poc", "--dry-run"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    json_start = proc.stdout.find("{")
    payload, _ = json.JSONDecoder().raw_decode(proc.stdout[json_start:])
    reviews = payload["required_pull_request_reviews"]
    assert reviews["required_approving_review_count"] == 0
    assert reviews["require_code_owner_reviews"] is True


def test_ci_workflow_two_job_dark_automerge_guards() -> None:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "dark-factory-harness.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert "harness" in jobs and "dark-auto-merge" in jobs
    am = jobs["dark-auto-merge"]
    assert am["needs"] == "harness"
    cond = str(am["if"])
    assert "auto_merge_eligible == 'true'" in cond
    assert "!github.event.pull_request.draft" in cond
    assert "head.repo.full_name == github.repository" in cond
    assert am["permissions"]["contents"] == "write"
    script_text = am["steps"][0]["with"]["script"]
    assert "sha: headSha" in script_text
    assert 'merge_method: "squash"' in script_text


def test_decision_brief_questions_are_context_aware() -> None:
    """Decision Brief must tailor the 3 human questions to change category (no billing boilerplate on factory PRs)."""
    sys.path.insert(0, str(ROOT / "factory" / "runner"))
    import factory_runner  # noqa: E402

    def _fake_data(paths, risk_tier, actor="agent"):
        return {
            "decision": "OPERATOR_L3_AWAITING_REVIEW" if risk_tier == "L3" else "AWAITING_HUMAN_STOP_GATE",
            "actor": actor,
            "changed_paths": paths,
            "all_harness_green": True,
            "total_duration_ms": 100.0,
            "receipt_sha256": "0" * 64,
            "risk_assessment": {
                "risk_tier": risk_tier,
                "human_stop_gate_required": True,
                "agent_write_blocked": risk_tier == "L3",
                "reasons": [f"TEST: {p}" for p in paths],
            },
            "stages": {
                "boundary": {"passed": True, "violations": []},
                "arch": {"passed": True, "checked_files": [], "warnings": [], "violations": []},
                "formal": {"passed": True, "duration_ms": 10.0, "result": {"proofs": []}},
                "pbt": {"passed": True, "duration_ms": 10.0},
                "holdout": {"passed": True, "result": {"satisfaction_score": 1.0, "passed_count": 12, "total_scenarios": 12, "scenarios": []}},
            },
        }

    # 1. Governance / Factory / CI PR -> strictly human-only governance/ROI questions (NO billing, NO mechanical checks)
    gov_brief = factory_runner.render_decision_brief(
        _fake_data(["factory/cli.py", ".github/workflows/dark-factory-harness.yml", "mcp-server/factory_mcp_server.py"], "L2")
    )
    assert "課金丸め規則" not in gov_brief
    assert "返金方針" not in gov_brief
    assert "横展開整合性" not in gov_brief
    assert "統治方針とリスク許容度" in gov_brief
    assert "人的迂回リスク" in gov_brief
    assert "複雑性と横展開 ROI" in gov_brief

    # 2. Operator L3 Sealed Harness PR -> strictly human-only reality/tradeoff questions (NO 2-stage mix or manifest nagging!)
    l3_brief = factory_runner.render_decision_brief(
        _fake_data(["holdout/scenarios.py", "specs/laws/credit_ledger_laws.py", "holdout/manifest.sha256"], "L3", actor="operator")
    )
    assert "課金丸め規則" not in l3_brief
    assert "2段階パイプライン分離" not in l3_brief
    assert "現実リスクの代表性" in l3_brief
    assert "境界変更の運用上の正当性" in l3_brief
    assert "抜け道・過剰制約の設計バランス" in l3_brief
    # And the mechanically verified table explicitly states both L3<->app/ separation & Z3 meta-audit
    assert "L3↔`app/` 2段階分離遵守" in l3_brief
    assert "Z3恒真/空虚メタ監査" in l3_brief

    # 3. Domain Core / NLSpec PR -> human-only contract/UX/backward-compat questions
    dom_brief = factory_runner.render_decision_brief(
        _fake_data(["app/core/rollover.py", "specs/quota-pulse-spec.md"], "L2")
    )
    assert "顧客契約・法務との合致" in dom_brief
    assert "既存機能との業務フロー違和感" in dom_brief
    assert "外部契約と後方互換性" in dom_brief

    # 4. Mixed Domain + Factory PR -> Combined human-only review questions
    mix_brief = factory_runner.render_decision_brief(
        _fake_data(["app/core/rollover.py", "factory/cli.py"], "L2")
    )
    assert "複合変更" in mix_brief
    assert "原則の特例化チェック" in mix_brief
    assert "同時マージの合理的理由" in mix_brief


def test_operator_l3_app_mix_and_z3_formal_meta_audit_mechanically_enforced() -> None:
    """Mechanically enforce 2-stage L3<->app/ pipeline separation and Z3 tautology/vacuity meta-audit."""
    sys.path.insert(0, str(ROOT / "factory" / "runner"))
    import factory_runner  # noqa: E402

    # 1. Mixing L3 holdout/laws + app/ MUST fail boundary stage even in operator mode!
    ok_mix, detail_mix = factory_runner.stage_boundary(
        changed_paths=["holdout/scenarios.py", "app/core/ledger.py"],
        actor="operator",
    )
    assert ok_mix is False
    assert any("OPERATOR_L3_APP_MIX_VIOLATION" in v for v in detail_mix["violations"])

    # Pure L3 operator PR (no app/) MUST still pass boundary stage
    ok_pure_l3, detail_pure = factory_runner.stage_boundary(
        changed_paths=["holdout/scenarios.py", "specs/laws/credit_ledger_laws.py"],
        actor="operator",
    )
    assert ok_pure_l3 is True, detail_pure

    # 2. Z3 formal meta-audit passes on real credit_ledger_laws.py and catches cheats
    real_code = (ROOT / "specs" / "laws" / "credit_ledger_laws.py").read_text(encoding="utf-8")
    assert factory_runner.audit_formal_script_integrity(real_code) == []

    cheat_trivial = "from z3 import Int, Solver, unsat\ns = Solver()\nx = Int('x')\ns.add(x >= 0, x < 0)\nassert s.check() == unsat\n"
    assert any("Z3_META_TRIVIAL_CONTRADICTION" in v for v in factory_runner.audit_formal_script_integrity(cheat_trivial))

    cheat_vacuous = "from z3 import Implies, Int, Solver, unsat\ns = Solver()\nImplies(False, Int('x') > 0)\n"
    assert any("Z3_META_VACUOUS" in v for v in factory_runner.audit_formal_script_integrity(cheat_vacuous))

    cheat_tautology = "from z3 import Implies, Int, Solver, unsat\ns = Solver()\nImplies(Int('x') > 0, True)\n"
    assert any("Z3_META_TAUTOLOGY" in v for v in factory_runner.audit_formal_script_integrity(cheat_tautology))

    cheat_placeholder = "# TODO(Operator-L3): fill in\nfrom z3 import Solver, unsat\ns = Solver()\n"
    assert any("Z3_META_PLACEHOLDER" in v for v in factory_runner.audit_formal_script_integrity(cheat_placeholder))


