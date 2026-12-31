"""Phase 2 Wave 1 + Wave 2 UX Regression Suite (UX1-UX6).

Verifies all critical human UX fixes across all 3 personas (Operator / Explorer / Builder):
  - UX1 (P0-1 & P0-2): pre-commit-gate.sh allows explore/<id>/ commits on explore/* branches
        (0.0x Harness Tax), blocks non-explore mixing on explore/* branches, blocks explore/
        on main, and renders human-readable `--format pretty` (NOT raw 200-line JSON).
  - UX2 (P1-4): `./factory-ctl explore kill <id> --reason ...` marks bundle killed & prunable.
  - UX3 (P1-4): `findings.md` with numbered Japanese headings graduates cleanly (100/100).
  - UX4 (P1-5): `factory.yaml` `reviewQuestions` customizes L2 Domain Decision Brief questions
        for non-billing SaaS without affecting Governance/L3 questions.
  - UX5 (P1-3 & P1-6): Persona-grouped `--help`, valid JSON templates under `factory/templates/`
        (MCP / IncidentSignal / QueueTask), and `setup-github --dry-run` Actions workflow perms.
  - UX6 (P1-1): `doctor` splits Product Harness LOC vs Shared Engine LOC so a fresh standalone
        starter project gets `[PASS]` instead of a false-positive `[WARN] 66x`.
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
import day2  # noqa: E402
import merge_queue  # noqa: E402
import project_generator  # noqa: E402


def _setup_standalone(dest: Path, app_name: str = "WorkflowHub") -> None:
    project_generator.generate_custom_project(dest=dest, app_name=app_name, owner="testowner")
    if (ROOT / ".venv").exists() and not (dest / ".venv").exists():
        os.symlink(ROOT / ".venv", dest / ".venv")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(dest), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "ux@example.com"], cwd=str(dest), check=True)
    subprocess.run(["git", "config", "user.name", "UX Verifier"], cwd=str(dest), check=True)
    subprocess.run(["git", "add", "."], cwd=str(dest), check=True)
    subprocess.run(["git", "commit", "-m", "init", "--quiet"], cwd=str(dest), check=True)
    hook_dst = dest / ".git" / "hooks" / "pre-commit"
    hook_dst.write_text((dest / "factory" / "hooks" / "pre-commit-gate.sh").read_text(encoding="utf-8"), encoding="utf-8")
    hook_dst.chmod(0o755)


def test_ux1_pre_commit_explore_branch_and_pretty_output(tmp_path: Path) -> None:
    """UX1: pre-commit allows explore/* commits on explore/* branches, blocks leaks, and outputs pretty summary."""
    dest = tmp_path / "ux-repo"
    _setup_standalone(dest)

    # 1. On a feature branch, normal commit outputs pretty summary (NOT raw JSON)
    subprocess.run(["git", "checkout", "-b", "feat/docs-note"], cwd=str(dest), check=True, capture_output=True)
    (dest / "README.md").write_text((dest / "README.md").read_text(encoding="utf-8") + "\nNote.\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(dest), check=True)
    c_feat = subprocess.run(["git", "commit", "-m", "docs: note"], cwd=str(dest), capture_output=True, text=True)
    feat_out = c_feat.stdout + c_feat.stderr
    assert c_feat.returncode == 0, feat_out
    assert "=== Software Dark Factory Harness ===" in feat_out
    assert '"receipt_sha256"' not in feat_out

    # 2. On explore/demo-spike branch, committing explore/demo-spike/ MUST SUCCEED (P0-1 fixed!)
    subprocess.run(["git", "checkout", "main"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-b", "explore/demo-spike"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["./factory-ctl", "explore", "init", "demo-spike", "--mode", "feature"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["git", "add", "explore/demo-spike"], cwd=str(dest), check=True)
    c_exp = subprocess.run(["git", "commit", "-m", "explore: spike"], cwd=str(dest), capture_output=True, text=True)
    exp_out = c_exp.stdout + c_exp.stderr
    assert c_exp.returncode == 0, exp_out
    assert "Exploration Check: demo-spike (PASS)" in exp_out

    # 3. On explore/demo-spike branch, mixing app/ files MUST be blocked!
    (dest / "app" / "shell" / "service.py").write_text(
        (dest / "app" / "shell" / "service.py").read_text(encoding="utf-8") + "\n# mixed\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "app/shell/service.py"], cwd=str(dest), check=True)
    c_mix = subprocess.run(["git", "commit", "-m", "bad mix"], cwd=str(dest), capture_output=True, text=True)
    assert c_mix.returncode != 0
    assert "BLOCKED on exploration branch" in c_mix.stderr
    subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=str(dest), check=True, capture_output=True)

    # 4. On main branch, committing explore/ files MUST STILL BE BLOCKED!
    subprocess.run(["git", "checkout", "main"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["./factory-ctl", "explore", "init", "bad-on-main", "--mode", "feature"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["git", "add", "explore/bad-on-main"], cwd=str(dest), check=True)
    c_main = subprocess.run(["git", "commit", "-m", "should fail"], cwd=str(dest), capture_output=True, text=True)
    assert c_main.returncode != 0
    assert "EXPLORE_ARTIFACT_ON_MAIN" in (c_main.stdout + c_main.stderr)


def test_ux2_explore_kill_and_prune(tmp_path: Path) -> None:
    """UX2: `./factory-ctl explore kill` marks bundle killed without manual YAML edit and prune archives it."""
    dest = tmp_path / "kill-repo"
    _setup_standalone(dest)

    subprocess.run(["./factory-ctl", "explore", "init", "bad-idea", "--mode", "feature"], cwd=str(dest), check=True, capture_output=True)
    k = subprocess.run(
        ["./factory-ctl", "explore", "kill", "bad-idea", "--reason", "Low demand", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    kdata = json.loads(k.stdout)
    assert kdata["status"] == "killed"
    assert kdata["kill_reason"] == "Low demand"

    pr = subprocess.run(["./factory-ctl", "explore", "prune", "--apply", "--json"], cwd=str(dest), capture_output=True, text=True, check=True)
    pdata = json.loads(pr.stdout)
    assert len(pdata["archived"]) == 1
    assert pdata["archived"][0]["exp_id"] == "bad-idea"
    assert not (dest / "explore" / "bad-idea").exists()


def test_ux3_japanese_numbered_findings_headings_graduate_cleanly(tmp_path: Path) -> None:
    """UX3: findings.md using natural numbered Japanese headings graduates 100/100 cleanly."""
    dest = tmp_path / "jp-repo"
    _setup_standalone(dest)

    subprocess.run(["./factory-ctl", "explore", "init", "jp-feature", "--mode", "feature"], cwd=str(dest), check=True, capture_output=True)
    (dest / "explore" / "jp-feature" / "findings.md").write_text(
        """# 探索結果: 日本語見出し検証

## 1. 確定した機能要件
- アカウント間送金 `transfer` を追加し、`idempotency_key` による冪等性と `InsufficientBalanceError` を保証する。

## 2. 確定したビジネス方針
- 課金端数は `floor`（切り捨て）を採用し、請求期間境界は `UTC 00:00` を基準とする。

## 3. 形式不変条件候補
- **LAW-4**: 送金後も残高保存則（`balance == total_deposited - total_spent`）と非負（`balance >= 0`）を保つ。

## 4. クロスAPI整合性ルール
- 既存の `deposit` / `spend` と同一の `AccountState` および `processed_keys` を共有する。

## 5. 失敗ケース
- `S3_jp_overdraft`: 残高超過の送金は `InsufficientBalanceError` で拒否される。
""",
        encoding="utf-8",
    )
    grad = subprocess.run(
        ["./factory-ctl", "graduate", "--from", "jp-feature", "--json"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(grad.stdout)
    assert report["graduated"] is True, report
    assert report["spec_lint"]["readiness_score"] == 100


def test_ux4_factory_yaml_customizes_non_billing_domain_decision_brief(tmp_path: Path) -> None:
    """UX4: Non-billing SaaS can customize L2 domain review questions via factory.yaml."""
    dest = tmp_path / "rbac-saas"
    _setup_standalone(dest, app_name="RBAC Guard")

    # Customize reviewQuestions for a non-billing RBAC SaaS
    fy = dest / "factory" / "factory.yaml"
    fy.write_text(
        fy.read_text(encoding="utf-8")
        .replace(
            "境界値・状態遷移・例外ポリシーの決定値は、実際の利用規約や業務期待と一致しているか？",
            "RBAC ロール継承と権限エスカレーション禁止ルールは、顧客セキュリティ契約と一致しているか？",
        ),
        encoding="utf-8",
    )

    dom_brief = subprocess.run(
        ["./factory-ctl", "brief", "--changed", "app/core/domain.py"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "RBAC ロール継承と権限エスカレーション禁止ルール" in dom_brief
    assert "課金丸め規則" not in dom_brief

    # Governance PR still gets Governance questions, unaffected by domain reviewQuestions
    gov_brief = subprocess.run(
        ["./factory-ctl", "brief", "--changed", "factory/cli.py"],
        cwd=str(dest),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "組織統治と運用 ROI" in gov_brief


def test_ux5_persona_help_templates_and_setup_github_workflow_perms(tmp_path: Path) -> None:
    """UX5: --help shows 3-persona quickstart, templates are schema-valid & copied, and setup-github includes Actions perms."""
    help_out = subprocess.run(["./factory-ctl", "--help"], cwd=str(ROOT), capture_output=True, text=True, check=True).stdout
    assert "[Explorer" in help_out
    assert "[Factory Builder" in help_out
    assert "[Platform Operator" in help_out
    assert "docs/user-guide.md" in help_out

    # Validate templates against live dataclasses
    mcp_cfg = json.loads((ROOT / "factory" / "templates" / "mcp.json.example").read_text(encoding="utf-8"))
    assert "dark-factory" in mcp_cfg["mcpServers"]

    inc_raw = json.loads((ROOT / "factory" / "templates" / "incident.example.json").read_text(encoding="utf-8"))
    inc = day2.IncidentSignal(**inc_raw)
    assert inc.incident_id == "INC-2026-001"

    q_raw = json.loads((ROOT / "factory" / "templates" / "queue-manifest.example.json").read_text(encoding="utf-8"))
    tasks = [merge_queue.QueueTask(**t) for t in q_raw["tasks"]]
    assert len(tasks) >= 2

    # Templates are copied into standalone projects too
    dest = tmp_path / "tmpl-check"
    project_generator.generate_custom_project(dest=dest, app_name="TmplApp", owner="testowner")
    for name in ("mcp.json.example", "incident.example.json", "queue-manifest.example.json"):
        assert (dest / "factory" / "templates" / name).is_file()

    # setup-github --dry-run includes Actions workflow permissions
    gh_dry = subprocess.run(
        ["./factory-ctl", "setup-github", "--owner", "testowner", "--repo", "tmpl-app", "--dry-run"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "actions/permissions/workflow" in gh_dry
    assert '"default_workflow_permissions": "write"' in gh_dry


def test_ux6_doctor_splits_product_harness_tax_from_shared_engine(tmp_path: Path) -> None:
    """UX6: Fresh standalone project gets PASS (no false-positive 66x WARN) on doctor Harness Tax."""
    dest = tmp_path / "doc-check"
    _setup_standalone(dest, app_name="CleanStarter")

    doc = subprocess.run(["./factory-ctl", "doctor", "--json"], cwd=str(dest), capture_output=True, text=True, check=True)
    data = json.loads(doc.stdout)
    tax = next(c for c in data["checks"] if "Harness Tax" in c["check"])
    assert tax["ok"] is True
    assert tax.get("warn", False) is False
    assert "Shared Engine:" in tax["detail"]
