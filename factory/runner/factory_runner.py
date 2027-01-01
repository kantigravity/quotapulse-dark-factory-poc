"""Executable Dark Factory Harness Orchestrator (Config-Driven OFS Runner).

Reads target project paths & verification scripts dynamically from `factory/factory.yaml`
so the same Dark Factory engine works unchanged across QuotaPulse OR any custom target SaaS
generated via `./factory-ctl new-project`.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
FACTORY_YAML_PATH = ROOT / "factory" / "factory.yaml"
POLICY_PATH = ROOT / "factory" / "policies" / "boundary-policy.json"
MANIFEST_PATH = ROOT / "holdout" / "manifest.sha256"
VENV_PY = ROOT / ".venv" / "bin" / "python3"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable
HEADROOM_WARN_RATIO = 0.85

DEFAULT_PROJECT_CONFIG: Dict[str, Any] = {
    "coreDir": "app/core",
    "shellDir": "app/shell",
    "testsDir": "app/tests",
    "specPath": "specs/quota-pulse-spec.md",
    "formalScript": "specs/laws/credit_ledger_laws.py",
    "pbtTarget": "app/tests/test_core.py",
    "holdoutScript": "holdout/scenarios.py",
    "sealedFiles": [
        "holdout/scenarios.py",
        "specs/laws/credit_ledger_laws.py",
        "factory/policies/boundary-policy.json",
    ],
}


def load_project_config() -> Dict[str, Any]:
    """Load `project:` section from factory/factory.yaml with safe defaults."""
    cfg = dict(DEFAULT_PROJECT_CONFIG)
    if not FACTORY_YAML_PATH.exists():
        return cfg
    try:
        import yaml  # type: ignore

        raw = yaml.safe_load(FACTORY_YAML_PATH.read_text(encoding="utf-8")) or {}
        proj = raw.get("project")
        if isinstance(proj, dict):
            cfg.update(proj)
        rq = raw.get("reviewQuestions")
        if isinstance(rq, dict):
            cfg["reviewQuestions"] = rq
        for list_key in ("environmentAssumptions", "unverifiedScope"):
            val = raw.get(list_key)
            if isinstance(val, list):
                cfg[list_key] = [str(x) for x in val]
        are_cfg = raw.get("are")
        if isinstance(are_cfg, dict):
            cfg["are"] = are_cfg
    except Exception:
        # Allow running basic checks even before PyYAML is installed (e.g., pre-init doctor)
        pass
    return cfg


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_holdout_manifest() -> Dict[str, str]:
    cfg = load_project_config()
    targets: List[str] = list(cfg["sealedFiles"])
    lines = []
    hashes = {}
    for rel in targets:
        h = sha256_file(ROOT / rel)
        hashes[rel] = h
        lines.append(f"{h}  {rel}")
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return hashes


def stage_boundary(
    changed_paths: List[str] | None = None,
    actor: str = "agent",
) -> Tuple[bool, Dict[str, Any]]:
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    violations: List[str] = []
    operator_notes: List[str] = []

    if not MANIFEST_PATH.exists():
        violations.append("missing holdout/manifest.sha256 (run `./factory-ctl seal`)")
    else:
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            expected_hash, rel = line.split(None, 1)
            target_file = ROOT / rel
            if not target_file.exists():
                violations.append(f"SEALED_FILE_MISSING: {rel}")
                continue
            actual_hash = sha256_file(target_file)
            if actual_hash != expected_hash:
                violations.append(
                    f"TAMPER_DETECTED: {rel} hash mismatch "
                    f"(expected {expected_hash[:12]}, got {actual_hash[:12]}). "
                    f"Operator updates must run `./factory-ctl seal`."
                )

    if changed_paths:
        main_forbidden = policy.get("mainForbiddenPrefixes", ["explore/"])
        l3_touched: List[str] = []
        app_touched: List[str] = []
        for raw in changed_paths:
            p = raw[2:] if raw.startswith("./") else raw.lstrip("/")
            if p.startswith("app/"):
                app_touched.append(p)
            if any(p.startswith(pref) for pref in main_forbidden):
                violations.append(
                    f"EXPLORE_ARTIFACT_ON_MAIN: '{p}' belongs to disposable Exploration Studio and cannot merge to main "
                    f"(run `./factory-ctl graduate --from <bundle>` to distill specs/laws/holdout instead)"
                )
            elif any(p.startswith(pref) for pref in policy["agentForbiddenWritePrefixes"]):
                l3_touched.append(p)
                if actor == "operator":
                    operator_notes.append(
                        f"OPERATOR_L3_CHANGE: '{p}' modified in audited operator mode (requires L3 CODEOWNERS sign-off)"
                    )
                else:
                    violations.append(
                        f"BOUNDARY_VIOLATION: agent attempted write to protected path '{p}' "
                        f"(if you are a platform operator updating harness/laws, separate L3 changes into a dedicated Operator PR)"
                    )
        if l3_touched and app_touched:
            violations.append(
                f"OPERATOR_L3_APP_MIX_VIOLATION: L3 harness files ({', '.join(l3_touched[:3])}) "
                f"cannot be mixed with product implementation ({', '.join(app_touched[:3])}) in the same PR "
                f"(enforce 2-stage pipeline: merge Operator L3 PR first, then product PR)."
            )

    return len(violations) == 0, {
        "actor": actor,
        "violations": violations,
        "operator_notes": operator_notes,
    }


def stage_arch_fitness() -> Tuple[bool, Dict[str, Any]]:
    """Enforce Functional Core purity: zero forbidden I/O imports, line-count cap, & 85% headroom warning."""
    cfg = load_project_config()
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    forbidden = set(policy["forbiddenImportsInCore"])
    max_lines = int(policy["maxCoreFileLines"])
    warn_lines = int(max_lines * HEADROOM_WARN_RATIO)
    violations: List[str] = []
    warnings: List[str] = []
    checked_files: List[str] = []
    file_metrics: List[Dict[str, Any]] = []

    core_dir = ROOT / cfg["coreDir"]
    for py_file in sorted(core_dir.glob("*.py")):
        rel = str(py_file.relative_to(ROOT))
        checked_files.append(rel)
        text = py_file.read_text(encoding="utf-8")
        line_count = len(text.splitlines())
        pct = round((line_count / max_lines) * 100, 1)
        file_metrics.append({"file": rel, "lines": line_count, "max_lines": max_lines, "utilization_pct": pct})

        if line_count > max_lines:
            violations.append(f"FILE_TOO_LARGE: {rel} has {line_count} lines (max {max_lines})")
        elif line_count >= warn_lines:
            warnings.append(
                f"HEADROOM_WARNING: {rel} is at {line_count}/{max_lines} lines ({pct}%) — split pure module before next feature"
            )

        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in forbidden:
                        violations.append(f"PURE_CORE_VIOLATION: {rel} imports forbidden module '{alias.name}'")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in forbidden:
                    violations.append(f"PURE_CORE_VIOLATION: {rel} imports from forbidden module '{node.module}'")

    return len(violations) == 0, {
        "checked_files": checked_files,
        "file_metrics": file_metrics,
        "warnings": warnings,
        "violations": violations,
    }


def _run_subprocess(cmd: List[str]) -> Tuple[int, str, str, float]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    return proc.returncode, proc.stdout, proc.stderr, dt_ms


def audit_formal_script_integrity(code: str) -> List[str]:
    """Deterministic Z3 meta-audit on formal laws scripts (blocks placeholders, tautologies, vacuous proofs)."""
    violations: List[str] = []
    if "TODO(Operator-L3)" in code:
        violations.append("Z3_META_PLACEHOLDER: unfinished `TODO(Operator-L3)` placeholder in formal laws script")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"Z3_META_SYNTAX: SyntaxError L{exc.lineno}: {exc.msg}"]

    has_solver = False
    has_unsat = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "unsat":
            has_unsat = True
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "Solver":
                has_solver = True
            elif isinstance(fn, ast.Attribute) and fn.attr == "Solver":
                has_solver = True

            # Reject trivial contradictions: s.add(False) or s.add(x >= 0, x < 0)
            if isinstance(fn, ast.Attribute) and fn.attr == "add":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and arg.value is False:
                        violations.append(
                            f"Z3_META_TRIVIAL_CONTRADICTION: L{node.lineno} `add(False)` makes proof trivially UNSAT"
                        )
                if len(node.args) == 2 and all(isinstance(a, ast.Compare) for a in node.args):
                    c1, c2 = node.args[0], node.args[1]
                    if (
                        isinstance(c1, ast.Compare)
                        and isinstance(c2, ast.Compare)
                        and isinstance(c1.left, ast.Name)
                        and isinstance(c2.left, ast.Name)
                        and c1.left.id == c2.left.id
                        and len(c1.ops) == 1
                        and len(c2.ops) == 1
                        and {type(c1.ops[0]), type(c2.ops[0])}
                        in ({ast.GtE, ast.Lt}, {ast.Gt, ast.LtE}, {ast.Eq, ast.NotEq})
                    ):
                        violations.append(
                            f"Z3_META_TRIVIAL_CONTRADICTION: L{node.lineno} opposite constraints on `{c1.left.id}`"
                        )

            # Reject vacuous Implies(False, ...) and tautological Implies(..., True)
            if (isinstance(fn, ast.Name) and fn.id == "Implies") or (
                isinstance(fn, ast.Attribute) and fn.attr == "Implies"
            ):
                if len(node.args) >= 2:
                    pre, post = node.args[0], node.args[1]
                    if isinstance(pre, ast.Constant) and pre.value is False:
                        violations.append(f"Z3_META_VACUOUS: L{node.lineno} `Implies(False, ...)` is vacuously true")
                    if isinstance(post, ast.Constant) and post.value is True:
                        violations.append(f"Z3_META_TAUTOLOGY: L{node.lineno} `Implies(..., True)` is a tautology")

    if not (has_solver and has_unsat):
        violations.append("Z3_META_NO_SOLVER: formal script must invoke Z3 `Solver()` with `unsat` verification")
    return violations


def stage_formal() -> Tuple[bool, Dict[str, Any]]:
    cfg = load_project_config()
    scripts: List[str] = [cfg["formalScript"]]
    for extra in cfg.get("extraFormalScripts") or []:
        if isinstance(extra, str) and extra not in scripts:
            scripts.append(extra)

    meta_violations: List[str] = []
    all_proofs: List[Any] = []
    total_ms = 0.0
    all_ok = True
    primary_parsed: Dict[str, Any] = {}
    extra_results: List[Dict[str, Any]] = []

    for idx, script_rel in enumerate(scripts):
        formal_path = ROOT / script_rel
        if formal_path.is_file():
            m_viols = audit_formal_script_integrity(formal_path.read_text(encoding="utf-8"))
            meta_violations.extend(f"[{script_rel}] {v}" if idx > 0 else v for v in m_viols)
        else:
            meta_violations.append(f"Z3_META_MISSING: formal script not found: {script_rel}")
            all_ok = False
            continue

        code, out, err, dt_ms = _run_subprocess([PYTHON, script_rel])
        total_ms = round(total_ms + dt_ms, 1)
        try:
            parsed = json.loads(out)
        except Exception:
            parsed = {"raw_stdout": out, "raw_stderr": err}

        proofs = parsed.get("proofs") if isinstance(parsed, dict) else None
        if not proofs:
            meta_violations.append(f"Z3_META_EMPTY_PROOFS: formal script reported zero proved laws ({script_rel})")
        else:
            all_proofs.extend(proofs)
        if code != 0:
            all_ok = False

        if idx == 0:
            primary_parsed = parsed if isinstance(parsed, dict) else {"raw": parsed}
        else:
            extra_results.append({"script": script_rel, "passed": code == 0, "duration_ms": dt_ms, "result": parsed})

    combined_result = dict(primary_parsed)
    combined_result["proofs"] = all_proofs
    if extra_results:
        combined_result["extra_scripts"] = extra_results
        combined_result["all_proved"] = all_ok and bool(primary_parsed.get("all_proved", True))

    passed = all_ok and (len(meta_violations) == 0)
    return passed, {
        "duration_ms": total_ms,
        "meta_audit_passed": len(meta_violations) == 0,
        "meta_violations": meta_violations,
        "result": combined_result,
    }


def stage_pbt() -> Tuple[bool, Dict[str, Any]]:
    cfg = load_project_config()
    code, out, err, dt_ms = _run_subprocess([PYTHON, "-m", "pytest", cfg["pbtTarget"], "-q"])
    return code == 0, {"duration_ms": dt_ms, "stdout": out.strip(), "stderr": err.strip()}


def stage_holdout() -> Tuple[bool, Dict[str, Any]]:
    cfg = load_project_config()
    code, out, err, dt_ms = _run_subprocess([PYTHON, cfg["holdoutScript"]])
    try:
        parsed = json.loads(out)
    except Exception:
        parsed = {"raw_stdout": out, "raw_stderr": err}

    total_ms = dt_ms
    all_ok = code == 0
    extra_entries = cfg.get("extraHoldoutScripts") or []
    deferred: List[Dict[str, str]] = []
    extra_runs: List[Dict[str, Any]] = []

    if extra_entries and isinstance(parsed, dict):
        scenarios = list(parsed.get("scenarios") or [])
        passed_count = int(parsed.get("passed_count", 0))
        total_scenarios = int(parsed.get("total_scenarios", len(scenarios)))
        threshold = float(parsed.get("threshold", 0.95))

        for entry in extra_entries:
            if isinstance(entry, str):
                script_rel, when_exists = entry, None
            elif isinstance(entry, dict) and entry.get("script"):
                script_rel = str(entry["script"])
                when_exists = str(entry["whenExists"]) if entry.get("whenExists") else None
            else:
                continue

            if when_exists and not (ROOT / when_exists).exists():
                deferred.append({"script": script_rel, "whenExists": when_exists})
                continue

            ec, eout, eerr, edt = _run_subprocess([PYTHON, script_rel])
            total_ms = round(total_ms + edt, 1)
            try:
                eparsed = json.loads(eout)
            except Exception:
                eparsed = {"raw_stdout": eout, "raw_stderr": eerr, "passed": False}
            e_scenarios = eparsed.get("scenarios") if isinstance(eparsed, dict) else []
            if isinstance(e_scenarios, list):
                scenarios.extend(e_scenarios)
                passed_count += int(eparsed.get("passed_count", sum(1 for s in e_scenarios if s.get("passed"))))
                total_scenarios += int(eparsed.get("total_scenarios", len(e_scenarios)))
            if ec != 0:
                all_ok = False
            extra_runs.append({"script": script_rel, "passed": ec == 0, "duration_ms": edt})

        satisfaction = round(passed_count / max(1, total_scenarios), 4)
        parsed = dict(parsed)
        parsed["scenarios"] = scenarios
        parsed["passed_count"] = passed_count
        parsed["total_scenarios"] = total_scenarios
        parsed["satisfaction_score"] = satisfaction
        parsed["passed"] = all_ok and satisfaction >= threshold
        if extra_runs:
            parsed["extra_holdout_runs"] = extra_runs
        if deferred:
            parsed["deferred_holdouts"] = deferred
        all_ok = bool(parsed["passed"])

    artifact_gate_entries = cfg.get("extraArtifactGates") or []
    artifact_gate_runs: List[Dict[str, Any]] = []
    if artifact_gate_entries and isinstance(parsed, dict):
        scenarios = list(parsed.get("scenarios") or [])
        passed_count = int(parsed.get("passed_count", sum(1 for s in scenarios if s.get("passed"))))
        total_scenarios = int(parsed.get("total_scenarios", len(scenarios)))
        threshold = float(parsed.get("threshold", 0.95))

        for gate in artifact_gate_entries:
            if not isinstance(gate, dict):
                continue
            g_name = str(gate.get("name") or "artifact_gate")
            rep_rel = gate.get("reportJsonPath")
            cmd_str = gate.get("command")
            g_ok = False
            g_detail = ""
            g_dt = 0.0
            if cmd_str:
                ec, gout, gerr, g_dt = _run_subprocess(["/bin/bash", "-lc", str(cmd_str)])
                total_ms = round(total_ms + g_dt, 1)
                g_ok = ec == 0
                try:
                    gjson = json.loads(gout.strip().splitlines()[-1]) if gout.strip() else {}
                    if isinstance(gjson, dict) and "passed" in gjson:
                        g_ok = g_ok and bool(gjson["passed"])
                except Exception:
                    pass
                g_detail = f"command exit={ec}" + (f" ({gerr.strip()[:120]})" if not g_ok and gerr.strip() else "")
            elif rep_rel:
                rp = ROOT / str(rep_rel)
                if not rp.is_file():
                    g_ok = False
                    g_detail = f"Missing artifact report JSON: {rep_rel}"
                else:
                    try:
                        rdata = json.loads(rp.read_text(encoding="utf-8"))
                        g_ok = bool(rdata.get("passed"))
                        g_detail = (
                            f"{rep_rel}: passed={g_ok} "
                            f"({rdata.get('passed_count', '?')}/{rdata.get('checked_count', '?')})"
                        )
                    except Exception as exc:
                        g_ok = False
                        g_detail = f"Invalid JSON in {rep_rel}: {exc}"
            else:
                continue

            total_scenarios += 1
            if g_ok:
                passed_count += 1
            else:
                all_ok = False
            scenarios.append({"scenario": f"ARTIFACT_GATE:{g_name}", "passed": g_ok, "detail": g_detail})
            artifact_gate_runs.append({"name": g_name, "passed": g_ok, "detail": g_detail, "duration_ms": g_dt})

        satisfaction = round(passed_count / max(1, total_scenarios), 4)
        parsed = dict(parsed)
        parsed["scenarios"] = scenarios
        parsed["passed_count"] = passed_count
        parsed["total_scenarios"] = total_scenarios
        parsed["satisfaction_score"] = satisfaction
        parsed["artifact_gates"] = artifact_gate_runs
        parsed["passed"] = all_ok and satisfaction >= threshold
        all_ok = bool(parsed["passed"])

    return all_ok, {"duration_ms": total_ms, "result": parsed}


def run_pipeline(changed_paths: List[str] | None = None, actor: str = "agent") -> Dict[str, Any]:
    cfg = load_project_config()
    sys.path.insert(0, str(ROOT / "mcp-server"))
    from factory_mcp_server import classify_paths  # noqa: E402

    default_path = f"{cfg['shellDir']}/service.py"
    risk = classify_paths(changed_paths or [default_path])
    t_start = time.perf_counter()

    stages = {}
    all_green = True
    for name, fn in [
        ("boundary", lambda: stage_boundary(changed_paths, actor=actor)),
        ("arch", stage_arch_fitness),
        ("formal", stage_formal),
        ("pbt", stage_pbt),
        ("holdout", stage_holdout),
    ]:
        ok, detail = fn()
        stages[name] = {"passed": ok, **detail}
        if not ok:
            all_green = False

    total_ms = round((time.perf_counter() - t_start) * 1000, 1)
    if not all_green:
        decision = "REJECTED_BY_HARNESS"
    elif risk["risk_tier"] == "L3" and actor == "operator":
        decision = "OPERATOR_L3_AWAITING_REVIEW"
    elif risk["human_stop_gate_required"]:
        decision = "AWAITING_HUMAN_STOP_GATE"
    else:
        decision = "AUTO_MERGE_APPROVED_DARK"

    receipt_payload = {
        "decision": decision,
        "actor": actor,
        "changed_paths": list(changed_paths or [default_path]),
        "all_harness_green": all_green,
        "total_duration_ms": total_ms,
        "risk_assessment": risk,
        "stages": stages,
    }
    digest = hashlib.sha256(
        json.dumps(receipt_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    receipt_payload["receipt_sha256"] = digest
    return receipt_payload


def render_pretty_summary(data: Dict[str, Any]) -> str:
    """Compact human-readable CLI summary (replaces raw 200-line JSON dumps)."""
    risk = data["risk_assessment"]
    stages = data["stages"]
    holdout = stages["holdout"].get("result", {})
    formal = stages["formal"].get("result", {})
    mark = lambda ok: "PASS" if ok else "FAIL"

    lines = [
        "=== Software Dark Factory Harness ===",
        f"Decision : {data['decision']}  (Risk: {risk['risk_tier']}, Actor: {data.get('actor', 'agent')})",
        f"Duration : {data['total_duration_ms']} ms | Receipt: {data['receipt_sha256'][:16]}",
        "-" * 60,
        f"  [{mark(stages['boundary']['passed'])}] 1. Boundary & SHA-256  (violations={len(stages['boundary'].get('violations', []))})",
        f"  [{mark(stages['arch']['passed'])}] 2. Arch Fitness Core   (files={len(stages['arch'].get('checked_files', []))}, warnings={len(stages['arch'].get('warnings', []))})",
        f"  [{mark(stages['formal']['passed'])}] 3. Z3 Formal Proofs    (laws={len(formal.get('proofs', []))}, {stages['formal'].get('duration_ms', 0)} ms)",
        f"  [{mark(stages['pbt']['passed'])}] 4. Hypothesis PBT      ({stages['pbt'].get('duration_ms', 0)} ms)",
        f"  [{mark(stages['holdout']['passed'])}] 5. Holdout + DTU Chaos (satisfaction={holdout.get('satisfaction_score', 'N/A')}, {holdout.get('passed_count', 0)}/{holdout.get('total_scenarios', 0)})",
    ]
    for w in stages["arch"].get("warnings", []):
        lines.append(f"  [WARN] {w}")
    for v in (
        stages["boundary"].get("violations", [])
        + stages["arch"].get("violations", [])
        + stages["formal"].get("meta_violations", [])
    ):
        lines.append(f"  [ERR ] {v}")
    for sc in holdout.get("scenarios", []):
        if not sc.get("passed"):
            lines.append(f"  [HOLD] {sc['scenario']}: {sc['detail']}")
    return "\n".join(lines)


def _build_human_review_questions(data: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Select strictly human-only review questions (never asking what deterministic gates already verify)."""
    risk = data.get("risk_assessment") or {}
    raw_paths = list(data.get("changed_paths") or [])
    if not raw_paths:
        raw_paths = [
            r.split(": ", 1)[1].strip()
            for r in risk.get("reasons", [])
            if isinstance(r, str) and ": " in r
        ]
    paths = [(p[2:] if p.startswith("./") else p.lstrip("/")) for p in raw_paths]

    l3_prefixes = ("holdout/", "specs/laws/", "factory/policies/", "factory/hooks/")
    gov_prefixes = ("factory/", "mcp-server/", ".github/", "specs/adr/")
    domain_prefixes = ("app/core/",)

    has_l3 = risk.get("risk_tier") == "L3" or any(p.startswith(l3_prefixes) for p in paths)
    has_domain = any(
        p.startswith(domain_prefixes) or (p.startswith("specs/") and p.endswith("-spec.md"))
        for p in paths
    )
    has_gov = any(
        (p.startswith(gov_prefixes) or p == "CODEOWNERS") and not p.startswith(l3_prefixes)
        for p in paths
    )

    if has_l3:
        return (
            "人間のみが判断できる3つの問い（Operator L3 — 機械検査できない現実妥当性と運用判断）",
            [
                "  1. **現実リスクの代表性**: 追加・変更された Z3 法則や Holdout シナリオは、現実の業務リスク・障害モードを抜け漏れなく表現しているか？",
                "  2. **境界変更の運用上の正当性**: なぜ今この不変条件・ポリシー・フック境界を変更するのか、その目的と運用負荷のトレードオフは妥当か？",
                "  3. **抜け道・過剰制約の設計バランス**: 将来の AI ワーカーに対して仕様ゲーム化の抜け道や、開発を止める過剰制約を生まないか？",
            ],
        )
    if has_gov and not has_domain:
        return (
            "人間のみが判断できる3つの問い（ファクトリー基盤 — 組織統治と運用 ROI を確認）",
            [
                "  1. **統治方針とリスク許容度**: チーム・組織の方針として、L0/L1 無人自動マージと L2/L3 人間承認の線引きは妥当か？",
                "  2. **人的迂回リスク（摩擦設計）**: 運用者や開発者が面倒でルールを回避（例: `--no-verify` 等）したくなる過剰摩擦や新たな抜け道を生まないか？",
                "  3. **複雑性と横展開 ROI**: この変更による基盤の複雑化は、将来の保守コスト（Harness Tax）と他プロダクト横展開価値に見合うか？",
            ],
        )
    if has_gov and has_domain:
        return (
            "人間のみが判断できる3つの問い（ドメイン仕様＋ファクトリー基盤の複合変更を確認）",
            [
                "  1. **業務仕様と顧客期待の一致**: 変更された仕様・振る舞いは、実際の顧客契約や業務フローの期待とズレていないか？",
                "  2. **原則の特例化チェック**: 今回 1 件のプロダクト都合のために、ファクトリー全体の安全原則を特例で曲げていないか？",
                "  3. **同時マージの合理的理由**: ドメイン変更と基盤変更を別 PR に分割せず、今回あえて同一 PR に含める合理的理由があるか？",
            ],
        )
    cfg = load_project_config()
    custom_rq = cfg.get("reviewQuestions") if isinstance(cfg.get("reviewQuestions"), dict) else {}
    custom_title = custom_rq.get("domainTitle") if isinstance(custom_rq.get("domainTitle"), str) else None
    custom_items = custom_rq.get("domainItems") if isinstance(custom_rq.get("domainItems"), list) else None
    if custom_items:
        formatted = [
            f"  {idx}. {item}" if not str(item).lstrip().startswith(f"{idx}.") else f"  {str(item).lstrip()}"
            for idx, item in enumerate(custom_items[:5], start=1)
        ]
        return (
            custom_title or "人間のみが判断できる3つの問い（コード細部ではなく業務意図・顧客契約を確認）",
            formatted,
        )
    return (
        "人間のみが判断できる3つの問い（コード細部ではなく業務意図・顧客契約を確認）",
        [
            "  1. **顧客契約・法務との合致**: 課金丸め規則・タイムゾーン境界・返金方針の決定値は、実際の利用規約・請求期待と一致しているか？",
            "  2. **既存機能との業務フロー違和感**: 新規/変更ロジックを既存 API と併用したとき、仕様書に書き忘れた顧客体験上の違和感がないか？",
            "  3. **外部契約と後方互換性**: 公開 API 仕様・エラー挙動・テナント権限モデルに意図しない破壊的変化や権限拡大が含まれていないか？",
        ],
    )


def render_decision_brief(
    data: Dict[str, Any],
    spec_lint: Dict[str, Any] | None = None,
    specialist_review: Dict[str, Any] | None = None,
) -> str:
    """1-Screen Human Stop Gate Decision Brief (for PR comments & Tech Lead CLI review)."""
    risk = data["risk_assessment"]
    stages = data["stages"]
    holdout = stages["holdout"].get("result", {})
    formal = stages["formal"].get("result", {})
    icon = lambda ok: "✅ PASS" if ok else "❌ FAIL"

    decision_badge = {
        "AUTO_MERGE_APPROVED_DARK": "🟢 `AUTO_MERGE_APPROVED_DARK`（L0/L1 自動マージ可・人間レビュー不要）",
        "AWAITING_HUMAN_STOP_GATE": "🟡 `AWAITING_HUMAN_STOP_GATE`（L2 仕様意図の人間承認待ち）",
        "OPERATOR_L3_AWAITING_REVIEW": "🟠 `OPERATOR_L3_AWAITING_REVIEW`（運営者L3ハーネス変更・CODEOWNERS承認待ち）",
        "REJECTED_BY_HARNESS": "🔴 `REJECTED_BY_HARNESS`（ハーネス却下・自動修復が必要）",
        "REJECTED_BY_SPECIALIST_REVIEW": "🔴 `REJECTED_BY_SPECIALIST_REVIEW`（専門レビューエージェント却下）",
        "CIRCUIT_BREAKER_TRIPPED": "🛑 `CIRCUIT_BREAKER_TRIPPED`（コスト/リトライ上限到達・人間エスカレーション）",
    }.get(data["decision"], data["decision"])

    proved_laws = [p["law"] for p in formal.get("proofs", []) if p.get("proved")]
    lines = [
        "## 🏭 Dark Factory Decision Brief",
        "",
        f"- **Decision**: {decision_badge}",
        f"- **Risk Tier**: `{risk['risk_tier']}` | **Actor**: `{data.get('actor', 'agent')}` | **Duration**: `{data['total_duration_ms']} ms`",
        f"- **Receipt SHA-256**: `{data['receipt_sha256']}`",
        "",
        "### ✅ 1. 機械検証済み（人間がコード1行ずつ確認しなくてよい領域）",
        "",
        "| Stage | Result | Verified Guarantee |",
        "| :--- | :---: | :--- |",
        f"| Boundary & SHA-256 | {icon(stages['boundary']['passed'])} | Holdout・Laws改ざんゼロ / 書き込み境界・L3↔`app/` 2段階分離遵守 |",
        f"| Arch Fitness (Pure Core) | {icon(stages['arch']['passed'])} | `app/core/` I/Oゼロ・行数上限内 ({len(stages['arch'].get('checked_files', []))} files) |",
        f"| Formal Proof (Z3 SMT) | {icon(stages['formal']['passed'])} | 全整数入力で不変条件証明＋Z3恒真/空虚メタ監査 ({', '.join(proved_laws) or 'FAILED'}) |",
        f"| Stateful PBT (Hypothesis) | {icon(stages['pbt']['passed'])} | ランダム操作列のステートフル不変性 ({stages['pbt'].get('duration_ms', 0)} ms) |",
        f"| Holdout E2E + DTU Chaos | {icon(stages['holdout']['passed'])} | Satisfaction `{holdout.get('satisfaction_score', 'N/A')}` ({holdout.get('passed_count', 0)}/{holdout.get('total_scenarios', 0)}) |",
        "",
    ]

    if specialist_review is not None:
        st_icon = {"APPROVE": "✅ APPROVE", "WARN": "⚠️ WARN", "BLOCK": "🛑 BLOCK"}
        lines.extend(
            [
                f"### 🤖 2. 並列専門レビューエージェント結果（{specialist_review['parallel_wall_ms']} ms / {specialist_review['total_estimated_tokens']} est. tokens）",
                "",
                "| Specialist | Verdict | Summary |",
                "| :--- | :---: | :--- |",
            ]
        )
        for v in specialist_review.get("verdicts", []):
            lines.append(f"| `{v['specialist']}` | {st_icon.get(v['status'], v['status'])} | {v['summary']} |")
        lines.append("")

    lines.extend(["### 🧠 3. 人間が確認・判断すべきポイント（ここだけ見る）", ""])

    if not data["all_harness_green"] or (specialist_review is not None and not specialist_review["passed"]):
        lines.append("- **自動ゲートが失敗しています**（人間レビュー前にエージェント/実装側で修復してください）:")
        for v in (
            stages["boundary"].get("violations", [])
            + stages["arch"].get("violations", [])
            + stages["formal"].get("meta_violations", [])
        ):
            lines.append(f"  - ⛔ `{v}`")
        for sc in holdout.get("scenarios", []):
            if not sc.get("passed"):
                lines.append(f"  - ⛔ Holdout `{sc['scenario']}`: {sc['detail']}")
        if specialist_review is not None:
            for sv in specialist_review.get("verdicts", []):
                for f in sv.get("findings", []):
                    if f["severity"] == "BLOCK":
                        lines.append(f"  - 🛑 [{sv['specialist']}/{f['rule']}] `{f['file']}:{f['line']}` {f['message']}")
    elif risk["human_stop_gate_required"]:
        q_title, q_items = _build_human_review_questions(data)
        lines.extend(
            [
                "- **ストップゲート発火理由**:",
                *[f"  - {r}" for r in risk.get("reasons", [])],
                f"- **{q_title}**:",
                *q_items,
            ]
        )
    else:
        lines.append("- **人間判断は不要です（L0/L1）**: 全5層ハーネス＋4専門レビューが通過しており、このまま自動マージ可能です。")

    cfg = load_project_config()
    unverified_items = list(
        cfg.get("unverifiedScope")
        or [
            "セマンティック認可・Web境界脆弱性（IDOR / CSRF / SSRF）は自動検証の射程外",
            "実外部 SaaS API の本番挙動・負荷・UI 操作性は DTU モックで代替しており未検証",
        ]
    )
    changed_non_py = [
        (p[2:] if p.startswith("./") else p.lstrip("/"))
        for p in (data.get("changed_paths") or [])
        if not p.endswith(".py")
    ]
    if changed_non_py:
        preview = ", ".join(f"`{p}`" for p in changed_non_py[:5])
        suffix = f" ほか {len(changed_non_py) - 5} 件" if len(changed_non_py) > 5 else ""
        unverified_items.append(f"非 Python 変更ファイル（{preview}{suffix}）の実運用挙動は Z3/PBT 対象外")

    env_assumptions = list(cfg.get("environmentAssumptions") or [])
    lines.extend(["", "### 🔍 4. Unverified Scope & 証明前提（機械検証の射程外）", ""])
    lines.append("- **Unverified（自動検証で保証されない領域）**:")
    for item in unverified_items:
        lines.append(f"  - {item}")
    if env_assumptions:
        lines.append("- **Environment Assumptions（この前提が変わると既存 Z3/Holdout 証明は無効化）**:")
        for a in env_assumptions:
            lines.append(f"  - {a}")

    arch_warns = stages["arch"].get("warnings", [])
    if arch_warns:
        lines.append("\n### ⚠️ 5. 運営者向け早期警告（Arch Fitness 余力監視）")
        for w in arch_warns:
            lines.append(f"- `{w}`")

    if spec_lint is not None:
        lines.append(
            f"\n### 📋 Spec Pre-Flight Readiness: `{spec_lint['readiness_score']}/100` "
            f"(blockers: {len(spec_lint['blockers'])}, warnings: {len(spec_lint['warnings'])})"
        )
        for b in spec_lint["blockers"][:3]:
            lines.append(f"- ⚠️ {b['message']}")

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Software Dark Factory Runner")
    parser.add_argument("--init-manifest", action="store_true", help="Generate tamper-evident holdout manifest")
    parser.add_argument("--stage", choices=["all", "boundary", "arch", "formal", "pbt", "holdout"], default="all")
    parser.add_argument("--changed", nargs="*", default=None, help="Simulated changed paths for risk/boundary evaluation")
    parser.add_argument("--actor", choices=["agent", "operator"], default="agent", help="Actor role for L3 boundary handling")
    parser.add_argument("--format", choices=["json", "pretty", "brief"], default="json", help="Output format")
    parser.add_argument("--trace", default=None, help="Optional JSONL path to append convergence loop telemetry")
    args = parser.parse_args()

    if args.init_manifest:
        hashes = write_holdout_manifest()
        print(json.dumps({"manifest_written": str(MANIFEST_PATH), "hashes": hashes}, indent=2))
        return

    if args.stage == "all":
        res = run_pipeline(args.changed, actor=args.actor)
        if args.trace:
            trace_path = Path(args.trace)
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp": round(time.time(), 3),
                "decision": res["decision"],
                "actor": res["actor"],
                "all_harness_green": res["all_harness_green"],
                "total_duration_ms": res["total_duration_ms"],
                "risk_tier": res["risk_assessment"]["risk_tier"],
                "stage_passed": {k: v["passed"] for k, v in res["stages"].items()},
                "failed_stages": [k for k, v in res["stages"].items() if not v["passed"]],
                "satisfaction_score": res["stages"]["holdout"].get("result", {}).get("satisfaction_score"),
                "receipt_sha256": res["receipt_sha256"],
            }
            with trace_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

        if args.format == "pretty":
            print(render_pretty_summary(res))
        elif args.format == "brief":
            sys.path.insert(0, str(ROOT / "factory"))
            import spec_linter  # noqa: E402

            cfg = load_project_config()
            print(render_decision_brief(res, spec_linter.lint_spec(ROOT / cfg["specPath"])))
        else:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["all_harness_green"] else 1)

    fn_map = {
        "boundary": lambda: stage_boundary(args.changed, actor=args.actor),
        "arch": stage_arch_fitness,
        "formal": stage_formal,
        "pbt": stage_pbt,
        "holdout": stage_holdout,
    }
    ok, detail = fn_map[args.stage]()
    print(json.dumps({"stage": args.stage, "passed": ok, **detail}, ensure_ascii=False, indent=2))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
