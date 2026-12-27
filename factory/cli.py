"""Unified Dark Factory CLI (`factory-ctl`) for Factory Operators & Factory Users.

Operator commands:
  - doctor           : Full factory health check (venv, Z3, hooks, manifest, MCP boundary, Arch headroom, Harness Tax)
  - seal             : Re-seal tamper-evident SHA-256 manifest with diff summary (Operator L3 workflow)
  - scaffold-feature : Print a 4-layer Dark Factory checklist for adding a new SaaS requirement safely

User (Product Engineer / Tech Lead / PM) commands:
  - lint-spec        : Pre-flight check on specs/quota-pulse-spec.md BEFORE burning agent tokens
  - triage           : Preview Risk Tier (L0-L3) and Stop Gate requirement for planned file edits
  - run              : Run 5-stage Dark Factory harness with human-friendly `--format pretty|brief|json`
  - brief            : Generate a 1-screen Human Stop Gate Decision Brief (what's proved vs what needs human judgment)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "mcp-server"))

import factory_mcp_server  # noqa: E402
import factory_runner  # noqa: E402
import spec_linter  # noqa: E402


def _fmt_status(ok: bool, warn: bool = False) -> str:
    if not ok:
        return "[FAIL]"
    return "[WARN]" if warn else "[PASS]"


def cmd_doctor(_args: argparse.Namespace) -> int:
    """Operator UX: 1-command factory health & headroom diagnostic."""
    checks: List[Dict[str, Any]] = []
    overall_ok = True

    # 1. Toolchain & venv
    venv_py = ROOT / ".venv" / "bin" / "python3"
    checks.append(
        {
            "check": "Python venv & verification stack",
            "ok": venv_py.exists(),
            "detail": str(venv_py) if venv_py.exists() else "Missing .venv — run setup",
        }
    )

    # 2. Git pre-commit hook installed
    hook_path = ROOT / ".git" / "hooks" / "pre-commit"
    hook_ok = hook_path.exists() and bool(hook_path.stat().st_mode & 0o111)
    checks.append(
        {
            "check": "Git pre-commit boundary hook",
            "ok": hook_ok,
            "detail": "Installed & executable" if hook_ok else "Missing .git/hooks/pre-commit",
        }
    )

    # 3. Holdout tamper manifest integrity
    b_ok, b_detail = factory_runner.stage_boundary(changed_paths=None)
    checks.append(
        {
            "check": "Holdout/Laws SHA-256 tamper seal",
            "ok": b_ok,
            "detail": "All sealed files intact" if b_ok else "; ".join(b_detail["violations"]),
        }
    )

    # 4. Architecture Fitness & Early-Warning Headroom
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

    # 5. Live MCP Server least-privilege self-test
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

    # 6. Spec Pre-Flight readiness
    lint = spec_linter.lint_spec()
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

    # 7. Harness Tax ratio snapshot
    prod_loc = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for sub in ("core", "shell")
        for p in (ROOT / "app" / sub).glob("*.py")
    )
    harness_loc = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for p in (
            list((ROOT / "specs").rglob("*.md"))
            + list((ROOT / "specs" / "laws").glob("*"))
            + list((ROOT / "dtu").glob("*.py"))
            + list((ROOT / "holdout").glob("*.py"))
            + list((ROOT / "factory").rglob("*.py"))
            + list((ROOT / "mcp-server").glob("*.py"))
        )
        if p.is_file()
    )
    ratio = round(harness_loc / max(1, prod_loc), 2)
    checks.append(
        {
            "check": "Harness Tax (Infra+Spec+DTU+Holdout / Prod LOC)",
            "ok": True,
            "warn": ratio > 2.5,
            "detail": f"{harness_loc} / {prod_loc} LOC ({ratio}x)",
        }
    )

    print("=== QuotaPulse Dark Factory Doctor (Operator Health Check) ===")
    for item in checks:
        if not item["ok"]:
            overall_ok = False
        badge = _fmt_status(item["ok"], item.get("warn", False))
        print(f"  {badge} {item['check']}: {item['detail']}")

    if _args.json:
        print(json.dumps({"healthy": overall_ok, "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if overall_ok else 1


def cmd_lint_spec(args: argparse.Namespace) -> int:
    """User UX: Pre-Flight check before launching coding agents."""
    path = Path(args.spec) if args.spec else spec_linter.DEFAULT_SPEC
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
    res = factory_runner.run_pipeline(
        changed_paths=args.changed or None,
        actor=args.actor,
    )
    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.format == "brief":
        lint = spec_linter.lint_spec()
        print(factory_runner.render_decision_brief(res, lint))
    else:
        print(factory_runner.render_pretty_summary(res))
    return 0 if res["all_harness_green"] else 1


def cmd_brief(args: argparse.Namespace) -> int:
    """User UX: 1-screen Human Stop Gate Decision Brief."""
    res = factory_runner.run_pipeline(changed_paths=args.changed or None, actor=args.actor)
    lint = spec_linter.lint_spec()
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
    print(
        f"""=== Dark Factory Feature Checklist: `{slug}` ===

1. [User / PM — Spec First] `specs/quota-pulse-spec.md`
   - 機能要件・公開関数シグネチャ・例外型・`idempotency_key` 規約を明記
   - 課金/丸め規則/タイムゾーン境界の曖昧性をゼロ化 (`./factory-ctl lint-spec` で100点確認)
   - **重要**: 既存APIとのクロス整合性（Cross-API Invariant）を必ず1項目書く

2. [Operator — Formal Laws (L3)] `specs/laws/credit_ledger_laws.py`
   - 新不変条件 `LAW-N` のZ3帰納証明 + 実装適合性チェックを追加

3. [Operator — Hidden Holdout & DTU (L3)] `holdout/scenarios.py`
   - 正常系 + 外部DTU障害（429/503/重複Webhook）+ 並列レース + クロスAPI整合性シナリオを追加
   - `./factory-ctl seal` で SHA-256 マニフェストを更新し、**L3ハーネスPRとして先行マージ**

4. [Autonomous Worker — Implementation (L1/L2)] `app/**`
   - エージェントには `specs/` と `app/` のみ公開し、`./factory-ctl run --format pretty` がグリーンになるまで自律収束させる
   - L2変更時は `./factory-ctl brief` の **Human Decision Brief** のみを確認して承認・マージ
"""
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="factory-ctl",
        description="QuotaPulse Software Dark Factory Unified CLI (Operator & User UX)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="[Operator] Run full Dark Factory health & headroom diagnostics")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=cmd_doctor)

    p_lint = sub.add_parser("lint-spec", help="[User] Pre-flight check NLSpec for ambiguities before agent runs")
    p_lint.add_argument("--spec", default=None)
    p_lint.add_argument("--json", action="store_true")
    p_lint.set_defaults(func=cmd_lint_spec)

    p_tri = sub.add_parser("triage", help="[User] Preview Risk Tier (L0-L3) for planned changed paths")
    p_tri.add_argument("paths", nargs="+")
    p_tri.add_argument("--json", action="store_true")
    p_tri.set_defaults(func=cmd_triage)

    p_run = sub.add_parser("run", help="[User/Operator] Run 5-stage Dark Factory harness")
    p_run.add_argument("--changed", nargs="*", default=[])
    p_run.add_argument("--actor", choices=["agent", "operator"], default="agent")
    p_run.add_argument("--format", choices=["pretty", "brief", "json"], default="pretty")
    p_run.set_defaults(func=cmd_run)

    p_brief = sub.add_parser("brief", help="[User] Render 1-screen Human Stop Gate Decision Brief")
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
