"""Regression & Governance Tests for Level 4.5 Auto-Merge & L2 Factory Guard.

Verifies the 3 fixes preventing L0/L1 approval friction and factory-harness classification gaps:
  1. `classify_paths()` enforces L2 Human Stop Gate on `factory/`, `mcp-server/`, `.github/`, `specs/adr/`,
     while keeping `docs/`, `app/tests/` (L0) and `app/shell/` (L1) auto-merge eligible.
  2. `.github/CODEOWNERS` covers every L2/L3 directory so `required_approving_review_count=0` +
     `require_code_owner_reviews=True` enforces human review strictly on L2/L3 and 0 reviews on L0/L1.
  3. `setup-github --dry-run` emits Level 4.5 protection (`required_approving_review_count: 0`,
     `require_code_owner_reviews: true`).
  4. `.github/workflows/dark-factory-harness.yml` wires Job 2 (`dark-auto-merge`) strictly behind
     `needs: harness`, same-repo check, `!draft`, `auto_merge_eligible == 'true'`, and head SHA pinning.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))
sys.path.insert(0, str(ROOT / "factory"))

import factory_mcp_server  # noqa: E402


def test_risk_classification_blocks_factory_and_mcp_from_l0_automerge() -> None:
    # True L0 (docs, tests) -> auto-merge eligible
    r_l0 = factory_mcp_server.classify_paths(["README.md", "docs/reproducibility-guide.md", "app/tests/test_core.py"])
    assert r_l0["risk_tier"] == "L0"
    assert r_l0["human_stop_gate_required"] is False
    assert r_l0["agent_write_blocked"] is False

    # True L1 (imperative shell) -> auto-merge eligible
    r_l1 = factory_mcp_server.classify_paths(["app/shell/service.py"])
    assert r_l1["risk_tier"] == "L1"
    assert r_l1["human_stop_gate_required"] is False
    assert r_l1["agent_write_blocked"] is False

    # L2 (core domain, specs, factory harness, MCP server, GitHub workflows) -> MUST trigger Human Stop Gate
    for path in [
        "app/core/rollover.py",
        "specs/quota-pulse-spec.md",
        "specs/adr/003-exploration-lane-and-graduation-gate.md",
        "factory/spec_linter.py",
        "factory/graduation.py",
        "mcp-server/factory_mcp_server.py",
        ".github/workflows/dark-factory-harness.yml",
    ]:
        r = factory_mcp_server.classify_paths([path])
        assert r["risk_tier"] == "L2", f"Expected L2 for {path}, got {r}"
        assert r["human_stop_gate_required"] is True
        assert r["agent_write_blocked"] is False

    # L3 (agent-immutable boundaries) -> MUST block agent writes
    for path in [
        "holdout/scenarios.py",
        "specs/laws/credit_ledger_laws.py",
        "factory/policies/boundary-policy.json",
        "factory/hooks/pre-commit-gate.sh",
    ]:
        r = factory_mcp_server.classify_paths([path])
        assert r["risk_tier"] == "L3", f"Expected L3 for {path}, got {r}"
        assert r["agent_write_blocked"] is True
        assert r["human_stop_gate_required"] is True


def test_codeowners_and_setup_github_enforce_level45_split() -> None:
    co_text = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    for required_prefix in [
        "/holdout/",
        "/specs/laws/",
        "/factory/policies/",
        "/factory/hooks/",
        "/.github/",
        "/app/core/",
        "/specs/quota-pulse-spec.md",
        "/specs/adr/",
        "/factory/",
        "/mcp-server/",
    ]:
        assert required_prefix in co_text, f"Missing CODEOWNERS entry for {required_prefix}"

    # Verify setup-github --dry-run sets required_approving_review_count=0 + require_code_owner_reviews=True
    proc = subprocess.run(
        [str(ROOT / "factory-ctl"), "setup-github", "--owner", "kantigravity", "--repo", "quotapulse-dark-factory-poc", "--dry-run"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    json_start = proc.stdout.find("{")
    payload = json.loads(proc.stdout[json_start:])
    reviews = payload["required_pull_request_reviews"]
    assert reviews["required_approving_review_count"] == 0
    assert reviews["require_code_owner_reviews"] is True


def test_ci_workflow_two_job_dark_automerge_guards() -> None:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "dark-factory-harness.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert "harness" in jobs and "dark-auto-merge" in jobs
    am = jobs["dark-auto-merge"]
    assert am["needs"] == "harness"
    cond = str(am["if"])
    assert "auto_merge_eligible == 'true'" in cond
    assert "!github.event.pull_request.draft" in cond
    assert "head.repo.full_name == github.repository" in cond
    assert am["permissions"]["contents"] == "write"
    script_text = am["steps"][0]["with"]["script"]
    assert "sha: headSha" in script_text
    assert 'merge_method: "squash"' in script_text
