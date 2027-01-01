"""Graduation Gate & 4-Layer Spec Distillation Engine (`./factory-ctl graduate`).

Bridges Exploration Studio (either in-repo `explore/<exp-id>` for 1->10 features OR an
external 0->1 repository via `--from <path>`) into the Software Dark Factory input contract:
  1. Factory Fit Economic Gate (parametric breakeven model from docs/final-dark-factory-report.md §7.2):
     -> `KILL` | `THIN_SHIP` | `GRADUATE_TO_FACTORY`
  2. Deterministic Layer-1 4-Layer Distillation:
     - NLSpec patch / standalone spec (`nlspec_distilled.md`)
     - Ubiquitous Language patch + conflict audit (`ubiquitous_language_patch.md`)
     - Z3 Formal Law draft (`laws_draft.py`)
     - Operator-only Holdout scenario seeds (`holdout_seeds.py`)
     - DTU requirements & Pure Core/Shell design sketch
     - Operator L3 PR checklist (`operator_l3_pr_checklist.md`)
  3. Pre-Flight Quality Gate:
     - Runs `spec_linter.lint_spec()` on the distilled NLSpec and enforces 100/100 (0 blockers, 0 warnings).
     - Stages outputs under `.factory-runs/graduation/<exp-id>/` WITHOUT mutating L3 files.
     - Emits SHA-256 signed `graduation_receipt.json`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import explore  # noqa: E402
import spec_linter  # noqa: E402

DEFAULT_ECONOMICS: Dict[str, float] = {
    "engineer_hourly_usd": 100.0,       # W_hr
    "review_hours_saved_per_pr": 0.5,   # h_rev
    "operator_monthly_hours": 8.0,      # H_ops
    "per_pr_run_cost_usd": 1.50,        # c_run
    "platform_init_cost_usd": 8000.0,   # C_plat
    "project_init_cost_usd": 2400.0,    # C_proj
}

DEFAULT_GRADUATION_ROOT = ROOT / ".factory-runs" / "graduation"

PLACEHOLDER_PATTERNS = [
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"\?\?\?"),
    re.compile(r"未定|要確認|未確定(?!予約|残高|注文|決済|トランザクション|状態|請求)"),
]


def load_economics(repo_root: Path = ROOT) -> Dict[str, float]:
    econ = dict(DEFAULT_ECONOMICS)
    fy = repo_root / "factory" / "factory.yaml"
    if not fy.exists():
        return econ
    try:
        import yaml  # type: ignore

        raw = yaml.safe_load(fy.read_text(encoding="utf-8")) or {}
        exp_cfg = raw.get("exploration") or {}
        custom = exp_cfg.get("economics") or {}
        if isinstance(custom, dict):
            for k in econ:
                if k in custom:
                    econ[k] = float(custom[k])
    except Exception:
        pass
    return econ


def evaluate_factory_fit(
    bundle_meta: Dict[str, Any],
    economics: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Deterministic Factory Fit Gate implementing the §7.2 parametric breakeven model."""
    econ = dict(DEFAULT_ECONOMICS)
    if economics:
        econ.update(economics)

    fit = bundle_meta.get("factoryFit") or {}
    n_dark = float(fit.get("expected_monthly_dark_prs", 0))
    services = max(1, int(fit.get("expected_service_count", 1)))
    b_inc = float(fit.get("monthly_incident_avoidance_usd", 0.0))
    has_critical = bool(fit.get("has_critical_invariants", False))
    kill_triggered = bool(fit.get("kill_criteria_triggered", False))

    w_hr = econ["engineer_hourly_usd"]
    h_rev = econ["review_hours_saved_per_pr"]
    h_ops = econ["operator_monthly_hours"]
    c_run = econ["per_pr_run_cost_usd"]
    c_plat = econ["platform_init_cost_usd"]
    c_proj = econ["project_init_cost_usd"]

    net_monthly = round((n_dark * h_rev - h_ops) * w_hr + b_inc - n_dark * c_run, 2)
    amortized_init = round(c_plat / services + c_proj, 2)
    payback_months = round(amortized_init / net_monthly, 2) if net_monthly > 0 else None

    if kill_triggered:
        decision = "KILL"
        rationale = "Kill Criteria triggered during exploration — archive findings with zero Dark Factory investment."
    elif net_monthly > 0:
        decision = "GRADUATE_TO_FACTORY"
        rationale = (
            f"Positive monthly net benefit (${net_monthly}/mo, payback ~{payback_months} mo at S={services}, "
            f"N_dark={int(n_dark)} PR/mo) justifies Dark Factory onboarding."
        )
    elif has_critical:
        decision = "GRADUATE_TO_FACTORY"
        rationale = (
            f"Economics alone are negative (${net_monthly}/mo), but critical domain invariants "
            f"(billing/auth/state integrity) justify governed Dark Factory protection."
        )
    else:
        decision = "THIN_SHIP"
        rationale = (
            f"Negative monthly net benefit (${net_monthly}/mo at S={services}, N_dark={int(n_dark)} PR/mo) "
            f"and no critical formal invariants — ship as a lightweight non-factory app/PR to avoid Harness Tax deficit."
        )

    return {
        "decision": decision,
        "rationale": rationale,
        "inputs": {
            "expected_monthly_dark_prs": int(n_dark),
            "expected_service_count": services,
            "monthly_incident_avoidance_usd": b_inc,
            "has_critical_invariants": has_critical,
            "kill_criteria_triggered": kill_triggered,
        },
        "economics": {
            "net_monthly_usd": net_monthly,
            "amortized_init_cost_usd": amortized_init,
            "payback_months": payback_months,
        },
    }


def _parse_markdown_sections(text: str) -> Dict[str, str]:
    """Extract level-2 markdown sections (`## Heading`) keyed by normalized lowercase heading."""
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            raw_head = m.group(1).strip().lower()
            current = re.sub(r"^\d+[\.\)\s、:：-]+", "", raw_head).strip() or raw_head
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _get_section(sections: Dict[str, str], *aliases: str) -> str:
    """Return combined content of all sections matching any English/Japanese alias."""
    matched: List[str] = []
    for key, val in sections.items():
        if not val.strip():
            continue
        if any(alias.lower() in key for alias in aliases):
            matched.append(val.strip())
    return "\n\n".join(matched)


def _extract_bullets(section_text: str) -> List[str]:
    items: List[str] = []
    for line in section_text.splitlines():
        s = line.strip()
        if s.startswith(("- ", "* ")):
            items.append(s[2:].strip())
    return items


def _has_placeholders(text: str) -> List[str]:
    hits: List[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for pat in PLACEHOLDER_PATTERNS:
            m = pat.search(line)
            if m:
                hits.append(f"L{lineno}: unresolved marker `{m.group(0)}` -> `{line.strip()[:80]}`")
                break
    return hits


def _extract_law_ids(invariants_text: str) -> List[Tuple[str, str]]:
    laws: List[Tuple[str, str]] = []
    for line in invariants_text.splitlines():
        m = re.search(r"(LAW-[A-Z0-9_-]+)\s*(?:\(([^)]+)\))?\**\s*:\s*(.+)", line)
        if m:
            law_id = m.group(1)
            desc = (f"({m.group(2)}) " if m.group(2) else "") + m.group(3).strip()
            laws.append((law_id, desc))
    return laws


def _extract_existing_terms(glossary_path: Optional[Path]) -> set[str]:
    if not glossary_path or not glossary_path.is_file():
        return set()
    terms: set[str] = set()
    for line in glossary_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*\*\*([^*]+)\*\*", line)
        if m:
            terms.add(m.group(1).strip().lower())
    return terms


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_nlspec_patch(
    exp_id: str,
    title: str,
    mode: str,
    functional: str,
    decisions: str,
    invariants: str,
    *,
    domain_profile: str = "billing-saas",
) -> str:
    decisions_heading = (
        "確定済みビジネス意思決定ログ（課金・運用ポリシー）"
        if domain_profile == "billing-saas"
        else "確定済み設計・運用意思決定ログ（Domain Decisions）"
    )
    if mode == "greenfield_0_to_1":
        return f"""# NLSpec: {title} (Distilled from Exploration `{exp_id}`)

## 1. 機能要件（Functional Specification）
{functional}

## 2. 絶対に破ってはならない不変条件（Formal Laws）
{invariants}

## 3. {decisions_heading}
{decisions}
"""
    return f"""<!-- Distilled Feature Spec Patch from Exploration `{exp_id}` -->

### 新規要件: {title} (`{exp_id}`)
{functional}

### 追加不変条件・クロスAPI整合性ルール（Formal Laws & Cross-API）
{invariants}

### 追加{decisions_heading}
{decisions}
"""


def _build_laws_draft(exp_id: str, title: str, laws: List[Tuple[str, str]]) -> str:
    checks = []
    for idx, (law_id, desc) in enumerate(laws, start=1):
        safe_fn = re.sub(r"[^a-z0-9_]", "_", law_id.lower())
        checks.append(
            f"""def prove_{safe_fn}() -> dict:
    \"\"\"{law_id}: {desc}\"\"\"
    s = Solver()
    # TODO(Operator-L3): Encode exact domain transition constraints for {law_id}
    x = Int("x_{idx}")
    s.add(x >= 0, x < 0)  # placeholder unsatisfiable violation check
    proved = s.check() == unsat
    return {{"law": "{law_id}", "description": {desc!r}, "proved": proved}}
"""
        )
    fn_calls = ", ".join(
        f"prove_{re.sub(r'[^a-z0-9_]', '_', lid.lower())}()" for lid, _ in laws
    )
    body = "\n\n".join(checks) if checks else "def prove_placeholder() -> dict:\n    return {'law': 'LAW-DRAFT', 'proved': False}\n"
    calls_expr = f"[{fn_calls}]" if fn_calls else "[prove_placeholder()]"
    return f'''"""OPERATOR-ONLY L3 DRAFT: Formal Laws distilled from exploration `{exp_id}` ({title}).

Review and tighten constraints before merging into `specs/laws/` and running `./factory-ctl seal`.
"""
from __future__ import annotations

import json
from z3 import Int, Solver, unsat


{body}


if __name__ == "__main__":
    proofs = {calls_expr}
    print(json.dumps({{"exp_id": "{exp_id}", "all_proved": all(p["proved"] for p in proofs), "proofs": proofs}}, ensure_ascii=False, indent=2))
'''


def _build_holdout_seeds(exp_id: str, title: str, failure_cases: List[str]) -> str:
    scenarios = []
    for idx, item in enumerate(failure_cases, start=1):
        scenarios.append(
            f"""    {{
        "seed_id": "SEED_{idx}",
        "source_exp": "{exp_id}",
        "description": {item!r},
        "operator_action": "Implement isolated black-box assertion in holdout/scenarios.py and run `./factory-ctl seal`",
    }}"""
        )
    joined = ",\n".join(scenarios)
    return f'''"""OPERATOR-ONLY L3 HOLDOUT SEEDS distilled from exploration `{exp_id}` ({title}).

SECURITY BOUNDARY: Never expose this file or its implemented tests to autonomous coding workers.
Merge reviewed scenarios into `holdout/scenarios.py` via an `operator:harness-change` L3 PR.
"""
from __future__ import annotations

HOLDOUT_SEEDS = [
{joined}
]
'''


def _dedupe_blockers(blockers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Eliminate triplicate TODO/ambiguity blocker noise across findings + patch + candidate lint (solves F-G5)."""
    seen_exact: set[Tuple[str, str]] = set()
    placeholder_snippets: set[str] = set()
    deduped: List[Dict[str, Any]] = []
    for b in blockers:
        code = str(b.get("code", ""))
        msg = str(b.get("message", ""))
        # Extract quoted line snippet if present (e.g. `-> \`...\`` or `— \`...\``)
        m_snip = re.search(r"`([^`]{4,})`", msg.split("—")[-1] if "—" in msg else msg.split("->")[-1])
        snip = m_snip.group(1).strip() if m_snip else ""
        if code == "UNRESOLVED_FINDINGS_PLACEHOLDER" and snip:
            placeholder_snippets.add(snip)
        if code == "UNRESOLVED_AMBIGUITY" and snip and snip in placeholder_snippets:
            continue
        key = (code, snip or msg)
        if key in seen_exact:
            continue
        seen_exact.add(key)
        deduped.append(b)
    return deduped


def graduate_bundle(
    bundle_dir: Path,
    *,
    repo_root: Path = ROOT,
    out_dir: Optional[Path] = None,
    override_fit_reason: Optional[str] = None,
    existing_spec_path: Optional[Path] = None,
    existing_glossary_path: Optional[Path] = None,
    deep_distill: bool = False,
    l2_backend: Optional[Any] = None,
    domain_profile: Optional[str] = None,
    mark_graduated: bool = False,
) -> Dict[str, Any]:
    """Run the Graduation Gate: Factory Fit -> 4-Layer Distillation -> lint-spec 100/100 -> Receipt."""
    bdir = bundle_dir.resolve()
    rroot = repo_root.resolve()
    bundle = explore.load_bundle(bdir)
    if not bundle["valid"]:
        return {
            "status": "INVALID_BUNDLE",
            "graduated": False,
            "exp_id": bundle.get("exp_id", bdir.name),
            "errors": bundle["errors"],
        }

    meta = bundle["meta"]
    md = meta.get("metadata") or {}
    exp_id = str(md.get("id") or bdir.name)
    title = str(md.get("title") or exp_id)
    mode = str(md.get("mode") or "feature_1_to_10")
    effective_profile = (
        domain_profile
        or (str(md.get("domain_profile")).strip() if md.get("domain_profile") else None)
        or spec_linter.load_domain_profile(rroot)
    )

    # 1. Factory Fit Economic Gate
    econ = load_economics(rroot)
    fit = evaluate_factory_fit(meta, economics=econ)
    if fit["decision"] == "KILL":
        return {
            "status": "KILLED",
            "graduated": False,
            "exp_id": exp_id,
            "mode": mode,
            "factory_fit": fit,
            "message": "Exploration terminated by Kill Criteria. Run `./factory-ctl explore prune --apply` to archive.",
        }
    if fit["decision"] == "THIN_SHIP" and not override_fit_reason:
        return {
            "status": "THIN_SHIP_RECOMMENDED",
            "graduated": False,
            "exp_id": exp_id,
            "mode": mode,
            "factory_fit": fit,
            "message": (
                "Factory Fit recommends lightweight non-factory shipping to avoid Harness Tax deficit. "
                "Pass `--override-fit <reason>` if you intentionally want to graduate anyway."
            ),
        }

    # 2. Parse findings & enforce completeness / zero unresolved ambiguities
    findings_text = bundle["findings_text"]
    sections = _parse_markdown_sections(findings_text)

    functional = _get_section(sections, "functional summary", "functional specification", "機能要件")
    decisions = _get_section(sections, "decisions", "確定済み意思決定", "意思決定", "ビジネス方針", "運用ポリシー")
    glossary_sec = _get_section(sections, "ubiquitous language", "ユビキタス言語", "用語集")
    invariants = _get_section(sections, "cross-api", "invariants", "不変条件", "クロスapi", "クロス整合性")
    failures_sec = _get_section(sections, "failure cases", "holdout", "失敗ケース", "エッジケース", "異常系")
    dtu_sec = _get_section(sections, "external dependencies", "dtu", "外部依存")
    sketch_sec = _get_section(sections, "pure core", "architecture", "アーキテクチャ")

    blockers: List[Dict[str, Any]] = []
    for sec_name, sec_val in [
        ("Functional Summary", functional),
        ("Decisions", decisions),
        ("Cross-API & Invariants", invariants),
        ("Failure Cases (Holdout Seeds)", failures_sec),
    ]:
        if not sec_val.strip():
            blockers.append(
                {
                    "code": "MISSING_FINDINGS_SECTION",
                    "message": f"findings.md に必須セクション `{sec_name}` の内容がありません。",
                }
            )

    for hit in _has_placeholders(findings_text):
        blockers.append({"code": "UNRESOLVED_FINDINGS_PLACEHOLDER", "message": hit})

    laws = _extract_law_ids(invariants)
    if not laws:
        blockers.append(
            {
                "code": "MISSING_FORMAL_LAW_ID",
                "message": "Cross-API & Invariants セクションに `LAW-*: ...` 形式の不変条件が見つかりません。",
            }
        )

    failure_bullets = _extract_bullets(failures_sec)
    if not failure_bullets:
        blockers.append(
            {
                "code": "MISSING_HOLDOUT_SEEDS",
                "message": "Failure Cases (Holdout Seeds) に箇条書きの失敗シナリオ種が1件以上必要です。",
            }
        )

    # 3. Build distilled NLSpec and run real `spec_linter.lint_spec()` (100/100 required!)
    nlspec_patch = _build_nlspec_patch(
        exp_id,
        title,
        mode,
        functional,
        decisions,
        invariants,
        domain_profile=effective_profile,
    )

    if mode == "feature_1_to_10":
        spec_file = existing_spec_path or spec_linter.default_spec_path(rroot)
        base_spec = spec_file.read_text(encoding="utf-8") if spec_file.is_file() else ""
        candidate_full_spec = (base_spec.rstrip() + "\n\n" + nlspec_patch).strip() + "\n"
    else:
        candidate_full_spec = nlspec_patch

    # Evaluate candidate spec via spec_linter using a temp file (no L3 mutation)
    stage_dir = (out_dir.resolve() if out_dir is not None else (DEFAULT_GRADUATION_ROOT / exp_id))
    stage_dir.mkdir(parents=True, exist_ok=True)
    candidate_spec_path = stage_dir / "nlspec_candidate.md"
    candidate_spec_path.write_text(candidate_full_spec, encoding="utf-8")
    lint_result = spec_linter.lint_spec(candidate_spec_path, domain_profile=effective_profile)

    # Also lint the patch itself for unresolved ambiguity/billing markers
    patch_only_path = stage_dir / "nlspec_patch.md"
    patch_only_path.write_text(nlspec_patch, encoding="utf-8")
    patch_lint = spec_linter.lint_spec(patch_only_path, domain_profile=effective_profile)
    for b in patch_lint["blockers"]:
        if b["code"] == "UNRESOLVED_AMBIGUITY":
            blockers.append(b)

    if not lint_result["ready_for_autonomous_run"] or lint_result["readiness_score"] < 100:
        for b in lint_result["blockers"]:
            blockers.append(b)
        for w in lint_result["warnings"]:
            blockers.append({"code": f"LINT_WARNING_AS_GATE:{w['code']}", "message": w["message"]})

    blockers = _dedupe_blockers(blockers)

    if blockers:
        # Clean up partial candidate files and refuse receipt issuance
        candidate_spec_path.unlink(missing_ok=True)
        patch_only_path.unlink(missing_ok=True)
        return {
            "status": "GRADUATION_BLOCKED_AMBIGUITY",
            "graduated": False,
            "exp_id": exp_id,
            "mode": mode,
            "domain_profile": effective_profile,
            "factory_fit": fit,
            "spec_lint": lint_result,
            "blockers": blockers,
        }

    # 4. Glossary conflict audit
    glossary_file = existing_glossary_path or (rroot / "specs" / "ubiquitous-language.md")
    existing_terms = _extract_existing_terms(glossary_file)
    new_terms: List[str] = []
    conflicts: List[str] = []
    for bullet in _extract_bullets(glossary_sec):
        m = re.match(r"`?([A-Za-z0-9_\- ]+)`?", bullet)
        term_name = m.group(1).strip() if m else bullet[:30]
        if term_name.lower() in existing_terms:
            conflicts.append(term_name)
        else:
            new_terms.append(term_name)

    glossary_patch_text = (
        f"# Ubiquitous Language Patch (`{exp_id}`)\n\n"
        f"- New terms: {', '.join(new_terms) or '(none)'}\n"
        f"- Overlaps with existing glossary (verify compatibility): {', '.join(conflicts) or '(none)'}\n\n"
        f"{glossary_sec or '(no glossary additions)'}\n"
    )

    laws_code = _build_laws_draft(exp_id, title, laws)
    holdout_code = _build_holdout_seeds(exp_id, title, failure_bullets)
    dtu_text = f"# DTU Extension Requirements (`{exp_id}`)\n\n{dtu_sec or 'No new external SaaS dependencies.'}\n"
    sketch_text = f"# Pure Core / Imperative Shell Sketch (`{exp_id}`)\n\n{sketch_sec or 'Split pure domain state transitions into app/core/.'}\n"
    checklist_text = f"""# Operator L3 PR Checklist — Graduation of `{exp_id}`

- **Title**: {title}
- **Mode**: `{mode}` | **Domain Profile**: `{effective_profile}`
- **Factory Fit**: `{fit['decision']}` (`NetMonthly=${fit['economics']['net_monthly_usd']}/mo`)
- **Spec Pre-Flight Score**: `{lint_result['readiness_score']}/100` (Blockers: 0, Warnings: 0)
- **Extracted Laws**: {', '.join(lid for lid, _ in laws)}
- **Holdout Seeds**: {len(failure_bullets)} scenario(s)

## Required Operator Steps (2-Stage Pipeline: PR #5 -> PR #6)
1. [ ] Review `nlspec_patch.md` and merge into target NLSpec (`specs/`).
2. [ ] Review `ubiquitous_language_patch.md` and update `specs/ubiquitous-language.md`.
3. [ ] Tighten and merge `laws_draft.py` into `specs/laws/`.
4. [ ] Implement `holdout_seeds.py` scenarios inside `holdout/scenarios.py` (keep hidden from coding agents).
5. [ ] Run `./factory-ctl seal` and open an **`operator:harness-change`** L3 PR (CODEOWNERS sign-off).
6. [ ] After L3 PR merges, run Dark Factory isolated worker (`./factory-ctl sandbox-run` / `blueprint`) to cleanly implement `app/core/` and `app/shell/` from scratch (do NOT copy `spike/`).
7. [ ] Archive/delete exploration bundle via `./factory-ctl explore prune --apply`.
"""

    staged_files: Dict[str, str] = {
        "nlspec_patch.md": nlspec_patch,
        "nlspec_candidate.md": candidate_full_spec,
        "ubiquitous_language_patch.md": glossary_patch_text,
        "laws_draft.py": laws_code,
        "holdout_seeds.py": holdout_code,
        "dtu_requirements.md": dtu_text,
        "pure_core_sketch.md": sketch_text,
        "operator_l3_pr_checklist.md": checklist_text,
    }

    l2_summary: Optional[Dict[str, Any]] = None
    if deep_distill:
        import distiller_l2  # noqa: E402

        spike_chunks: List[str] = []
        for sf in bundle.get("spike_files", []):
            sp = bdir / sf
            if sp.is_file() and sp.suffix == ".py":
                spike_chunks.append(f"# --- {sf} ---\n" + sp.read_text(encoding="utf-8")[:4000])
        l2_res = distiller_l2.run_layer2_distillation(
            exp_id=exp_id,
            title=title,
            findings_text=findings_text,
            laws=laws,
            failure_cases=failure_bullets,
            spike_code="\n\n".join(spike_chunks),
            repo_root=rroot,
            backend=l2_backend,
            domain_profile=effective_profile,
        )
        if not l2_res["passed"]:
            candidate_spec_path.unlink(missing_ok=True)
            patch_only_path.unlink(missing_ok=True)
            meta_blockers = [
                {"code": v["rule"], "message": v["message"]}
                for v in l2_res["z3_meta_audit"].get("violations", [])
            ] + [
                {"code": "HOLDOUT_AST_ERROR", "message": e}
                for e in l2_res["holdout_ast_audit"].get("errors", [])
            ]
            return {
                "status": "GRADUATION_BLOCKED_L2_META_AUDIT",
                "graduated": False,
                "exp_id": exp_id,
                "mode": mode,
                "domain_profile": effective_profile,
                "factory_fit": fit,
                "spec_lint": lint_result,
                "layer2_distillation": {
                    "backend": l2_res["backend"],
                    "passed": False,
                    "estimated_tokens": l2_res["estimated_tokens"],
                    "duration_ms": l2_res["duration_ms"],
                    "z3_meta_audit": l2_res["z3_meta_audit"],
                    "holdout_ast_audit": l2_res["holdout_ast_audit"],
                },
                "blockers": meta_blockers,
            }

        staged_files["laws_l2_verified.py"] = l2_res["laws_code"]
        staged_files["holdout_scenarios_l2.py"] = l2_res["holdout_code"]
        l2_summary = {
            "backend": l2_res["backend"],
            "domain_profile": l2_res.get("domain_profile", effective_profile),
            "passed": True,
            "estimated_tokens": l2_res["estimated_tokens"],
            "duration_ms": l2_res["duration_ms"],
            "z3_meta_audit": {
                "passed": l2_res["z3_meta_audit"]["passed"],
                "tautology_free": l2_res["z3_meta_audit"]["tautology_free"],
                "vacuity_checked": l2_res["z3_meta_audit"]["vacuity_checked"],
                "domain_grounded": l2_res["z3_meta_audit"].get("domain_grounded", True),
                "executed_ok": l2_res["z3_meta_audit"]["executed_ok"],
                "checked_functions": l2_res["z3_meta_audit"]["checked_functions"],
            },
            "holdout_ast_audit": l2_res["holdout_ast_audit"],
        }

    staged_hashes: Dict[str, str] = {}
    for fname, content in staged_files.items():
        p = stage_dir / fname
        p.write_text(content, encoding="utf-8")
        staged_hashes[fname] = _sha256_bytes(content.encode("utf-8"))

    input_hashes = {
        name: _sha256_bytes((bdir / name).read_bytes())
        for name in ("explore.yaml", "hypothesis.md", "findings.md")
    }

    receipt_payload: Dict[str, Any] = {
        "apiVersion": "openfactory.dev/v0.2-graduation-receipt",
        "status": "GRADUATED_STAGED_FOR_OPERATOR_L3",
        "graduated": True,
        "exp_id": exp_id,
        "title": title,
        "mode": mode,
        "domain_profile": effective_profile,
        "source_bundle": str(bdir),
        "staging_dir": str(stage_dir),
        "factory_fit": fit,
        "override_fit_reason": override_fit_reason,
        "spec_lint": {
            "readiness_score": lint_result["readiness_score"],
            "ready_for_autonomous_run": lint_result["ready_for_autonomous_run"],
            "blockers": len(lint_result["blockers"]),
            "warnings": len(lint_result["warnings"]),
            "glossary_hints": lint_result.get("glossary_hints", []),
        },
        "extracted_laws": [lid for lid, _ in laws],
        "holdout_seed_count": len(failure_bullets),
        "glossary_new_terms": new_terms,
        "glossary_overlaps": conflicts,
        "l3_files_mutated": False,
        "layer2_distillation": l2_summary,
        "input_sha256": input_hashes,
        "staged_artifacts_sha256": staged_hashes,
    }
    receipt_digest = _sha256_bytes(
        json.dumps(receipt_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    )
    receipt_payload["receipt_sha256"] = receipt_digest
    (stage_dir / "graduation_receipt.json").write_text(
        json.dumps(receipt_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if mark_graduated:
        explore.mark_graduated_bundle(bdir, receipt_sha256=receipt_digest)
        receipt_payload["bundle_marked_graduated"] = True
    return receipt_payload


def render_graduation_pretty(res: Dict[str, Any]) -> str:
    lines = [
        f"=== Graduation Gate: {res.get('exp_id', '?')} ===",
        f"  Status : {res['status']} (graduated={res['graduated']})",
    ]
    fit = res.get("factory_fit")
    if fit:
        ec = fit["economics"]
        lines.append(
            f"  Fit    : {fit['decision']} | NetMonthly=${ec['net_monthly_usd']}/mo "
            f"| Init=${ec['amortized_init_cost_usd']} | Payback={ec['payback_months']} mo"
        )
        lines.append(f"           {fit['rationale']}")
    if res.get("graduated"):
        sl = res["spec_lint"]
        lines.extend(
            [
                f"  Lint   : {sl['readiness_score']}/100 (blockers={sl['blockers']}, warnings={sl['warnings']})",
                f"  Distill: laws={res['extracted_laws']} | holdout_seeds={res['holdout_seed_count']} | l3_mutated={res['l3_files_mutated']}",
            ]
        )
        l2 = res.get("layer2_distillation")
        if l2:
            z3a = l2["z3_meta_audit"]
            ha = l2["holdout_ast_audit"]
            lines.append(
                f"  Layer2 : backend={l2['backend']} | z3_meta=PASS (tautology_free={z3a['tautology_free']}, "
                f"vacuity_checked={z3a['vacuity_checked']}) | holdout_fns={len(ha['scenario_functions'])} "
                f"| est_tokens={l2['estimated_tokens']} ({l2['duration_ms']} ms)"
            )
        lines.extend(
            [
                f"  Staged : {res['staging_dir']}",
                f"  Receipt: {res['receipt_sha256'][:16]}",
            ]
        )
    for b in res.get("blockers", []):
        lines.append(f"  [BLOCK] ({b['code']}) {b['message']}")
    for e in res.get("errors", []):
        lines.append(f"  [ERR  ] {e}")
    return "\n".join(lines)
