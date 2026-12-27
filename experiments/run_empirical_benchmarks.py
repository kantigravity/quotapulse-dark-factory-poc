"""Reproducible Multi-Trial & Scaling Empirical Benchmark Runner for Software Dark Factory.

Captures environment metadata + median/min/max variance across repeated trials:
  1. Sandbox Isolation Overhead (`workspace` vs `docker`, n=5)
  2. Blueprint + 4 Parallel Specialists + Hybrid Semantic Review (`n=5`)
  3. Day-2 Closed-Loop Self-Healing MTTR in Docker (`n=3`)
  4. Parallel Multi-Worker Fleet Scaling Curve (`N = 1, 2, 3, 5` concurrent Docker sandboxes,
     measuring Phase 1 parallel speedup AND Phase 2 serial Merge Queue bottleneck)

Outputs structured JSON to `experiments/benchmark_summary.json`.
"""
from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT))

import blueprint  # noqa: E402
import day2  # noqa: E402
import merge_queue  # noqa: E402
import sandbox  # noqa: E402
import semantic_reviewer  # noqa: E402
from experiments.test_sandbox_and_day2 import DAY2_INCIDENT_3X_429  # noqa: E402


def _stats(vals: List[float]) -> Dict[str, Any]:
    return {
        "n": len(vals),
        "median": round(statistics.median(vals), 1),
        "min": round(min(vals), 1),
        "max": round(max(vals), 1),
        "raw": [round(v, 1) for v in vals],
    }


def _env_metadata() -> Dict[str, Any]:
    docker_ver = "unavailable"
    try:
        docker_ver = subprocess.check_output(["docker", "--version"], text=True, timeout=5).strip()
    except Exception:
        pass
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python_version": platform.python_version(),
        "docker_version": docker_ver,
        "docker_image": sandbox.DEFAULT_DOCKER_IMAGE,
        "token_estimation_method": "deterministic chars // 3 proxy (offline SpecContractSemanticBackend; no external LLM API calls)",
    }


def bench_isolation(n: int = 5) -> Dict[str, Any]:
    ws_totals, ws_snaps, ws_workers = [], [], []
    dk_totals, dk_snaps, dk_workers = [], [], []
    for _ in range(n):
        w = sandbox.run_in_sandbox("python3 -c 'print(1)'", mode="workspace", verify_outer=False)
        ws_totals.append(w["timings_ms"]["total_ms"])
        ws_snaps.append(w["timings_ms"]["snapshot_ms"])
        ws_workers.append(w["timings_ms"]["worker_ms"])
        if sandbox.docker_available():
            d = sandbox.run_in_sandbox("python3 -c 'print(1)'", mode="docker", verify_outer=False)
            dk_totals.append(d["timings_ms"]["total_ms"])
            dk_snaps.append(d["timings_ms"]["snapshot_ms"])
            dk_workers.append(d["timings_ms"]["worker_ms"])
    out: Dict[str, Any] = {
        "workspace_total_ms": _stats(ws_totals),
        "workspace_snapshot_ms": _stats(ws_snaps),
        "workspace_worker_ms": _stats(ws_workers),
    }
    if dk_totals:
        out["docker_total_ms"] = _stats(dk_totals)
        out["docker_snapshot_ms"] = _stats(dk_snaps)
        out["docker_worker_ms"] = _stats(dk_workers)
        out["docker_incremental_median_ms"] = round(
            out["docker_total_ms"]["median"] - out["workspace_total_ms"]["median"], 1
        )
    return out


def bench_blueprint_and_review(n: int = 5) -> Dict[str, Any]:
    bp_wall, l1_wall, hyb_wall, sem_wall = [], [], [], []
    l1_tokens, sem_tokens = 0, 0
    for _ in range(n):
        bp = blueprint.run_blueprint(changed_paths=["app/shell/service.py"], actor="agent")
        bp_wall.append(bp["circuit_breaker"]["elapsed_seconds"] * 1000.0)
        l1_wall.append(bp["specialist_review"]["parallel_wall_ms"])
        l1_tokens = bp["specialist_review"]["total_estimated_tokens"]

        hyb = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=["app/shell/service.py"])
        hyb_wall.append(hyb["total_wall_ms"])
        sem_wall.append(hyb["semantic_wall_ms"])
        sem_tokens = hyb["semantic_tokens"]
    return {
        "blueprint_total_ms": _stats(bp_wall),
        "layer1_4specialists_ms": _stats(l1_wall),
        "layer1_est_tokens": l1_tokens,
        "hybrid_total_ms": _stats(hyb_wall),
        "layer2_semantic_ms": _stats(sem_wall),
        "layer2_est_tokens": sem_tokens,
    }


def bench_day2_mttr(n: int = 3) -> Dict[str, Any]:
    mode = "docker" if sandbox.docker_available() else "workspace"
    worker = """python3 -c '
import pathlib
p = pathlib.Path("app/shell/service.py")
p.write_text(p.read_text().replace("max_retries: int = 3", "max_retries: int = 4", 1))
'"""
    mttrs, outer_ms, worker_ms = [], [], []
    with tempfile.TemporaryDirectory(prefix="df-bench-ledger-") as tmp:
        ledger = Path(tmp) / "bench.jsonl"
        for _ in range(n):
            res = day2.run_day2_loop(
                DAY2_INCIDENT_3X_429,
                worker,
                mode=mode,
                apply_on_pass=False,
                ledger_path=ledger,
            )
            assert res["all_green"] is True
            mttrs.append(res["mttr_ms"])
            outer_ms.append(res["sandbox_heal"]["timings_ms"]["outer_verify_ms"])
            worker_ms.append(res["sandbox_heal"]["timings_ms"]["worker_ms"])
    return {
        "isolation_mode": mode,
        "mttr_ms": _stats(mttrs),
        "worker_ms": _stats(worker_ms),
        "outer_verify_ms": _stats(outer_ms),
    }


def bench_parallel_scaling(ns: List[int] = [1, 2, 3, 5]) -> List[Dict[str, Any]]:
    mode = "docker" if sandbox.docker_available() else "workspace"
    rows: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="df-bench-queue-") as tmp:
        ledger = Path(tmp) / "queue.jsonl"
        for count in ns:
            tasks = [
                merge_queue.QueueTask(
                    task_id=f"SCALE-{k}",
                    description=f"Independent clean unit test worker #{k}",
                    priority=k * 10,
                    worker_cmd=(
                        f"python3 -c 'import pathlib; "
                        f"pathlib.Path(\"app/tests/test_scale_{k}.py\").write_text("
                        f"\"def test_scale_{k}():\\n    assert {k} + 1 == {k + 1}\\n\")'"
                    ),
                )
                for k in range(1, count + 1)
            ]
            res = merge_queue.run_merge_queue(
                tasks,
                max_workers=count,
                mode=mode,
                apply_admitted=False,
                ledger_path=ledger,
            )
            assert res["all_admitted"] is True, res
            t = res["timings_ms"]
            rows.append(
                {
                    "n_workers": count,
                    "isolation_mode": mode,
                    "phase1_parallel_wall_ms": t["phase1_parallel_wall_ms"],
                    "phase1_sequential_sum_ms": t["phase1_sequential_sum_ms"],
                    "phase1_speedup": t["parallel_speedup"],
                    "phase2_serial_queue_ms": t["phase2_merge_queue_ms"],
                    "total_ms": t["total_ms"],
                    "effective_total_speedup": round(t["phase1_sequential_sum_ms"] / t["total_ms"], 2)
                    if t["total_ms"] > 0
                    else 1.0,
                    "phase2_share_pct": round((t["phase2_merge_queue_ms"] / t["total_ms"]) * 100.0, 1)
                    if t["total_ms"] > 0
                    else 0.0,
                }
            )
    return rows


def main() -> None:
    print("[1/4] Benchmarking sandbox isolation overhead (n=5)...", flush=True)
    iso = bench_isolation(n=5)
    print("[2/4] Benchmarking Blueprint + Hybrid Review latency (n=5)...", flush=True)
    bp = bench_blueprint_and_review(n=5)
    print("[3/4] Benchmarking Day-2 Closed-Loop MTTR in Docker (n=3)...", flush=True)
    d2 = bench_day2_mttr(n=3)
    print("[4/4] Benchmarking Parallel Fleet Scaling Curve (N=1,2,3,5)...", flush=True)
    scale = bench_parallel_scaling(ns=[1, 2, 3, 5])

    summary = {
        "environment": _env_metadata(),
        "isolation_overhead": iso,
        "blueprint_and_review": bp,
        "day2_mttr": d2,
        "parallel_scaling": scale,
    }
    out_path = ROOT / "experiments" / "benchmark_summary.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved benchmark summary to {out_path}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
