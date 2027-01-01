"""Unified Dark Factory CLI (`factory-ctl`) for Factory Operators & Factory Users.

Bootstrap & Reproducibility commands:
  - init             : 1-command clean-room setup (venv, Z3/Hypothesis, git pre-commit hook, doctor)
  - verify-all       : 1-command end-to-end verification (doctor + lint-spec + 5-stage harness + 7-experiment audit)
  - new-project      : Scaffold a standalone Dark Factory + custom starter verification project anywhere
  - setup-github     : Configure CODEOWNERS, 5 risk/operator labels, and main branch protection for any fork/repo

Operator commands:
  - doctor           : Full factory health check (venv, Z3, hooks, manifest, MCP boundary, Arch headroom, Harness Tax)
  - seal             : Re-seal tamper-evident SHA-256 manifest with diff summary (Operator L3 workflow)
  - scaffold-feature : Print a 4-layer Dark Factory checklist for adding a new SaaS requirement safely

User commands:
  - lint-spec        : Pre-flight check on NLSpec BEFORE burning agent tokens
  - triage           : Preview Risk Tier (L0-L3) and Stop Gate requirement for planned file edits
  - run              : Run 5-stage Dark Factory harness with `--format pretty|brief|json`
  - brief            : Generate a 1-screen Human Stop Gate Decision Brief
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "mcp-server"))

import blueprint  # noqa: E402
import factory_mcp_server  # noqa: E402
import factory_runner  # noqa: E402
import project_generator  # noqa: E402
import reviewers  # noqa: E402
import spec_linter  # noqa: E402


def _fmt_status(ok: bool, warn: bool = False) -> str:
    if not ok:
        return "[FAIL]"
    return "[WARN]" if warn else "[PASS]"


def _default_spec_path() -> Path:
    cfg = factory_runner.load_project_config()
    return ROOT / cfg["specPath"]


def cmd_init(args: argparse.Namespace) -> int:
    """Reproducibility UX: 1-command clean-room bootstrap after `git clone` or `new-project`."""
    print("=== Dark Factory Clean-Room Bootstrap (`factory-ctl init`) ===")
    venv_dir = ROOT / ".venv"
    venv_py = venv_dir / "bin" / "python3"
    venv_pip = venv_dir / "bin" / "pip"
    req_file = ROOT / "requirements-harness.txt"

    # 1. Create Python venv if missing
    if not venv_py.exists():
        print(f"[1/4] Creating virtual environment at {venv_dir} ...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    else:
        print(f"[1/4] Virtual environment already exists at {venv_dir}")

    # 2. Install pinned harness dependencies (Z3, Hypothesis, PyYAML, pytest)
    if not args.skip_pip:
        print(f"[2/4] Installing harness dependencies from {req_file.name} ...")
        subprocess.run([str(venv_pip), "install", "-q", "-r", str(req_file)], check=True)
    else:
        print("[2/4] Skipping pip install (--skip-pip)")

    # 3. Install Git pre-commit boundary hook (if inside a git repo)
    git_hooks_dir = ROOT / ".git" / "hooks"
    hook_src = ROOT / "factory" / "hooks" / "pre-commit-gate.sh"
    if git_hooks_dir.is_dir():
        hook_dst = git_hooks_dir / "pre-commit"
        shutil.copy2(hook_src, hook_dst)
        hook_dst.chmod(hook_dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"[3/4] Installed executable pre-commit hook at {hook_dst}")
    else:
        print("[3/4] Note: `.git/` not found yet — run `git init -b main && ./factory-ctl init` to enable pre-commit hook.")

    # 4. Run doctor via the freshly created venv Python
    print("[4/4] Running Factory Doctor health verification ...\n")
    proc = subprocess.run([str(venv_py), str(ROOT / "factory" / "cli.py"), "doctor"], cwd=str(ROOT))
    return proc.returncode


def cmd_doctor(args: argparse.Namespace) -> int:
    """Operator UX: 1-command factory health & headroom diagnostic."""
    cfg = factory_runner.load_project_config()
    checks: List[Dict[str, Any]] = []
    overall_ok = True

    venv_py = ROOT / ".venv" / "bin" / "python3"
    checks.append(
        {
            "check": "Python venv & verification stack",
            "ok": venv_py.exists(),
            "detail": str(venv_py) if venv_py.exists() else "Missing .venv — run `./factory-ctl init`",
        }
    )

    hook_path = ROOT / ".git" / "hooks" / "pre-commit"
    hook_ok = hook_path.exists() and bool(hook_path.stat().st_mode & 0o111)
    checks.append(
        {
            "check": "Git pre-commit boundary hook",
            "ok": hook_ok,
            "detail": "Installed & executable" if hook_ok else "Missing .git/hooks/pre-commit — run `./factory-ctl init`",
        }
    )

    b_ok, b_detail = factory_runner.stage_boundary(changed_paths=None)
    checks.append(
        {
            "check": "Holdout/Laws SHA-256 tamper seal",
            "ok": b_ok,
            "detail": "All sealed files intact" if b_ok else "; ".join(b_detail["violations"]),
        }
    )

    a_ok, a_detail = factory_runner.stage_arch_fitness()
    arch_warns = a_detail.get("warnings", [])
    checks.append(
        {
            "check": "Pure Core Arch Fitness & line-cap headroom",
            "ok": a_ok,
            "warn": bool(arch_warns),
            "detail": (
                f"{len(a_detail['checked_files'])} files clean"
                + (f" | {len(arch_warns)} headroom warning(s): {'; '.join(arch_warns)}" if arch_warns else "")
                if a_ok
                else "; ".join(a_detail["violations"])
            ),
        }
    )

    mcp_resp = factory_mcp_server.handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "read_spec", "arguments": {"relative_path": "holdout/scenarios.py"}},
        }
    )
    mcp_blocked = bool(mcp_resp.get("result", {}).get("isError"))
    checks.append(
        {
            "check": "MCP Server least-privilege holdout isolation",
            "ok": mcp_blocked,
            "detail": "Holdout read properly denied by MCP boundary" if mcp_blocked else "CRITICAL: MCP leaked holdout!",
        }
    )

    lint = spec_linter.lint_spec(_default_spec_path())
    checks.append(
        {
            "check": "NLSpec Pre-Flight readiness",
            "ok": True,
            "warn": not lint["ready_for_autonomous_run"] or bool(lint["warnings"]),
            "detail": (
                f"score={lint['readiness_score']}/100 "
                f"(blockers={len(lint['blockers'])}, warnings={len(lint['warnings'])})"
            ),
        }
    )

    prod_loc = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for d in (cfg["coreDir"], cfg["shellDir"])
        for p in (ROOT / d).glob("*.py")
    )
    product_harness_loc = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for p in (
            list((ROOT / "specs").rglob("*.md"))
            + list((ROOT / "specs" / "laws").glob("*"))
            + list((ROOT / "dtu").glob("*.py"))
            + list((ROOT / "holdout").glob("*.py"))
        )
        if p.is_file()
    )
    engine_loc = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for p in (
            list((ROOT / "factory").rglob("*.py"))
            + list((ROOT / "mcp-server").glob("*.py"))
        )
        if p.is_file()
    )
    product_ratio = round(product_harness_loc / max(1, prod_loc), 2)
    checks.append(
        {
            "check": "Harness Tax (Product Spec+DTU+Holdout / Prod LOC)",
            "ok": True,
            "warn": prod_loc >= 200 and product_ratio > 2.5,
            "detail": (
                f"Product: {product_harness_loc} / {prod_loc} LOC ({product_ratio}x) "
                f"| Shared Engine: {engine_loc} LOC"
            ),
        }
    )

    import explore as explore_mod  # noqa: E402

    exp_bundles = explore_mod.list_bundles(ROOT / "explore")
    expired_exps = [b["exp_id"] for b in exp_bundles if b.get("expired")]
    checks.append(
        {
            "check": "Exploration Studio TTL & hygiene (`explore/`)",
            "ok": True,
            "warn": bool(expired_exps),
            "detail": (
                f"{len(exp_bundles)} bundle(s), {len(expired_exps)} expired: {', '.join(expired_exps)} "
                f"(run `./factory-ctl explore prune --apply`)"
                if expired_exps
                else f"{len(exp_bundles)} active/tracked bundle(s), 0 expired"
            ),
        }
    )

    import day2 as day2_mod  # noqa: E402

    tel = day2_mod.summarize_telemetry(day2_mod.DEFAULT_LEDGER_PATH)
    are = tel.get("are_governance") or {"action": "HOLD", "rationale": "No run history yet"}
    checks.append(
        {
            "check": "ARE Error Budget & Auto-Demotion Guard",
            "ok": True,
            "warn": are.get("action") == "DEMOTE_AUTOMATION_IMMEDIATELY",
            "detail": f"{are.get('action', 'HOLD')} — {are.get('rationale', '')}",
        }
    )

    for item in checks:
        if not item["ok"]:
            overall_ok = False

    if args.json:
        print(json.dumps({"healthy": overall_ok, "checks": checks}, ensure_ascii=False, indent=2))
    else:
        print("=== Software Dark Factory Doctor (Operator Health Check) ===")
        for item in checks:
            badge = _fmt_status(item["ok"], item.get("warn", False))
            print(f"  {badge} {item['check']}: {item['detail']}")
    return 0 if overall_ok else 1


def cmd_verify_all(args: argparse.Namespace) -> int:
    """Third-party reproducibility: Doctor + Spec Pre-Flight + Blueprint/Hybrid Review + Sandbox + Experiments."""
    import sandbox  # noqa: E402
    import semantic_reviewer  # noqa: E402

    print("=== 1/5 Factory Doctor ===")
    if cmd_doctor(argparse.Namespace(json=False)) != 0:
        print("Doctor failed. Run `./factory-ctl init` first.")
        return 1

    print("\n=== 2/5 Spec Pre-Flight Linter ===")
    lint_rc = cmd_lint_spec(argparse.Namespace(spec=None, json=False))
    if lint_rc != 0:
        print("Spec Pre-Flight reported unresolved blockers.")
        return 1

    print("\n=== 3/5 Blueprint Orchestrator (5-Stage Harness + 4 Parallel Specialists + Hybrid Semantic) ===")
    bp = blueprint.run_blueprint(changed_paths=None, actor="agent")
    print(blueprint.render_blueprint_pretty(bp))
    if not bp["all_green"]:
        return 1
    hyb = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=None)
    sem_v = hyb.get("semantic_verdict") or {}
    print(f"  [Hybrid Semantic] {sem_v.get('status', 'SKIP')}: {sem_v.get('summary', 'short-circuited')}")
    if not hyb["passed"]:
        return 1

    print("\n=== 4/5 Physical Isolation Sandbox Smoke Check ===")
    sb = sandbox.run_in_sandbox(
        "python3 -c 'import pathlib; assert not pathlib.Path(\"holdout\").exists(); print(\"SANDBOX_ISOLATION_OK\")'",
        mode="auto",
        verify_outer=False,
    )
    print(sandbox.render_sandbox_pretty(sb))
    if not sb["all_green"]:
        return 1

    exp_script = ROOT / "experiments" / "run_experiments.py"
    if exp_script.exists() and not args.skip_experiments:
        print("\n=== 5/5 Empirical Fault-Injection & Factory Capability Suites ===")
        exp_out = ROOT / ".factory-runs" / "experiments-results.json"
        proc = subprocess.run(
            [factory_runner.PYTHON, str(exp_script), "--out", str(exp_out)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            print(proc.stdout)
            print(proc.stderr)
            return proc.returncode
        data = json.loads(exp_out.read_text(encoding="utf-8"))
        for exp in data["experiments"]:
            print(
                f"  - {exp['id']}: {exp['factory_decision']} "
                f"(Regime A={exp['regime_comparison']['A_basic_ai_unit_only']}, "
                f"L5={exp['regime_comparison']['B_pure_dark_factory_L5']}, "
                f"L4.5={exp['regime_comparison']['C_governed_dark_factory_L4_5']})"
            )

        if getattr(args, "full", False):
            suites = [
                "experiments/test_blueprint_and_reviewers.py",
                "experiments/test_sandbox_and_day2.py",
                "experiments/test_merge_queue.py",
                "experiments/test_semantic_review_boundary.py",
                "experiments/test_explore_and_graduation.py",
                "experiments/test_risk_gate_and_automerge.py",
                "experiments/test_cross_project_expansion.py",
                "experiments/test_ux_wave1_wave2.py",
                "experiments/test_are_and_supply_chain.py",
                "experiments/test_operator_promote.py",
                "experiments/test_worker_presets_and_github_are.py",
                "experiments/test_v03_domain_agnostic.py",
            ]
            pytest_cmd = [factory_runner.PYTHON, "-m", "pytest", *suites, "-v"]
        else:
            pytest_cmd = [
                factory_runner.PYTHON,
                "-m",
                "pytest",
                "experiments/test_semantic_review_boundary.py",
                "experiments/test_sandbox_and_day2.py",
                "experiments/test_explore_and_graduation.py",
                "experiments/test_risk_gate_and_automerge.py",
                "experiments/test_cross_project_expansion.py",
                "experiments/test_ux_wave1_wave2.py",
                "experiments/test_are_and_supply_chain.py",
                "experiments/test_operator_promote.py",
                "experiments/test_worker_presets_and_github_are.py",
                "experiments/test_v03_domain_agnostic.py",
                "-k",
                "c1 or c2 or c3 or c4 or c5 or sd1 or sd2 or sd6 or ex1 or ex2 or ex3 or ex6 or risk_classification or codeowners or ci_workflow or decision_brief or operator_l3_app_mix or cp1 or cp2 or cp3 or ux1 or ux2 or ux3 or ux4 or ux5 or ux6 or are1 or are2 or are3 or are4 or are5 or are6 or are7 or are8 or op1 or op2 or op3 or op4 or op5 or op6 or w1 or w2 or w3 or ga1 or ga2 or ga3 or ga4 or v03_",
                "-v",
            ]
        p_res = subprocess.run(pytest_cmd, cwd=str(ROOT))
        if p_res.returncode != 0:
            return p_res.returncode
    else:
        print("\n=== 5/5 Experiments skipped (standalone project or --skip-experiments) ===")

    print("\nALL REPRODUCIBILITY VERIFICATION CHECKS PASSED!")
    return 0


def cmd_new_project(args: argparse.Namespace) -> int:
    """Scaffold a standalone Dark Factory + custom starter verification project."""
    dest = Path(args.dest)
    from_exp = Path(args.from_explore) if getattr(args, "from_explore", None) else None
    info = project_generator.generate_custom_project(
        dest=dest,
        app_name=args.name,
        owner=args.owner,
        from_explore=from_exp,
        override_fit_reason=getattr(args, "override_fit", None),
        domain_profile=getattr(args, "domain_profile", None),
    )
    print(f"=== Generated Standalone Dark Factory Project: {info['app_name']} ===")
    print(f"  Location : {info['project_dir']}")
    print(f"  Owner    : @{info['owner']}")
    if info.get("domain_profile"):
        print(f"  Profile  : {info['domain_profile']}")
    if info.get("graduated_from"):
        print(f"  Graduated: {info['graduated_from']} (receipt={info['graduation_receipt_sha256'][:16]})")
    print("\nNext steps to boot & verify your new factory (2-stage bootstrap commit):")
    print(f"  cd {info['project_dir']}")
    print("  git init -b main && ./factory-ctl init")
    print("  git add .gitignore .github AGENTS.md README.md factory-ctl requirements-harness.txt factory dtu holdout mcp-server specs")
    print('  FACTORY_ACTOR=operator git commit -m "ops(bootstrap): stage 1 L3 harness & specs"')
    print('  git add app && git commit -m "feat(bootstrap): stage 2 starter app"')
    print("  ./factory-ctl run --format pretty")
    return 0


def cmd_setup_github(args: argparse.Namespace) -> int:
    """Configure CODEOWNERS, 5 risk/operator labels, Actions permissions, and main branch protection."""
    owner = args.owner
    repo = args.repo
    full_repo = f"{owner}/{repo}"
    cfg = factory_runner.load_project_config()

    codeowners_content = f"""# Software Dark Factory — CODEOWNERS (Generated by `./factory-ctl setup-github`)
# Risk Tier L3 (Hard Boundary — Agent-Immutable; Human Owner Required)
/holdout/           @{owner}
/specs/laws/        @{owner}
/factory/policies/  @{owner}
/factory/hooks/     @{owner}
/.github/           @{owner}

# Risk Tier L2 (High-Risk Domain Core, NLSpec & Factory/MCP Harness — Human Stop Gate Required)
/{cfg['coreDir']}/  @{owner}
/{cfg['specPath']}  @{owner}
/specs/adr/         @{owner}
/factory/           @{owner}
/mcp-server/        @{owner}
"""
    labels = [
        ("risk:L0-auto-dark", "0e8a16", "L0 Trivial/Safe - Pure Dark Auto-Merge Eligible"),
        ("risk:L1-standard-dark", "1d76db", "L1 Standard Feature - Dark Factory Async Summary"),
        ("risk:L2-human-stop-gate", "fbca04", "L2 High-Risk Domain/Spec - Human Stop Gate Required"),
        ("risk:L3-boundary-blocked", "b60205", "L3 Agent-Immutable Boundary - Blocked by Harness"),
        ("operator:harness-change", "d93f0b", "Audited Platform Operator L3 harness/laws/holdout maintenance PR"),
    ]
    # Level 4.5 Governed Dark Factory branch protection:
    # - required_approving_review_count=0 + require_code_owner_reviews=True means:
    #   * L0/L1 PRs (outside CODEOWNERS) can auto-merge immediately once CI passes (0 human reviews).
    #   * L2/L3 PRs (touching CODEOWNERS paths) strictly require CODEOWNER human approval.
    protection_payload = {
        "required_status_checks": {"strict": True, "contexts": ["5-Stage Harness & Risk Gate"]},
        "enforce_admins": False,
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": True,
            "required_approving_review_count": 0,
        },
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }
    actions_workflow_perms = {
        "default_workflow_permissions": "write",
        "can_approve_pull_request_reviews": False,
    }

    if args.dry_run:
        print(f"=== Dry-Run GitHub Forge Setup for {full_repo} ===")
        print("\n[1] Would write .github/CODEOWNERS:")
        print(codeowners_content)
        print("[2] Would create 5 labels via `gh label create`:")
        for name, color, desc in labels:
            print(f"  gh label create {name!r} -R {full_repo} --color {color} --description {desc!r} --force")
        print("\n[3] Would enable allow_auto_merge & apply Level 4.5 `main` branch protection via `gh api`:")
        print(json.dumps(protection_payload, indent=2))
        print("\n[4] Would configure GitHub Actions workflow write permissions (`actions/permissions/workflow`) for L0/L1 Dark Auto-Merge:")
        print(json.dumps(actions_workflow_perms, indent=2))
        return 0

    (ROOT / ".github" / "CODEOWNERS").write_text(codeowners_content, encoding="utf-8")
    print(f"[1/5] Updated .github/CODEOWNERS for @{owner}")
    for name, color, desc in labels:
        subprocess.run(
            ["gh", "label", "create", name, "-R", full_repo, "--color", color, "--description", desc, "--force"],
            check=True,
        )
    print(f"[2/5] Created/updated 5 labels on {full_repo}")
    subprocess.run(
        ["gh", "api", "-X", "PATCH", f"repos/{full_repo}", "-F", "allow_auto_merge=true", "-F", "delete_branch_on_merge=true"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    print(f"[3/5] Enabled allow_auto_merge & delete_branch_on_merge on {full_repo}")
    wf_proc = subprocess.run(
        ["gh", "api", "-X", "PUT", f"repos/{full_repo}/actions/permissions/workflow", "--input", "-"],
        input=json.dumps(actions_workflow_perms),
        text=True,
        capture_output=True,
    )
    if wf_proc.returncode == 0:
        print(f"[4/5] Configured GitHub Actions workflow write permissions on {full_repo}")
    else:
        print(
            f"[4/5] [WARN] Could not update Actions workflow permissions via API ({wf_proc.stderr.strip()}). "
            "Verify manually under Settings > Actions > General > Workflow permissions -> Read and write."
        )
    subprocess.run(
        ["gh", "api", "-X", "PUT", f"repos/{full_repo}/branches/main/protection", "--input", "-"],
        input=json.dumps(protection_payload),
        text=True,
        check=True,
    )
    print(f"[5/5] Configured Level 4.5 `main` branch protection on {full_repo} (L0/L1=0 reviews, L2/L3=CODEOWNERS required)")
    return 0


def cmd_lint_spec(args: argparse.Namespace) -> int:
    """User UX: Pre-Flight check before launching coding agents."""
    path = Path(args.spec) if args.spec else _default_spec_path()
    res = spec_linter.lint_spec(path)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ready_for_autonomous_run"] else 1

    status = "READY" if res["ready_for_autonomous_run"] else "NEEDS HUMAN CLARIFICATION BEFORE AGENT RUN"
    print(f"=== Spec Pre-Flight Linter: {res['spec_path']} ===")
    print(f"Status: {status} | Readiness Score: {res['readiness_score']}/100")
    if res["blockers"]:
        print("\n[BLOCKERS — Resolve before autonomous run to prevent E6 blind spots]")
        for b in res["blockers"]:
            print(f"  - ({b['code']}) {b['message']}")
            if "action" in b:
                print(f"    -> Action: {b['action']}")
    if res["warnings"]:
        print("\n[WARNINGS — Recommended clarifications]")
        for w in res["warnings"]:
            print(f"  - ({w['code']}) {w['message']}")
            if "action" in w:
                print(f"    -> Action: {w['action']}")
    if res["passed_checks"]:
        print("\n[PASSED]")
        for p in res["passed_checks"]:
            print(f"  + {p}")
    return 0 if res["ready_for_autonomous_run"] else 1


def cmd_triage(args: argparse.Namespace) -> int:
    """User UX: Preview Risk Tier & Stop Gate before editing files."""
    risk = factory_mcp_server.classify_paths(args.paths)
    if args.json:
        print(json.dumps(risk, ensure_ascii=False, indent=2))
        return 0
    print(f"=== Risk Triage Preview ({len(args.paths)} paths) ===")
    print(f"  Risk Tier        : {risk['risk_tier']}")
    print(f"  Human Stop Gate  : {'REQUIRED' if risk['human_stop_gate_required'] else 'No (Auto-Dark eligible)'}")
    print(f"  Agent Write Block: {'BLOCKED (Operator-only L3)' if risk['agent_write_blocked'] else 'Writable'}")
    for r in risk["reasons"]:
        print(f"  - {r}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Unified run wrapper with pretty / brief / json output and --actor support."""
    res = factory_runner.run_pipeline(changed_paths=args.changed or None, actor=args.actor)
    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.format == "brief":
        lint = spec_linter.lint_spec(_default_spec_path())
        print(factory_runner.render_decision_brief(res, lint))
    else:
        print(factory_runner.render_pretty_summary(res))
    return 0 if res["all_harness_green"] else 1


def cmd_brief(args: argparse.Namespace) -> int:
    """User UX: 1-screen Human Stop Gate Decision Brief."""
    res = factory_runner.run_pipeline(changed_paths=args.changed or None, actor=args.actor)
    lint = spec_linter.lint_spec(_default_spec_path())
    print(factory_runner.render_decision_brief(res, lint))
    return 0 if res["all_harness_green"] else 1


def cmd_seal(args: argparse.Namespace) -> int:
    """Operator UX: Safely re-seal holdout/manifest.sha256 with before/after audit."""
    old_hashes: Dict[str, str] = {}
    if factory_runner.MANIFEST_PATH.exists():
        for line in factory_runner.MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
            if line.strip():
                h, rel = line.split(None, 1)
                old_hashes[rel] = h
    new_hashes = factory_runner.write_holdout_manifest()
    print("=== Operator L3 Manifest Re-Seal Audit ===")
    for rel, new_h in new_hashes.items():
        old_h = old_hashes.get(rel, "<new>")
        changed = "UPDATED" if old_h != new_h else "UNCHANGED"
        print(f"  [{changed}] {rel}: {old_h[:12]} -> {new_h[:12]}")
    if args.json:
        print(json.dumps({"hashes": new_hashes}, indent=2))
    return 0


def cmd_scaffold_feature(args: argparse.Namespace) -> int:
    """Operator UX: Generate 4-layer Dark Factory checklist for a new SaaS feature."""
    slug = args.name.strip().lower().replace(" ", "-")
    cfg = factory_runner.load_project_config()
    print(
        f"""=== Dark Factory Feature Checklist: `{slug}` ===

1. [User / PM — Spec First] `{cfg['specPath']}`
   - 機能要件・公開関数シグネチャ・例外型・`idempotency_key` 規約を明記
   - 課金/丸め規則/タイムゾーン境界の曖昧性をゼロ化 (`./factory-ctl lint-spec` で100点確認)
   - **重要**: 既存APIとのクロス整合性（Cross-API Invariant）を必ず1項目書く

2. [Operator — Formal Laws (L3)] `{cfg['formalScript']}`
   - 新不変条件 `LAW-N` のZ3帰納証明 + 実装適合性チェックを追加

3. [Operator — Hidden Holdout & DTU (L3)] `{cfg['holdoutScript']}`
   - 正常系 + 外部DTU障害 + 並列レース + クロスAPI整合性シナリオを追加
   - `./factory-ctl seal` で SHA-256 マニフェストを更新し、**`operator:harness-change` 付きL3ハーネスPRとして先行マージ**

4. [Autonomous Worker — Implementation (L1/L2)] `app/**`
   - エージェントには `specs/` と `app/` のみ公開し、`./factory-ctl run --format pretty` がグリーンになるまで自律収束させる
   - L2変更時は `./factory-ctl brief` の **Human Decision Brief** のみを確認して承認・マージ
"""
    )
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """Run all 4 parallel specialist review agents (+ optional Layer 2 Hybrid Semantic Reviewer)."""
    if getattr(args, "semantic", False):
        import semantic_reviewer  # noqa: E402

        out = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=args.changed or None)
    else:
        out = reviewers.run_parallel_specialist_reviews(changed_paths=args.changed or None)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        header = "Hybrid Deterministic + Semantic Review" if out.get("hybrid_mode") else "Parallel Specialist Review"
        wall = out.get("total_wall_ms", out["parallel_wall_ms"])
        print(f"=== {header} ({wall} ms wall, {out['total_estimated_tokens']} est. tokens) ===")
        for v in out["verdicts"]:
            print(f"  [{v['status']:7s}] {v['specialist']:15s}: {v['summary']} ({v['duration_ms']} ms)")
            for f in v["findings"]:
                print(f"            -> ({f['severity']} {f['rule']}) {f['file']}:{f['line']} {f['message']}")
    return 0 if out["passed"] else 1


def cmd_blueprint(args: argparse.Namespace) -> int:
    """Run full Blueprint state machine (Preflight -> Triage -> Harness -> 4 Specialists -> Gate) with Circuit Breaker."""
    budget = blueprint.load_blueprint_budget()
    if args.max_retries is not None:
        budget.max_iterations = args.max_retries
    if args.max_cost is not None:
        budget.max_cost_usd = args.max_cost
    res = blueprint.run_blueprint(changed_paths=args.changed or None, actor=args.actor, budget=budget)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(blueprint.render_blueprint_pretty(res))
    return 0 if res["all_green"] else 1


def cmd_sandbox_run(args: argparse.Namespace) -> int:
    import day2  # noqa: E402
    import sandbox  # noqa: E402
    import worker_presets  # noqa: E402

    if getattr(args, "list_workers", False):
        presets = worker_presets.list_worker_presets(ROOT)
        if args.json:
            print(json.dumps({"workers": presets}, ensure_ascii=False, indent=2))
        else:
            print(worker_presets.render_presets_pretty(presets))
        return 0

    resolved = worker_presets.resolve_worker_command(
        worker_cmd=args.worker_cmd,
        worker_preset=getattr(args, "worker_preset", None),
        task=getattr(args, "task", None),
        repo_root=ROOT,
        check_binary=not getattr(args, "dry_run_cmd", False),
    )
    if getattr(args, "dry_run_cmd", False):
        if args.json:
            print(json.dumps(resolved, ensure_ascii=False, indent=2))
        else:
            print(f"=== Worker Preset Dry-Run ({resolved.get('preset', '?')}) ===")
            if resolved.get("error"):
                print(f"  [ERR] {resolved['error']}")
                return 1
            print(f"  Command    : {resolved['command']}")
            print(f"  Deny Rules : {len(resolved.get('deny_rules_applied') or [])} applied")
            pf = resolved.get("preflight") or {}
            print(f"  Preflight  : binary={pf.get('binary')} (found={pf.get('binary_found')})")
            for w in pf.get("warnings") or []:
                print(f"  [WARN] {w}")
        return 0 if resolved["ok"] else 1

    if not resolved["ok"]:
        if args.json:
            print(json.dumps(resolved, ensure_ascii=False, indent=2))
        else:
            print(f"[sandbox-run] {resolved['error']}", file=sys.stderr)
        return 1

    res = sandbox.run_in_sandbox(
        resolved["command"],
        mode=args.mode,
        timeout_seconds=args.timeout,
        apply_on_pass=args.apply,
        verify_outer=not args.skip_verify,
    )
    res["worker_preset"] = resolved["preset"]
    if not args.no_telemetry:
        outer_bp = ((res.get("outer_verification") or {}).get("blueprint")) or {}
        spec_rev = outer_bp.get("specialist_review") or {}
        cb = outer_bp.get("circuit_breaker") or {}
        day2.record_run_telemetry(
            {
                "run_type": "sandbox",
                "worker_preset": resolved["preset"],
                "decision": res["decision"],
                "risk_tier": (outer_bp.get("risk_assessment") or {}).get("risk_tier", "UNKNOWN"),
                "all_green": res["all_green"],
                "isolation_mode": res["isolation_mode"],
                "duration_ms": res["timings_ms"]["total_ms"],
                "tokens_used": int(cb.get("tokens_used", 0)),
                "estimated_cost_usd": float(cb.get("estimated_cost_usd", 0.0)),
                "circuit_breaker_tripped": bool(cb.get("tripped", False)),
                "specialist_blocked_by": list(spec_rev.get("blocked_by") or []),
                "specialist_warned_by": list(spec_rev.get("warned_by") or []),
                "receipt_sha256": res["sandbox_receipt_sha256"][:16],
            }
        )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(sandbox.render_sandbox_pretty(res))
    return 0 if res["all_green"] else 1


def cmd_day2_heal(args: argparse.Namespace) -> int:
    import day2  # noqa: E402
    import worker_presets  # noqa: E402

    raw = json.loads(Path(args.incident).read_text(encoding="utf-8"))
    incident = day2.IncidentSignal(**raw)
    resolved = worker_presets.resolve_worker_command(
        worker_cmd=args.worker_cmd,
        worker_preset=getattr(args, "worker_preset", None),
        task=getattr(args, "task", None),
        repo_root=ROOT,
        incident_id=incident.incident_id,
        incident_summary=f"{incident.error_code}: {incident.summary}",
        check_binary=not getattr(args, "dry_run_cmd", False),
    )
    if getattr(args, "dry_run_cmd", False):
        if args.json:
            print(json.dumps(resolved, ensure_ascii=False, indent=2))
        else:
            print(f"=== Day-2 Heal Worker Dry-Run ({incident.incident_id}, preset={resolved.get('preset', '?')}) ===")
            if resolved.get("error"):
                print(f"  [ERR] {resolved['error']}")
                return 1
            print(f"  Command    : {resolved['command']}")
            print(f"  Deny Rules : {len(resolved.get('deny_rules_applied') or [])} applied")
        return 0 if resolved["ok"] else 1

    if not resolved["ok"]:
        if args.json:
            print(json.dumps(resolved, ensure_ascii=False, indent=2))
        else:
            print(f"[day2-heal] {resolved['error']}", file=sys.stderr)
        return 1

    res = day2.run_day2_loop(
        incident,
        resolved["command"],
        mode=args.mode,
        timeout_seconds=args.timeout,
        apply_on_pass=args.apply,
        ledger_path=None if args.no_telemetry else day2.DEFAULT_LEDGER_PATH,
    )
    res["worker_preset"] = resolved["preset"]
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(day2.render_day2_brief(res))
    return 0 if res["all_green"] else 1


def cmd_telemetry(args: argparse.Namespace) -> int:
    import day2  # noqa: E402

    ledger = Path(args.ledger) if args.ledger else day2.DEFAULT_LEDGER_PATH
    sync_info: Optional[Dict[str, Any]] = None
    if getattr(args, "sync_github", False):
        sync_info = day2.sync_github_are_ledger(
            repo=getattr(args, "repo", None),
            limit=getattr(args, "limit", 100),
            ledger_path=ledger,
            repo_root=ROOT,
        )
        summary = sync_info["summary"]
    else:
        summary = day2.summarize_telemetry(ledger)

    payload = {**summary, "github_sync": {k: v for k, v in sync_info.items() if k != "summary"}} if sync_info else summary
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(day2.render_telemetry_pretty(summary, sync_info=sync_info))

    are_action = (summary.get("are_governance") or {}).get("action")
    if getattr(args, "fail_on_demote", False) and are_action == "DEMOTE_AUTOMATION_IMMEDIATELY":
        return 2
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    import day2  # noqa: E402
    import merge_queue  # noqa: E402

    raw = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    raw_tasks = raw["tasks"] if isinstance(raw, dict) else raw
    tasks = [merge_queue.QueueTask(**t) for t in raw_tasks]
    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=args.max_workers,
        mode=args.mode,
        apply_admitted=args.apply,
        ledger_path=None if args.no_telemetry else day2.DEFAULT_LEDGER_PATH,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(merge_queue.render_queue_pretty(res))
    return 0 if res["all_admitted"] else 1


def cmd_explore(args: argparse.Namespace) -> int:
    import explore as explore_mod  # noqa: E402

    action = args.explore_action
    if action == "init":
        mode_map = {"feature": "feature_1_to_10", "greenfield": "greenfield_0_to_1"}
        dest = Path(args.dest) if args.dest else None
        res = explore_mod.init_bundle(
            args.exp_id,
            dest_root=dest,
            mode=mode_map.get(args.mode, args.mode),
            title=args.title,
            ttl_days=args.ttl,
            owner=args.owner,
            domain_profile=getattr(args, "domain_profile", None),
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"=== Initialized Exploration Bundle: {res['exp_id']} ===")
            print(f"  Directory : {res['bundle_dir']}")
            print(f"  Mode      : {res['mode']} | TTL: {res['ttl_days']} days")
            print(f"  Files     : {', '.join(res['files'])}")
            if res["mode"] == "feature_1_to_10":
                print(f"  Tip       : Work on branch `explore/{res['exp_id']}` (never merge `explore/` to `main`).")
        return 0

    if action == "status":
        bundles = explore_mod.list_bundles(Path(args.dir) if args.dir else explore_mod.DEFAULT_EXPLORE_DIR)
        if args.json:
            print(json.dumps({"bundles": bundles}, ensure_ascii=False, indent=2))
        else:
            print(explore_mod.render_status_pretty(bundles))
        return 0

    if action == "check":
        bdir = Path(args.target)
        if not bdir.exists() and (ROOT / "explore" / args.target).exists():
            bdir = ROOT / "explore" / args.target
        res = explore_mod.check_bundle(
            bdir,
            changed_paths=args.changed or None,
            smoke_cmd=args.smoke,
            repo_root=ROOT,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(explore_mod.render_check_pretty(res))
        return 0 if res["passed"] else 1

    if action == "prune":
        res = explore_mod.prune_bundles(
            Path(args.dir) if args.dir else explore_mod.DEFAULT_EXPLORE_DIR,
            apply=args.apply,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            mode_lbl = "APPLIED" if args.apply else "DRY-RUN"
            print(f"=== Exploration Prune ({mode_lbl}) ===")
            print(f"  Candidates : {len(res['candidates'])} | Kept: {len(res['kept'])}")
            for c in res["candidates"]:
                print(f"  - {c['exp_id']}: {c['prune_reason']}")
            for a in res["archived"]:
                print(f"  [ARCHIVED] {a['exp_id']} -> {a['archived_to']}")
        return 0

    if action == "kill":
        bdir = Path(args.target)
        if not bdir.exists() and (ROOT / "explore" / args.target).exists():
            bdir = ROOT / "explore" / args.target
        res = explore_mod.kill_bundle(bdir, reason=args.reason)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"=== Killed Exploration Bundle: {res['exp_id']} ===")
            print(f"  Status : {res['previous_status']} -> {res['status']} ({res['killed_at']})")
            if res["kill_reason"]:
                print(f"  Reason : {res['kill_reason']}")
            print("  Tip    : Run `./factory-ctl explore prune --apply` to archive this bundle.")
        return 0

    if action == "prompt":
        tmpl = explore_mod.PROMPT_TEMPLATES.get(args.name)
        if not tmpl:
            print(f"Unknown prompt template: {args.name}")
            return 1
        print(tmpl)
        return 0

    return 1


def cmd_graduate(args: argparse.Namespace) -> int:
    import graduation as grad_mod  # noqa: E402

    src = Path(args.source)
    if not src.exists() and (ROOT / "explore" / args.source).exists():
        src = ROOT / "explore" / args.source
    out_dir = Path(args.out) if args.out else None
    res = grad_mod.graduate_bundle(
        src,
        repo_root=ROOT,
        out_dir=out_dir,
        override_fit_reason=args.override_fit,
        deep_distill=getattr(args, "deep_distill", False),
        domain_profile=getattr(args, "domain_profile", None),
        mark_graduated=getattr(args, "mark_graduated", False),
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(grad_mod.render_graduation_pretty(res))
    return 0 if res.get("graduated") else 1


def cmd_operator_promote(args: argparse.Namespace) -> int:
    import operator_promote as prom_mod  # noqa: E402

    res = prom_mod.promote_graduation(
        args.source,
        repo_root=ROOT,
        apply=args.apply,
        commit=args.commit,
        open_pr=args.open_pr,
        branch_name=args.branch,
        when_exists=args.when_exists,
        owner=args.owner,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(prom_mod.render_promote_pretty(res))
    return 0 if res.get("promoted") else 1


def main() -> None:
    epilog = """\
Role-Based Quickstart (Daily 7 Commands):
  [Explorer — 0->1 / 1->10 Discovery (0.0x Harness Tax)]
    explore init|check|kill|prune   Create, smoke-check, kill, or archive exploration spikes
    graduate --from <id> --deep-distill  Distill findings -> 100/100 NLSpec + Z3 + Holdout

  [Factory Builder — Spec-First Delivery (L0-L2)]
    triage <paths...>               Preview Risk Tier (L0/L1 auto-merge vs L2 Stop Gate)
    lint-spec                       Ensure NLSpec readiness == 100/100 before coding
    blueprint / review --semantic   Run 5-stage harness + 4 parallel specialists (+ LLM layer)
    sandbox-run / brief             Execute worker in Holdout-free sandbox / view Decision Brief

  [Platform Operator — Setup, L3 Sealing & Day-2]
    init / new-project / setup-github   Bootstrap repo, scaffold standalone SaaS, configure GitHub
    operator-promote --from <id>        Verify receipt, promote L3 laws/holdout, seal & open L3 PR
    doctor / seal / telemetry           Check health & headroom, re-seal L3 manifest, inspect KPIs
    day2-heal / queue                   Closed-loop incident healing & parallel semantic merge queue

Templates: factory/templates/{mcp.json.example, incident.example.json, queue-manifest.example.json, agent-deny-policy.json.example}
Full Guide: docs/user-guide.md"""

    parser = argparse.ArgumentParser(
        prog="factory-ctl",
        description="Software Dark Factory Unified CLI (Exploration Studio, Graduation Gate, Operator L3 Promote, Blueprint, Sandbox, Day-2, Merge Queue)",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="[Operator/Bootstrap] Clean-room setup: venv, Z3/Hypothesis, git pre-commit hook, doctor")
    p_init.add_argument("--skip-pip", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_ver = sub.add_parser("verify-all", help="[Operator/Bootstrap] Run full verification suite (doctor + lint + blueprint + sandbox + experiments)")
    p_ver.add_argument("--skip-experiments", action="store_true")
    p_ver.add_argument("--full", action="store_true", help="Run all empirical suites (E1-E7, T1-T5, SD1-SD6, MQ1-MQ5, C1-C5, EX1-EX11, Risk/CI, CP1-CP3, UX1-UX6, ARE1-ARE8, OP1-OP6, v0.3)")
    p_ver.set_defaults(func=cmd_verify_all)

    p_new = sub.add_parser("new-project", help="[Operator/Bootstrap] Scaffold a standalone Dark Factory + custom verification project")
    p_new.add_argument("dest", help="Destination directory path")
    p_new.add_argument("--name", required=True, help="Target verification SaaS/project name")
    p_new.add_argument("--owner", default=os.environ.get("USER", "your-github-handle"), help="GitHub handle for CODEOWNERS")
    p_new.add_argument("--from-explore", default=None, help="Optional 0->1 Exploration Bundle path to distill & seed into the new factory")
    p_new.add_argument("--override-fit", default=None, help="Optional rationale to override THIN_SHIP Factory Fit verdict")
    p_new.add_argument("--domain-profile", choices=["billing-saas", "generic", "game-simulation"], default=None, help="Domain profile for NLSpec lint and Layer 2 distillation")
    p_new.set_defaults(func=cmd_new_project)

    p_exp = sub.add_parser("explore", help="[Explorer] Layer 0 zero-harness-tax Exploration Studio (init / status / check / kill / prune / prompt)")
    exp_sub = p_exp.add_subparsers(dest="explore_action", required=True)

    pe_init = exp_sub.add_parser("init", help="Create a new Exploration Bundle (explore.yaml, hypothesis.md, findings.md, spike/)")
    pe_init.add_argument("exp_id", help="Exploration ID slug (e.g. exp-credit-rollover)")
    pe_init.add_argument("--mode", choices=["feature", "greenfield", "feature_1_to_10", "greenfield_0_to_1"], default="feature")
    pe_init.add_argument("--dest", default=None, help="Optional external directory path (for 0->1 greenfield explorations)")
    pe_init.add_argument("--title", default=None)
    pe_init.add_argument("--ttl", type=int, default=14)
    pe_init.add_argument("--owner", default=os.environ.get("USER", "operator"))
    pe_init.add_argument("--domain-profile", choices=["billing-saas", "generic", "game-simulation"], default=None)
    pe_init.add_argument("--json", action="store_true")
    pe_init.set_defaults(func=cmd_explore)

    pe_st = exp_sub.add_parser("status", help="List tracked exploration bundles and TTL remaining")
    pe_st.add_argument("--dir", default=None)
    pe_st.add_argument("--json", action="store_true")
    pe_st.set_defaults(func=cmd_explore)

    pe_chk = exp_sub.add_parser("check", help="Run zero-harness-tax boundary & optional smoke check on an exploration bundle")
    pe_chk.add_argument("target", help="Exploration ID or bundle path")
    pe_chk.add_argument("--changed", nargs="*", default=[])
    pe_chk.add_argument("--smoke", default=None, help="Optional smoke command executed inside spike/")
    pe_chk.add_argument("--json", action="store_true")
    pe_chk.set_defaults(func=cmd_explore)

    pe_kill = exp_sub.add_parser("kill", help="Mark an exploration bundle as killed (ready for `explore prune --apply`)")
    pe_kill.add_argument("target", help="Exploration ID or bundle path")
    pe_kill.add_argument("--reason", default=None, help="Optional reason why the hypothesis was discarded")
    pe_kill.add_argument("--json", action="store_true")
    pe_kill.set_defaults(func=cmd_explore)

    pe_pr = exp_sub.add_parser("prune", help="Archive killed, graduated, or TTL-expired exploration bundles")
    pe_pr.add_argument("--dir", default=None)
    pe_pr.add_argument("--apply", action="store_true", help="Move prunable bundles into .factory-runs/explore-archive/")
    pe_pr.add_argument("--json", action="store_true")
    pe_pr.set_defaults(func=cmd_explore)

    pe_prm = exp_sub.add_parser("prompt", help="Print an exploration prompt template (in-your-own-words | reframe)")
    pe_prm.add_argument("name", choices=["in-your-own-words", "reframe"])
    pe_prm.set_defaults(func=cmd_explore)

    p_grad = sub.add_parser("graduate", help="[Explorer] Evaluate Factory Fit, distill 4-layer specs, enforce lint-spec 100/100, and emit Receipt")
    p_grad.add_argument("--from", dest="source", required=True, help="Exploration ID or path (in-repo explore/<id> or external 0->1 dir)")
    p_grad.add_argument("--out", default=None, help="Optional staging directory (defaults to .factory-runs/graduation/<exp-id>)")
    p_grad.add_argument("--override-fit", default=None, help="Rationale to override THIN_SHIP economic verdict")
    p_grad.add_argument("--deep-distill", action="store_true", help="Also run Layer 2 synthesizer + Z3 Tautology/Vacuity/Grounding Meta-Checker + executable Holdout generator")
    p_grad.add_argument("--domain-profile", choices=["billing-saas", "generic", "game-simulation"], default=None, help="Override domain profile for spec lint & L2 synthesis")
    p_grad.add_argument("--mark-graduated", action="store_true", help="Update explore.yaml status to `graduated` so `explore prune --apply` archives cleanly")
    p_grad.add_argument("--json", action="store_true")
    p_grad.set_defaults(func=cmd_graduate)

    p_prom = sub.add_parser("operator-promote", help="[Operator/L3] Verify graduation receipt & atomically promote staged NLSpec, Z3 laws, Holdout, and seal manifest")
    p_prom.add_argument("--from", dest="source", required=True, help="Graduated exp-id (under .factory-runs/graduation/<id>) or staging directory path")
    p_prom.add_argument("--apply", action="store_true", help="Apply promotion to NLSpec, specs/laws/, holdout/, factory.yaml, and re-seal manifest (default is safe dry-run)")
    p_prom.add_argument("--commit", action="store_true", help="Create ops/promote-<id> branch (if on main) and commit ONLY promoted L3 files with FACTORY_ACTOR=operator")
    p_prom.add_argument("--open-pr", action="store_true", help="Push operator branch and open PR with `operator:harness-change` label (implies --commit)")
    p_prom.add_argument("--branch", default=None, help="Optional custom branch name for --commit")
    p_prom.add_argument("--when-exists", default=None, help="Optional Stage-2 implementation file path (e.g. app/core/foo.py) to defer promoted Holdout execution until created")
    p_prom.add_argument("--owner", default="platform-arch", help="Owner handle for newly appended Minimal Ontology terms")
    p_prom.add_argument("--json", action="store_true")
    p_prom.set_defaults(func=cmd_operator_promote)

    p_gh = sub.add_parser("setup-github", help="[Operator] Configure CODEOWNERS, 5 labels, Actions permissions, and main branch protection")
    p_gh.add_argument("--owner", required=True, help="GitHub owner/user or org")
    p_gh.add_argument("--repo", required=True, help="GitHub repository name")
    p_gh.add_argument("--dry-run", action="store_true", help="Print actions without modifying GitHub")
    p_gh.set_defaults(func=cmd_setup_github)

    p_bp = sub.add_parser("blueprint", help="[Builder] Run full Blueprint pipeline with Cost/Retry Circuit Breaker & 4 Parallel Specialists")
    p_bp.add_argument("--changed", nargs="*", default=[])
    p_bp.add_argument("--actor", choices=["agent", "operator"], default="agent")
    p_bp.add_argument("--max-retries", type=int, default=None)
    p_bp.add_argument("--max-cost", type=float, default=None)
    p_bp.add_argument("--json", action="store_true")
    p_bp.set_defaults(func=cmd_blueprint)

    p_rev = sub.add_parser("review", help="[Builder] Run 4 Parallel Specialist Review Agents (+ optional --semantic Layer 2)")
    p_rev.add_argument("--changed", nargs="*", default=[])
    p_rev.add_argument("--semantic", action="store_true", help="Also run Layer 2 Semantic/LLM reviewer with confidence & consensus gating")
    p_rev.add_argument("--json", action="store_true")
    p_rev.set_defaults(func=cmd_review)

    p_sb = sub.add_parser("sandbox-run", help="[Builder] Run an untrusted worker in a Holdout-stripped Docker/workspace sandbox & verify patch externally")
    p_sb.add_argument("--cmd", dest="worker_cmd", default=None, help="Raw shell command for the worker to execute inside the sandbox")
    p_sb.add_argument("--worker", dest="worker_preset", default=None, help="Standardized worker preset (claude, codex, gemini, aider, or factory.yaml workers.*)")
    p_sb.add_argument("--task", default=None, help="Natural-language task instruction passed to `--worker <preset>` (auto-injects AGENTS.md & NLSpec)")
    p_sb.add_argument("--dry-run-cmd", action="store_true", help="Print resolved command, deny rules, and preflight status without running sandbox")
    p_sb.add_argument("--list-workers", action="store_true", help="List available worker presets and binary/env readiness")
    p_sb.add_argument("--mode", choices=["auto", "docker", "workspace"], default="auto")
    p_sb.add_argument("--timeout", type=int, default=60)
    p_sb.add_argument("--apply", action="store_true", help="Apply verified patch to host repository ONLY if all outer gates pass")
    p_sb.add_argument("--skip-verify", action="store_true", help="Skip outer Blueprint verification (patch firewall still runs)")
    p_sb.add_argument("--no-telemetry", action="store_true")
    p_sb.add_argument("--json", action="store_true")
    p_sb.set_defaults(func=cmd_sandbox_run)

    p_d2 = sub.add_parser("day2-heal", help="[Operator/Day-2] Run closed-loop incident reproduction -> L3 Holdout proposal -> isolated sandbox heal")
    p_d2.add_argument("--incident", required=True, help="Path to IncidentSignal JSON file (see factory/templates/incident.example.json)")
    p_d2.add_argument("--cmd", dest="worker_cmd", default=None, help="Raw healing worker command executed inside physical sandbox")
    p_d2.add_argument("--worker", dest="worker_preset", default=None, help="Standardized worker preset (claude, codex, gemini, aider, or custom); auto-builds prompt from incident.json")
    p_d2.add_argument("--task", default=None, help="Optional extra task instruction appended to incident healing prompt")
    p_d2.add_argument("--dry-run-cmd", action="store_true", help="Print resolved healing worker command without executing")
    p_d2.add_argument("--mode", choices=["auto", "docker", "workspace"], default="auto")
    p_d2.add_argument("--timeout", type=int, default=60)
    p_d2.add_argument("--apply", action="store_true")
    p_d2.add_argument("--no-telemetry", action="store_true")
    p_d2.add_argument("--json", action="store_true")
    p_d2.set_defaults(func=cmd_day2_heal)

    p_q = sub.add_parser("queue", help="[Operator/Fleet] Run parallel isolated workers & gate admission via Speculative Semantic Merge Queue")
    p_q.add_argument("--manifest", required=True, help="Path to QueueTask manifest JSON (see factory/templates/queue-manifest.example.json)")
    p_q.add_argument("--mode", choices=["auto", "docker", "workspace"], default="auto")
    p_q.add_argument("--max-workers", type=int, default=4)
    p_q.add_argument("--apply", action="store_true", help="Apply admitted patches to host repo in admission order")
    p_q.add_argument("--no-telemetry", action="store_true")
    p_q.add_argument("--json", action="store_true")
    p_q.set_defaults(func=cmd_queue)

    p_tel = sub.add_parser("telemetry", help="[Operator] Show aggregated KPIs from Factory Run Ledger (.factory-runs/history.jsonl) + optional GitHub ARE sync")
    p_tel.add_argument("--ledger", default=None)
    p_tel.add_argument("--sync-github", action="store_true", help="Fetch merged GitHub PRs & Revert PRs via `gh` and sync into ARE Run Ledger")
    p_tel.add_argument("--repo", default=None, help="Optional GitHub `owner/repo` (defaults to origin remote)")
    p_tel.add_argument("--limit", type=int, default=100, help="Max merged PRs to inspect when syncing from GitHub")
    p_tel.add_argument("--fail-on-demote", action="store_true", help="Exit with code 2 if ARE governance recommends DEMOTE_AUTOMATION_IMMEDIATELY (for CI)")
    p_tel.add_argument("--json", action="store_true")
    p_tel.set_defaults(func=cmd_telemetry)

    p_doc = sub.add_parser("doctor", help="[Operator] Run full Dark Factory health & headroom diagnostics")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=cmd_doctor)

    p_lint = sub.add_parser("lint-spec", help="[Builder] Pre-flight check NLSpec for ambiguities before agent runs")
    p_lint.add_argument("--spec", default=None)
    p_lint.add_argument("--json", action="store_true")
    p_lint.set_defaults(func=cmd_lint_spec)

    p_tri = sub.add_parser("triage", help="[Builder] Preview Risk Tier (L0-L3) for planned changed paths")
    p_tri.add_argument("paths", nargs="+")
    p_tri.add_argument("--json", action="store_true")
    p_tri.set_defaults(func=cmd_triage)

    p_run = sub.add_parser("run", help="[Builder/Operator] Run 5-stage Dark Factory harness")
    p_run.add_argument("--changed", nargs="*", default=[])
    p_run.add_argument("--actor", choices=["agent", "operator"], default="agent")
    p_run.add_argument("--format", choices=["pretty", "brief", "json"], default="pretty")
    p_run.set_defaults(func=cmd_run)

    p_brief = sub.add_parser("brief", help="[Builder] Render 1-screen Human Stop Gate Decision Brief")
    p_brief.add_argument("--changed", nargs="*", default=[])
    p_brief.add_argument("--actor", choices=["agent", "operator"], default="agent")
    p_brief.set_defaults(func=cmd_brief)

    p_seal = sub.add_parser("seal", help="[Operator] Re-seal holdout/manifest.sha256 with audit diff")
    p_seal.add_argument("--json", action="store_true")
    p_seal.set_defaults(func=cmd_seal)

    p_scaf = sub.add_parser("scaffold-feature", help="[Operator] Print 4-layer checklist for a new feature")
    p_scaf.add_argument("name")
    p_scaf.set_defaults(func=cmd_scaffold_feature)

    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
