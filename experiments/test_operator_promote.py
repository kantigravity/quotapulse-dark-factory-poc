"""Empirical tests OP1-OP6 for Operator L3 Promotion (`./factory-ctl operator-promote`).

Covers:
  - OP1: End-to-end Dry-Run + `--apply` on an isolated standalone `new-project` repo (cross-project parity)
  - OP2: Idempotent re-apply produces zero duplicate NLSpec blocks, ontology rows, or factory.yaml entries
  - OP3: Tampered staged artifact or graduation_receipt.json fails closed before touching repo files
  - OP4: 2-stage pipeline guard (dirty `app/` blocked) & missing Layer-2 (`--deep-distill`) artifacts blocked
  - OP5: `--when-exists` defers promoted Holdout in Stage 1 and auto-activates when Stage 2 file appears
  - OP6: `--apply --commit` creates `ops/promote-*` branch and commits via real `FACTORY_ACTOR=operator` pre-commit hook
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import project_generator  # noqa: E402


def _run(cmd: list[str], cwd: Path, *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=check)


def _bootstrap_standalone_graduated_repo(tmp_path: Path, *, deep_distill: bool = True) -> Path:
    dest = tmp_path / "order-wallet"
    project_generator.generate_custom_project(dest, app_name="OrderWallet", owner="ops-lead")

    # Add Minimal Ontology table so ontology promotion is exercised end-to-end
    (dest / "specs" / "ubiquitous-language.md").write_text(
        """# OrderWallet Ubiquitous Language (Minimal Ontology)

| 用語 (Term) | 型 / 識別子 | 定義 | Owner | Source | Status | Valid Period (valid_from..until / recorded) |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **Account** | `AccountState` | 顧客ウォレット口座。残高は整数単位で管理される。 | `@ops-lead` | `NLSpec §1` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
""",
        encoding="utf-8",
    )

    # Reuse host .venv via symlink for fast, offline Z3/Hypothesis execution
    host_venv = ROOT / ".venv"
    if host_venv.exists() and not (dest / ".venv").exists():
        os.symlink(host_venv, dest / ".venv")

    # Initialize git repo, seal & make initial bootstrap commit, then install real pre-commit hook
    _run(["git", "init", "-b", "main"], dest, check=True)
    _run(["git", "config", "user.name", "Ops Tester"], dest, check=True)
    _run(["git", "config", "user.email", "ops@example.com"], dest, check=True)
    seal_p = _run(["./factory-ctl", "seal"], dest)
    assert seal_p.returncode == 0, seal_p.stdout + seal_p.stderr
    _run(["git", "add", "."], dest, check=True)
    init_c = _run(["git", "commit", "-m", "chore: initial standalone factory"], dest)
    assert init_c.returncode == 0, init_c.stdout + init_c.stderr

    hook_dst = dest / ".git" / "hooks" / "pre-commit"
    shutil.copy2(dest / "factory" / "hooks" / "pre-commit-gate.sh", hook_dst)
    hook_dst.chmod(hook_dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Create exploration bundle and graduate it
    exp_id = "exp-voucher-cap"
    init_exp = _run(["./factory-ctl", "explore", "init", exp_id, "--mode", "feature", "--title", "Voucher Cap"], dest)
    assert init_exp.returncode == 0, init_exp.stdout + init_exp.stderr

    bdir = dest / "explore" / exp_id
    ey = yaml.safe_load((bdir / "explore.yaml").read_text(encoding="utf-8"))
    ey["factoryFit"]["expected_monthly_dark_prs"] = 25
    ey["factoryFit"]["has_critical_invariants"] = True
    (bdir / "explore.yaml").write_text(yaml.safe_dump(ey, sort_keys=False, allow_unicode=True), encoding="utf-8")

    (bdir / "findings.md").write_text(
        """# Exploration Findings: Voucher Cap

## 1. Functional Summary
- テナント口座に対してバウチャー上限（`voucher_cap`、整数単位）を設定し、消費額が上限を超えないことを保証する。
- **クロスAPI整合性ルール**: `spend` およびバウチャー消費は同一の純粋関数バリデーションを経由し、負額や上限超過は即時拒否する。

## 2. Decisions
- バウチャー端数処理は `floor`（切り捨て）を採用し、リセット時刻境界は `UTC 00:00` 固定とする。
- 期限切れまたは上限超過時は状態を変更せず例外を送出し、返金・補填は行わない。

## 3. Ubiquitous Language
- `VoucherCap` (voucher_cap): 口座ごとの月間バウチャー消費上限（非負整数）。
- `Account`: 既存口座モデルと完全互換を維持。

## 4. Cross-API & Invariants
- **LAW-4 (Voucher Cap Bound)**: `voucher_spent >= 0` かつ `voucher_spent <= voucher_cap` が常に成立し、上限超過消費は拒否される。

## 5. Failure Cases (Holdout Seeds)
- Duplicate deposit/spend idempotency key must be a strict no-op without double-charging.
- Spend exceeding remaining balance must raise InsufficientBalanceError without mutating state.
""",
        encoding="utf-8",
    )

    grad_cmd = ["./factory-ctl", "graduate", "--from", exp_id, "--json"]
    if deep_distill:
        grad_cmd.insert(-1, "--deep-distill")
    g_proc = _run(grad_cmd, dest)
    assert g_proc.returncode == 0, g_proc.stdout + g_proc.stderr
    g_res = json.loads(g_proc.stdout)
    assert g_res["graduated"] is True
    return dest


def test_op1_end_to_end_dry_run_and_apply_on_standalone_project(tmp_path: Path) -> None:
    dest = _bootstrap_standalone_graduated_repo(tmp_path)
    spec_before = (dest / "specs" / "app-spec.md").read_text(encoding="utf-8")

    # 1) Safe Dry-Run must NOT mutate any file
    dry = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--json"], dest)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    dry_res = json.loads(dry.stdout)
    assert dry_res["status"] == "DRY_RUN_READY"
    assert dry_res["promoted"] is True
    assert dry_res["applied"] is False
    assert (dest / "specs" / "app-spec.md").read_text(encoding="utf-8") == spec_before
    assert not (dest / "specs" / "laws" / "promoted_exp_voucher_cap_laws.py").exists()

    # 2) --apply promotes NLSpec, ontology, Z3 laws, Holdout, factory.yaml (preserving comments), and re-seals
    app = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest)
    assert app.returncode == 0, app.stdout + app.stderr
    app_res = json.loads(app.stdout)
    assert app_res["status"] == "PROMOTED_AND_SEALED"
    assert app_res["promoted"] is True
    assert app_res["applied"] is True
    assert app_res["post_verify"]["all_harness_green"] is True
    assert app_res["post_verify"]["decision"] == "OPERATOR_L3_AWAITING_REVIEW"
    assert app_res["post_verify"]["formal_laws_count"] == 3  # 2 base starter laws + 1 promoted LAW-4
    assert "VoucherCap" in app_res["ontology_terms_added"]

    # Verify comments preserved in factory.yaml and lists registered
    fy_text = (dest / "factory" / "factory.yaml").read_text(encoding="utf-8")
    assert "# Customize these 3 strictly human-only" in fy_text
    fy_obj = yaml.safe_load(fy_text)
    assert "specs/laws/promoted_exp_voucher_cap_laws.py" in fy_obj["project"]["sealedFiles"]
    assert "holdout/promoted_exp_voucher_cap_scenarios.py" in fy_obj["project"]["sealedFiles"]
    assert "specs/laws/promoted_exp_voucher_cap_laws.py" in fy_obj["project"]["extraFormalScripts"]
    assert "holdout/promoted_exp_voucher_cap_scenarios.py" in fy_obj["project"]["extraHoldoutScripts"]

    # Verify promoted holdout ROOT depth rewritten from parents[3] to parents[1]
    h_text = (dest / "holdout" / "promoted_exp_voucher_cap_scenarios.py").read_text(encoding="utf-8")
    assert "parents[1]" in h_text and "parents[3]" not in h_text

    # Verify NLSpec scores 100/100 and doctor passes cleanly
    lint = _run(["./factory-ctl", "lint-spec", "--json"], dest)
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert json.loads(lint.stdout)["readiness_score"] == 100

    doc = _run(["./factory-ctl", "doctor", "--json"], dest)
    assert doc.returncode == 0, doc.stdout + doc.stderr
    assert json.loads(doc.stdout)["healthy"] is True


def test_op2_idempotent_reapply_produces_no_duplicates(tmp_path: Path) -> None:
    dest = _bootstrap_standalone_graduated_repo(tmp_path)
    r1 = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest)
    assert r1.returncode == 0, r1.stdout + r1.stderr

    r2 = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    res2 = json.loads(r2.stdout)
    assert res2["status"] == "PROMOTED_AND_SEALED"
    assert res2["ontology_terms_added"] == []

    spec_text = (dest / "specs" / "app-spec.md").read_text(encoding="utf-8")
    assert spec_text.count("<!-- BEGIN GRADUATED: exp-voucher-cap -->") == 1

    ont_text = (dest / "specs" / "ubiquitous-language.md").read_text(encoding="utf-8")
    assert ont_text.count("**VoucherCap**") == 1

    fy_obj = yaml.safe_load((dest / "factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert fy_obj["project"]["sealedFiles"].count("specs/laws/promoted_exp_voucher_cap_laws.py") == 1
    assert fy_obj["project"]["extraFormalScripts"].count("specs/laws/promoted_exp_voucher_cap_laws.py") == 1
    assert fy_obj["project"]["extraHoldoutScripts"].count("holdout/promoted_exp_voucher_cap_scenarios.py") == 1


def test_op3_tampered_receipt_or_staged_artifact_is_blocked(tmp_path: Path) -> None:
    dest = _bootstrap_standalone_graduated_repo(tmp_path)
    sdir = dest / ".factory-runs" / "graduation" / "exp-voucher-cap"
    patch_file = sdir / "nlspec_patch.md"
    orig_patch = patch_file.read_text(encoding="utf-8")

    # 1) Tamper staged artifact
    patch_file.write_text(orig_patch + "\n<!-- tampered -->\n", encoding="utf-8")
    bad1 = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest)
    assert bad1.returncode == 1
    b1 = json.loads(bad1.stdout)
    assert b1["status"] == "PROMOTION_BLOCKED"
    assert any(e["code"] == "STAGED_ARTIFACT_TAMPERED" for e in b1["errors"])
    assert not (dest / "specs" / "laws" / "promoted_exp_voucher_cap_laws.py").exists()

    # 2) Restore artifact, tamper receipt payload
    patch_file.write_text(orig_patch, encoding="utf-8")
    rec_file = sdir / "graduation_receipt.json"
    rec = json.loads(rec_file.read_text(encoding="utf-8"))
    rec["title"] = "Tampered Title"
    rec_file.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    bad2 = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest)
    assert bad2.returncode == 1
    b2 = json.loads(bad2.stdout)
    assert any(e["code"] == "RECEIPT_HASH_MISMATCH" for e in b2["errors"])


def test_op4_2stage_app_dirty_guard_and_missing_l2_artifacts_block(tmp_path: Path) -> None:
    # A) Dirty app/ file must block promotion (2-stage pipeline protection)
    dest_a = _bootstrap_standalone_graduated_repo(tmp_path / "case_a", deep_distill=True)
    domain_py = dest_a / "app" / "core" / "domain.py"
    domain_py.write_text(domain_py.read_text(encoding="utf-8") + "\n# dirty edit\n", encoding="utf-8")

    blk_a = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--json"], dest_a)
    assert blk_a.returncode == 1
    res_a = json.loads(blk_a.stdout)
    assert any(e["code"] == "DIRTY_APP_FILES_FORBIDDEN" for e in res_a["errors"])

    # B) Layer-1 only graduation (missing --deep-distill) must be blocked cleanly
    dest_b = _bootstrap_standalone_graduated_repo(tmp_path / "case_b", deep_distill=False)
    blk_b = _run(["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--json"], dest_b)
    assert blk_b.returncode == 1
    res_b = json.loads(blk_b.stdout)
    assert any(e["code"] == "MISSING_L2_ARTIFACTS" for e in res_b["errors"])


def test_op5_deferred_holdout_when_exists_activates_on_stage2(tmp_path: Path) -> None:
    dest = _bootstrap_standalone_graduated_repo(tmp_path)
    p = _run(
        [
            "./factory-ctl",
            "operator-promote",
            "--from",
            "exp-voucher-cap",
            "--apply",
            "--when-exists",
            "app/core/voucher_cap.py",
            "--json",
        ],
        dest,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    res = json.loads(p.stdout)
    assert res["status"] == "PROMOTED_AND_SEALED"
    assert res["post_verify"]["deferred_holdouts"] == [
        {"script": "holdout/promoted_exp_voucher_cap_scenarios.py", "whenExists": "app/core/voucher_cap.py"}
    ]

    # Stage 2: once app/core/voucher_cap.py is created, holdout auto-activates!
    (dest / "app" / "core" / "voucher_cap.py").write_text(
        '"""Pure voucher cap module."""\n\n\ndef check_cap(spent: int, cap: int) -> bool:\n    return 0 <= spent <= cap\n',
        encoding="utf-8",
    )
    r_stage2 = _run(
        ["./factory-ctl", "run", "--format", "json", "--changed", "app/core/voucher_cap.py"],
        dest,
    )
    assert r_stage2.returncode == 0, r_stage2.stdout + r_stage2.stderr
    s2 = json.loads(r_stage2.stdout)
    assert s2["all_harness_green"] is True
    h_res = s2["stages"]["holdout"]["result"]
    assert not h_res.get("deferred_holdouts")
    assert any(x["script"] == "holdout/promoted_exp_voucher_cap_scenarios.py" and x["passed"] for x in h_res["extra_holdout_runs"])
    assert h_res["total_scenarios"] >= 4  # 2 base starter + 2 promoted L2 scenarios


def test_op6_commit_creates_operator_branch_and_passes_real_precommit_hook(tmp_path: Path) -> None:
    dest = _bootstrap_standalone_graduated_repo(tmp_path)
    p = _run(
        ["./factory-ctl", "operator-promote", "--from", "exp-voucher-cap", "--apply", "--commit", "--json"],
        dest,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    res = json.loads(p.stdout)
    assert res["status"] == "PROMOTED_AND_SEALED"
    assert res["git"]["ok"] is True
    assert res["git"]["branch"] == "ops/promote-exp_voucher_cap"
    assert res["git"]["committed"] is True
    assert res["git"]["commit_sha"]

    # Confirm HEAD branch and that ONLY L3/spec files were committed (no app/, no explore/)
    cur_br = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], dest, check=True).stdout.strip()
    assert cur_br == "ops/promote-exp_voucher_cap"

    changed_in_commit = _run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
        dest,
        check=True,
    ).stdout.splitlines()
    assert changed_in_commit
    assert all(not f.startswith(("app/", "explore/")) for f in changed_in_commit)
    assert "specs/laws/promoted_exp_voucher_cap_laws.py" in changed_in_commit
    assert "holdout/promoted_exp_voucher_cap_scenarios.py" in changed_in_commit
    assert "holdout/manifest.sha256" in changed_in_commit
