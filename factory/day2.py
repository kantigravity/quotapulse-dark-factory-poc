"""Day-2 Closed-Loop Feedback Engine & Factory Run Ledger Telemetry.

Closes the post-merge Dark Factory loop:
  1. Runtime Incident Intake   : Structured error / DTU chaos / invariant violation signal.
  2. Baseline Reproduction     : Verifies synthesized Day-2 Regression Probe FAILS before healing
                                 (0 worker tokens burned if not reproducible).
  3. L3 Operator Evolution     : Generates a separated `operator:harness-change` proposal
                                 (new Holdout scenario + Z3 Law clause + `./factory-ctl seal`)
                                 without ever exposing Holdout code to the coding worker.
  4. Physically Isolated Heal  : Runs the autonomous healing worker inside `factory/sandbox.py`
                                 (`docker --network none` or stripped `workspace`), passing ONLY
                                 a sanitized Holdout-free `incident.json`.
  5. Trusted Outer Gate        : Patch Firewall -> Full Blueprint (5-Stage Harness + 4 Specialists)
                                 -> Newly synthesized Day-2 Regression Probe.
  6. Factory Run Ledger        : Persists structured JSONL telemetry to `.factory-runs/history.jsonl`
                                 and computes live Dark Factory KPIs (Dark Auto-Merge Rate, MTTR,
                                 Specialist Block Rates, Docker vs Workspace Isolation Overhead).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER_PATH = ROOT / ".factory-runs" / "history.jsonl"

sys.path.insert(0, str(ROOT / "factory"))
import sandbox  # noqa: E402


@dataclass
class IncidentSignal:
    incident_id: str
    severity: str  # "SEV1" | "SEV2" | "SEV3"
    service: str
    error_code: str
    summary: str
    repro_trace: str
    violated_expectation: str
    suspected_files: List[str]
    regression_probe_code: str
    proposed_law_clause: str = ""
    dtu_snapshot: Dict[str, Any] = field(default_factory=dict)

    def to_sanitized_worker_brief(self) -> Dict[str, Any]:
        """Return Holdout-free incident context safe to mount read-only inside the worker sandbox."""
        return {
            "incident_id": self.incident_id,
            "severity": self.severity,
            "service": self.service,
            "error_code": self.error_code,
            "summary": self.summary,
            "repro_trace": self.repro_trace,
            "violated_expectation": self.violated_expectation,
            "suspected_files": list(self.suspected_files),
            "dtu_snapshot": dict(self.dtu_snapshot),
            "worker_rules": [
                "Modify ONLY files under app/.",
                "Do NOT rely on holdout/ or specs/laws/ (physically absent in sandbox).",
                "Preserve all pure-core purity rules, tenant locking, and integer-credit accounting.",
            ],
        }


# ---------------------------------------------------------------------------
# Factory Run Ledger (Telemetry Persistence & KPI Aggregation)
# ---------------------------------------------------------------------------


def record_run_telemetry(
    entry: Dict[str, Any],
    *,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> Dict[str, Any]:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **entry,
    }
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_run_ledger(ledger_path: Path = DEFAULT_LEDGER_PATH) -> List[Dict[str, Any]]:
    if not ledger_path.exists():
        return []
    entries: List[Dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def summarize_telemetry(ledger_path: Path = DEFAULT_LEDGER_PATH) -> Dict[str, Any]:
    entries = load_run_ledger(ledger_path)
    total = len(entries)
    if total == 0:
        return {
            "ledger_path": str(ledger_path),
            "total_runs": 0,
            "by_run_type": {},
            "by_decision": {},
            "by_isolation_mode": {},
            "dark_auto_merge_rate_pct": 0.0,
            "all_green_rate_pct": 0.0,
            "circuit_breaker_trips": 0,
            "specialist_blocks": {},
            "total_tokens": 0,
            "total_cost_usd": 0.0,
            "avg_duration_by_isolation_ms": {},
            "day2_runs": 0,
            "day2_healed": 0,
            "day2_avg_mttr_ms": None,
            "are_governance": evaluate_are_governance([]),
        }

    by_type: Dict[str, int] = {}
    by_decision: Dict[str, int] = {}
    by_iso: Dict[str, int] = {}
    iso_latencies: Dict[str, List[float]] = {}
    specialist_blocks: Dict[str, int] = {}
    cb_trips = 0
    total_tokens = 0
    total_cost = 0.0
    green_count = 0
    dark_auto_count = 0
    day2_mttrs: List[float] = []
    day2_runs = 0
    day2_healed = 0

    for e in entries:
        rt = str(e.get("run_type", "unknown"))
        by_type[rt] = by_type.get(rt, 0) + 1

        dec = str(e.get("decision", "UNKNOWN"))
        by_decision[dec] = by_decision.get(dec, 0) + 1
        if dec in ("AUTO_MERGE_APPROVED_DARK", "DAY2_HEAL_AUTO_APPROVED"):
            dark_auto_count += 1

        if e.get("all_green"):
            green_count += 1

        iso = str(e.get("isolation_mode", "none"))
        by_iso[iso] = by_iso.get(iso, 0) + 1
        if isinstance(e.get("duration_ms"), (int, float)):
            iso_latencies.setdefault(iso, []).append(float(e["duration_ms"]))

        if e.get("circuit_breaker_tripped"):
            cb_trips += 1

        for sp in e.get("specialist_blocked_by") or []:
            specialist_blocks[sp] = specialist_blocks.get(sp, 0) + 1

        total_tokens += int(e.get("tokens_used", 0))
        total_cost += float(e.get("estimated_cost_usd", 0.0))

        if rt == "day2_heal":
            day2_runs += 1
            if e.get("all_green"):
                day2_healed += 1
                if isinstance(e.get("duration_ms"), (int, float)):
                    day2_mttrs.append(float(e["duration_ms"]))

    avg_iso = {
        k: round(sum(vals) / len(vals), 1)
        for k, vals in iso_latencies.items()
        if vals
    }

    are_gov = evaluate_are_governance(entries)

    return {
        "ledger_path": str(ledger_path),
        "total_runs": total,
        "by_run_type": by_type,
        "by_decision": by_decision,
        "by_isolation_mode": by_iso,
        "dark_auto_merge_rate_pct": round((dark_auto_count / total) * 100.0, 1),
        "all_green_rate_pct": round((green_count / total) * 100.0, 1),
        "circuit_breaker_trips": cb_trips,
        "specialist_blocks": specialist_blocks,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 4),
        "avg_duration_by_isolation_ms": avg_iso,
        "day2_runs": day2_runs,
        "day2_healed": day2_healed,
        "day2_avg_mttr_ms": round(sum(day2_mttrs) / len(day2_mttrs), 1) if day2_mttrs else None,
        "are_governance": are_gov,
    }


def _iso_week_key(entry: Dict[str, Any]) -> str:
    if entry.get("week"):
        return str(entry["week"])
    ts = str(entry.get("timestamp_utc") or "")
    if len(ts) >= 10:
        try:
            d = datetime.strptime(ts[:10], "%Y-%m-%d").date()
            iso = d.isocalendar()
            return f"{iso.year}-W{iso.week:02d}"
        except ValueError:
            pass
    return "unknown"


def evaluate_are_governance(
    entries: List[Dict[str, Any]],
    *,
    max_weekly_revert_rate_pct: float = 5.0,
    demote_on_l0_incident: bool = True,
    consecutive_breach_weeks_to_demote: int = 2,
    clean_weeks_to_promote: int = 4,
) -> Dict[str, Any]:
    """Evaluate AI Reliability Engineering (ARE) error budget & auto-demotion/promotion triggers."""
    try:
        import factory_runner  # noqa: E402

        are_cfg = factory_runner.load_project_config().get("are") or {}
        if isinstance(are_cfg, dict):
            max_weekly_revert_rate_pct = float(are_cfg.get("maxWeeklyRevertRatePct", max_weekly_revert_rate_pct))
            demote_on_l0_incident = bool(are_cfg.get("demoteOnL0Incident", demote_on_l0_incident))
            consecutive_breach_weeks_to_demote = int(
                are_cfg.get("consecutiveBreachWeeksToDemote", consecutive_breach_weeks_to_demote)
            )
            clean_weeks_to_promote = int(are_cfg.get("cleanWeeksToPromote", clean_weeks_to_promote))
    except Exception:
        pass

    l0_incidents = 0
    weekly: Dict[str, Dict[str, int]] = {}
    for e in entries:
        tier = str(e.get("risk_tier", "")).upper()
        reverted = bool(e.get("reverted", False))
        post_inc = bool(e.get("post_merge_incident", False))
        if tier == "L0" and (reverted or post_inc):
            l0_incidents += 1
        wk = _iso_week_key(e)
        if wk == "unknown":
            continue
        bucket = weekly.setdefault(wk, {"runs": 0, "reverts": 0, "incidents": 0})
        bucket["runs"] += 1
        if reverted:
            bucket["reverts"] += 1
        if post_inc:
            bucket["incidents"] += 1

    weekly_summary: List[Dict[str, Any]] = []
    for wk in sorted(weekly):
        b = weekly[wk]
        rate = round((b["reverts"] / max(1, b["runs"])) * 100.0, 2)
        breached = rate > max_weekly_revert_rate_pct or b["incidents"] > 0
        weekly_summary.append(
            {
                "week": wk,
                "runs": b["runs"],
                "reverts": b["reverts"],
                "incidents": b["incidents"],
                "revert_rate_pct": rate,
                "breached": breached,
            }
        )

    consecutive_breach = 0
    for w in reversed(weekly_summary):
        if w["breached"]:
            consecutive_breach += 1
        else:
            break

    consecutive_clean = 0
    for w in reversed(weekly_summary):
        if not w["breached"] and w["runs"] > 0:
            consecutive_clean += 1
        else:
            break

    if demote_on_l0_incident and l0_incidents > 0:
        action = "DEMOTE_AUTOMATION_IMMEDIATELY"
        rationale = (
            f"L0 post-merge incident/revert detected ({l0_incidents} event(s)): "
            "immediately demote automation by 1 tier and audit risk classification."
        )
    elif consecutive_breach >= consecutive_breach_weeks_to_demote:
        action = "DEMOTE_AUTOMATION_IMMEDIATELY"
        rationale = (
            f"Error budget breached for {consecutive_breach} consecutive weeks "
            f"(threshold > {max_weekly_revert_rate_pct}% revert rate or post-merge incident): demote automation by 1 tier."
        )
    elif consecutive_clean >= clean_weeks_to_promote:
        action = "PROMOTE_CANDIDATE"
        rationale = (
            f"{consecutive_clean} consecutive clean weeks within error budget "
            f"(<= {max_weekly_revert_rate_pct}% revert rate, 0 L0 incidents): eligible to review autonomy promotion."
        )
    else:
        action = "HOLD"
        rationale = (
            f"Within ARE error budget (L0 incidents=0, consecutive breach weeks={consecutive_breach}, "
            f"clean weeks={consecutive_clean}/{clean_weeks_to_promote})."
        )

    return {
        "action": action,
        "rationale": rationale,
        "l0_post_merge_incidents": l0_incidents,
        "consecutive_breach_weeks": consecutive_breach,
        "consecutive_clean_weeks": consecutive_clean,
        "thresholds": {
            "max_weekly_revert_rate_pct": max_weekly_revert_rate_pct,
            "demote_on_l0_incident": demote_on_l0_incident,
            "consecutive_breach_weeks_to_demote": consecutive_breach_weeks_to_demote,
            "clean_weeks_to_promote": clean_weeks_to_promote,
        },
        "weekly": weekly_summary[-8:],
    }


def render_telemetry_pretty(summary: Dict[str, Any]) -> str:
    are = summary.get("are_governance") or {}
    lines = [
        "=== Software Dark Factory Run Ledger Telemetry ===",
        f"Ledger          : {summary['ledger_path']}",
        f"Total Runs      : {summary['total_runs']} (All-Green: {summary['all_green_rate_pct']}%, Dark Auto-Merge: {summary['dark_auto_merge_rate_pct']}%)",
        f"Run Types       : {summary['by_run_type']}",
        f"Decisions       : {summary['by_decision']}",
        f"Isolation Modes : {summary['by_isolation_mode']} | Avg ms: {summary['avg_duration_by_isolation_ms']}",
        f"Budget Totals   : {summary['total_tokens']} est. tokens | ${summary['total_cost_usd']:.4f} | CB trips: {summary['circuit_breaker_trips']}",
        f"Specialist BLOCK: {summary['specialist_blocks'] or 'none'}",
        f"Day-2 Healing   : {summary['day2_healed']}/{summary['day2_runs']} healed | Avg MTTR: {summary['day2_avg_mttr_ms']} ms",
        f"ARE Governance  : [{are.get('action', 'HOLD')}] {are.get('rationale', '')}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Day-2 Closed-Loop Feedback Orchestrator
# ---------------------------------------------------------------------------


def _run_baseline_probe(probe_code: str, repo_root: Path) -> Dict[str, Any]:
    python_exe = (
        str(repo_root / ".venv" / "bin" / "python3")
        if (repo_root / ".venv" / "bin" / "python3").exists()
        else sys.executable
    )
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="df-day2-repro-") as tmp:
        outer_dir = Path(tmp) / "baseline"
        outer_dir.mkdir()
        sandbox._copy_outer_verification_repo(repo_root, outer_dir)
        proc = subprocess.run(
            [python_exe, "-c", probe_code],
            cwd=outer_dir,
            env={**os.environ, "PYTHONPATH": str(outer_dir)},
            capture_output=True,
            text=True,
        )
    return {
        "failed_as_expected": proc.returncode != 0,
        "returncode": proc.returncode,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "stdout": proc.stdout.strip()[-500:],
        "stderr": proc.stderr.strip()[-500:],
    }


def build_operator_l3_proposal(incident: IncidentSignal) -> Dict[str, Any]:
    """Generate the separated L3 Operator PR package for Holdout + Law evolution."""
    safe_id = incident.incident_id.lower().replace("-", "_")
    return {
        "track": "L3_OPERATOR_HARNESS_EVOLUTION",
        "required_pr_label": "operator:harness-change",
        "required_actor": "operator",
        "target_holdout_scenario": f"S_DAY2_{safe_id}",
        "holdout_snippet": (
            f"# Day-2 Regression Scenario synthesized from {incident.incident_id} ({incident.error_code})\n"
            f"# Violated expectation: {incident.violated_expectation}\n"
            f"{incident.regression_probe_code.strip()}\n"
        ),
        "proposed_law_clause": incident.proposed_law_clause
        or f"Formalize invariant preventing {incident.error_code}: {incident.violated_expectation}",
        "post_edit_command": "./factory-ctl seal && ./factory-ctl run --actor operator --format pretty",
    }


def run_day2_loop(
    incident: IncidentSignal,
    worker_cmd: str,
    *,
    mode: str = "auto",
    timeout_seconds: int = 60,
    apply_on_pass: bool = False,
    repo_root: Path = ROOT,
    ledger_path: Optional[Path] = DEFAULT_LEDGER_PATH,
) -> Dict[str, Any]:
    """Execute the full Day-2 closed loop:
    Baseline Reproduction -> L3 Operator Evolution Proposal -> Physically Isolated L2 Healing
    -> Trusted Outer Blueprint + Day-2 Regression Probe -> Run Ledger Telemetry.
    """
    t0 = time.perf_counter()

    # Step 1: Confirm the incident actually reproduces on the current codebase (0 worker tokens if not!)
    baseline = _run_baseline_probe(incident.regression_probe_code, repo_root)
    l3_proposal = build_operator_l3_proposal(incident)

    if not baseline["failed_as_expected"]:
        total_ms = round((time.perf_counter() - t0) * 1000, 1)
        res = {
            "incident_id": incident.incident_id,
            "decision": "DAY2_INCIDENT_NOT_REPRODUCED",
            "all_green": False,
            "reproduced_before_fix": False,
            "isolation_mode": "none",
            "mttr_ms": total_ms,
            "baseline_reproduction": baseline,
            "operator_l3_proposal": l3_proposal,
            "sandbox_heal": None,
        }
        res["day2_receipt_sha256"] = hashlib.sha256(
            json.dumps(res, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return res

    # Step 2: Launch healing worker inside physical isolation sandbox with Holdout-free incident brief
    sanitized_brief = incident.to_sanitized_worker_brief()
    sb_res = sandbox.run_in_sandbox(
        worker_cmd,
        mode=mode,
        timeout_seconds=timeout_seconds,
        incident_payload=sanitized_brief,
        extra_probe_code=incident.regression_probe_code,
        apply_on_pass=apply_on_pass,
        repo_root=repo_root,
        verify_outer=True,
    )

    # Step 3: Synthesize Day-2 Decision preserving L2/L1 Human Stop Gate governance
    outer_bp = ((sb_res.get("outer_verification") or {}).get("blueprint")) or {}
    outer_probe = (sb_res.get("outer_verification") or {}).get("extra_probe") or {}
    risk_tier = (outer_bp.get("risk_assessment") or {}).get("risk_tier", "L2")
    spec_rev = outer_bp.get("specialist_review") or {}
    cb_snap = outer_bp.get("circuit_breaker") or {}

    if not sb_res["all_green"]:
        day2_decision = f"DAY2_HEAL_REJECTED ({sb_res['decision']})"
        all_green = False
    elif risk_tier in ("L0", "L1"):
        day2_decision = "DAY2_HEAL_AUTO_APPROVED"
        all_green = True
    else:
        day2_decision = "DAY2_HEAL_VERIFIED_AWAITING_L2_GATE"
        all_green = True

    mttr_ms = round((time.perf_counter() - t0) * 1000, 1)
    result = {
        "incident_id": incident.incident_id,
        "severity": incident.severity,
        "error_code": incident.error_code,
        "decision": day2_decision,
        "all_green": all_green,
        "reproduced_before_fix": True,
        "regression_fixed_after_patch": bool(outer_probe.get("passed", False)),
        "risk_tier": risk_tier,
        "isolation_mode": sb_res["isolation_mode"],
        "mttr_ms": mttr_ms,
        "baseline_reproduction": baseline,
        "operator_l3_proposal": l3_proposal,
        "sandbox_heal": sb_res,
    }
    result["day2_receipt_sha256"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    # Step 4: Persist structured telemetry in Run Ledger
    if ledger_path is not None:
        record_run_telemetry(
            {
                "run_type": "day2_heal",
                "incident_id": incident.incident_id,
                "decision": day2_decision,
                "risk_tier": risk_tier,
                "all_green": all_green,
                "isolation_mode": sb_res["isolation_mode"],
                "duration_ms": mttr_ms,
                "tokens_used": int(cb_snap.get("tokens_used", 0)),
                "estimated_cost_usd": float(cb_snap.get("estimated_cost_usd", 0.0)),
                "circuit_breaker_tripped": bool(cb_snap.get("tripped", False)),
                "specialist_blocked_by": list(spec_rev.get("blocked_by") or []),
                "specialist_warned_by": list(spec_rev.get("warned_by") or []),
                "receipt_sha256": result["day2_receipt_sha256"][:16],
            },
            ledger_path=ledger_path,
        )

    return result


def render_day2_brief(res: Dict[str, Any]) -> str:
    sb = res.get("sandbox_heal") or {}
    t = sb.get("timings_ms") or {}
    p = sb.get("patch") or {}
    l3 = res.get("operator_l3_proposal") or {}
    lines = [
        f"=== Software Dark Factory Day-2 Closed-Loop Brief ({res['incident_id']}) ===",
        f"Decision   : {res['decision']} (Risk: {res.get('risk_tier', 'N/A')}, MTTR: {res['mttr_ms']} ms)",
        f"Lifecycle  : Baseline Repro={'FAIL (Confirmed)' if res['reproduced_before_fix'] else 'NOT_REPRODUCED'} -> Isolated Heal ({res['isolation_mode']}) -> Regression Probe={'PASS' if res.get('regression_fixed_after_patch') else 'FAIL'}",
        f"Patch      : {p.get('changed_paths', [])} ({p.get('patch_bytes', 0)} B) | Firewall={'PASS' if p.get('firewall_passed') else 'BLOCK'}",
        f"Timings    : snapshot {t.get('snapshot_ms', 0)}ms | worker {t.get('worker_ms', 0)}ms | outer_verify {t.get('outer_verify_ms', 0)}ms",
        f"L3 Track   : Synthesized `{l3.get('target_holdout_scenario')}` (label: `{l3.get('required_pr_label')}`)",
        f"Receipt    : {res['day2_receipt_sha256'][:16]}",
    ]
    return "\n".join(lines)
