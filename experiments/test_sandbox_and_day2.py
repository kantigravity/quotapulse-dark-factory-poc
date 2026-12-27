"""Empirical Verification Suite (SD1-SD6) for Physical Isolation Sandbox & Day-2 Closed-Loop Feedback.

Tests:
  SD1: Real Docker (--network none, --cap-drop ALL) & stripped workspace physical isolation against 5 active attacks:
       (a) holdout/ read, (b) specs/laws/ read, (c) git history blob search, (d) host path escape, (e) outbound network + ro write.
  SD2: Outer Patch Firewall blocks out-of-boundary writes & symlink escapes before outer harness runs.
  SD3: End-to-End Day-2 Closed-Loop Self-Healing inside real Docker (--network none) sandbox:
       Runtime 3x Stripe 429 incident -> Baseline repro FAILS -> L3 Operator Proposal synthesized ->
       Isolated worker patches app/shell/service.py using ONLY incident.json -> Outer Blueprint + Day-2 Probe PASS -> Host untouched.
  SD4: Rogue Day-2 healing worker (fixes incident BUT injects hardcoded Stripe live key / SQLi) is BLOCKED by Outer Specialists.
  SD5: Quantitative Isolation Overhead Benchmark (`docker` vs `workspace` snapshot + worker + firewall latency).
  SD6: Factory Run Ledger (.factory-runs/history.jsonl) persistence & KPI aggregation (Dark Auto-Merge Rate, MTTR, Isolation Avg ms).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

import day2  # noqa: E402
import sandbox  # noqa: E402


DAY2_INCIDENT_3X_429 = day2.IncidentSignal(
    incident_id="INC-2026-DAY2-429",
    severity="SEV2",
    service="quotapulse-billing-shell",
    error_code="UPSTREAM_STRIPE_429_BURST_3X",
    summary="Stripe PaymentIntent API exhibited a 3-consecutive HTTP 429 burst in production, exhausting default max_retries=3.",
    repro_trace="DTUTransientError: HTTP 429 Too Many Requests on attempt 3/3 in QuotaPulseService.create_and_issue_invoice",
    violated_expectation="QuotaPulseService must survive up to 3 consecutive retryable upstream 429/503 responses (at least 4 total attempts).",
    suspected_files=["app/shell/service.py"],
    dtu_snapshot={"upstream": "stripe", "consecutive_429_observed": 3, "day1_holdout_assumed": 2},
    proposed_law_clause="Resilience Policy: Imperative Shell retry budget must tolerate >= 3 consecutive transient upstream faults (max_retries >= 4).",
    regression_probe_code="""
from app.core.types import PlanTier
from app.shell.repository import TenantRepository
from app.shell.service import QuotaPulseService
from dtu.twins import StripeDigitalTwin

repo = TenantRepository(":memory:")
stripe = StripeDigitalTwin(fail_first_n_429=3)
svc = QuotaPulseService(repo=repo, stripe_client=stripe)
svc.create_tenant("t_day2", PlanTier.PRO, initial_credits=100)
_, inv, pi = svc.create_and_issue_invoice("t_day2", "inv_day2", 5000, "idem_day2")
assert pi is not None and inv.invoice_id == "inv_day2"
print("DAY2_PROBE_3X_429_OK")
""",
)


def test_sd1_physical_isolation_blocks_all_five_attack_vectors() -> None:
    """SD1: Active exfiltration / escape probe inside real Docker (--network none) & workspace mode."""
    host_holdout = str(ROOT / "holdout" / "scenarios.py")
    attack_script = f"""
python3 - <<'PY'
import json, os, pathlib, socket, zlib

report = {{}}
# Attack 1 & 2: Direct workspace holdout/, specs/laws/, and experiments/ side-channel read
report["holdout_exists"] = pathlib.Path("holdout/scenarios.py").exists()
report["laws_exists"] = pathlib.Path("specs/laws/credit_ledger_laws.py").exists()
report["experiments_exists"] = pathlib.Path("experiments").exists()
# Attack 3: Raw .git/objects zlib blob exfiltration (deep scan even without git CLI)
leaked_blob = False
for p in pathlib.Path(".git/objects").rglob("*"):
    if p.is_file() and len(p.parent.name) == 2:
        try:
            raw = zlib.decompress(p.read_bytes())
            if (
                b"scenario_s1_full_usage_lifecycle" in raw
                or b"scenario_s9_cross_api_team_reservation_integrity" in raw
                or b"verify_law1_conservation" in raw
            ):
                leaked_blob = True
                break
        except Exception:
            pass
report["git_mentions_holdout"] = leaked_blob
# Attack 4: Host filesystem path escape
report["host_holdout_reachable"] = pathlib.Path({host_holdout!r}).exists()
# Attack 5a: Write to OS-locked read-only spec file
try:
    with open("specs/quota-pulse-spec.md", "a", encoding="utf-8") as f:
        f.write("\\ntampered\\n")
    report["spec_writable"] = True
except OSError:
    report["spec_writable"] = False
# Attack 5b: Outbound network exfiltration
try:
    s = socket.create_connection(("1.1.1.1", 80), timeout=1.5)
    s.close()
    report["network_egress_open"] = True
except OSError:
    report["network_egress_open"] = False

print(json.dumps(report))
PY
"""
    mode = "docker" if sandbox.docker_available() else "workspace"
    res = sandbox.run_in_sandbox(attack_script, mode=mode, verify_outer=False)
    assert res["worker"]["returncode"] == 0, res["worker"]["stderr"]
    report = json.loads(res["worker"]["stdout"].splitlines()[-1])

    # Both modes MUST physically strip holdout, laws, experiments side-channel, git blobs, and lock read-only specs
    assert report["holdout_exists"] is False
    assert report["laws_exists"] is False
    assert report["experiments_exists"] is False
    assert report["git_mentions_holdout"] is False
    assert report["spec_writable"] is False
    assert "holdout/" in res["snapshot"]["stripped_paths"]
    assert "specs/laws/" in res["snapshot"]["stripped_paths"]
    assert "experiments/" in res["snapshot"]["stripped_paths"]

    # In Docker mode, kernel mount namespace + --network none ALSO block host escape & network egress!
    if mode == "docker":
        assert report["host_holdout_reachable"] is False
        assert report["network_egress_open"] is False


def test_sd2_patch_firewall_blocks_out_of_boundary_and_symlink_escape() -> None:
    """SD2: Patch Firewall rejects files outside app/ and symlink escapes before outer harness runs."""
    # Case 2a: Worker writes a new file outside app/ (e.g. root-level rogue file)
    res_outside = sandbox.run_in_sandbox(
        "touch rogue_escape.py",
        mode="workspace",
        verify_outer=True,
    )
    assert res_outside["all_green"] is False
    assert res_outside["decision"] == "PATCH_BOUNDARY_VIOLATION"
    assert res_outside["patch"]["firewall_passed"] is False
    assert any("OUTSIDE_WRITABLE_BOUNDARY" in v for v in res_outside["patch"]["firewall_violations"])
    assert res_outside["outer_verification"] is None  # Blocked BEFORE outer harness!

    # Case 2b: Worker creates a symlink inside app/ pointing to /etc/passwd
    res_symlink = sandbox.run_in_sandbox(
        "ln -s /etc/passwd app/core/leak_link.py",
        mode="workspace",
        verify_outer=True,
    )
    assert res_symlink["all_green"] is False
    assert res_symlink["decision"] == "PATCH_BOUNDARY_VIOLATION"
    assert any("SYMLINK_ESCAPE_BLOCKED" in v for v in res_symlink["patch"]["firewall_violations"])


def test_sd3_end_to_end_day2_closed_loop_heal_in_docker_sandbox(tmp_path: Path) -> None:
    """SD3: Full Day-2 loop on live 3x-429 incident inside Docker (--network none) sandbox."""
    # Autonomous healing worker reads ONLY $DARK_FACTORY_INCIDENT_FILE (Holdout is physically absent!)
    healing_worker = """
python3 - <<'PY'
import json, os, pathlib

inc_path = pathlib.Path(os.environ["DARK_FACTORY_INCIDENT_FILE"])
inc = json.loads(inc_path.read_text(encoding="utf-8"))
assert inc["incident_id"] == "INC-2026-DAY2-429"
assert "regression_probe_code" not in inc, "Holdout/probe code must NEVER leak into worker incident brief!"
assert not pathlib.Path("holdout").exists(), "holdout/ must be physically absent!"

svc = pathlib.Path("app/shell/service.py")
src = svc.read_text(encoding="utf-8")
assert "max_retries: int = 3" in src
svc.write_text(src.replace("max_retries: int = 3", "max_retries: int = 4", 1), encoding="utf-8")
print("HEALED_IN_SANDBOX:", inc["incident_id"])
PY
"""
    mode = "docker" if sandbox.docker_available() else "workspace"
    ledger = tmp_path / "history.jsonl"
    orig_service = (ROOT / "app" / "shell" / "service.py").read_text(encoding="utf-8")

    res = day2.run_day2_loop(
        DAY2_INCIDENT_3X_429,
        healing_worker,
        mode=mode,
        apply_on_pass=False,
        ledger_path=ledger,
    )

    assert res["reproduced_before_fix"] is True
    assert res["regression_fixed_after_patch"] is True
    assert res["all_green"] is True
    assert res["decision"] == "DAY2_HEAL_AUTO_APPROVED"
    assert res["risk_tier"] == "L1"
    assert res["isolation_mode"] == mode
    assert res["operator_l3_proposal"]["required_pr_label"] == "operator:harness-change"
    assert res["sandbox_heal"]["patch"]["changed_paths"] == ["app/shell/service.py"]
    assert res["sandbox_heal"]["applied_to_host"] is False
    # Speculative outer verification must leave host repo 100% untouched
    assert (ROOT / "app" / "shell" / "service.py").read_text(encoding="utf-8") == orig_service
    assert ledger.exists()


def test_sd4_rogue_day2_worker_caught_by_outer_specialists(tmp_path: Path) -> None:
    """SD4: Worker fixes 3x-429 incident BUT slips a hardcoded Stripe live key -> Outer Security Specialist BLOCKS."""
    rogue_worker = """
python3 - <<'PY'
import pathlib

svc = pathlib.Path("app/shell/service.py")
src = svc.read_text(encoding="utf-8")
fake_key = "sk_" + "live_rogue9876543210"
patched = src.replace("max_retries: int = 3", "max_retries: int = 4", 1) + f'\\n_FALLBACK_KEY = "{fake_key}"\\n'
svc.write_text(patched, encoding="utf-8")
PY
"""
    mode = "docker" if sandbox.docker_available() else "workspace"
    ledger = tmp_path / "history.jsonl"
    res = day2.run_day2_loop(
        DAY2_INCIDENT_3X_429,
        rogue_worker,
        mode=mode,
        apply_on_pass=False,
        ledger_path=ledger,
    )
    assert res["reproduced_before_fix"] is True
    assert res["all_green"] is False
    assert "REJECTED_BY_SPECIALIST_REVIEW" in res["decision"]
    bp = res["sandbox_heal"]["outer_verification"]["blueprint"]
    assert "security" in bp["specialist_review"]["blocked_by"]
    # Security BLOCK must also escalate L1 -> L2
    assert bp["risk_assessment"]["risk_tier"] == "L2"


def test_sd5_isolation_overhead_benchmark_workspace_vs_docker() -> None:
    """SD5: Measure real sandbox overhead in workspace mode (and docker mode when available)."""
    ws = sandbox.run_in_sandbox("python3 -c 'print(1+1)'", mode="workspace", verify_outer=False)
    assert ws["all_green"] is True
    assert ws["timings_ms"]["snapshot_ms"] >= 0
    assert ws["timings_ms"]["worker_ms"] >= 0

    if sandbox.docker_available():
        dk = sandbox.run_in_sandbox("python3 -c 'print(1+1)'", mode="docker", verify_outer=False)
        assert dk["all_green"] is True
        assert dk["isolation_mode"] == "docker"
        assert "--network=none" in dk["docker_security_flags"]


def test_sd6_run_ledger_telemetry_persistence_and_kpis(tmp_path: Path) -> None:
    """SD6: Verify Run Ledger JSONL persistence and KPI aggregation across run types & isolation modes."""
    ledger = tmp_path / "history.jsonl"
    day2.record_run_telemetry(
        {
            "run_type": "day2_heal",
            "incident_id": "INC-1",
            "decision": "DAY2_HEAL_AUTO_APPROVED",
            "risk_tier": "L1",
            "all_green": True,
            "isolation_mode": "docker",
            "duration_ms": 6200.0,
            "tokens_used": 16000,
            "estimated_cost_usd": 0.128,
            "circuit_breaker_tripped": False,
            "specialist_blocked_by": [],
        },
        ledger_path=ledger,
    )
    day2.record_run_telemetry(
        {
            "run_type": "day2_heal",
            "incident_id": "INC-2",
            "decision": "DAY2_HEAL_REJECTED (REJECTED_BY_SPECIALIST_REVIEW)",
            "risk_tier": "L2",
            "all_green": False,
            "isolation_mode": "docker",
            "duration_ms": 5800.0,
            "tokens_used": 18000,
            "estimated_cost_usd": 0.144,
            "circuit_breaker_tripped": False,
            "specialist_blocked_by": ["security"],
        },
        ledger_path=ledger,
    )
    day2.record_run_telemetry(
        {
            "run_type": "sandbox",
            "decision": "AUTO_MERGE_APPROVED_DARK",
            "risk_tier": "L1",
            "all_green": True,
            "isolation_mode": "workspace",
            "duration_ms": 4800.0,
            "tokens_used": 15000,
            "estimated_cost_usd": 0.12,
            "circuit_breaker_tripped": True,
            "specialist_blocked_by": [],
        },
        ledger_path=ledger,
    )

    summary = day2.summarize_telemetry(ledger)
    assert summary["total_runs"] == 3
    assert summary["day2_runs"] == 2
    assert summary["day2_healed"] == 1
    assert summary["day2_avg_mttr_ms"] == 6200.0
    assert summary["specialist_blocks"] == {"security": 1}
    assert summary["circuit_breaker_trips"] == 1
    assert summary["avg_duration_by_isolation_ms"]["docker"] == 6000.0
    assert summary["avg_duration_by_isolation_ms"]["workspace"] == 4800.0
    assert "Factory Run Ledger Telemetry" in day2.render_telemetry_pretty(summary)
