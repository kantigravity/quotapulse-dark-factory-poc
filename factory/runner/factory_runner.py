"""Executable Dark Factory Harness Orchestrator (OFS-inspired Runner).

Runs all 5 verification stages defined in factory/factory.yaml:
  1. Boundary & Holdout Tamper Check (Hook/Policy)
  2. Architecture Fitness Functions (Pure Functional Core enforcement)
  3. Formal Invariant Verification (Z3 SMT Solver)
  4. Unit + Stateful Property-Based Testing (pytest + Hypothesis)
  5. Holdout Black-Box E2E Scenarios + Digital Twin Universe (Satisfaction Score)
And evaluates Risk Tier (L0-L3) + Human Stop Gate requirement.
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
POLICY_PATH = ROOT / "factory" / "policies" / "boundary-policy.json"
MANIFEST_PATH = ROOT / "holdout" / "manifest.sha256"
VENV_PY = ROOT / ".venv" / "bin" / "python3"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_holdout_manifest() -> Dict[str, str]:
    targets = [
        "holdout/scenarios.py",
        "specs/laws/credit_ledger_laws.py",
        "factory/policies/boundary-policy.json",
    ]
    lines = []
    hashes = {}
    for rel in targets:
        h = sha256_file(ROOT / rel)
        hashes[rel] = h
        lines.append(f"{h}  {rel}")
    MANIFEST_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return hashes


def stage_boundary(changed_paths: List[str] | None = None) -> Tuple[bool, Dict[str, Any]]:
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    violations: List[str] = []

    # 1. Verify tamper-evident SHA-256 manifest for holdout/laws/policy
    if not MANIFEST_PATH.exists():
        violations.append("missing holdout/manifest.sha256")
    else:
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            expected_hash, rel = line.split(None, 1)
            actual_hash = sha256_file(ROOT / rel)
            if actual_hash != expected_hash:
                violations.append(f"TAMPER_DETECTED: {rel} hash mismatch (expected {expected_hash[:12]}, got {actual_hash[:12]})")

    # 2. Verify changed paths against agent write boundary
    if changed_paths:
        for raw in changed_paths:
            p = raw.lstrip("./")
            if any(p.startswith(pref) for pref in policy["agentForbiddenWritePrefixes"]):
                violations.append(f"BOUNDARY_VIOLATION: agent attempted write to protected path '{p}'")

    return len(violations) == 0, {"violations": violations}


def stage_arch_fitness() -> Tuple[bool, Dict[str, Any]]:
    """Enforce Functional Core purity: zero forbidden I/O imports & line-count cap."""
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    forbidden = set(policy["forbiddenImportsInCore"])
    max_lines = int(policy["maxCoreFileLines"])
    violations: List[str] = []
    checked_files: List[str] = []

    for py_file in sorted((ROOT / "app" / "core").glob("*.py")):
        rel = str(py_file.relative_to(ROOT))
        checked_files.append(rel)
        text = py_file.read_text(encoding="utf-8")
        lines = text.splitlines()
        if len(lines) > max_lines:
            violations.append(f"FILE_TOO_LARGE: {rel} has {len(lines)} lines (max {max_lines})")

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

    return len(violations) == 0, {"checked_files": checked_files, "violations": violations}


def _run_subprocess(cmd: List[str]) -> Tuple[int, str, str, float]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    return proc.returncode, proc.stdout, proc.stderr, dt_ms


def stage_formal() -> Tuple[bool, Dict[str, Any]]:
    code, out, err, dt_ms = _run_subprocess([PYTHON, "specs/laws/credit_ledger_laws.py"])
    try:
        parsed = json.loads(out)
    except Exception:
        parsed = {"raw_stdout": out, "raw_stderr": err}
    return code == 0, {"duration_ms": dt_ms, "result": parsed}


def stage_pbt() -> Tuple[bool, Dict[str, Any]]:
    code, out, err, dt_ms = _run_subprocess([PYTHON, "-m", "pytest", "app/tests/test_core.py", "-q"])
    return code == 0, {"duration_ms": dt_ms, "stdout": out.strip(), "stderr": err.strip()}


def stage_holdout() -> Tuple[bool, Dict[str, Any]]:
    code, out, err, dt_ms = _run_subprocess([PYTHON, "holdout/scenarios.py"])
    try:
        parsed = json.loads(out)
    except Exception:
        parsed = {"raw_stdout": out, "raw_stderr": err}
    return code == 0, {"duration_ms": dt_ms, "result": parsed}


def run_pipeline(changed_paths: List[str] | None = None) -> Dict[str, Any]:
    sys.path.insert(0, str(ROOT / "mcp-server"))
    from factory_mcp_server import classify_paths  # noqa: E402

    risk = classify_paths(changed_paths or ["app/shell/service.py"])
    t_start = time.perf_counter()

    stages = {}
    all_green = True
    for name, fn in [
        ("boundary", lambda: stage_boundary(changed_paths)),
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
    elif risk["human_stop_gate_required"]:
        decision = "AWAITING_HUMAN_STOP_GATE"
    else:
        decision = "AUTO_MERGE_APPROVED_DARK"

    receipt_payload = {
        "decision": decision,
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


def main() -> None:
    parser = argparse.ArgumentParser(description="QuotaPulse Software Dark Factory Runner")
    parser.add_argument("--init-manifest", action="store_true", help="Generate tamper-evident holdout manifest")
    parser.add_argument("--stage", choices=["all", "boundary", "arch", "formal", "pbt", "holdout"], default="all")
    parser.add_argument("--changed", nargs="*", default=None, help="Simulated changed paths for risk/boundary evaluation")
    parser.add_argument("--trace", default=None, help="Optional JSONL path to append convergence loop telemetry")
    args = parser.parse_args()

    if args.init_manifest:
        hashes = write_holdout_manifest()
        print(json.dumps({"manifest_written": str(MANIFEST_PATH), "hashes": hashes}, indent=2))
        return

    if args.stage == "all":
        res = run_pipeline(args.changed)
        if args.trace:
            trace_path = Path(args.trace)
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp": round(time.time(), 3),
                "decision": res["decision"],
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
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["all_harness_green"] else 1)

    fn_map = {
        "boundary": lambda: stage_boundary(args.changed),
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
