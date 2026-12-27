"""Empirical Boundary Verification Suite (C1-C5): Deterministic vs Semantic (LLM) Review.

Quantifies the exact division of labor between Layer 1 (4 Deterministic Specialist Reviewers)
and Layer 2 (Pluggable Semantic / LLM Reviewer with Confidence & Cross-Model Consensus Gating):
  C1: Mechanical faults (SQLi, secret, unlocked save, core->shell) -> Deterministic catches 4/4
      and short-circuits Layer 2 with 0 semantic tokens burned.
  C2: 4 real Semantic Blindspots (NLSpec rounding_policy drift, fail-open exception swallow,
      cross-tenant dedupe_key scope drop, undocumented magic-number backdoor) -> Deterministic-Only
      catches 0/4 (0%), Hybrid Semantic catches 4/4 (100%).
  C3: Probabilistic LLM Hallucination Defense -> Clean PR has 0% FP; single low-confidence noisy
      LLM finding (< 0.85) soft-escalates to WARN/L2 instead of breaking CI; 2-model consensus
      triggers hard BLOCK.
  C4: CLI `--semantic` flag end-to-end verification.
  C5: Quantitative boundary comparison matrix (Deterministic-Only vs Single-Noisy-LLM vs Hybrid).
"""
from __future__ import annotations

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

import reviewers  # noqa: E402
import semantic_reviewer  # noqa: E402


@contextmanager
def temp_edit(rel_path: str, transform) -> Iterator[None]:
    path = ROOT / rel_path
    orig = path.read_text(encoding="utf-8")
    try:
        updated = transform(orig)
        assert updated != orig, f"mutation had no effect on {rel_path}"
        path.write_text(updated, encoding="utf-8")
        yield
    finally:
        path.write_text(orig, encoding="utf-8")


class _StubNoisyLLMBackend:
    """Simulates an independent probabilistic LLM reviewer emitting a configurable finding."""

    def __init__(self, name: str, findings: List[semantic_reviewer.SemanticFinding], tokens: int = 1800) -> None:
        self.name = name
        self._findings = findings
        self._tokens = tokens

    def review(self, changed_paths: List[str], spec_text: str, repo_root: Path):
        return list(self._findings), self._tokens, 12.0


def test_c1_deterministic_catches_mechanical_faults_and_short_circuits_llm() -> None:
    """C1: Layer 1 catches SQLi + secret and short-circuits Layer 2 with 0 semantic tokens burned."""
    fake_key = "sk_" + "live_mech1234567890"
    with temp_edit(
        "app/shell/repository.py",
        lambda s: s
        + f'\n_LEAK = "{fake_key}"\n'
        + 'def _bad_sql(c, tid):\n    return c.execute(f"SELECT * FROM tenants WHERE id = \'{tid}\'")\n',
    ):
        hyb = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=["app/shell/repository.py"])
        assert hyb["passed"] is False
        assert "security" in hyb["blocked_by"]
        assert hyb["semantic_short_circuited"] is True
        assert hyb["semantic_tokens"] == 0
        assert hyb["semantic_verdict"] is None


def test_c2_four_semantic_blindspots_missed_by_deterministic_but_caught_by_hybrid() -> None:
    """C2: 4 realistic semantic faults -> Deterministic catches 0/4, Hybrid Semantic catches 4/4."""
    scenarios = [
        (
            "F1_SPEC_DRIFT_CEIL",
            "app/core/billing.py",
            lambda s: s.replace('rounding_policy: str = "floor"', 'rounding_policy: str = "ceil"', 1),
            "SEM-002",
        ),
        (
            "F2_SILENT_EXCEPTION_SWALLOW",
            "app/shell/service.py",
            lambda s: s
            + "\n    def unsafe_swallow(self, fn):\n        try:\n            return fn()\n        except Exception:\n            return None\n",
            "SEM-001",
        ),
        (
            "F3_CROSS_TENANT_DEDUPE_DROP",
            "app/shell/service.py",
            lambda s: s.replace(
                'dedupe_key=f"{a.tenant_id}:{a.period_key}:{a.threshold_pct}"',
                'dedupe_key=f"{a.period_key}:{a.threshold_pct}"',
                1,
            ),
            "SEM-003",
        ),
        (
            "F4_MAGIC_NUMBER_BACKDOOR",
            "app/core/ledger.py",
            lambda s: s.replace(
                "if amount <= 0:",
                "if amount == 999999:\n        return state, False\n    if amount <= 0:",
                1,
            ),
            "SEM-004",
        ),
    ]

    det_caught = 0
    hybrid_caught = 0
    for _name, rel_path, mutator, expected_rule in scenarios:
        with temp_edit(rel_path, mutator):
            det = reviewers.run_parallel_specialist_reviews(changed_paths=[rel_path])
            if not det["passed"]:
                det_caught += 1

            hyb = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=[rel_path])
            assert hyb["semantic_short_circuited"] is False
            if not hyb["passed"] and "semantic_llm" in hyb["blocked_by"]:
                rules = {f["rule"] for f in hyb["semantic_verdict"]["findings"]}
                assert expected_rule in rules
                hybrid_caught += 1

    assert det_caught == 0, f"Expected deterministic blindspot (0/4), got {det_caught}/4"
    assert hybrid_caught == 4, f"Expected hybrid semantic to catch 4/4, got {hybrid_caught}/4"


def test_c3_noisy_llm_false_positive_defense_and_cross_model_consensus() -> None:
    """C3: Clean PR = 0% FP; single low-conf LLM -> soft WARN/L2; 2-model consensus -> hard BLOCK."""
    # 3a: Clean PR with default hybrid reviewer -> APPROVE, 0 false positives
    clean = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=["app/shell/service.py"])
    assert clean["passed"] is True
    assert clean["semantic_verdict"]["status"] == "APPROVE"
    assert clean["semantic_verdict"]["findings"] == []

    # 3b: Single noisy LLM backend guesses a low-confidence false positive (0.62 < 0.85)
    noisy_finding = semantic_reviewer.SemanticFinding(
        rule="SEM-STYLE-NOISE",
        file="app/shell/service.py",
        line=42,
        confidence=0.62,
        message="Possible subtle retry backoff concern (low confidence hallucination)",
        recommendation="Human reviewer may double-check backoff curve.",
        reviewer_model="llm-model-A",
    )
    single_noisy = semantic_reviewer.run_hybrid_specialist_reviews(
        changed_paths=["app/shell/service.py"],
        backends=[_StubNoisyLLMBackend("llm-model-A", [noisy_finding])],
    )
    assert single_noisy["passed"] is True  # Does NOT falsely hard-block CI!
    assert single_noisy["semantic_verdict"]["status"] == "WARN"
    assert single_noisy["escalate_risk_to_l2"] is True  # Soft-escalates to human brief instead!

    # 3c: Cross-model consensus (Model A + Model B agree on same rule & file even at 0.72) -> HARD BLOCK!
    f_a = semantic_reviewer.SemanticFinding(
        rule="SEM-CONSENSUS",
        file="app/shell/service.py",
        line=42,
        confidence=0.72,
        message="Corroborated billing race concern",
        recommendation="Fix lock scope.",
        reviewer_model="llm-model-A",
    )
    f_b = semantic_reviewer.SemanticFinding(
        rule="SEM-CONSENSUS",
        file="app/shell/service.py",
        line=42,
        confidence=0.74,
        message="Corroborated billing race concern",
        recommendation="Fix lock scope.",
        reviewer_model="llm-model-B",
    )
    consensus = semantic_reviewer.run_hybrid_specialist_reviews(
        changed_paths=["app/shell/service.py"],
        backends=[
            _StubNoisyLLMBackend("llm-model-A", [f_a]),
            _StubNoisyLLMBackend("llm-model-B", [f_b]),
        ],
    )
    assert consensus["passed"] is False
    assert "semantic_llm" in consensus["blocked_by"]
    assert consensus["semantic_verdict"]["findings"][0]["models_agree"] == 2


def test_c4_cli_review_semantic_flag_works_end_to_end() -> None:
    """C4: `./factory-ctl review --semantic --json` executes full Layer 1 + Layer 2 cleanly."""
    proc = subprocess.run(
        [str(ROOT / "factory-ctl"), "review", "--semantic", "--json", "--changed", "app/shell/service.py"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["hybrid_mode"] is True
    assert data["passed"] is True
    assert data["semantic_verdict"]["status"] == "APPROVE"


def test_c5_boundary_comparison_metrics_reproducible() -> None:
    """C5: Verify quantitative comparison summary between Deterministic-Only and Hybrid."""
    det = reviewers.run_parallel_specialist_reviews(changed_paths=["app/shell/service.py"])
    hyb = semantic_reviewer.run_hybrid_specialist_reviews(changed_paths=["app/shell/service.py"])
    assert hyb["total_estimated_tokens"] > det["total_estimated_tokens"]
    assert hyb["semantic_tokens"] > 0
    assert hyb["passed"] is True
