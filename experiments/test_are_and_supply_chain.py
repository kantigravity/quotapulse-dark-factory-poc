"""ARE Governance, Supply-Chain Pinning, Unverified Scope & Formal Assumptions Suite (ARE1-ARE5).

Verifies PR A (High-Priority 1-4 from 2026/2027 Practice Guide synthesis):
  - ARE1: GitHub Actions in `.github/workflows/*.yml` are strictly pinned to 40-char commit SHAs
          and `requirements-harness.txt` uses exact `==` pins.
  - ARE2: `harness-self-test.yml` runs Able-to-Fail E1-E6 plus all capability suites (including EX/CP/UX/ARE).
  - ARE3: `render_decision_brief()` always renders `Unverified Scope` (including non-Python changed files)
          and `Environment Assumptions` (Formal Methods Theater guard).
  - ARE4: `day2.evaluate_are_governance()` enforces L0 immediate demotion, 2-week consecutive error-budget
          breach demotion, 4-week clean promotion candidate, and HOLD within budget.
  - ARE5: `explore init` `hypothesis.md` includes Concrete Example Scenarios (5) & Illegal State Elimination.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import day2  # noqa: E402
import explore  # noqa: E402
import factory_runner  # noqa: E402

SHA40_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}(?:\s+#.*)?$")


def test_are1_ci_actions_pinned_to_40char_sha_and_deps_exact_pinned() -> None:
    """ARE1: Every `uses:` in .github/workflows/*.yml is pinned to a 40-char full commit SHA; deps use ==."""
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert len(workflows) >= 2
    uses_found = 0
    for wf in workflows:
        for lineno, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), start=1):
            m = re.match(r"^\s*-?\s*uses:\s*(.+?)\s*$", line)
            if m:
                uses_found += 1
                ref = m.group(1)
                assert SHA40_RE.match(ref), f"{wf.name}:L{lineno} mutable action ref not 40-char SHA pinned: {ref}"
    assert uses_found >= 6

    reqs = [
        line.strip()
        for line in (ROOT / "requirements-harness.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(reqs) >= 4
    for req in reqs:
        assert "==" in req and ">=" not in req, f"Unpinned harness dependency: {req}"


def test_are2_harness_self_test_covers_all_capability_suites() -> None:
    """ARE2: Weekly able-to-fail workflow covers E1-E6 plus EX, Risk/CI, CP, UX, and ARE suites."""
    text = (ROOT / ".github" / "workflows" / "harness-self-test.yml").read_text(encoding="utf-8")
    for expected in [
        "experiments/run_experiments.py --out",
        "experiments/test_blueprint_and_reviewers.py",
        "experiments/test_sandbox_and_day2.py",
        "experiments/test_merge_queue.py",
        "experiments/test_semantic_review_boundary.py",
        "experiments/test_explore_and_graduation.py",
        "experiments/test_risk_gate_and_automerge.py",
        "experiments/test_cross_project_expansion.py",
        "experiments/test_ux_wave1_wave2.py",
        "experiments/test_are_and_supply_chain.py",
    ]:
        assert expected in text, f"Missing suite in harness-self-test.yml: {expected}"


def test_are3_decision_brief_surfaces_unverified_scope_and_env_assumptions() -> None:
    """ARE3: Decision Brief explicitly discloses Unverified Scope (IDOR/CSRF/SSRF, non-Python files) & Z3 Environment Assumptions."""
    data = {
        "decision": "AWAITING_HUMAN_STOP_GATE",
        "actor": "agent",
        "changed_paths": ["factory/cli.py", ".github/workflows/dark-factory-harness.yml"],
        "all_harness_green": True,
        "total_duration_ms": 120.0,
        "receipt_sha256": "b" * 64,
        "risk_assessment": {
            "risk_tier": "L2",
            "human_stop_gate_required": True,
            "agent_write_blocked": False,
            "reasons": ["HIGH_RISK_DOMAIN: factory/cli.py requires Human Stop Gate (L2)"],
        },
        "stages": {
            "boundary": {"passed": True, "violations": []},
            "arch": {"passed": True, "checked_files": ["app/core/ledger.py"], "warnings": [], "violations": []},
            "formal": {"passed": True, "meta_violations": [], "result": {"proofs": [{"law": "LAW-1", "proved": True}]}},
            "pbt": {"passed": True, "duration_ms": 10.0},
            "holdout": {"passed": True, "result": {"satisfaction_score": 1.0, "passed_count": 12, "total_scenarios": 12, "scenarios": []}},
        },
    }
    brief = factory_runner.render_decision_brief(data)
    assert "Unverified Scope" in brief
    assert "IDOR / CSRF / SSRF" in brief
    assert ".github/workflows/dark-factory-harness.yml" in brief
    assert "Environment Assumptions" in brief
    assert "単一 SQLite" in brief


def test_are4_error_budget_demotion_and_promotion_triggers(tmp_path: Path) -> None:
    """ARE4: ARE evaluator triggers immediate demotion on L0 incident or 2 consecutive breach weeks, and promotion after 4 clean weeks."""
    # 1. Single L0 post-merge incident -> DEMOTE_AUTOMATION_IMMEDIATELY
    res_l0 = day2.evaluate_are_governance(
        [
            {"week": "2027-W01", "risk_tier": "L0", "post_merge_incident": True},
            {"week": "2027-W01", "risk_tier": "L1", "reverted": False},
        ]
    )
    assert res_l0["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"
    assert res_l0["l0_post_merge_incidents"] == 1

    # 2. Two consecutive weeks exceeding 5% revert rate -> DEMOTE_AUTOMATION_IMMEDIATELY
    res_2wk = day2.evaluate_are_governance(
        [
            {"week": "2027-W01", "risk_tier": "L1", "reverted": True},
            {"week": "2027-W01", "risk_tier": "L1", "reverted": False},
            {"week": "2027-W02", "risk_tier": "L1", "reverted": True},
            {"week": "2027-W02", "risk_tier": "L1", "reverted": False},
        ]
    )
    assert res_2wk["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"
    assert res_2wk["consecutive_breach_weeks"] == 2

    # 3. Four consecutive clean weeks -> PROMOTE_CANDIDATE
    clean_entries = [
        {"week": f"2027-W0{w}", "risk_tier": "L1", "reverted": False, "post_merge_incident": False}
        for w in range(1, 5)
    ]
    res_4wk = day2.evaluate_are_governance(clean_entries)
    assert res_4wk["action"] == "PROMOTE_CANDIDATE"
    assert res_4wk["consecutive_clean_weeks"] == 4

    # 4. Doctor integrates ARE check cleanly
    doc = subprocess.run(["./factory-ctl", "doctor", "--json"], cwd=str(ROOT), capture_output=True, text=True, check=True)
    checks = json.loads(doc.stdout)["checks"]
    are_check = next(c for c in checks if "ARE Error Budget" in c["check"])
    assert are_check["ok"] is True


def test_are5_explore_hypothesis_includes_5_scenarios_and_type_modeling(tmp_path: Path) -> None:
    """ARE5: Exploration bundle hypothesis.md requires 5 concrete example scenarios & illegal-state type elimination."""
    exp_dir = tmp_path / "exp-model"
    explore.init_bundle("exp-model", dest_root=exp_dir, mode="feature_1_to_10", title="Model Check")
    hyp = (exp_dir / "hypothesis.md").read_text(encoding="utf-8")
    assert "Concrete Example Scenarios" in hyp
    assert "5 件の具体例シナリオ" in hyp
    assert "Illegal State Elimination" in hyp


def test_are6_minimal_agents_md_and_reviewer_nit_cap(tmp_path: Path) -> None:
    """ARE6: AGENTS.md stays minimal (<= 50 lines) & copied to standalone projects; reviewers cap WARN/nit at 5 while preserving all BLOCKs."""
    import project_generator  # noqa: E402
    import reviewers  # noqa: E402

    agents_md = ROOT / "AGENTS.md"
    assert agents_md.is_file()
    lines = agents_md.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 50, f"AGENTS.md bloated ({len(lines)} lines > 50)"
    text = "\n".join(lines)
    assert "Inverted Pyramid" in text
    assert "Able to Fail" in text
    assert "Unverified" in text

    # Copied into standalone projects
    dest = tmp_path / "standalone-agents"
    project_generator.generate_custom_project(dest=dest, app_name="SlimApp", owner="testowner")
    assert (dest / "AGENTS.md").is_file()
    assert (dest / "factory" / "templates" / "agent-deny-policy.json.example").is_file()

    # Nit cap test: stub specialist emitting 1 BLOCK + 8 WARN -> 1 BLOCK + 5 WARN kept, 3 suppressed
    def _noisy_reviewer(_changed):
        findings = [
            reviewers.ReviewFinding("BLOCK", "app/x.py", 1, "B1", "real blocker", "fix"),
            *[reviewers.ReviewFinding("WARN", "app/x.py", i + 2, f"W{i}", f"nit {i}", "opt") for i in range(8)],
        ]
        return reviewers.SpecialistVerdict("noisy_test", "BLOCK", 1.0, 10, None, findings, "noisy")

    reviewers.SPECIALIST_REGISTRY["noisy_test"] = _noisy_reviewer
    try:
        res = reviewers.run_parallel_specialist_reviews(specialists=["noisy_test"], max_nits=5)
        kept = res["verdicts"][0]["findings"]
        assert sum(1 for f in kept if f["severity"] == "BLOCK") == 1
        assert sum(1 for f in kept if f["severity"] == "WARN") == 5
        assert res["suppressed_nit_count"] == 3
    finally:
        reviewers.SPECIALIST_REGISTRY.pop("noisy_test", None)


def test_are7_sandbox_strips_dotenv_and_aws_secrets_and_deny_policy_blocks_admin(tmp_path: Path) -> None:
    """ARE7: Sandbox snapshot physically strips .env*, .aws/, and private keys; deny policy regex blocks AWS *-admin & SSO escalation."""
    import sandbox  # noqa: E402

    fake_repo = tmp_path / "repo"
    (fake_repo / "app" / "core").mkdir(parents=True)
    (fake_repo / "app" / "core" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (fake_repo / "factory" / "policies").mkdir(parents=True)
    (fake_repo / "factory" / "policies" / "boundary-policy.json").write_text(
        (ROOT / "factory" / "policies" / "boundary-policy.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (fake_repo / ".env.local").write_text("SECRET=456\n", encoding="utf-8")
    (fake_repo / ".env.example").write_text("SECRET=placeholder\n", encoding="utf-8")
    (fake_repo / "private.pem").write_text("-----BEGIN KEY-----\n", encoding="utf-8")
    (fake_repo / ".aws").mkdir()
    (fake_repo / ".aws" / "credentials").write_text("[prod-admin]\n", encoding="utf-8")

    snap = tmp_path / "snap"
    snap.mkdir()
    policy = sandbox.load_policy(fake_repo)
    info = sandbox._copy_stripped_snapshot(fake_repo, snap, policy)
    assert not (snap / ".env").exists()
    assert not (snap / ".env.local").exists()
    assert not (snap / "private.pem").exists()
    assert not (snap / ".aws").exists()
    assert (snap / ".env.example").is_file()
    assert ".env" in info["stripped_paths"]
    assert ".aws/" in info["stripped_paths"]

    # Validate agent-deny-policy.json.example blocks dummy *-admin and aws sso get-role-credentials
    deny_cfg = json.loads(
        (ROOT / "factory" / "templates" / "agent-deny-policy.json.example").read_text(encoding="utf-8")
    )
    patterns = [re.compile(p) for p in deny_cfg["preToolUseGuardRegex"]]
    for dangerous_cmd in [
        "aws sts get-caller-identity --profile dummy-admin",
        "AWS_PROFILE=prod-admin aws s3 ls",
        "aws sso get-role-credentials --role-name Admin",
        "git commit --no-verify -m bypass",
    ]:
        assert any(pat.search(dangerous_cmd) for pat in patterns), f"Deny regex missed: {dangerous_cmd}"


def test_are8_minimal_ontology_metadata_and_deprecated_term_lint(tmp_path: Path) -> None:
    """ARE8: ubiquitous-language.md carries Owner/Source/Status/Valid Period and spec_linter flags deprecated terms."""
    import spec_linter  # noqa: E402

    terms = spec_linter.load_ontology_terms(ROOT)
    assert len(terms) >= 14
    active = [t for t in terms if t["status"] == "active"]
    deprecated = [t for t in terms if t["status"] == "deprecated"]
    aliases = [t for t in terms if t["status"] == "alias"]
    assert len(active) >= 10
    assert any(t["term"] == "未確定予約" for t in aliases)
    assert {t["term"] for t in deprecated} >= {"無料枠超過", "無制限繰越"}
    assert all(t["owner"] and t["source"] and t["valid_period"] for t in terms)

    # Real QuotaPulse spec stays 100/100 with zero deprecated-term warnings
    real_lint = spec_linter.lint_spec(ROOT / "specs" / "quota-pulse-spec.md")
    assert real_lint["readiness_score"] == 100
    assert not any(w["code"] == "DEPRECATED_ONTOLOGY_TERM" for w in real_lint["warnings"])

    # Draft spec using deprecated terms triggers DEPRECATED_ONTOLOGY_TERM warnings
    bad_spec = tmp_path / "draft-spec.md"
    bad_spec.write_text(
        """# NLSpec Draft
## 1. 機能要件（Functional Specification）
- 無料枠超過 と 無制限繰越 を扱うテスト仕様。`idempotency_key` 必須、エラーは Error 送出、既存APIとのクロスAPI整合性を保つ。
## 2. Formal Laws
- LAW-1: balance >= 0
""",
        encoding="utf-8",
    )
    res = spec_linter.lint_spec(bad_spec)
    dep_codes = [w for w in res["warnings"] if w["code"] == "DEPRECATED_ONTOLOGY_TERM"]
    assert len(dep_codes) == 2
    assert {w["term"] for w in dep_codes} == {"無料枠超過", "無制限繰越"}

