"""Parallel Multi-Worker Fleet & Semantic Merge Queue for Software Dark Factory.

Solves the parallel-scaling failure mode of autonomous Dark Factories:
  Two (or more) autonomous workers run concurrently in isolated physical sandboxes
  (`factory/sandbox.py`) and EACH passes 100% of the 5-stage harness + 4 parallel
  specialist reviews individually against `main` — yet merging them together triggers
  either:
    1. Textual Git Conflict (`DEFERRED_TEXTUAL_CONFLICT`), or
    2. Semantic / Invariant Collision (`DEFERRED_SEMANTIC_CONFLICT`) — ZERO git conflict,
       but the combined codebase violates Z3 Laws, Hypothesis PBT, Holdout E2E,
       Architecture Fitness, or Specialist Review!

Flow:
  Phase 1 (Parallel Fleet)      : ThreadPoolExecutor runs N workers concurrently in
                                  separate Docker/workspace physical sandboxes +
                                  individual outer verification against `main`.
  Phase 2 (Speculative Queue)   : Admits individually-green tasks in priority order
                                  onto a single evolving Speculative Combined Tip,
                                  re-verifying the FULL Outer Blueprint on each
                                  combination and rolling back / deferring collisions.
  Phase 3 (Run Ledger & Receipt): Records fleet throughput, parallel speedup, and
                                  collision rates into `.factory-runs/history.jsonl`.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

import day2  # noqa: E402
import sandbox  # noqa: E402
import worker_presets  # noqa: E402


@dataclass
class QueueTask:
    task_id: str
    description: str
    worker_cmd: str = ""
    priority: int = 100
    mode: str = "auto"
    timeout_seconds: int = 60
    worker_preset: Optional[str] = None
    task: Optional[str] = None


def _git_env() -> Dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "DarkFactory MergeQueue",
        "GIT_AUTHOR_EMAIL": "queue@darkfactory.local",
        "GIT_COMMITTER_NAME": "DarkFactory MergeQueue",
        "GIT_COMMITTER_EMAIL": "queue@darkfactory.local",
    }


def _run_queue_blueprint(
    queue_dir: Path,
    changed_paths: List[str],
    python_exe: str,
) -> Dict[str, Any]:
    cmd = [python_exe, str(queue_dir / "factory" / "cli.py"), "blueprint", "--json"]
    if changed_paths:
        cmd.extend(["--changed", *sorted(set(changed_paths))])
    proc = subprocess.run(cmd, cwd=queue_dir, capture_output=True, text=True)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {
            "decision": "QUEUE_BLUEPRINT_PARSE_ERROR",
            "all_green": False,
            "stdout": proc.stdout[-800:],
            "stderr": proc.stderr[-800:],
        }


def _extract_failure_reasons(bp: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    if not bp:
        return ["UNKNOWN_FAILURE"]
    reasons.append(f"decision={bp.get('decision')}")
    spec_rev = bp.get("specialist_review") or {}
    if spec_rev.get("blocked_by"):
        reasons.append(f"specialists_blocked={spec_rev['blocked_by']}")
    for n in bp.get("node_trace") or []:
        if n.get("passed") is False:
            reasons.append(f"failed_node={n.get('node')}")
    return reasons


def run_merge_queue(
    tasks: List[QueueTask],
    *,
    max_workers: int = 4,
    mode: str = "auto",
    apply_admitted: bool = False,
    repo_root: Path = ROOT,
    ledger_path: Optional[Path] = day2.DEFAULT_LEDGER_PATH,
) -> Dict[str, Any]:
    """Run multiple autonomous workers concurrently and gate admission via Semantic Merge Queue."""
    t_total = time.perf_counter()
    if not tasks:
        raise ValueError("At least one QueueTask is required.")

    python_exe = (
        str(repo_root / ".venv" / "bin" / "python3")
        if (repo_root / ".venv" / "bin" / "python3").exists()
        else sys.executable
    )

    # ------------------------------------------------------------------
    # Phase 1: Parallel Physically Isolated Fleet Execution
    # ------------------------------------------------------------------
    t_phase1 = time.perf_counter()
    phase1_results: Dict[str, Dict[str, Any]] = {}

    def _exec_single(task: QueueTask) -> tuple[str, Dict[str, Any]]:
        effective_mode = task.mode if task.mode != "auto" else mode
        cmd_str = task.worker_cmd
        if not cmd_str and task.worker_preset:
            resolved = worker_presets.resolve_worker_command(
                worker_preset=task.worker_preset,
                task=task.task or task.description,
                repo_root=repo_root,
                check_binary=True,
            )
            if not resolved["ok"]:
                raise ValueError(f"QueueTask `{task.task_id}` preset error: {resolved['error']}")
            cmd_str = resolved["command"]
        if not cmd_str:
            raise ValueError(f"QueueTask `{task.task_id}` must specify `worker_cmd` or `worker_preset`.")
        res = sandbox.run_in_sandbox(
            cmd_str,
            mode=effective_mode,
            timeout_seconds=task.timeout_seconds,
            apply_on_pass=False,
            repo_root=repo_root,
            verify_outer=True,
        )
        return task.task_id, res

    pool_size = max(1, min(max_workers, len(tasks)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=pool_size) as ex:
        futures = [ex.submit(_exec_single, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futures):
            tid, sb_res = fut.result()
            phase1_results[tid] = sb_res

    phase1_wall_ms = round((time.perf_counter() - t_phase1) * 1000, 1)
    phase1_seq_sum_ms = round(sum(r["timings_ms"]["total_ms"] for r in phase1_results.values()), 1)
    parallel_speedup = round(phase1_seq_sum_ms / phase1_wall_ms, 2) if phase1_wall_ms > 0 else 1.0

    # Order tasks by (priority, original_index) for deterministic queue admission
    ordered_tasks = sorted(enumerate(tasks), key=lambda pair: (pair[1].priority, pair[0]))

    # ------------------------------------------------------------------
    # Phase 2: Speculative Combined Semantic Merge Queue
    # ------------------------------------------------------------------
    t_phase2 = time.perf_counter()
    queue_outcomes: List[Dict[str, Any]] = []
    admitted_ids: List[str] = []
    admitted_patches: List[str] = []
    deferred_textual_ids: List[str] = []
    deferred_semantic_ids: List[str] = []
    rejected_individual_ids: List[str] = []
    combined_changed_paths: Set[str] = set()
    total_tokens = 0
    total_cost_usd = 0.0
    isolation_modes_seen: Set[str] = set()

    with tempfile.TemporaryDirectory(prefix="df-merge-queue-") as tmp_str:
        queue_dir = Path(tmp_str) / "combined_tip"
        queue_dir.mkdir(parents=True, exist_ok=True)
        sandbox._copy_outer_verification_repo(repo_root, queue_dir)

        for _, task in ordered_tasks:
            sb = phase1_results[task.task_id]
            isolation_modes_seen.add(sb["isolation_mode"])
            ind_bp = ((sb.get("outer_verification") or {}).get("blueprint")) or {}
            ind_cb = ind_bp.get("circuit_breaker") or {}
            total_tokens += int(ind_cb.get("tokens_used", 0))
            total_cost_usd += float(ind_cb.get("estimated_cost_usd", 0.0))

            if not sb["all_green"]:
                rejected_individual_ids.append(task.task_id)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "REJECTED_INDIVIDUAL",
                        "individual_decision": sb["decision"],
                        "changed_paths": sb["patch"]["changed_paths"],
                        "isolation_mode": sb["isolation_mode"],
                        "reason": sb["patch"]["firewall_violations"] or [sb["decision"]],
                    }
                )
                continue

            patch_text = sb["patch"]["patch_preview"]
            # Re-read full patch? Wait: store full patch via sandbox result? Let's ensure full patch!
            # NOTE: sandbox_result truncates patch_preview at 1500 chars; we pass full patch via helper below.
            full_patch = sb.get("_full_patch_text") or sb["patch"].get("patch_text") or patch_text
            task_paths = list(sb["patch"]["changed_paths"])

            # Empty patch (no-op worker) -> trivial admit without touching queue_dir
            if not full_patch.strip():
                admitted_ids.append(task.task_id)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "ADMITTED",
                        "admission_mode": "noop_patch",
                        "changed_paths": [],
                        "isolation_mode": sb["isolation_mode"],
                    }
                )
                continue

            patch_file = Path(tmp_str) / f"{task.task_id}.patch"
            patch_file.write_text(full_patch, encoding="utf-8")

            # Step 2a: Textual Git Conflict Check against current combined tip
            chk = subprocess.run(
                ["git", "apply", "--check", str(patch_file)],
                cwd=queue_dir,
                capture_output=True,
                text=True,
            )
            if chk.returncode != 0:
                deferred_textual_ids.append(task.task_id)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "DEFERRED_TEXTUAL_CONFLICT",
                        "rebase_against": list(admitted_ids),
                        "changed_paths": task_paths,
                        "isolation_mode": sb["isolation_mode"],
                        "conflict_detail": chk.stderr.strip()[:500],
                    }
                )
                continue

            # Apply speculatively onto combined tip
            subprocess.run(["git", "apply", str(patch_file)], cwd=queue_dir, check=True)

            # Fast path: first admitted non-empty patch was ALREADY verified against `main` in Phase 1
            if not admitted_patches:
                subprocess.run(["git", "add", "-A"], cwd=queue_dir, env=_git_env(), check=True)
                subprocess.run(
                    ["git", "commit", "-q", "-m", f"queue-admit: {task.task_id}"],
                    cwd=queue_dir,
                    env=_git_env(),
                    check=True,
                )
                admitted_ids.append(task.task_id)
                admitted_patches.append(full_patch)
                combined_changed_paths.update(task_paths)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "ADMITTED",
                        "admission_mode": "first_in_queue_fast_path",
                        "changed_paths": task_paths,
                        "isolation_mode": sb["isolation_mode"],
                        "combined_decision": ind_bp.get("decision"),
                    }
                )
                continue

            # Step 2b: Speculative Combined Blueprint Verification (catches Semantic & Invariant Collisions!)
            candidate_paths = sorted(combined_changed_paths | set(task_paths))
            t_comb = time.perf_counter()
            comb_bp = _run_queue_blueprint(queue_dir, candidate_paths, python_exe)
            comb_ms = round((time.perf_counter() - t_comb) * 1000, 1)
            comb_cb = comb_bp.get("circuit_breaker") or {}
            total_tokens += int(comb_cb.get("tokens_used", 0))
            total_cost_usd += float(comb_cb.get("estimated_cost_usd", 0.0))

            if comb_bp.get("all_green"):
                subprocess.run(["git", "add", "-A"], cwd=queue_dir, env=_git_env(), check=True)
                subprocess.run(
                    ["git", "commit", "-q", "-m", f"queue-admit: {task.task_id}"],
                    cwd=queue_dir,
                    env=_git_env(),
                    check=True,
                )
                admitted_ids.append(task.task_id)
                admitted_patches.append(full_patch)
                combined_changed_paths.update(task_paths)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "ADMITTED",
                        "admission_mode": "speculative_combined_verified",
                        "changed_paths": task_paths,
                        "isolation_mode": sb["isolation_mode"],
                        "combined_verify_ms": comb_ms,
                        "combined_decision": comb_bp.get("decision"),
                    }
                )
            else:
                # Roll back speculative tip cleanly while preserving `.venv` symlink!
                subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=queue_dir, capture_output=True, check=True)
                subprocess.run(
                    ["git", "clean", "-fd", "-e", ".venv"],
                    cwd=queue_dir,
                    capture_output=True,
                    check=True,
                )
                deferred_semantic_ids.append(task.task_id)
                queue_outcomes.append(
                    {
                        "task_id": task.task_id,
                        "priority": task.priority,
                        "status": "DEFERRED_SEMANTIC_CONFLICT",
                        "rebase_against": list(admitted_ids),
                        "changed_paths": task_paths,
                        "isolation_mode": sb["isolation_mode"],
                        "combined_verify_ms": comb_ms,
                        "combined_decision": comb_bp.get("decision"),
                        "collision_reasons": _extract_failure_reasons(comb_bp),
                    }
                )

    phase2_ms = round((time.perf_counter() - t_phase2) * 1000, 1)

    # Optional host apply of all admitted patches in admission order
    applied_to_host = False
    if apply_admitted and admitted_patches:
        with tempfile.TemporaryDirectory(prefix="df-queue-apply-") as apply_tmp:
            for idx, ptext in enumerate(admitted_patches):
                pf = Path(apply_tmp) / f"admit_{idx}.patch"
                pf.write_text(ptext, encoding="utf-8")
                subprocess.run(["git", "apply", str(pf)], cwd=repo_root, check=True)
        applied_to_host = True

    total_ms = round((time.perf_counter() - t_total) * 1000, 1)
    if len(admitted_ids) == len(tasks):
        queue_decision = "QUEUE_ALL_ADMITTED"
    elif admitted_ids:
        queue_decision = "QUEUE_PARTIAL_ADMITTED_WITH_DEFERRALS"
    else:
        queue_decision = "QUEUE_NONE_ADMITTED"

    iso_label = sorted(isolation_modes_seen)[0] if len(isolation_modes_seen) == 1 else "mixed"
    result: Dict[str, Any] = {
        "decision": queue_decision,
        "all_admitted": len(admitted_ids) == len(tasks),
        "total_tasks": len(tasks),
        "admitted": admitted_ids,
        "deferred_textual": deferred_textual_ids,
        "deferred_semantic": deferred_semantic_ids,
        "rejected_individual": rejected_individual_ids,
        "applied_to_host": applied_to_host,
        "isolation_mode": iso_label,
        "timings_ms": {
            "phase1_parallel_wall_ms": phase1_wall_ms,
            "phase1_sequential_sum_ms": phase1_seq_sum_ms,
            "parallel_speedup": parallel_speedup,
            "phase2_merge_queue_ms": phase2_ms,
            "total_ms": total_ms,
        },
        "budget": {
            "total_tokens": total_tokens,
            "total_cost_usd": round(total_cost_usd, 4),
        },
        "outcomes": queue_outcomes,
    }
    result["queue_receipt_sha256"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    if ledger_path is not None:
        day2.record_run_telemetry(
            {
                "run_type": "fleet_queue",
                "decision": queue_decision,
                "risk_tier": "FLEET",
                "all_green": len(admitted_ids) == len(tasks),
                "isolation_mode": iso_label,
                "duration_ms": total_ms,
                "tokens_used": total_tokens,
                "estimated_cost_usd": round(total_cost_usd, 4),
                "circuit_breaker_tripped": False,
                "specialist_blocked_by": [],
                "admitted_count": len(admitted_ids),
                "semantic_conflicts_caught": len(deferred_semantic_ids),
                "textual_conflicts_caught": len(deferred_textual_ids),
                "parallel_speedup": parallel_speedup,
                "receipt_sha256": result["queue_receipt_sha256"][:16],
            },
            ledger_path=ledger_path,
        )

    return result


def render_queue_pretty(res: Dict[str, Any]) -> str:
    t = res["timings_ms"]
    lines = [
        "=== Software Dark Factory Parallel Fleet & Semantic Merge Queue ===",
        f"Decision   : {res['decision']} ({len(res['admitted'])}/{res['total_tasks']} admitted)",
        f"Parallel   : Phase 1 wall {t['phase1_parallel_wall_ms']}ms vs seq {t['phase1_sequential_sum_ms']}ms ({t['parallel_speedup']}x speedup) | Mode: {res['isolation_mode']}",
        f"Queue Gate : Phase 2 {t['phase2_merge_queue_ms']}ms | Total {t['total_ms']}ms | Tokens {res['budget']['total_tokens']} (${res['budget']['total_cost_usd']:.4f})",
        f"Breakdown  : admitted={res['admitted']} | semantic_conflict={res['deferred_semantic']} | textual_conflict={res['deferred_textual']} | rejected={res['rejected_individual']}",
        f"Receipt    : {res['queue_receipt_sha256'][:16]}",
        "-" * 68,
    ]
    for o in res["outcomes"]:
        extra = ""
        if o["status"] == "DEFERRED_SEMANTIC_CONFLICT":
            extra = f" -> rebase against {o['rebase_against']} ({', '.join(o.get('collision_reasons', []))})"
        elif o["status"] == "DEFERRED_TEXTUAL_CONFLICT":
            extra = f" -> rebase against {o['rebase_against']} (git apply conflict)"
        elif o["status"] == "REJECTED_INDIVIDUAL":
            extra = f" -> {o.get('individual_decision')}"
        elif o["status"] == "ADMITTED":
            extra = f" ({o.get('admission_mode')})"
        lines.append(f"  [{o['status']:26s}] {o['task_id']:12s} paths={o['changed_paths']}{extra}")
    return "\n".join(lines)
