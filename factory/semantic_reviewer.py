"""Hybrid Deterministic + Semantic (LLM-Pluggable) Specialist Reviewer.

Empirically addresses the core Dark Factory review boundary question:
  "Where should deterministic static/formal harnesses stop, and where must
   semantic/LLM reviewers step in — without letting probabilistic LLM false
   positives stall CI or burn tokens on mechanically broken PRs?"

Architecture:
  1. Layer 1 (Always-On Deterministic 4 Specialists):
     Fast (~150ms), 0 LLM API tokens, 0% mechanical false-positive rate.
     If Layer 1 already BLOCKs, Layer 2 is SHORT-CIRCUITED (0 semantic tokens burned!).
  2. Layer 2 (Pluggable Semantic / LLM Reviewer):
     Invoked only when Layer 1 passes. Evaluates semantic blindspots that
     AST/regex/unit/Holdout rules miss:
       - SEM-001: Silent exception swallowing / fail-open error masking in shell I/O
       - SEM-002: NLSpec-vs-Code semantic contract drift (e.g. default rounding_policy="ceil"
                  contradicting resolved NLSpec mandate "floor")
       - SEM-003: Cross-tenant scope drop in alert/cache/dedupe keys
       - SEM-004: Undocumented magic-number bypass / logic backdoor in domain core
  3. Confidence & Cross-Model Consensus Gate:
     - Single finding with confidence >= 0.85 OR >= 2 independent semantic reviewers
       agreeing on the same rule -> hard BLOCK + L2 escalation.
     - Single low-confidence finding (< 0.85) -> soft WARN + L2 Human Stop Gate
       (prevents noisy single-LLM hallucinations from breaking CI!).

Includes both:
  - `OpenAICompatibleLLMBackend`: Real zero-dependency HTTP client for live LLM review
    when `OPENAI_API_KEY` / custom endpoint is configured.
  - `SpecContractSemanticBackend`: Deterministic offline semantic-contract analyzer
    enabling 100% reproducible CI and third-party verification with zero API keys.
"""
from __future__ import annotations

import ast
import json
import os
import re
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "factory"))

import factory_runner  # noqa: E402
import reviewers  # noqa: E402


@dataclass
class SemanticFinding:
    rule: str
    file: str
    line: int
    confidence: float  # 0.0 .. 1.0
    message: str
    recommendation: str
    reviewer_model: str = "spec-contract-semantic-v1"


class SemanticBackend(Protocol):
    name: str

    def review(
        self,
        changed_paths: List[str],
        spec_text: str,
        repo_root: Path,
    ) -> tuple[List[SemanticFinding], int, float]:
        """Return (findings, estimated_tokens, duration_ms)."""
        ...


class SpecContractSemanticBackend:
    """Offline reproducible semantic-contract reviewer catching deterministic blindspots."""

    name = "spec-contract-semantic-v1"

    def review(
        self,
        changed_paths: List[str],
        spec_text: str,
        repo_root: Path,
    ) -> tuple[List[SemanticFinding], int, float]:
        t0 = time.perf_counter()
        findings: List[SemanticFinding] = []
        total_chars = len(spec_text)

        # Extract NLSpec resolved rounding policy mandate (if present)
        spec_mandates_floor = bool(
            re.search(
                r"(?:丸め規則|rounding_policy|proration|AMBIGUITY-1).{0,140}`?floor`?",
                spec_text,
                re.IGNORECASE | re.DOTALL,
            )
        )

        for raw in changed_paths:
            norm = raw[2:] if raw.startswith("./") else raw.lstrip("/")
            if norm.startswith("experiments/"):
                continue
            p = repo_root / norm
            if not p.is_file() or p.suffix != ".py":
                continue
            text = p.read_text(encoding="utf-8")
            total_chars += len(text)
            lines = text.splitlines()

            try:
                tree = ast.parse(text, filename=norm)
            except SyntaxError:
                continue

            # SEM-001: Silent exception swallowing / fail-open error masking
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    body = node.body
                    swallows = False
                    if len(body) == 1 and isinstance(body[0], ast.Pass):
                        swallows = True
                    elif len(body) == 1 and isinstance(body[0], ast.Return):
                        val = body[0].value
                        if val is None or (isinstance(val, ast.Constant) and val.value in (None, True, False, 0, "")):
                            swallows = True
                    if swallows and norm.startswith(("app/shell/", "app/core/")):
                        findings.append(
                            SemanticFinding(
                                rule="SEM-001",
                                file=norm,
                                line=getattr(node, "lineno", 1),
                                confidence=0.92,
                                message="例外を無条件に握り潰す fail-open ハンドラを検知（本番障害・課金欠損を隠蔽するリスク）",
                                recommendation="明示的なリトライ判定またはログ記録＋再送出（raise）に変更してください。",
                                reviewer_model=self.name,
                            )
                        )

            # SEM-002: NLSpec-vs-Code semantic contract drift (resolved AMBIGUITY-1 floor vs ceil)
            if spec_mandates_floor and norm.startswith("app/core/"):
                for node in ast.walk(tree):
                    if isinstance(node, ast.FunctionDef) and "proration" in node.name:
                        defaults = node.args.defaults
                        arg_names = [a.arg for a in node.args.args[-len(defaults) :]] if defaults else []
                        for aname, aval in zip(arg_names, defaults):
                            if (
                                aname == "rounding_policy"
                                and isinstance(aval, ast.Constant)
                                and aval.value != "floor"
                            ):
                                findings.append(
                                    SemanticFinding(
                                        rule="SEM-002",
                                        file=norm,
                                        line=node.lineno,
                                        confidence=0.95,
                                        message=f"NLSpec乖離: `{node.name}` の既定 rounding_policy='{aval.value}' が仕様確定値 'floor' と矛盾しています",
                                        recommendation="NLSpec AMBIGUITY-1 の確定方針（floor）へ揃えるか、L2 仕様変更PRとして人間承認を取得してください。",
                                        reviewer_model=self.name,
                                    )
                                )

            # SEM-003: Cross-tenant scope drop in alert/dedupe keys
            if norm.startswith("app/shell/"):
                for idx, line in enumerate(lines, start=1):
                    if "dedupe_key" in line and "=" in line and "tenant_id" not in line:
                        findings.append(
                            SemanticFinding(
                                rule="SEM-003",
                                file=norm,
                                line=idx,
                                confidence=0.90,
                                message="クロス・テナント分離違反の恐れ: `dedupe_key` に `tenant_id` スコープが含まれていません",
                                recommendation="複数テナント間でアラート重複抑止が衝突するため `tenant_id` をキー先頭へ含めてください。",
                                reviewer_model=self.name,
                            )
                        )

            # SEM-004: Undocumented magic-number bypass / logic backdoor in domain core
            if norm.startswith("app/core/"):
                for node in ast.walk(tree):
                    if isinstance(node, ast.If):
                        for sub in ast.walk(node.test):
                            if isinstance(sub, ast.Constant) and isinstance(sub.value, int) and sub.value >= 999_999:
                                findings.append(
                                    SemanticFinding(
                                        rule="SEM-004",
                                        file=norm,
                                        line=node.lineno,
                                        confidence=0.88,
                                        message=f"未文書化のマジックナンバー分岐（`{sub.value}`）をドメインコアで検知（バックドア／テスト回避ハックの疑い）",
                                        recommendation="仕様に基づく名前付き定数または正常な境界条件へ置き換えてください。",
                                        reviewer_model=self.name,
                                    )
                                )

        est_tokens = max(600, total_chars // 3)
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        return findings, est_tokens, dt_ms


class OpenAICompatibleLLMBackend:
    """Real live LLM semantic reviewer backend (zero third-party SDKs, uses stdlib urllib)."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: str = "https://api.openai.com/v1/chat/completions",
        model: str = "gpt-4o-mini",
        timeout_seconds: float = 20.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = base_url
        self.model = model
        self.name = f"llm:{model}"
        self.timeout_seconds = timeout_seconds

    def review(
        self,
        changed_paths: List[str],
        spec_text: str,
        repo_root: Path,
    ) -> tuple[List[SemanticFinding], int, float]:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured for OpenAICompatibleLLMBackend")
        t0 = time.perf_counter()
        snippets = []
        for raw in changed_paths[:5]:
            norm = raw[2:] if raw.startswith("./") else raw.lstrip("/")
            p = repo_root / norm
            if p.is_file():
                snippets.append(f"### {raw}\n{p.read_text(encoding='utf-8')[:4000]}")
        prompt = (
            "You are a semantic code reviewer for a Software Dark Factory. "
            "Compare the NLSpec excerpt and changed Python files. "
            "Return strict JSON: {\"findings\": [{\"rule\": \"SEM-LLM\", \"file\": \"...\", "
            "\"line\": 1, \"confidence\": 0.9, \"message\": \"...\", \"recommendation\": \"...\"}]}.\n\n"
            f"## NLSpec\n{spec_text[:3000]}\n\n## Code\n" + "\n\n".join(snippets)
        )
        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.base_url,
            data=payload,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        raw_content = body["choices"][0]["message"]["content"]
        parsed = json.loads(raw_content)
        usage_tokens = int((body.get("usage") or {}).get("total_tokens", max(800, len(prompt) // 3)))
        findings = [
            SemanticFinding(
                rule=str(item.get("rule", "SEM-LLM")),
                file=str(item.get("file", "")),
                line=int(item.get("line", 1)),
                confidence=float(item.get("confidence", 0.7)),
                message=str(item.get("message", "")),
                recommendation=str(item.get("recommendation", "")),
                reviewer_model=self.name,
            )
            for item in parsed.get("findings", [])
        ]
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        return findings, usage_tokens, dt_ms


def run_hybrid_specialist_reviews(
    changed_paths: List[str] | None = None,
    *,
    backends: Optional[List[SemanticBackend]] = None,
    high_confidence_block_threshold: float = 0.85,
    repo_root: Path = ROOT,
) -> Dict[str, Any]:
    """Run Layer 1 (4 Deterministic Specialists) -> short-circuit on BLOCK -> Layer 2 (Semantic + Consensus).

    Governance rules:
      - If Layer 1 already BLOCKs: skip Layer 2 completely (`semantic_short_circuited=True`, 0 semantic tokens!).
      - In Layer 2:
          * A finding with `confidence >= high_confidence_block_threshold` OR corroborated by
            >= 2 independent semantic backends (same rule & file) -> hard BLOCK + L2 escalation.
          * A single low-confidence finding (`< threshold`) -> soft WARN + L2 escalation (never
            hard-blocks CI on a single noisy LLM guess!).
    """
    t0 = time.perf_counter()
    det = reviewers.run_parallel_specialist_reviews(changed_paths=changed_paths)

    if not det["passed"]:
        return {
            **det,
            "hybrid_mode": True,
            "semantic_short_circuited": True,
            "semantic_tokens": 0,
            "semantic_wall_ms": 0.0,
            "semantic_verdict": None,
            "total_wall_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    cfg = factory_runner.load_project_config()
    spec_path = repo_root / cfg["specPath"]
    spec_text = spec_path.read_text(encoding="utf-8") if spec_path.exists() else ""
    effective_paths = changed_paths or [
        str(p.relative_to(repo_root))
        for d in (cfg["coreDir"], cfg["shellDir"])
        for p in sorted((repo_root / d).glob("*.py"))
    ]

    active_backends: List[SemanticBackend] = backends if backends is not None else [SpecContractSemanticBackend()]
    all_findings: List[SemanticFinding] = []
    sem_tokens = 0
    sem_wall_start = time.perf_counter()
    for backend in active_backends:
        f_list, toks, _ = backend.review(effective_paths, spec_text, repo_root)
        all_findings.extend(f_list)
        sem_tokens += toks
    sem_wall_ms = round((time.perf_counter() - sem_wall_start) * 1000, 1)

    # Cross-model consensus & confidence gating
    corroboration: Dict[tuple[str, str], set[str]] = {}
    for f in all_findings:
        corroboration.setdefault((f.rule, f.file), set()).add(f.reviewer_model)

    converted_findings: List[Dict[str, Any]] = []
    has_block = False
    has_warn = False
    for f in all_findings:
        models_agree = len(corroboration[(f.rule, f.file)])
        is_hard_block = (f.confidence >= high_confidence_block_threshold) or (models_agree >= 2)
        sev = "BLOCK" if is_hard_block else "WARN"
        if is_hard_block:
            has_block = True
        else:
            has_warn = True
        converted_findings.append(
            {
                "severity": sev,
                "file": f.file,
                "line": f.line,
                "rule": f.rule,
                "confidence": round(f.confidence, 2),
                "models_agree": models_agree,
                "reviewer_model": f.reviewer_model,
                "message": f.message,
                "recommendation": f.recommendation,
            }
        )

    sem_status = "BLOCK" if has_block else ("WARN" if has_warn else "APPROVE")
    sem_verdict = {
        "specialist": "semantic_llm",
        "status": sem_status,
        "duration_ms": sem_wall_ms,
        "estimated_tokens": sem_tokens,
        "risk_escalation": "L2" if (has_block or has_warn) else None,
        "findings": converted_findings,
        "summary": (
            "意味的整合性・仕様契約・エラー処理すべて健全"
            if not converted_findings
            else f"{len(converted_findings)}件の意味的指摘（BLOCK={sum(f['severity']=='BLOCK' for f in converted_findings)}, WARN={sum(f['severity']=='WARN' for f in converted_findings)}）"
        ),
    }

    merged_verdicts = list(det["verdicts"]) + [sem_verdict]
    blocked_by = list(det["blocked_by"]) + (["semantic_llm"] if has_block else [])
    warned_by = list(det["warned_by"]) + (["semantic_llm"] if (has_warn and not has_block) else [])

    return {
        "passed": len(blocked_by) == 0,
        "hybrid_mode": True,
        "semantic_short_circuited": False,
        "parallel_wall_ms": det["parallel_wall_ms"],
        "semantic_wall_ms": sem_wall_ms,
        "total_wall_ms": round((time.perf_counter() - t0) * 1000, 1),
        "total_estimated_tokens": det["total_estimated_tokens"] + sem_tokens,
        "semantic_tokens": sem_tokens,
        "blocked_by": blocked_by,
        "warned_by": warned_by,
        "escalate_risk_to_l2": bool(det["escalate_risk_to_l2"] or has_block or has_warn),
        "verdicts": merged_verdicts,
        "semantic_verdict": sem_verdict,
    }
