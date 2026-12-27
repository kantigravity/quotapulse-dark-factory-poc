"""Deterministic Blueprint Orchestrator with Cost & Retry Circuit Breaker.

Inspired by Stripe Minions' Blueprints (interleaving zero-token deterministic nodes
with bounded agent/review nodes) and OpenAI's parallel specialist review pipeline.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
BLUEPRINT_PATH = ROOT / "factory" / "blueprints" / "default-feature.yaml"
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "mcp-server"))

import factory_mcp_server  # noqa: E402
import factory_runner  # noqa: E402
import reviewers  # noqa: E402
import spec_linter  # noqa: E402


@dataclass
class CircuitBreakerBudget:
    max_iterations: int = 3
    max_estimated_tokens: int = 120_000
    max_cost_usd: float = 1.50
    max_wall_seconds: float = 120.0
    usd_per_1k_tokens: float = 0.008


@dataclass
class CircuitBreaker:
    budget: CircuitBreakerBudget
    iterations_used: int = 0
    tokens_used: int = 0
    started_at: float = field(default_factory=time.perf_counter)
    tripped_reason: Optional[str] = None

    @property
    def elapsed_seconds(self) -> float:
        return round(time.perf_counter() - self.started_at, 3)

    @property
    def estimated_cost_usd(self) -> float:
        return round((self.tokens_used / 1000.0) * self.budget.usd_per_1k_tokens, 5)

    def record(self, *, add_iteration: bool = False, tokens: int = 0) -> Optional[str]:
        if add_iteration:
            self.iterations_used += 1
        self.tokens_used += max(0, tokens)
        return self.check()

    def check(self) -> Optional[str]:
        if self.tripped_reason:
            return self.tripped_reason
        if self.iterations_used > self.budget.max_iterations:
            self.tripped_reason = (
                f"MAX_ITERATIONS_EXCEEDED: {self.iterations_used} > {self.budget.max_iterations}"
            )
        elif self.tokens_used > self.budget.max_estimated_tokens:
            self.tripped_reason = (
                f"MAX_TOKENS_EXCEEDED: {self.tokens_used} > {self.budget.max_estimated_tokens}"
            )
        elif self.estimated_cost_usd > self.budget.max_cost_usd:
            self.tripped_reason = (
                f"MAX_COST_USD_EXCEEDED: ${self.estimated_cost_usd:.4f} > ${self.budget.max_cost_usd:.2f}"
            )
        elif self.elapsed_seconds > self.budget.max_wall_seconds:
            self.tripped_reason = (
                f"MAX_WALL_SECONDS_EXCEEDED: {self.elapsed_seconds}s > {self.budget.max_wall_seconds}s"
            )
        return self.tripped_reason

    def snapshot(self) -> Dict[str, Any]:
        return {
            "tripped": self.tripped_reason is not None,
            "tripped_reason": self.tripped_reason,
            "iterations_used": self.iterations_used,
            "max_iterations": self.budget.max_iterations,
            "tokens_used": self.tokens_used,
            "max_estimated_tokens": self.budget.max_estimated_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "max_cost_usd": self.budget.max_cost_usd,
            "elapsed_seconds": self.elapsed_seconds,
            "max_wall_seconds": self.budget.max_wall_seconds,
        }


def load_blueprint_budget(blueprint_path: Path = BLUEPRINT_PATH) -> CircuitBreakerBudget:
    if not blueprint_path.exists():
        return CircuitBreakerBudget()
    try:
        import yaml  # type: ignore

        raw = yaml.safe_load(blueprint_path.read_text(encoding="utf-8")) or {}
        cb = raw.get("circuitBreaker") or {}
        return CircuitBreakerBudget(
            max_iterations=int(cb.get("maxIterations", 3)),
            max_estimated_tokens=int(cb.get("maxEstimatedTokens", 120_000)),
            max_cost_usd=float(cb.get("maxCostUsd", 1.50)),
            max_wall_seconds=float(cb.get("maxWallSeconds", 120.0)),
            usd_per_1k_tokens=float(cb.get("usdPer1kTokens", 0.008)),
        )
    except Exception:
        return CircuitBreakerBudget()


def run_blueprint(
    changed_paths: List[str] | None = None,
    actor: str = "agent",
    budget: Optional[CircuitBreakerBudget] = None,
    repair_callback: Optional[Callable[[int, Dict[str, Any]], int]] = None,
    spec_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute the 5-node Blueprint pipeline with hard Circuit Breaker governance.

    - `repair_callback(attempt_idx, failed_harness_result) -> estimated_tokens_spent`:
      Optional pluggable autonomous repair worker hook. If provided and harness fails,
      the Blueprint invokes it up to `budget.max_iterations` while enforcing token/cost/time caps.
    """
    cfg = factory_runner.load_project_config()
    cb = CircuitBreaker(budget=budget or load_blueprint_budget())
    node_trace: List[Dict[str, Any]] = []

    # Node 1: Spec Pre-Flight (0 tokens — fail fast before burning agent compute!)
    t0 = time.perf_counter()
    target_spec = spec_path or (ROOT / cfg["specPath"])
    lint = spec_linter.lint_spec(target_spec)
    node_trace.append(
        {
            "node": "spec_preflight",
            "type": "deterministic",
            "passed": lint["ready_for_autonomous_run"],
            "tokens": 0,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "readiness_score": lint["readiness_score"],
        }
    )
    if not lint["ready_for_autonomous_run"]:
        return _finalize(
            decision="PREFLIGHT_BLOCKED_SPEC_AMBIGUOUS",
            all_green=False,
            actor=actor,
            risk={"risk_tier": "L2", "human_stop_gate_required": True, "agent_write_blocked": False, "reasons": ["Spec Pre-Flight blockers present"]},
            cb=cb,
            node_trace=node_trace,
            spec_lint=lint,
            harness=None,
            specialist_review=None,
        )

    # Node 2: Risk Triage (0 tokens — immediate L3 block for rogue agents)
    t0 = time.perf_counter()
    effective_paths = changed_paths or [f"{cfg['shellDir']}/service.py"]
    risk = factory_mcp_server.classify_paths(effective_paths)
    l3_blocked = bool(risk["agent_write_blocked"] and actor != "operator")
    node_trace.append(
        {
            "node": "risk_triage",
            "type": "deterministic",
            "passed": not l3_blocked,
            "tokens": 0,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "risk_tier": risk["risk_tier"],
        }
    )
    if l3_blocked:
        return _finalize(
            decision="REJECTED_BY_HARNESS",
            all_green=False,
            actor=actor,
            risk=risk,
            cb=cb,
            node_trace=node_trace,
            spec_lint=lint,
            harness=None,
            specialist_review=None,
        )

    # Node 3: 5-Stage Harness Verification + Bounded Retry Loop
    harness_res: Optional[Dict[str, Any]] = None
    while True:
        trip = cb.record(add_iteration=True, tokens=0)
        if trip:
            return _finalize(
                decision="CIRCUIT_BREAKER_TRIPPED",
                all_green=False,
                actor=actor,
                risk=risk,
                cb=cb,
                node_trace=node_trace,
                spec_lint=lint,
                harness=harness_res,
                specialist_review=None,
            )

        harness_res = factory_runner.run_pipeline(changed_paths=effective_paths, actor=actor)
        node_trace.append(
            {
                "node": "harness_verify",
                "attempt": cb.iterations_used,
                "type": "deterministic",
                "passed": harness_res["all_harness_green"],
                "tokens": 0,
                "duration_ms": harness_res["total_duration_ms"],
            }
        )
        if harness_res["all_harness_green"]:
            break

        if repair_callback is None:
            return _finalize(
                decision="REJECTED_BY_HARNESS",
                all_green=False,
                actor=actor,
                risk=risk,
                cb=cb,
                node_trace=node_trace,
                spec_lint=lint,
                harness=harness_res,
                specialist_review=None,
            )

        # Invoke autonomous repair callback and bill its token cost against the Circuit Breaker
        spent_tokens = int(repair_callback(cb.iterations_used, harness_res))
        trip = cb.record(add_iteration=False, tokens=spent_tokens)
        node_trace.append(
            {
                "node": "agent_repair",
                "attempt": cb.iterations_used,
                "type": "agentic",
                "tokens": spent_tokens,
                "circuit_breaker_tripped": trip is not None,
            }
        )
        if trip:
            return _finalize(
                decision="CIRCUIT_BREAKER_TRIPPED",
                all_green=False,
                actor=actor,
                risk=risk,
                cb=cb,
                node_trace=node_trace,
                spec_lint=lint,
                harness=harness_res,
                specialist_review=None,
            )

    # Node 4: Parallel Specialist Review Agents (4 concurrent specialists)
    spec_rev = reviewers.run_parallel_specialist_reviews(changed_paths=effective_paths)
    trip = cb.record(add_iteration=False, tokens=spec_rev["total_estimated_tokens"])
    node_trace.append(
        {
            "node": "specialist_review",
            "type": "parallel_specialists",
            "passed": spec_rev["passed"],
            "tokens": spec_rev["total_estimated_tokens"],
            "duration_ms": spec_rev["parallel_wall_ms"],
            "blocked_by": spec_rev["blocked_by"],
            "warned_by": spec_rev["warned_by"],
        }
    )
    if trip:
        return _finalize(
            decision="CIRCUIT_BREAKER_TRIPPED",
            all_green=False,
            actor=actor,
            risk=risk,
            cb=cb,
            node_trace=node_trace,
            spec_lint=lint,
            harness=harness_res,
            specialist_review=spec_rev,
        )

    # Node 5: Gate Decision Synthesis
    effective_risk = dict(risk)
    if spec_rev["escalate_risk_to_l2"] and effective_risk["risk_tier"] in ("L0", "L1"):
        effective_risk["risk_tier"] = "L2"
        effective_risk["human_stop_gate_required"] = True
        effective_risk["reasons"] = list(effective_risk.get("reasons", [])) + [
            f"ESCALATED_BY_SPECIALIST: {', '.join(spec_rev['blocked_by'])}"
        ]

    all_green = bool(harness_res["all_harness_green"] and spec_rev["passed"])
    if not spec_rev["passed"]:
        decision = "REJECTED_BY_SPECIALIST_REVIEW"
    elif effective_risk["risk_tier"] == "L3" and actor == "operator":
        decision = "OPERATOR_L3_AWAITING_REVIEW"
    elif effective_risk["human_stop_gate_required"]:
        decision = "AWAITING_HUMAN_STOP_GATE"
    else:
        decision = "AUTO_MERGE_APPROVED_DARK"

    node_trace.append({"node": "gate_decision", "type": "deterministic", "passed": all_green, "decision": decision})
    return _finalize(
        decision=decision,
        all_green=all_green,
        actor=actor,
        risk=effective_risk,
        cb=cb,
        node_trace=node_trace,
        spec_lint=lint,
        harness=harness_res,
        specialist_review=spec_rev,
    )


def _finalize(
    *,
    decision: str,
    all_green: bool,
    actor: str,
    risk: Dict[str, Any],
    cb: CircuitBreaker,
    node_trace: List[Dict[str, Any]],
    spec_lint: Dict[str, Any],
    harness: Optional[Dict[str, Any]],
    specialist_review: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    payload = {
        "decision": decision,
        "all_green": all_green,
        "actor": actor,
        "risk_assessment": risk,
        "circuit_breaker": cb.snapshot(),
        "node_trace": node_trace,
        "spec_preflight": {
            "readiness_score": spec_lint["readiness_score"],
            "blockers": len(spec_lint["blockers"]),
            "warnings": len(spec_lint["warnings"]),
        },
        "harness_receipt_sha256": harness["receipt_sha256"] if harness else None,
        "specialist_review": specialist_review,
    }
    payload["blueprint_receipt_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return payload


def render_blueprint_pretty(res: Dict[str, Any]) -> str:
    cb = res["circuit_breaker"]
    risk = res["risk_assessment"]
    lines = [
        "=== Software Dark Factory Blueprint Execution ===",
        f"Decision : {res['decision']} (Risk: {risk['risk_tier']}, Actor: {res['actor']})",
        (
            f"Budget   : iter {cb['iterations_used']}/{cb['max_iterations']} | "
            f"tokens {cb['tokens_used']}/{cb['max_estimated_tokens']} | "
            f"cost ${cb['estimated_cost_usd']:.4f}/${cb['max_cost_usd']:.2f} | "
            f"wall {cb['elapsed_seconds']}s/{cb['max_wall_seconds']}s"
        ),
        f"Receipt  : {res['blueprint_receipt_sha256'][:16]}",
        "-" * 66,
    ]
    if cb["tripped"]:
        lines.append(f"  [TRIPPED] CIRCUIT BREAKER: {cb['tripped_reason']}")
    for n in res["node_trace"]:
        ok = n.get("passed", not n.get("circuit_breaker_tripped", False))
        badge = "PASS" if ok else "FAIL"
        extra = f"attempt={n['attempt']} " if "attempt" in n else ""
        lines.append(
            f"  [{badge}] {n['node']:18s} ({n['type']:20s}) {extra}tokens={n.get('tokens', 0)} {n.get('duration_ms', 0)}ms"
        )
    rev = res.get("specialist_review")
    if rev:
        lines.append("-" * 66)
        lines.append(f"Parallel Specialist Review ({rev['parallel_wall_ms']} ms wall, {rev['total_estimated_tokens']} est. tokens):")
        for v in rev["verdicts"]:
            lines.append(f"  [{v['status']:7s}] {v['specialist']:15s}: {v['summary']} ({v['duration_ms']} ms)")
            for f in v["findings"][:3]:
                lines.append(f"            -> ({f['severity']} {f['rule']}) {f['file']}:{f['line']} {f['message']}")
    return "\n".join(lines)
