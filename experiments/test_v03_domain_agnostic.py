"""Factory-ctl v0.3 Domain-Agnostic & Cross-Project Verification Suite (F-G1..F-G6).

Verifies all improvements distilled from the Ashen Crown Tactics empirical validation:
  - F-G1a: Custom non-QuotaPulse service (`TacticsEngineService`) passes 1->10 `graduate --deep-distill`
           and `operator-promote --apply` end-to-end with domain-grounded Z3 & executable Holdout.
  - F-G1b: `Z3-META-005` blocks Domain-Mismatched Formal Methods Theater (billing Z3 vars in non-billing domain).
  - F-G2 : `domainProfile: game-simulation / generic` avoids spurious billing/idempotency blockers.
  - F-G3 : `new-project --from-explore` generates a Minimal Ontology Markdown table parsed by `load_ontology_terms`.
  - F-G4 : `graduate --mark-graduated` updates `explore.yaml` status so `explore prune --apply` works with zero edits.
  - F-G5 : `graduate` deduplicates repeated TODO/ambiguity blockers (1 per unresolved line, not 3x).
  - F-G6 : `project.extraArtifactGates` integrates non-Python artifact JSON reports into Stage 5.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / "bin" / "python3"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable

sys.path.insert(0, str(ROOT / "factory"))
import distiller_l2  # noqa: E402
import explore  # noqa: E402
import graduation  # noqa: E402
import project_generator  # noqa: E402
import spec_linter  # noqa: E402


def _setup_standalone_repo(dest: Path) -> None:
    if (ROOT / ".venv").exists() and not (dest / ".venv").exists():
        os.symlink(ROOT / ".venv", dest / ".venv")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(dest), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "v03@example.com"], cwd=str(dest), check=True)
    subprocess.run(["git", "config", "user.name", "V03Tester"], cwd=str(dest), check=True)
    subprocess.run(["git", "add", "."], cwd=str(dest), check=True)
    subprocess.run(["git", "commit", "-m", "init", "--quiet"], cwd=str(dest), check=True)
    hook_dst = dest / ".git" / "hooks" / "pre-commit"
    hook_dst.write_text((dest / "factory" / "hooks" / "pre-commit-gate.sh").read_text(encoding="utf-8"), encoding="utf-8")
    hook_dst.chmod(0o755)


def test_v03_fg2_and_fg3_game_profile_greenfield_and_ontology_table(tmp_path: Path) -> None:
    """F-G2 + F-G3: Non-billing game-simulation 0->1 needs zero billing/idempotency hacks and emits table ontology."""
    exp_dir = tmp_path / "exp-tactics"
    explore.init_bundle(
        "exp-tactics",
        dest_root=exp_dir,
        mode="greenfield_0_to_1",
        title="Grid Tactics",
        domain_profile="game-simulation",
    )
    (exp_dir / "explore.yaml").write_text(
        """apiVersion: openfactory.dev/v0.2-explore
kind: ExplorationBundle
metadata:
  id: exp-tactics
  title: Grid Tactics
  mode: greenfield_0_to_1
  created_at: '2027-01-01'
  ttl_days: 14
  status: active
  owner: tester
  domain_profile: game-simulation
factoryFit:
  expected_monthly_dark_prs: 32
  expected_service_count: 2
  monthly_incident_avoidance_usd: 400
  has_critical_invariants: true
  kill_criteria_triggered: false
""",
        encoding="utf-8",
    )
    # Intentionally contains ZERO billing keywords, ZERO floor/UTC declarations, ZERO idempotency_key!
    (exp_dir / "findings.md").write_text(
        """# Findings Log: Grid Tactics (`exp-tactics`)

## Functional Summary
- 等角グリッド上のユニット移動と高低差射程計算を提供する。
- 不正な移動は `InvalidMoveError` で拒否する。

## Decisions
- 高低差は `0.25m` 刻みの整数ステップに固定し、背面攻撃を正面より優遇する。

## Ubiquitous Language
- `ElevationStep` (`height`): 0.25m 刻みの整数高度レベル。
- `Facing` (`Facing`): ユニットの向き（N/E/S/W）。

## Cross-API & Invariants
- **LAW-1 (Elevation Bounds)**: 高度レベルは `0 <= height <= 10` の有界範囲を維持する。
- **Cross-API Rule**: 全コマンドは `app/core/domain.py` を単一ソースとして経由する。

## Failure Cases (Holdout Seeds)
- `S1_height_bounds`: 高度範囲外の移動が `InvalidMoveError` で拒否されること。
""",
        encoding="utf-8",
    )

    dest = tmp_path / "grid-tactics-repo"
    info = project_generator.generate_custom_project(
        dest=dest,
        app_name="Grid Tactics",
        owner="tester",
        from_explore=exp_dir,
    )
    assert info["domain_profile"] == "game-simulation"

    # F-G2: Generated NLSpec has NO spurious `課金` heading and passes lint-spec 100/100
    spec_text = (dest / "specs" / "app-spec.md").read_text(encoding="utf-8")
    assert "課金" not in spec_text
    lint_res = spec_linter.lint_spec(dest / "specs" / "app-spec.md")
    assert lint_res["domain_profile"] == "game-simulation"
    assert lint_res["readiness_score"] == 100
    assert lint_res["ready_for_autonomous_run"] is True

    # F-G3: Minimal Ontology table is immediately parsed by spec_linter.load_ontology_terms()
    terms = spec_linter.load_ontology_terms(dest)
    term_names = {t["term"] for t in terms}
    assert {"ElevationStep", "Facing"}.issubset(term_names)


def test_v03_fg1_and_fg4_custom_service_deep_distill_promote_and_prune(tmp_path: Path) -> None:
    """F-G1a + F-G4: Custom TacticsEngineService passes 1->10 deep-distill, operator-promote, and prune cleanly."""
    dest = tmp_path / "tactics-app"
    project_generator.generate_custom_project(
        dest=dest,
        app_name="Tactics App",
        owner="tester",
        domain_profile="game-simulation",
    )
    # Replace StarterService with a custom non-QuotaPulse service + DTU
    (dest / "dtu" / "twins.py").write_text(
        """from dataclasses import dataclass, field
from typing import List


@dataclass
class BattleTelemetryTwin:
    events: List[str] = field(default_factory=list)
""",
        encoding="utf-8",
    )
    (dest / "app" / "shell" / "service.py").write_text(
        """from __future__ import annotations
from typing import Any, Dict, Optional


class TacticsEngineService:
    def __init__(self, telemetry: Optional[Any] = None) -> None:
        self._battles: Dict[str, Dict[str, Any]] = {}
        self.telemetry = telemetry

    def create_battle(self, battle_id: str) -> Dict[str, Any]:
        st = {"battle_id": battle_id, "turn": 1, "weather": "clear"}
        self._battles[battle_id] = st
        return st

    def get_battle(self, battle_id: str) -> Dict[str, Any]:
        return self._battles[battle_id]
""",
        encoding="utf-8",
    )
    # Keep holdout/scenarios.py compatible with TacticsEngineService & re-seal
    (dest / "holdout" / "scenarios.py").write_text(
        """import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.shell.service import TacticsEngineService

def main():
    svc = TacticsEngineService()
    st = svc.create_battle("b1")
    ok = svc.get_battle("b1") == st
    print(json.dumps({"passed": ok, "satisfaction_score": 1.0 if ok else 0.0, "threshold": 0.95, "passed_count": 1 if ok else 0, "total_scenarios": 1, "scenarios": [{"scenario": "S1", "passed": ok, "detail": "ok"}]}))
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )
    _setup_standalone_repo(dest)
    subprocess.run(["./factory-ctl", "seal"], cwd=str(dest), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "add", "holdout/manifest.sha256"], cwd=str(dest), check=True)
    env_op = {**os.environ, "FACTORY_ACTOR": "operator"}
    subprocess.run(["git", "commit", "-m", "seal", "--quiet"], cwd=str(dest), env=env_op, check=True)

    # 1->10 Exploration for weather bounds
    subprocess.run(
        ["./factory-ctl", "explore", "init", "exp-weather", "--mode", "feature", "--domain-profile", "game-simulation"],
        cwd=str(dest),
        check=True,
        stdout=subprocess.DEVNULL,
    )
    (dest / "explore" / "exp-weather" / "explore.yaml").write_text(
        """apiVersion: openfactory.dev/v0.2-explore
kind: ExplorationBundle
metadata:
  id: exp-weather
  title: Tactical Weather
  mode: feature_1_to_10
  created_at: '2027-01-01'
  ttl_days: 14
  status: active
  owner: tester
  domain_profile: game-simulation
factoryFit:
  expected_monthly_dark_prs: 30
  expected_service_count: 2
  monthly_incident_avoidance_usd: 300
  has_critical_invariants: true
  kill_criteria_triggered: false
""",
        encoding="utf-8",
    )
    (dest / "explore" / "exp-weather" / "findings.md").write_text(
        """# Findings Log: Tactical Weather (`exp-weather`)

## Functional Summary
- 戦場天候（CLEAR/RAIN/GALE）による属性倍率を提供する。不正値は `InvalidActionError` で拒否する。

## Decisions
- 天候倍率は整数パーセントに固定する。

## Ubiquitous Language
- `WeatherType` (`WeatherType`): 戦場天候 Enum。

## Cross-API & Invariants
- **LAW-6 (Weather Multiplier Bounds)**: 天候係数は `50 <= elem_pct <= 150` の範囲に収まる。
- **Cross-API Rule**: 全天候計算は単一ソースを経由する。

## Failure Cases (Holdout Seeds)
- `S6_weather_bounds`: `TacticsEngineService` が天候状態を持つバトルを生成・取得できること。
""",
        encoding="utf-8",
    )

    grad_proc = subprocess.run(
        ["./factory-ctl", "graduate", "--from", "exp-weather", "--deep-distill", "--mark-graduated", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    grad_data = json.loads(grad_proc.stdout)
    assert grad_data["graduated"] is True
    assert grad_data["bundle_marked_graduated"] is True
    assert grad_data["layer2_distillation"]["z3_meta_audit"]["domain_grounded"] is True

    # Verify synthesized Z3 uses real domain var `elem_pct` (zero QuotaPulse billing vars!)
    stage_dir = Path(grad_data["staging_dir"])
    laws_src = (stage_dir / "laws_l2_verified.py").read_text(encoding="utf-8")
    assert 'Int("elem_pct")' in laws_src
    assert "overdraft" not in laws_src and "forfeit" not in laws_src

    # Verify synthesized Holdout imports TacticsEngineService and actually PASSES live!
    holdout_src = (stage_dir / "holdout_scenarios_l2.py").read_text(encoding="utf-8")
    assert "TacticsEngineService" in holdout_src
    assert "QuotaPulseService" not in holdout_src

    # End-to-end operator-promote --apply MUST succeed cleanly!
    prom_proc = subprocess.run(
        ["./factory-ctl", "operator-promote", "--from", "exp-weather", "--apply", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    prom_data = json.loads(prom_proc.stdout)
    assert prom_data["promoted"] is True and prom_data["applied"] is True

    # F-G4: Because --mark-graduated updated explore.yaml, prune archives with ZERO manual edits!
    prune_proc = subprocess.run(
        ["./factory-ctl", "explore", "prune", "--apply", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    prune_data = json.loads(prune_proc.stdout)
    assert len(prune_data["archived"]) == 1 and prune_data["archived"][0]["exp_id"] == "exp-weather"


def test_v03_fg1_z3_meta_005_blocks_domain_mismatch_theater() -> None:
    """F-G1b: Z3-META-005 rejects valid QuotaPulse billing Z3 code when domainProfile is game-simulation."""
    bogus_billing_z3 = '''import json, sys
from z3 import And, Implies, Int, Not, Solver, unsat

def verify_law_1():
    bal, granted, captured, overdraft, forfeit = Int("bal"), Int("granted"), Int("captured"), Int("overdraft"), Int("forfeit")
    pre = And(bal == granted - captured, overdraft >= 0, forfeit >= 0, bal - forfeit >= -overdraft)
    post = (bal - forfeit) == granted - (captured + forfeit)
    s = Solver()
    s.add(Not(Implies(pre, post)))
    return {"law": "LAW-1", "proved": s.check() == unsat}

if __name__ == "__main__":
    p = [verify_law_1()]
    print(json.dumps({"all_proved": all(x["proved"] for x in p), "proofs": p}))
'''
    audit = distiller_l2.audit_z3_laws_code(
        bogus_billing_z3,
        execute=False,
        domain_profile="game-simulation",
        law_descriptions=["Weather multiplier stays in 50 <= elem_pct <= 150"],
    )
    assert audit["passed"] is False
    assert audit["domain_grounded"] is False
    assert any(v["rule"] == "Z3-META-005" for v in audit["violations"])


def test_v03_fg5_deduplicates_unresolved_todo_blockers(tmp_path: Path) -> None:
    """F-G5: Unresolved TODO lines in findings.md are reported once per line, not triplicated."""
    exp_dir = tmp_path / "exp-dup"
    explore.init_bundle("exp-dup", dest_root=exp_dir, mode="greenfield_0_to_1", domain_profile="generic")
    (exp_dir / "explore.yaml").write_text(
        """apiVersion: openfactory.dev/v0.2-explore
kind: ExplorationBundle
metadata:
  id: exp-dup
  title: Dup Check
  mode: greenfield_0_to_1
  created_at: '2027-01-01'
  ttl_days: 14
  status: active
  owner: tester
  domain_profile: generic
factoryFit:
  expected_monthly_dark_prs: 30
  expected_service_count: 2
  monthly_incident_avoidance_usd: 200
  has_critical_invariants: true
  kill_criteria_triggered: false
""",
        encoding="utf-8",
    )
    res = graduation.graduate_bundle(exp_dir, repo_root=ROOT)
    assert res["status"] == "GRADUATION_BLOCKED_AMBIGUITY"
    todo_blockers = [b for b in res["blockers"] if "TODO" in b["message"]]
    # Template has exactly 2 TODO lines -> must emit exactly 2 blockers (not 6!)
    assert len(todo_blockers) == 2, f"Expected 2 deduplicated TODO blockers, got {len(todo_blockers)}: {todo_blockers}"


def test_v03_fg6_extra_artifact_gates_in_stage5(tmp_path: Path) -> None:
    """F-G6: `project.extraArtifactGates` plugs external JSON asset verification into Stage 5."""
    dest = tmp_path / "artifact-gate-app"
    project_generator.generate_custom_project(dest=dest, app_name="Art Gate", owner="tester", domain_profile="game-simulation")
    _setup_standalone_repo(dest)

    # Register an artifact gate in factory.yaml
    fy = dest / "factory" / "factory.yaml"
    fy_text = fy.read_text(encoding="utf-8").replace(
        "  sealedFiles:",
        "  extraArtifactGates:\n    - name: blender_glb_gate\n      reportJsonPath: assets/reports/asset_validation_report.json\n  sealedFiles:",
    )
    fy.write_text(fy_text, encoding="utf-8")

    rep_path = dest / "assets" / "reports" / "asset_validation_report.json"
    rep_path.parent.mkdir(parents=True, exist_ok=True)

    # 1) Failing report MUST fail Stage 5 harness
    rep_path.write_text(json.dumps({"passed": False, "passed_count": 0, "checked_count": 9}), encoding="utf-8")
    p_fail = subprocess.run(["./factory-ctl", "run", "--format", "json"], cwd=str(dest), capture_output=True, text=True)
    assert p_fail.returncode != 0
    j_fail = json.loads(p_fail.stdout)
    assert j_fail["stages"]["holdout"]["passed"] is False

    # 2) Passing report MUST pass Stage 5 harness with ARTIFACT_GATE recorded
    rep_path.write_text(json.dumps({"passed": True, "passed_count": 9, "checked_count": 9}), encoding="utf-8")
    p_pass = subprocess.run(["./factory-ctl", "run", "--format", "json"], cwd=str(dest), capture_output=True, text=True, check=True)
    j_pass = json.loads(p_pass.stdout)
    assert j_pass["stages"]["holdout"]["passed"] is True
    assert any(s["scenario"] == "ARTIFACT_GATE:blender_glb_gate" and s["passed"] for s in j_pass["stages"]["holdout"]["result"]["scenarios"])
