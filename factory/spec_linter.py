"""Spec Pre-Flight Linter for QuotaPulse Dark Factory (User UX Improvement).

Prevents Experiment E6 (Spec Ambiguity -> 100%-verified wrong business logic) and
Phase B S9 (Cross-API Interaction Gap) BEFORE spending agent tokens.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]


def default_spec_path(repo_root: Path = ROOT) -> Path:
    """Resolve active NLSpec path from factory/factory.yaml (QuotaPulse or standalone project)."""
    yaml_path = repo_root / "factory" / "factory.yaml"
    if yaml_path.is_file():
        try:
            import yaml  # type: ignore

            raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            spec_rel = (raw.get("project") or {}).get("specPath")
            if spec_rel:
                return repo_root / str(spec_rel)
        except Exception:
            pass
    qp = repo_root / "specs" / "quota-pulse-spec.md"
    if qp.is_file():
        return qp
    app_spec = repo_root / "specs" / "app-spec.md"
    if app_spec.is_file():
        return app_spec
    return qp


DEFAULT_SPEC = default_spec_path(ROOT)

AMBIGUITY_PATTERNS = [
    (re.compile(r"AMBIGUITY-\d+", re.IGNORECASE), "明示的な曖昧性マーカーが残存"),
    (re.compile(r"\b(TBD|TODO|FIXME)\b"), "未決定マーカー (TBD/TODO) が残存"),
    (
        re.compile(r"(未確定(?!予約|残高|注文|決済|トランザクション|状態|請求)|要確認|要業務承認|意図的に残された仕様の曖昧点)"),
        "業務意思決定が未完了",
    ),
]

GLOSSARY_STYLE_HINTS = [
    (
        re.compile(r"未確定予約"),
        "ユビキタス言語の統一推奨: 「未確定予約」は `open` 状態の予約（`ReservationStatus.OPEN`）表記への統一を推奨します。",
    ),
]

REQUIRED_SECTIONS = [
    ("functional_spec", re.compile(r"機能要件|Functional Specification", re.IGNORECASE), "機能要件セクション"),
    ("formal_laws", re.compile(r"LAW-\d+|不変条件|Formal Laws", re.IGNORECASE), "形式不変条件 (LAW-*)"),
    ("idempotency", re.compile(r"idempotency_key|冪等", re.IGNORECASE), "冪等性（リトライ・重複耐性）規約"),
    ("error_handling", re.compile(r"Error|エラー|Conflict|禁止", re.IGNORECASE), "異常系・禁止遷移の明文化"),
    ("cross_api", re.compile(r"クロスAPI|既存API|併用|相互作用|cross-api", re.IGNORECASE), "既存APIとのクロス整合性ルール"),
]

BILLING_KEYWORDS = re.compile(r"(返金|日割り|プロレーション|proration|課金|請求|月次リセット)", re.IGNORECASE)
ROUNDING_DECIDED = re.compile(r"(切り捨て|切り上げ|floor|ceil).*(採用|固定|とする)", re.IGNORECASE)
TIMEZONE_DECIDED = re.compile(r"(UTC|JST).*(採用|固定|基準とする)", re.IGNORECASE)


VALID_DOMAIN_PROFILES = ("billing-saas", "generic", "game-simulation")


def load_domain_profile(repo_root: Path = ROOT) -> str:
    """Resolve `project.domainProfile` from factory/factory.yaml (defaults to `billing-saas`)."""
    yaml_path = repo_root / "factory" / "factory.yaml"
    if yaml_path.is_file():
        try:
            import yaml  # type: ignore

            raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            prof = (raw.get("project") or {}).get("domainProfile")
            if isinstance(prof, str) and prof.strip() in VALID_DOMAIN_PROFILES:
                return prof.strip()
        except Exception:
            pass
    return "billing-saas"


def lint_spec(spec_path: Path | None = None, *, domain_profile: str | None = None) -> Dict[str, Any]:
    if spec_path is None:
        spec_path = default_spec_path(ROOT)
    inferred_root = spec_path.parent.parent if spec_path.parent.name == "specs" else ROOT
    profile = domain_profile if domain_profile in VALID_DOMAIN_PROFILES else load_domain_profile(inferred_root)

    if not spec_path.exists():
        return {
            "spec_path": str(spec_path),
            "domain_profile": profile,
            "ready_for_autonomous_run": False,
            "readiness_score": 0,
            "blockers": [{"code": "SPEC_MISSING", "message": f"Spec file not found: {spec_path}"}],
            "warnings": [],
            "passed_checks": [],
        }

    text = spec_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    blockers: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    passed: List[str] = []

    # 1. Scan line-by-line for unresolved ambiguities
    for lineno, line in enumerate(lines, start=1):
        for pat, desc in AMBIGUITY_PATTERNS:
            m = pat.search(line)
            if m:
                blockers.append(
                    {
                        "code": "UNRESOLVED_AMBIGUITY",
                        "line": lineno,
                        "match": m.group(0),
                        "message": f"L{lineno}: {desc} — `{line.strip()[:90]}`",
                        "action": "エージェント実行前に業務ルールを確定し、決定値と根拠をNLSpecへ明文化してください（E6リスク防止）。",
                    }
                )
                break

    # 2. Check mandatory Dark Factory spec sections
    for key, pat, label in REQUIRED_SECTIONS:
        if pat.search(text):
            passed.append(f"{label} を検出")
        elif key == "idempotency" and profile != "billing-saas":
            # Non-billing domains (generic / game-simulation) may opt out of mandatory idempotency_key
            continue
        else:
            item = {
                "code": f"MISSING_{key.upper()}",
                "message": f"{label} がNLSpecに見当たりません。",
                "action": f"NLSpecに「{label}」を追記してください（未定義のままAIへ渡すと実装乖離やS9型リークの原因になります）。",
            }
            if key == "cross_api":
                warnings.append(item)
            else:
                blockers.append(item)

    # 3. Domain-specific billing/money ambiguity check (billing-saas profile only)
    if profile == "billing-saas" and BILLING_KEYWORDS.search(text):
        if ROUNDING_DECIDED.search(text):
            passed.append("課金・返金の端数丸めポリシーが確定済み")
        else:
            warnings.append(
                {
                    "code": "BILLING_ROUNDING_UNSPECIFIED",
                    "message": "課金/日割り返金の記述がありますが、端数丸め規則（floor/ceil/返金不可）の確定宣言が見当たりません。",
                    "action": "「`floor`（切り捨て）を採用」のように明示宣言するか、L2ストップゲートで人間確認してください。",
                }
            )
        if TIMEZONE_DECIDED.search(text):
            passed.append("請求期間・リセット時刻のタイムゾーン基準が確定済み")
        else:
            warnings.append(
                {
                    "code": "BILLING_TIMEZONE_UNSPECIFIED",
                    "message": "月次リセット等のタイムゾーン基準（UTC vs テナント現地時刻）の確定宣言が見当たりません。",
                    "action": "「UTC 00:00 を基準とする」等、タイムゾーン境界を明記してください。",
                }
            )

    glossary_hints: List[Dict[str, Any]] = []
    for lineno, line in enumerate(lines, start=1):
        for pat, hint in GLOSSARY_STYLE_HINTS:
            if pat.search(line):
                glossary_hints.append({"line": lineno, "message": hint})

    # 4. Minimal Ontology Lint: flag any `deprecated` term defined in specs/ubiquitous-language.md
    ontology_terms = load_ontology_terms(inferred_root)
    deprecated_terms = [t for t in ontology_terms if t.get("status") == "deprecated"]
    for term_entry in deprecated_terms:
        term = term_entry["term"]
        for lineno, line in enumerate(lines, start=1):
            if term in line:
                warnings.append(
                    {
                        "code": "DEPRECATED_ONTOLOGY_TERM",
                        "line": lineno,
                        "term": term,
                        "owner": term_entry.get("owner", ""),
                        "source": term_entry.get("source", ""),
                        "message": (
                            f"L{lineno}: 廃止済みオントロジー用語 `{term}` を検出 "
                            f"(Owner: {term_entry.get('owner', 'N/A')}, Source: {term_entry.get('source', 'N/A')})"
                        ),
                        "action": f"`{term_entry.get('identifier') or '推奨用語'}` へ置換してください（{term_entry.get('definition', '')}）。",
                    }
                )
                break
    if ontology_terms:
        passed.append(f"最小オントロジー監査完了 ({len(ontology_terms)} terms, deprecated={len(deprecated_terms)})")

    score = 100
    score -= min(60, len(blockers) * 20)
    score -= min(30, len(warnings) * 10)
    score = max(0, score)

    return {
        "spec_path": str(spec_path.relative_to(ROOT)) if spec_path.is_relative_to(ROOT) else str(spec_path),
        "domain_profile": profile,
        "ready_for_autonomous_run": len(blockers) == 0,
        "readiness_score": score,
        "blockers": blockers,
        "warnings": warnings,
        "glossary_hints": glossary_hints,
        "passed_checks": passed,
    }


def load_ontology_terms(repo_root: Path = ROOT) -> List[Dict[str, str]]:
    """Parse minimal ontology metadata (Term, Identifier, Definition, Owner, Source, Status, Valid Period)."""
    glossary_path = repo_root / "specs" / "ubiquitous-language.md"
    if not glossary_path.is_file():
        return []
    entries: List[Dict[str, str]] = []
    for line in glossary_path.read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        m = re.match(r"^\*\*([^*]+)\*\*$", cells[0])
        if not m:
            continue
        term = m.group(1).strip()
        ident = cells[1].replace("`", "").strip()
        defn = cells[2]
        owner = cells[3].replace("`", "").strip() if len(cells) > 3 else ""
        source = cells[4].replace("`", "").strip() if len(cells) > 4 else ""
        status = cells[5].replace("`", "").strip().lower() if len(cells) > 5 else "active"
        valid_period = cells[6].replace("`", "").strip() if len(cells) > 6 else ""
        entries.append(
            {
                "term": term,
                "identifier": ident,
                "definition": defn,
                "owner": owner,
                "source": source,
                "status": status or "active",
                "valid_period": valid_period,
            }
        )
    return entries


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SPEC
    res = lint_spec(target)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["ready_for_autonomous_run"] else 1)
