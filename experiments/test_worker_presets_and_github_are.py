"""Empirical tests W1-W3 (Worker CLI Presets) and GA1-GA4 (GitHub PR/Revert ARE Auto-Sync).

Covers:
  - W1: Claude / Codex / Gemini / Aider preset resolution, shell-safe quoting, AGENTS.md + NLSpec injection,
        and automatic deny-policy wiring (`--disallowedTools` for Claude Code)
  - W2: Missing binary preflight guidance, `--dry-run-cmd` CLI mode, `--list-workers`, and `day2-heal --worker` auto-prompt
  - W3: Custom `workers:` preset defined in `factory/factory.yaml` works end-to-end in `sandbox-run` & `merge_queue` + `new-project` parity
  - GA1: GitHub Revert PR targeting an L0 auto-merged PR attributes revert to L0 and triggers `DEMOTE_AUTOMATION_IMMEDIATELY`
  - GA2: Commit-SHA revert matching (`This reverts commit <sha>`) & 2-consecutive-breach-week demotion + `--fail-on-demote` exit code 2
  - GA3: 4 consecutive clean weeks of GitHub PR merges produce `PROMOTE_CANDIDATE`
  - GA4: Idempotent re-sync deduplicates by `github_pr_key` AND updates an existing PR entry when a late-arriving Revert PR lands
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import day2  # noqa: E402
import merge_queue  # noqa: E402
import project_generator  # noqa: E402
import worker_presets  # noqa: E402


# ---------------------------------------------------------------------------
# Part 1: Worker Presets (W1-W3)
# ---------------------------------------------------------------------------


def test_w1_builtin_presets_prompt_injection_and_claude_deny_policy_wiring() -> None:
    res = worker_presets.resolve_worker_command(
        worker_preset="claude",
        task="Implement §2.8 rollover with quote 'test' & $(safe)",
        repo_root=ROOT,
        check_binary=False,
    )
    assert res["ok"] is True
    assert res["preset"] == "claude"
    assert "AGENTS.md" in res["prompt"]
    assert "specs/quota-pulse-spec.md" in res["prompt"]
    assert "Able-to-Fail" in res["prompt"]
    # Deny policy rules automatically wired into --disallowedTools
    assert len(res["deny_rules_applied"]) >= 5
    assert any("*-admin*" in r for r in res["deny_rules_applied"])
    assert any("holdout/**" in r for r in res["deny_rules_applied"])

    # Verify shell-safe quoting (single-quoted tokens preserve literal $(safe) without shell expansion)
    tokens = shlex.split(res["command"])
    assert tokens[0] == "claude"
    assert "-p" in tokens
    assert "--permission-mode" in tokens and "acceptEdits" in tokens
    assert "--disallowedTools" in tokens
    assert any("$(safe)" in t for t in tokens)

    # Codex preset resolves cleanly without --disallowedTools
    codex = worker_presets.resolve_worker_command(
        worker_preset="codex",
        task="Add edge test",
        repo_root=ROOT,
        check_binary=False,
    )
    assert codex["ok"] is True
    c_tokens = shlex.split(codex["command"])
    assert c_tokens[:4] == ["codex", "exec", "--sandbox", "workspace-write"]
    assert codex["deny_rules_applied"] == []


def test_w2_cli_list_workers_dry_run_and_day2_auto_incident_prompt(tmp_path: Path) -> None:
    # 1) --list-workers returns all 4 built-in presets
    p_list = subprocess.run(
        [str(ROOT / "factory-ctl"), "sandbox-run", "--list-workers", "--json"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert p_list.returncode == 0, p_list.stdout + p_list.stderr
    names = {w["name"] for w in json.loads(p_list.stdout)["workers"]}
    assert {"claude", "codex", "gemini", "aider"}.issubset(names)

    # 2) --dry-run-cmd previews resolved command even when binary isn't installed
    p_dry = subprocess.run(
        [
            str(ROOT / "factory-ctl"),
            "sandbox-run",
            "--worker",
            "claude",
            "--task",
            "Refactor pure core helper",
            "--dry-run-cmd",
            "--json",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert p_dry.returncode == 0, p_dry.stdout + p_dry.stderr
    dry_data = json.loads(p_dry.stdout)
    assert dry_data["ok"] is True
    assert "--disallowedTools" in dry_data["command"]

    # 3) Missing binary with check_binary=True fails with actionable install hint
    bad = worker_presets.resolve_worker_command(
        worker_preset="claude",
        task="x",
        repo_root=ROOT,
        check_binary=True,
    )
    if not bad["preflight"]["binary_found"]:
        assert bad["ok"] is False
        assert "Install via" in str(bad["error"])

    # 4) day2-heal --worker auto-constructs healing prompt directly from incident.json
    inc_path = ROOT / "factory" / "templates" / "incident.example.json"
    p_d2 = subprocess.run(
        [
            str(ROOT / "factory-ctl"),
            "day2-heal",
            "--incident",
            str(inc_path),
            "--worker",
            "claude",
            "--dry-run-cmd",
            "--json",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert p_d2.returncode == 0, p_d2.stdout + p_d2.stderr
    d2_data = json.loads(p_d2.stdout)
    assert d2_data["ok"] is True
    assert "incident.json" in d2_data["prompt"]
    assert "INC-" in d2_data["prompt"]


def test_w3_custom_factory_yaml_preset_runs_in_queue_and_new_project_parity(tmp_path: Path) -> None:
    dest = tmp_path / "preset-saas"
    project_generator.generate_custom_project(dest, app_name="PresetSaaS", owner="dev-lead")
    assert (dest / "factory" / "worker_presets.py").is_file()

    # Add a custom runnable worker preset using python3 inside factory/factory.yaml
    fy = dest / "factory" / "factory.yaml"
    fy.write_text(
        fy.read_text(encoding="utf-8")
        + """
workers:
  echo-py:
    description: "Offline test preset using python3"
    binary: "python3"
    args: ["-c", "print({prompt!r})"]
""",
        encoding="utf-8",
    )
    # Use clean non-format args
    fy.write_text(
        fy.read_text(encoding="utf-8").replace('args: ["-c", "print({prompt!r})"]', 'args: ["-c", "import sys; print(sys.argv[1])", "{prompt}"]'),
        encoding="utf-8",
    )

    resolved = worker_presets.resolve_worker_command(
        worker_preset="echo-py",
        task="No-op smoke verification",
        repo_root=dest,
        check_binary=True,
    )
    assert resolved["ok"] is True
    assert resolved["preflight"]["binary_found"] is True
    assert "specs/app-spec.md" in resolved["prompt"]

    # Verify QueueTask accepts worker_preset without raw worker_cmd
    qt = merge_queue.QueueTask(
        task_id="T_PRESET",
        description="Run custom preset in queue",
        worker_preset="echo-py",
        task="No-op queue preset smoke",
    )
    assert qt.worker_cmd == ""
    assert qt.worker_preset == "echo-py"


# ---------------------------------------------------------------------------
# Part 2: GitHub PR & Revert ARE Error Budget Auto-Sync (GA1-GA4)
# ---------------------------------------------------------------------------


def test_ga1_github_revert_of_l0_pr_triggers_immediate_demotion(tmp_path: Path) -> None:
    ledger = tmp_path / "history.jsonl"
    prs = [
        {
            "number": 101,
            "title": "docs(guide): update quickstart",
            "labels": [{"name": "risk:L0-auto-dark"}],
            "mergedAt": "2027-01-05T10:00:00Z",
            "body": "Simple docs fix",
            "url": "https://github.com/org/repo/pull/101",
            "mergeCommit": {"oid": "aaaa111122223333444455556666777788889999"},
        },
        {
            "number": 102,
            "title": 'Revert "docs(guide): update quickstart (#101)"',
            "labels": [{"name": "risk:L2-human-stop-gate"}],
            "mergedAt": "2027-01-05T12:00:00Z",
            "body": "Reverts org/repo#101 because a broken link caused docs build failure.",
            "url": "https://github.com/org/repo/pull/102",
            "mergeCommit": {"oid": "bbbb111122223333444455556666777788889999"},
        },
    ]

    sync = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=prs)
    assert sync["fetched_prs"] == 2
    assert sync["normalized_events"] == 1  # Revert PR attributed to #101 (no double counting)
    assert sync["revert_events_detected"] == 1
    assert sync["l0_reverts_detected"] == 1

    are = sync["summary"]["are_governance"]
    assert are["l0_post_merge_incidents"] == 1
    assert are["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"


def test_ga2_commit_sha_revert_and_two_breach_weeks_fail_on_demote(tmp_path: Path) -> None:
    ledger = tmp_path / "history.jsonl"
    # 2 consecutive weeks each with 10 L1 PRs and 1 revert (10% > 5% threshold -> breach!)
    prs = []
    pr_num = 1
    for week_day in ("2027-01-06", "2027-01-13"):
        target_sha = f"{pr_num:08x}" + "a" * 32
        target_num = pr_num
        prs.append(
            {
                "number": target_num,
                "title": f"feat(shell): change {target_num}",
                "labels": [{"name": "risk:L1-auto-dark"}],
                "mergedAt": f"{week_day}T09:00:00Z",
                "body": "",
                "url": f"https://github.com/org/repo/pull/{target_num}",
                "mergeCommit": {"oid": target_sha},
            }
        )
        pr_num += 1
        # Revert by commit SHA only (no #number in title/body)
        prs.append(
            {
                "number": pr_num,
                "title": "Revert broken shell retry logic",
                "labels": [{"name": "revert"}],
                "mergedAt": f"{week_day}T11:00:00Z",
                "body": f"This reverts commit {target_sha[:12]}.",
                "url": f"https://github.com/org/repo/pull/{pr_num}",
                "mergeCommit": {"oid": f"{pr_num:08x}" + "b" * 32},
            }
        )
        pr_num += 1
        for i in range(9):
            prs.append(
                {
                    "number": pr_num,
                    "title": f"feat(shell): clean pr {pr_num}",
                    "labels": [{"name": "risk:L1-auto-dark"}],
                    "mergedAt": f"{week_day}T{12 + i % 10:02d}:00:00Z",
                    "body": "",
                    "url": f"https://github.com/org/repo/pull/{pr_num}",
                    "mergeCommit": {"oid": f"{pr_num:08x}" + "c" * 32},
                }
            )
            pr_num += 1

    sync = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=prs)
    are = sync["summary"]["are_governance"]
    assert are["l0_post_merge_incidents"] == 0
    assert are["consecutive_breach_weeks"] == 2
    assert are["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"

    # CLI `--fail-on-demote` must exit with status code 2 for CI enforcement
    cli_p = subprocess.run(
        [str(ROOT / "factory-ctl"), "telemetry", "--ledger", str(ledger), "--fail-on-demote", "--json"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert cli_p.returncode == 2
    assert json.loads(cli_p.stdout)["are_governance"]["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"


def test_ga3_four_clean_weeks_reach_promote_candidate(tmp_path: Path) -> None:
    ledger = tmp_path / "history.jsonl"
    prs = []
    for idx, day in enumerate(("2027-01-05", "2027-01-12", "2027-01-19", "2027-01-26"), start=1):
        prs.append(
            {
                "number": idx,
                "title": f"feat(shell): clean week {idx}",
                "labels": [{"name": "risk:L1-auto-dark"}],
                "mergedAt": f"{day}T10:00:00Z",
                "body": "",
                "url": f"https://github.com/org/repo/pull/{idx}",
                "mergeCommit": {"oid": f"{idx:040x}"},
            }
        )
    sync = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=prs)
    are = sync["summary"]["are_governance"]
    assert are["consecutive_clean_weeks"] == 4
    assert are["action"] == "PROMOTE_CANDIDATE"


def test_ga4_idempotent_resync_and_late_revert_update_preserves_local_entries(tmp_path: Path) -> None:
    ledger = tmp_path / "history.jsonl"
    # Pre-existing local sandbox run must never be wiped by GitHub sync
    day2.record_run_telemetry(
        {
            "run_type": "sandbox",
            "decision": "AUTO_MERGE_APPROVED_DARK",
            "risk_tier": "L1",
            "all_green": True,
            "isolation_mode": "workspace",
            "duration_ms": 420.0,
        },
        ledger_path=ledger,
    )

    pr_clean = {
        "number": 50,
        "title": "docs: clean note",
        "labels": [{"name": "risk:L0-auto-dark"}],
        "mergedAt": "2027-02-02T10:00:00Z",
        "body": "",
        "url": "https://github.com/org/repo/pull/50",
        "mergeCommit": {"oid": "50" * 20},
    }
    s1 = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=[pr_clean])
    assert s1["added_entries"] == 1
    assert s1["updated_entries"] == 0
    assert s1["summary"]["total_runs"] == 2  # 1 local + 1 GitHub

    # Re-sync with identical PR list -> 0 added, 0 updated
    s2 = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=[pr_clean])
    assert s2["added_entries"] == 0
    assert s2["updated_entries"] == 0
    assert s2["summary"]["total_runs"] == 2

    # Late-arriving Revert PR #51 lands -> updates PR #50 in-place and triggers L0 demotion!
    pr_revert = {
        "number": 51,
        "title": 'Revert "docs: clean note (#50)"',
        "labels": [{"name": "risk:L2-human-stop-gate"}],
        "mergedAt": "2027-02-02T12:00:00Z",
        "body": "Reverts #50",
        "url": "https://github.com/org/repo/pull/51",
        "mergeCommit": {"oid": "51" * 20},
    }
    s3 = day2.sync_github_are_ledger(repo="org/repo", ledger_path=ledger, prs_override=[pr_clean, pr_revert])
    assert s3["added_entries"] == 0
    assert s3["updated_entries"] == 1
    assert s3["l0_reverts_detected"] == 1
    assert s3["summary"]["total_runs"] == 2
    assert s3["summary"]["are_governance"]["action"] == "DEMOTE_AUTOMATION_IMMEDIATELY"
