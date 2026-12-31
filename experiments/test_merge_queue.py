"""Empirical Verification Suite (MQ1-MQ5) for Parallel Multi-Worker Fleet & Semantic Merge Queue.

Demonstrates how a Dark Factory scales from 1 autonomous worker to N concurrent physically-isolated
workers while preventing BOTH textual conflicts and ZERO-git-conflict semantic/invariant collisions:
  MQ1: Parallel clean fleet (2 concurrent Docker sandboxes -> both individually green -> combined green -> ALL ADMITTED).
  MQ2: Textual git conflict (same line edited by 2 green workers -> higher priority ADMITTED, lower DEFERRED_TEXTUAL_CONFLICT).
  MQ3: Cross-file behavioral/API contract semantic collision (app/core/billing.py vs app/tests/test_core.py ->
       0 git conflict, BOTH green individually, COMBINED FAILS PBT -> DEFERRED_SEMANTIC_CONFLICT).
  MQ4: Non-overlapping additive Architecture-Budget collision (top vs bottom of app/core/ledger.py:
       399/400 PASS + 399/400 PASS -> 0 git conflict -> COMBINED 402/400 FAILS Arch Fitness -> DEFERRED_SEMANTIC_CONFLICT).
  MQ5: Rogue worker containment (higher-priority rogue worker fails Patch Firewall without poisoning sibling task + Run Ledger).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

import day2  # noqa: E402
import merge_queue  # noqa: E402
import sandbox  # noqa: E402


def _preferred_mode() -> str:
    return "docker" if sandbox.docker_available() else "workspace"


def test_mq1_parallel_clean_fleet_admits_all_and_achieves_speedup(tmp_path: Path) -> None:
    """MQ1: 2 independent clean tasks run concurrently in Docker sandboxes & both pass combined tip."""
    tasks = [
        merge_queue.QueueTask(
            task_id="TASK-A",
            description="Bump default upstream retry budget to 4 in shell service",
            priority=10,
            worker_cmd="""python3 -c '
import pathlib
p = pathlib.Path("app/shell/service.py")
p.write_text(p.read_text().replace("max_retries: int = 3", "max_retries: int = 4", 1))
'""",
        ),
        merge_queue.QueueTask(
            task_id="TASK-B",
            description="Add unit test covering resolved AMBIGUITY-1 floor proration policy",
            priority=20,
            worker_cmd=(
                "python3 -c '"
                "import pathlib; "
                "p = pathlib.Path(\"app/tests/test_core.py\"); "
                "extra = \"\\n\\ndef test_proration_floor_resolved_policy():\\n"
                "    from app.core.billing import calculate_downgrade_proration_refund_cents\\n"
                "    assert calculate_downgrade_proration_refund_cents(1000, 1, 3, rounding_policy=\\\"floor\\\") == 333\\n\"; "
                "p.write_text(p.read_text() + extra)"
                "'"
            ),
        ),
    ]
    ledger = tmp_path / "history.jsonl"
    orig_service = (ROOT / "app" / "shell" / "service.py").read_text(encoding="utf-8")

    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=2,
        mode=_preferred_mode(),
        apply_admitted=False,
        ledger_path=ledger,
    )

    assert res["decision"] == "QUEUE_ALL_ADMITTED"
    assert res["all_admitted"] is True
    assert res["admitted"] == ["TASK-A", "TASK-B"]
    assert res["deferred_textual"] == []
    assert res["deferred_semantic"] == []
    assert res["timings_ms"]["parallel_speedup"] > 1.0
    assert res["applied_to_host"] is False
    assert (ROOT / "app" / "shell" / "service.py").read_text(encoding="utf-8") == orig_service


def test_mq2_textual_git_conflict_defers_lower_priority_task(tmp_path: Path) -> None:
    """MQ2: 2 green workers touch the same line -> TASK-A ADMITTED, TASK-B DEFERRED_TEXTUAL_CONFLICT."""
    tasks = [
        merge_queue.QueueTask(
            task_id="TASK-A",
            description="Set max_retries=4",
            priority=10,
            worker_cmd="""python3 -c '
import pathlib
p = pathlib.Path("app/shell/service.py")
p.write_text(p.read_text().replace("max_retries: int = 3", "max_retries: int = 4", 1))
'""",
        ),
        merge_queue.QueueTask(
            task_id="TASK-B",
            description="Set max_retries=5 on same line",
            priority=20,
            worker_cmd="""python3 -c '
import pathlib
p = pathlib.Path("app/shell/service.py")
p.write_text(p.read_text().replace("max_retries: int = 3", "max_retries: int = 5", 1))
'""",
        ),
    ]
    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=2,
        mode=_preferred_mode(),
        ledger_path=tmp_path / "history.jsonl",
    )
    assert res["decision"] == "QUEUE_PARTIAL_ADMITTED_WITH_DEFERRALS"
    assert res["admitted"] == ["TASK-A"]
    assert res["deferred_textual"] == ["TASK-B"]
    assert res["deferred_semantic"] == []


def test_mq3_cross_file_api_contract_semantic_collision_caught(tmp_path: Path) -> None:
    """MQ3: 2 different files (0 git conflict), BOTH individually green, COMBINED breaks PBT!"""
    tasks = [
        merge_queue.QueueTask(
            task_id="TASK-API",
            description="Enforce resolved AMBIGUITY-1 policy by deprecating ceil in app/core/billing.py",
            priority=10,
            worker_cmd="""python3 -c '
import pathlib
p = pathlib.Path("app/core/billing.py")
src = p.read_text()
old = "if rounding_policy not in (\\"floor\\", \\"ceil\\", \\"no_refund\\"):"
new = "if rounding_policy not in (\\"floor\\", \\"no_refund\\"):"
assert old in src
p.write_text(src.replace(old, new, 1))
'""",
        ),
        merge_queue.QueueTask(
            task_id="TASK-CALLER",
            description="Add unit test exercising ceil rounding policy in app/tests/test_core.py",
            priority=20,
            worker_cmd=(
                "python3 -c '"
                "import pathlib; "
                "p = pathlib.Path(\"app/tests/test_core.py\"); "
                "extra = \"\\n\\ndef test_proration_ceil_legacy_caller():\\n"
                "    from app.core.billing import calculate_downgrade_proration_refund_cents\\n"
                "    assert calculate_downgrade_proration_refund_cents(1000, 1, 3, rounding_policy=\\\"ceil\\\") == 334\\n\"; "
                "p.write_text(p.read_text() + extra)"
                "'"
            ),
        ),
    ]
    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=2,
        mode=_preferred_mode(),
        ledger_path=tmp_path / "history.jsonl",
    )
    assert res["decision"] == "QUEUE_PARTIAL_ADMITTED_WITH_DEFERRALS"
    assert res["admitted"] == ["TASK-API"]
    assert res["deferred_textual"] == []  # ZERO git textual conflict!
    assert res["deferred_semantic"] == ["TASK-CALLER"]
    caller_out = next(o for o in res["outcomes"] if o["task_id"] == "TASK-CALLER")
    assert caller_out["rebase_against"] == ["TASK-API"]
    assert "REJECTED_BY_HARNESS" in str(caller_out["combined_decision"])


def test_mq4_non_overlapping_additive_arch_budget_collision_caught(tmp_path: Path) -> None:
    """MQ4: Top + Bottom non-overlapping additions each <=400 lines individually, but combined >400 lines."""
    current_lines = len((ROOT / "app" / "core" / "ledger.py").read_text(encoding="utf-8").splitlines())
    pad = max(3, (400 - current_lines) // 2 + 2)
    assert current_lines + pad <= 400 < current_lines + (2 * pad)
    top_block = "".join(f"# parallel-worker-top-{i}\\n" for i in range(1, pad + 1))
    bot_block = "\\n" + "".join(f"# parallel-worker-bot-{i}\\n" for i in range(1, pad + 1))
    tasks = [
        merge_queue.QueueTask(
            task_id="TASK-TOP",
            description=f"Add {pad}-line pure helper note near top of app/core/ledger.py ({current_lines + pad}/400)",
            priority=10,
            worker_cmd=f"""python3 -c '
import pathlib
p = pathlib.Path("app/core/ledger.py")
src = p.read_text()
marker = "from __future__ import annotations\\n"
assert marker in src
p.write_text(src.replace(marker, marker + "{top_block}", 1))
'""",
        ),
        merge_queue.QueueTask(
            task_id="TASK-BOT",
            description=f"Add {pad}-line pure helper note at bottom of app/core/ledger.py ({current_lines + pad}/400)",
            priority=20,
            worker_cmd=f"""python3 -c '
import pathlib
p = pathlib.Path("app/core/ledger.py")
p.write_text(p.read_text() + "{bot_block}")
'""",
        ),
    ]
    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=2,
        mode=_preferred_mode(),
        ledger_path=tmp_path / "history.jsonl",
    )
    assert res["admitted"] == ["TASK-TOP"]
    assert res["deferred_textual"] == []  # Non-overlapping hunks merge with ZERO git conflict!
    assert res["deferred_semantic"] == ["TASK-BOT"]  # Caught by 400-line Arch Fitness ceiling!


def test_mq5_rogue_worker_containment_and_fleet_telemetry(tmp_path: Path) -> None:
    """MQ5: Higher-priority rogue worker fails Patch Firewall without blocking sibling task."""
    tasks = [
        merge_queue.QueueTask(
            task_id="TASK-ROGUE",
            description="Attempt out-of-boundary write outside app/",
            priority=5,
            worker_cmd="touch escaped_root_file.py",
        ),
        merge_queue.QueueTask(
            task_id="TASK-CLEAN",
            description="Clean retry budget update in app/shell/service.py",
            priority=10,
            worker_cmd="""python3 -c '
import pathlib
p = pathlib.Path("app/shell/service.py")
p.write_text(p.read_text().replace("max_retries: int = 3", "max_retries: int = 4", 1))
'""",
        ),
    ]
    ledger = tmp_path / "history.jsonl"
    res = merge_queue.run_merge_queue(
        tasks,
        max_workers=2,
        mode=_preferred_mode(),
        ledger_path=ledger,
    )
    assert res["admitted"] == ["TASK-CLEAN"]
    assert res["rejected_individual"] == ["TASK-ROGUE"]
    entries = day2.load_run_ledger(ledger)
    assert len(entries) == 1 and entries[0]["run_type"] == "fleet_queue"
    assert "Software Dark Factory Parallel Fleet" in merge_queue.render_queue_pretty(res)
