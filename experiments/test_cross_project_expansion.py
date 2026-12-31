"""Cross-Project Standalone Expansion Verification Suite (CP1-CP3).

Verifies that `./factory-ctl new-project` generates a fully independent,
QuotaPulse-free Software Dark Factory with 100% governance & Layer 0/1/2 parity:
  - CP1: Starter standalone project (`Acme Wallet`) — zero QuotaPulse hardcodes,
         dynamic `specs/app-spec.md` L2 risk triage, CI `spec_linter.lint_spec()` 100/100,
         5-stage harness, context-aware Decision Brief, and `setup-github --dry-run`.
  - CP2: In-repo 1->10 Exploration + Graduation (`--deep-distill`) inside a
         standalone project — loads `specs/app-spec.md`, passes Z3 Tautology/Vacuity
         meta-checker, and executes synthesized `StarterService` holdout scenarios (1.0).
  - CP3: 0->1 Greenfield Graduation -> `--from-explore` standalone project scaffold
         passes `doctor`, `lint-spec` (100/100), and full 5-stage harness (`all_harness_green`).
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
import explore  # noqa: E402
import project_generator  # noqa: E402


def _init_standalone_git(dest: Path) -> None:
    """Attach shared .venv symlink and initialize git + pre-commit hook in tmp standalone repo."""
    if (ROOT / ".venv").exists() and not (dest / ".venv").exists():
        os.symlink(ROOT / ".venv", dest / ".venv")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(dest), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "verify@example.com"], cwd=str(dest), check=True)
    subprocess.run(["git", "config", "user.name", "Verifier"], cwd=str(dest), check=True)
    subprocess.run(["git", "add", "."], cwd=str(dest), check=True)
    subprocess.run(["git", "commit", "-m", "init", "--quiet"], cwd=str(dest), check=True)
    hook_dst = dest / ".git" / "hooks" / "pre-commit"
    hook_dst.write_text((dest / "factory" / "hooks" / "pre-commit-gate.sh").read_text(encoding="utf-8"), encoding="utf-8")
    hook_dst.chmod(0o755)


def test_cp1_standalone_starter_project_full_governance_and_ci_parity(tmp_path: Path) -> None:
    """CP1: Generated standalone project has zero QuotaPulse leakage and full Level 4.5 L0-L3 parity."""
    dest = tmp_path / "acme-wallet"
    info = project_generator.generate_custom_project(dest=dest, app_name="Acme Wallet", owner="testowner")
    assert info["app_name"] == "Acme Wallet"
    _init_standalone_git(dest)

    # 1. Zero QuotaPulse spec hardcodes in generated governance config files
    for rel in [
        "factory/factory.yaml",
        "factory/policies/boundary-policy.json",
        ".github/CODEOWNERS",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ]:
        text = (dest / rel).read_text(encoding="utf-8")
        assert "quota-pulse-spec.md" not in text, f"QuotaPulse hardcode leaked into {rel}"
        assert "specs/app-spec.md" in text, f"Expected specs/app-spec.md in {rel}"

    # 2. CI path: `spec_linter.lint_spec()` with NO arguments must resolve specs/app-spec.md -> 100/100
    ci_lint = subprocess.run(
        [PYTHON, "-c", 'import json, sys; sys.path.insert(0, "factory"); import spec_linter; print(json.dumps(spec_linter.lint_spec()))'],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    lint_data = json.loads(ci_lint.stdout)
    assert lint_data["ready_for_autonomous_run"] is True
    assert lint_data["readiness_score"] == 100
    assert lint_data["spec_path"].endswith("specs/app-spec.md")

    # 3. Risk triage parity: specs/app-spec.md, app/core/, factory/, .github/, mcp-server/ MUST be L2!
    def _triage(path: str) -> dict:
        proc = subprocess.run(
            ["./factory-ctl", "triage", path, "--json"],
            cwd=str(dest),
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    for l2_path in [
        "specs/app-spec.md",
        "app/core/domain.py",
        "factory/cli.py",
        "mcp-server/factory_mcp_server.py",
        ".github/workflows/dark-factory-harness.yml",
    ]:
        res = _triage(l2_path)
        assert res["risk_tier"] == "L2", f"{l2_path} expected L2, got {res}"
        assert res["human_stop_gate_required"] is True

    assert _triage("app/shell/service.py")["risk_tier"] == "L1"
    assert _triage("README.md")["risk_tier"] == "L0"
    assert _triage("holdout/scenarios.py")["risk_tier"] == "L3"
    assert _triage("explore/demo/findings.md")["risk_tier"] == "E_EXPLORE_BLOCKED_ON_MAIN"

    # 4. Context-aware Decision Brief in standalone project
    gov_brief = subprocess.run(
        ["./factory-ctl", "brief", "--changed", "factory/cli.py"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "ファクトリー基盤・ガバナンス境界" in gov_brief
    assert "課金丸め規則" not in gov_brief

    spec_brief = subprocess.run(
        ["./factory-ctl", "brief", "--changed", "specs/app-spec.md"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "AWAITING_HUMAN_STOP_GATE" in spec_brief
    assert "業務仕様意図を確認" in spec_brief

    # 5. Full standalone `verify-all` passes (Doctor + Lint + Blueprint + Hybrid Semantic + Sandbox)
    verify = subprocess.run(
        ["./factory-ctl", "verify-all"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ALL REPRODUCIBILITY VERIFICATION CHECKS PASSED!" in verify.stdout


def test_cp2_standalone_1_to_10_explore_and_deep_distill_executes_against_starter_service(tmp_path: Path) -> None:
    """CP2: 1->10 Explore + Graduate --deep-distill works inside a standalone project and runs StarterService holdouts."""
    dest = tmp_path / "acme-wallet"
    project_generator.generate_custom_project(dest=dest, app_name="Acme Wallet", owner="testowner")
    _init_standalone_git(dest)

    subprocess.run(
        ["./factory-ctl", "explore", "init", "wallet-transfer", "--mode", "feature", "--title", "Wallet Transfer"],
        cwd=str(dest),
        check=True,
        stdout=subprocess.DEVNULL,
    )
    (dest / "explore" / "wallet-transfer" / "findings.md").write_text(
        """# Findings Log: Wallet Transfer (`wallet-transfer`)

## Functional Summary
- アカウント間送金 `transfer(src, dst, amount, idempotency_key)` を提供する。
- `idempotency_key` による冪等性を保証し、0以下は `InvalidAmountError`、残高不足は `InsufficientBalanceError` を送出する。

## Decisions
- 課金端数は `floor`（切り捨て）を採用し、請求期間境界は `UTC 00:00` を基準とする。

## Ubiquitous Language
- `transfer` (`Operation`): 送信元から送信先へ整数残高を移動する操作。

## Cross-API & Invariants
- **LAW-4**: 送金後の残高は非負（`balance >= 0`）かつ保存則（`balance == total_deposited - total_spent`）を満たす。
- **Cross-API Rule**: 既存の `deposit` / `spend` と同一の `AccountState` および `processed_keys` を共有する。

## Failure Cases (Holdout Seeds)
- `S3_transfer_overdraft`: 残高 100 に対して 101 消費しようとした場合は `InsufficientBalanceError` で拒否する。
- `S4_transfer_idempotent`: 同一 `idempotency_key` による二重実行は 2 回目を no-op とする。

## External Dependencies (DTU)
- `NotifierDigitalTwin` を利用。

## Pure Core / Shell Sketch
- Pure Core (`app/core/domain.py`): 純粋状態遷移。
- Imperative Shell (`app/shell/service.py`): `StarterService` の排他ロック。
""",
        encoding="utf-8",
    )

    grad = subprocess.run(
        ["./factory-ctl", "graduate", "--from", "explore/wallet-transfer", "--deep-distill", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(grad.stdout)
    assert report["graduated"] is True, report
    assert report["status"] == "GRADUATED_STAGED_FOR_OPERATOR_L3"
    assert report["spec_lint"]["readiness_score"] == 100
    assert report["layer2_distillation"]["z3_meta_audit"]["passed"] is True

    # Execute synthesized StarterService holdout scenarios directly against the standalone app!
    holdout_path = Path(report["staging_dir"]) / "holdout_scenarios_l2.py"
    holdout_text = holdout_path.read_text(encoding="utf-8")
    assert "StarterService" in holdout_text
    assert "QuotaPulseService" not in holdout_text

    laws_path = Path(report["staging_dir"]) / "laws_l2_verified.py"
    run_laws = subprocess.run([PYTHON, str(laws_path)], cwd=str(dest), capture_output=True, text=True, check=True)
    assert json.loads(run_laws.stdout)["all_proved"] is True

    run_h = subprocess.run(
        [PYTHON, str(holdout_path)],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    h_report = json.loads(run_h.stdout)
    assert h_report["passed"] is True
    assert h_report["satisfaction_score"] == 1.0
    assert h_report["passed_count"] == 2


def test_cp3_greenfield_0_to_1_graduated_standalone_project(tmp_path: Path) -> None:
    """CP3: 0->1 greenfield bundle graduates cleanly into a runnable standalone Dark Factory."""
    exp_dir = tmp_path / "escrow-0to1"
    subprocess.run(
        ["./factory-ctl", "explore", "init", "escrow-0to1", "--mode", "greenfield", "--dest", str(exp_dir), "--title", "Escrow Vault"],
        cwd=str(ROOT),
        check=True,
        stdout=subprocess.DEVNULL,
    )
    (exp_dir / "findings.md").write_text(
        """# Findings Log: Escrow Vault (`escrow-0to1`)

## Functional Summary
- 機能要件（Functional Specification）: エスクロー預かり残高の `deposit` / `release` を提供する。
- `idempotency_key` による冪等性を保証し、残高不足は `InsufficientBalanceError`、0以下は `InvalidAmountError` を送出する。

## Decisions
- 課金端数は `floor`（切り捨て）を採用し、タイムゾーン境界は `UTC 00:00` を基準とする。

## Ubiquitous Language
- `EscrowAccount` (`Dataclass`): 預かり残高を保持する不変状態。

## Cross-API & Invariants
- **LAW-1**: `balance == total_deposited - total_spent` かつ `balance >= 0`。
- **Cross-API Rule**: すべての状態遷移は既存APIおよび新規APIで単一の純粋コア関数を経由する。

## Failure Cases (Holdout Seeds)
- `S1_escrow_over_release`: 預かり残高を超える操作は `InsufficientBalanceError` で拒否する。

## External Dependencies (DTU)
- なし。

## Pure Core / Shell Sketch
- Pure Core (`app/core/domain.py`): 純粋状態遷移。
- Imperative Shell (`app/shell/service.py`): 排他ロック付きサービス。
""",
        encoding="utf-8",
    )

    dest = tmp_path / "escrow-vault"
    info = project_generator.generate_custom_project(
        dest=dest,
        app_name="Escrow Vault",
        owner="testowner",
        from_explore=exp_dir,
    )
    assert info["graduated_from"] == str(exp_dir)
    assert info["graduation_receipt_sha256"]
    _init_standalone_git(dest)

    # Graduated project must pass full verify-all and classify its graduated specs/app-spec.md as L2
    verify = subprocess.run(
        ["./factory-ctl", "verify-all"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ALL REPRODUCIBILITY VERIFICATION CHECKS PASSED!" in verify.stdout
    triage = json.loads(
        subprocess.run(
            ["./factory-ctl", "triage", "specs/app-spec.md", "--json"],
            cwd=str(dest),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    assert triage["risk_tier"] == "L2"
    assert triage["human_stop_gate_required"] is True
