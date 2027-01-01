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


def _detect_github_repo(repo_root: Path = ROOT) -> Optional[str]:
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    url = proc.stdout.strip()
    import re

    m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$", url)
    return m.group(1) if m else None


def _extract_label_names(raw_labels: Any) -> List[str]:
    out: List[str] = []
    for item in raw_labels or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]))
    return out


def _risk_tier_from_labels(labels: List[str]) -> str:
    lows = [lbl.lower() for lbl in labels]
    if any("l3" in l or "operator:harness-change" in l for l in lows):
        return "L3"
    if any("l2" in l for l in lows):
        return "L2"
    if any("l1" in l for l in lows):
        return "L1"
    if any("l0" in l for l in lows):
        return "L0"
    return "UNKNOWN"


def _detect_revert_and_target(pr: Dict[str, Any], commit_to_pr: Dict[str, int]) -> tuple[bool, Optional[int]]:
    import re

    title = str(pr.get("title") or "").strip()
    body = str(pr.get("body") or "")
    labels = [l.lower() for l in _extract_label_names(pr.get("labels"))]

    is_revert = (
        bool(re.match(r"^(?:revert\b|\[revert\])", title, re.IGNORECASE))
        or any(l in ("revert", "rollback") for l in labels)
    )
    if not is_revert:
        return False, None

    # 1) Explicit "Reverts owner/repo#18" or "Reverts #18" in PR body
    m_body = re.search(r"\breverts?\s+(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#(\d+)", body, re.IGNORECASE)
    if m_body:
        return True, int(m_body.group(1))

    # 2) GitHub default squash-revert title: `Revert "... (#18)"`
    m_title = re.search(r"\(#(\d+)\)", title)
    if m_title:
        return True, int(m_title.group(1))

    # 3) "This reverts commit <sha>" matched against earlier merged PR commit (any 7-40 char prefix)
    m_sha = re.search(r"reverts\s+commit\s+([0-9a-f]{7,40})", body, re.IGNORECASE)
    if m_sha:
        sha = m_sha.group(1).lower()
        if sha in commit_to_pr:
            return True, commit_to_pr[sha]
        prefix_hits = {num for oid, num in commit_to_pr.items() if oid.startswith(sha)}
        if len(prefix_hits) == 1:
            return True, next(iter(prefix_hits))

    return True, None


def _is_incident_pr(pr: Dict[str, Any]) -> bool:
    import re

    title = str(pr.get("title") or "").strip()
    labels = [l.lower() for l in _extract_label_names(pr.get("labels"))]
    if any(l in ("incident", "hotfix", "sev1", "sev2", "post-merge-incident") for l in labels):
        return True
    return bool(re.match(r"^(?:hotfix|incident)\s*[:(]|^\[(?:hotfix|incident)\]", title, re.IGNORECASE))


def parse_github_pr_are_events(
    prs: List[Dict[str, Any]],
    *,
    repo: str = "github",
) -> List[Dict[str, Any]]:
    """Convert GitHub merged PR records into normalized ARE telemetry ledger entries.

    Revert PRs are attributed back to the original merged PR's `risk_tier` (so reverting an L0
    auto-merged PR immediately increments `l0_post_merge_incidents` and triggers auto-demotion).
    """
    pr_by_num: Dict[int, Dict[str, Any]] = {}
    commit_to_pr: Dict[str, int] = {}
    for pr in prs:
        num = pr.get("number")
        if num is None:
            continue
        inum = int(num)
        pr_by_num[inum] = pr
        mc = pr.get("mergeCommit")
        oid = str(mc.get("oid") if isinstance(mc, dict) else (mc or "")).strip().lower()
        if oid:
            commit_to_pr[oid] = inum

    # Pass 1: Identify revert PRs and attribute them to their original PR numbers
    reverted_targets: Dict[int, int] = {}  # original_pr -> reverting_pr
    attributed_revert_prs: set[int] = set()
    unmatched_revert_prs: set[int] = set()
    for inum, pr in pr_by_num.items():
        is_rev, target_num = _detect_revert_and_target(pr, commit_to_pr)
        if not is_rev:
            continue
        if target_num is not None and target_num in pr_by_num and target_num != inum:
            reverted_targets[target_num] = inum
            attributed_revert_prs.add(inum)
        else:
            unmatched_revert_prs.add(inum)

    # Pass 2: Emit normalized ledger entries
    events: List[Dict[str, Any]] = []
    for inum in sorted(pr_by_num):
        if inum in attributed_revert_prs:
            continue
        pr = pr_by_num[inum]
        labels = _extract_label_names(pr.get("labels"))
        tier = _risk_tier_from_labels(labels)
        merged_at = str(pr.get("mergedAt") or "")
        ts = merged_at[:19] + "+00:00" if len(merged_at) >= 19 and merged_at.endswith("Z") else (merged_at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
        reverted = (inum in reverted_targets) or (inum in unmatched_revert_prs)
        post_inc = _is_incident_pr(pr)
        if tier in ("L0", "L1") and not reverted and not post_inc:
            decision = "AUTO_MERGE_APPROVED_DARK"
        elif tier == "L3":
            decision = "OPERATOR_L3_MERGED"
        else:
            decision = "HUMAN_APPROVED_MERGED"

        events.append(
            {
                "timestamp_utc": ts,
                "run_type": "github_pr_merge",
                "github_pr_key": f"{repo}#{inum}",
                "pr_number": inum,
                "pr_title": str(pr.get("title") or "")[:120],
                "pr_url": str(pr.get("url") or ""),
                "risk_tier": tier,
                "decision": decision,
                "all_green": not reverted and not post_inc,
                "reverted": reverted,
                "reverted_by_pr": reverted_targets.get(inum),
                "post_merge_incident": post_inc,
                "isolation_mode": "github-ci",
            }
        )
    return events


def sync_github_are_ledger(
    *,
    repo: Optional[str] = None,
    limit: int = 100,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    repo_root: Path = ROOT,
    prs_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Fetch merged PRs from GitHub via `gh`, deduplicate into Run Ledger, and evaluate ARE governance."""
    resolved_repo = repo or _detect_github_repo(repo_root) or "local/repo"
    if prs_override is not None:
        prs = list(prs_override)
    else:
        cmd = [
            "gh",
            "pr",
            "list",
            "--repo",
            resolved_repo,
            "--state",
            "merged",
            "--limit",
            str(limit),
            "--json",
            "number,title,labels,mergedAt,body,url,mergeCommit",
        ]
        proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"gh pr list failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
        prs = json.loads(proc.stdout or "[]")

    new_events = parse_github_pr_are_events(prs, repo=resolved_repo)
    existing = load_run_ledger(ledger_path)

    existing_by_key: Dict[str, int] = {}
    for idx, entry in enumerate(existing):
        k = entry.get("github_pr_key")
        if k:
            existing_by_key[str(k)] = idx

    added = 0
    updated = 0
    for ev in new_events:
        k = str(ev["github_pr_key"])
        if k in existing_by_key:
            idx = existing_by_key[k]
            if existing[idx] != ev:
                existing[idx] = ev
                updated += 1
        else:
            existing.append(ev)
            existing_by_key[k] = len(existing) - 1
            added += 1

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ledger_path.with_suffix(".jsonl.tmp")
    tmp_path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in existing),
        encoding="utf-8",
    )
    tmp_path.replace(ledger_path)

    summary = summarize_telemetry(ledger_path)
    revert_count = sum(1 for e in new_events if e.get("reverted"))
    l0_reverts = sum(1 for e in new_events if e.get("reverted") and e.get("risk_tier") == "L0")
    return {
        "synced_repo": resolved_repo,
        "fetched_prs": len(prs),
        "normalized_events": len(new_events),
        "added_entries": added,
        "updated_entries": updated,
        "revert_events_detected": revert_count,
        "l0_reverts_detected": l0_reverts,
        "summary": summary,
    }


def render_telemetry_pretty(summary: Dict[str, Any], sync_info: Optional[Dict[str, Any]] = None) -> str:
    are = summary.get("are_governance") or {}
    lines = [
        "=== Software Dark Factory Run Ledger Telemetry ===",
        f"Ledger          : {summary['ledger_path']}",
    ]
    if sync_info:
        lines.append(
            f"GitHub ARE Sync : {sync_info['synced_repo']} (fetched={sync_info['fetched_prs']} PRs, "
            f"+{sync_info['added_entries']} added, ~{sync_info['updated_entries']} updated, "
            f"reverts={sync_info['revert_events_detected']}, L0_reverts={sync_info['l0_reverts_detected']})"
        )
    lines.extend(
        [
            f"Total Runs      : {summary['total_runs']} (All-Green: {summary['all_green_rate_pct']}%, Dark Auto-Merge: {summary['dark_auto_merge_rate_pct']}%)",
            f"Run Types       : {summary['by_run_type']}",
            f"Decisions       : {summary['by_decision']}",
            f"Isolation Modes : {summary['by_isolation_mode']} | Avg ms: {summary['avg_duration_by_isolation_ms']}",
            f"Budget Totals   : {summary['total_tokens']} est. tokens | ${summary['total_cost_usd']:.4f} | CB trips: {summary['circuit_breaker_trips']}",
            f"Specialist BLOCK: {summary['specialist_blocks'] or 'none'}",
            f"Day-2 Healing   : {summary['day2_healed']}/{summary['day2_runs']} healed | Avg MTTR: {summary['day2_avg_mttr_ms']} ms",
            f"ARE Governance  : [{are.get('action', 'HOLD')}] {are.get('rationale', '')}",
        ]
    )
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
