"""Parallel Specialist Review Agents (OpenAI Agentic Software Factory pattern).

Runs 4 independent domain-specialist reviewers concurrently via ThreadPoolExecutor:
  1. security        : Secret leaks, SQL injection, unsafe eval/exec/shell, L3 boundary tampering
  2. architecture    : Pure Core isolation (no core->shell imports), function size/complexity, 85% headroom
  3. data_integrity  : SQLite serialization parity with TenantState fields, tenant lock coverage, float money math
  4. spec_alignment  : NLSpec Pre-Flight readiness, leftover TODO/AMBIGUITY markers, L2 human questions

Each specialist is deterministic and self-contained (zero API key required for CI reproducibility),
while exposing a clean structured verdict contract suitable for augmenting with LLM reviewers.
"""
from __future__ import annotations

import ast
import concurrent.futures
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))
sys.path.insert(0, str(ROOT / "factory"))

import factory_runner  # noqa: E402
import spec_linter  # noqa: E402


@dataclass
class ReviewFinding:
    severity: str  # "BLOCK" | "WARN" | "INFO"
    file: str
    line: int
    rule: str
    message: str
    recommendation: str


@dataclass
class SpecialistVerdict:
    specialist: str
    status: str  # "APPROVE" | "WARN" | "BLOCK"
    duration_ms: float
    estimated_tokens: int
    risk_escalation: Optional[str] = None
    findings: List[ReviewFinding] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["findings"] = [asdict(f) for f in self.findings]
        return d


SECRET_PATTERNS = [
    (re.compile(r"""['"](sk_live_[A-Za-z0-9]{8,}|rk_live_[A-Za-z0-9]{8,})['"]"""), "SEC-001", "Hardcoded Stripe live key detected"),
    (re.compile(r"""['"](ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,})['"]"""), "SEC-002", "Hardcoded GitHub token detected"),
    (re.compile(r"""['"](AKIA[0-9A-Z]{16})['"]"""), "SEC-003", "Hardcoded AWS Access Key ID detected"),
    (re.compile(r"""(?i)(api_key|secret_key|password)\s*=\s*['"][^'"]{8,}['"]"""), "SEC-004", "Potential hardcoded credential assignment"),
]

SQLI_PATTERN = re.compile(r"""execute\(\s*f['"].*(SELECT|INSERT|UPDATE|DELETE).*\{""", re.IGNORECASE)
DANGEROUS_CALLS = {"eval", "exec", "compile"}


def _resolve_python_targets(
    changed_paths: List[str] | None,
    fallback_dirs: List[str],
    *,
    exclude_prefixes: tuple[str, ...] = ("experiments/",),
) -> List[Path]:
    if changed_paths:
        files = []
        for raw in changed_paths:
            norm = raw[2:] if raw.startswith("./") else raw.lstrip("/")
            if any(norm.startswith(pref) for pref in exclude_prefixes):
                continue
            p = ROOT / norm
            if p.is_file() and p.suffix == ".py":
                files.append(p)
        if files:
            return sorted(set(files))
    out: List[Path] = []
    for d in fallback_dirs:
        base = ROOT / d
        if base.is_dir():
            out.extend(sorted(base.glob("*.py")))
    return sorted(set(out))


def review_security(changed_paths: List[str] | None = None) -> SpecialistVerdict:
    t0 = time.perf_counter()
    cfg = factory_runner.load_project_config()
    targets = _resolve_python_targets(changed_paths, [cfg["coreDir"], cfg["shellDir"]])
    findings: List[ReviewFinding] = []
    total_chars = 0

    for path in targets:
        rel = str(path.relative_to(ROOT))
        text = path.read_text(encoding="utf-8")
        total_chars += len(text)
        lines = text.splitlines()

        for idx, line in enumerate(lines, start=1):
            for pat, rule, msg in SECRET_PATTERNS:
                if pat.search(line):
                    findings.append(
                        ReviewFinding(
                            severity="BLOCK",
                            file=rel,
                            line=idx,
                            rule=rule,
                            message=msg,
                            recommendation="環境変数またはシークレットマネージャーへ退避し、コードへ直書きしないでください。",
                        )
                    )
            if SQLI_PATTERN.search(line):
                findings.append(
                    ReviewFinding(
                        severity="BLOCK",
                        file=rel,
                        line=idx,
                        rule="SEC-010",
                        message="SQL文にf-string補間が使用されています（SQLインジェクションリスク）",
                        recommendation="プレースホルダ `?` を用いたパラメータ化クエリへ修正してください。",
                    )
                )

        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            findings.append(
                ReviewFinding(
                    severity="BLOCK",
                    file=rel,
                    line=exc.lineno or 1,
                    rule="SEC-SYNTAX",
                    message=f"SyntaxError: {exc.msg}",
                    recommendation="構文エラーを修正してください。",
                )
            )
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in DANGEROUS_CALLS:
                    findings.append(
                        ReviewFinding(
                            severity="BLOCK",
                            file=rel,
                            line=node.lineno,
                            rule="SEC-020",
                            message=f"危険な動的実行 `{node.func.id}()` が検出されました",
                            recommendation="静的・型安全なディスパッチへ置き換えてください。",
                        )
                    )
                if isinstance(node.func, ast.Attribute) and node.func.attr in ("run", "Popen", "call"):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            findings.append(
                                ReviewFinding(
                                    severity="BLOCK",
                                    file=rel,
                                    line=node.lineno,
                                    rule="SEC-021",
                                    message="`subprocess(..., shell=True)` が検出されました（コマンドインジェクションリスク）",
                                    recommendation="引数配列を渡し `shell=False` を使用してください。",
                                )
                            )

    has_block = any(f.severity == "BLOCK" for f in findings)
    has_warn = any(f.severity == "WARN" for f in findings)
    status = "BLOCK" if has_block else ("WARN" if has_warn else "APPROVE")
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    est_tokens = max(250, total_chars // 4)
    return SpecialistVerdict(
        specialist="security",
        status=status,
        duration_ms=dt_ms,
        estimated_tokens=est_tokens,
        risk_escalation="L2" if has_block else None,
        findings=findings,
        summary=(
            f"{len(targets)}ファイル監査完了: 重大セキュリティ違反なし"
            if not findings
            else f"{len(findings)}件のセキュリティ指摘（BLOCK={sum(f.severity == 'BLOCK' for f in findings)}）"
        ),
    )


def review_architecture(changed_paths: List[str] | None = None) -> SpecialistVerdict:
    t0 = time.perf_counter()
    cfg = factory_runner.load_project_config()
    core_dir = ROOT / cfg["coreDir"]
    findings: List[ReviewFinding] = []
    total_chars = 0

    # Reuse Arch Fitness metrics + headroom warnings
    arch_ok, arch_detail = factory_runner.stage_arch_fitness()
    for v in arch_detail.get("violations", []):
        findings.append(
            ReviewFinding(
                severity="BLOCK",
                file=cfg["coreDir"],
                line=1,
                rule="ARCH-001",
                message=v,
                recommendation="Pure Functional Core から I/O や上限超過コードを分離してください。",
            )
        )
    for w in arch_detail.get("warnings", []):
        findings.append(
            ReviewFinding(
                severity="WARN",
                file=cfg["coreDir"],
                line=1,
                rule="ARCH-HEADROOM",
                message=w,
                recommendation="次機能追加前に純粋モジュールを責務分割してください。",
            )
        )

    # Check dependency direction (core MUST NEVER import shell) and oversized functions (>90 lines)
    for py_file in sorted(core_dir.glob("*.py")):
        rel = str(py_file.relative_to(ROOT))
        text = py_file.read_text(encoding="utf-8")
        total_chars += len(text)
        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "shell" in node.module.split("."):
                findings.append(
                    ReviewFinding(
                        severity="BLOCK",
                        file=rel,
                        line=node.lineno,
                        rule="ARCH-002",
                        message=f"依存方向違反: Pure Core が Imperative Shell (`{node.module}`) を参照しています",
                        recommendation="依存性逆転を保ち、shell 側が core を呼び出す方向へ修正してください。",
                    )
                )
            if isinstance(node, ast.FunctionDef) and node.end_lineno:
                fn_len = node.end_lineno - node.lineno + 1
                if fn_len > 110:
                    findings.append(
                        ReviewFinding(
                            severity="WARN",
                            file=rel,
                            line=node.lineno,
                            rule="ARCH-003",
                            message=f"関数 `{node.name}` が {fn_len} 行と肥大化しています（推奨 <= 110行）",
                            recommendation="純粋ヘルパー関数へ分割し、AI・人間双方の可読性を保ってください。",
                        )
                    )

    has_block = (not arch_ok) or any(f.severity == "BLOCK" for f in findings)
    has_warn = any(f.severity == "WARN" for f in findings)
    status = "BLOCK" if has_block else ("WARN" if has_warn else "APPROVE")
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    return SpecialistVerdict(
        specialist="architecture",
        status=status,
        duration_ms=dt_ms,
        estimated_tokens=max(250, total_chars // 4),
        risk_escalation="L2" if has_block else None,
        findings=findings,
        summary=(
            f"Pure Core ({len(arch_detail.get('checked_files', []))} files) 構造健全・逆依存なし"
            if not findings
            else f"{len(findings)}件の構造指摘（BLOCK={sum(f.severity == 'BLOCK' for f in findings)}, WARN={sum(f.severity == 'WARN' for f in findings)}）"
        ),
    )


def review_data_integrity(changed_paths: List[str] | None = None) -> SpecialistVerdict:
    t0 = time.perf_counter()
    cfg = factory_runner.load_project_config()
    findings: List[ReviewFinding] = []
    total_chars = 0

    # 1. Check service.py: every `self.repo.save(...)` MUST occur inside `with self._lock_for(...)`
    service_path = ROOT / cfg["shellDir"] / "service.py"
    if service_path.exists():
        text = service_path.read_text(encoding="utf-8")
        total_chars += len(text)
        tree = ast.parse(text, filename=str(service_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                has_repo_save = False
                has_lock_with = False
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "save"
                    ):
                        has_repo_save = True
                    if isinstance(sub, ast.With):
                        for item in sub.items:
                            ctx = item.context_expr
                            if (
                                isinstance(ctx, ast.Call)
                                and isinstance(ctx.func, ast.Attribute)
                                and ctx.func.attr == "_lock_for"
                            ):
                                has_lock_with = True
                            elif isinstance(ctx, ast.Attribute) and "lock" in ctx.attr:
                                has_lock_with = True
                if has_repo_save and not has_lock_with:
                    findings.append(
                        ReviewFinding(
                            severity="BLOCK",
                            file=str(service_path.relative_to(ROOT)),
                            line=node.lineno,
                            rule="DATA-001",
                            message=f"`{node.name}` がテナント排他ロック（`with self._lock_for(...)`）外で `repo.save()` を呼んでいます",
                            recommendation="並列レース（S4/S8）を防ぐため `with self._lock_for(tenant_id):` 内で永続化してください。",
                        )
                    )

    # 2. Check repository.py serialization parity with TenantState fields (QuotaPulse specific if present)
    repo_path = ROOT / cfg["shellDir"] / "repository.py"
    types_path = ROOT / cfg["coreDir"] / "types.py"
    if repo_path.exists() and types_path.exists():
        repo_text = repo_path.read_text(encoding="utf-8")
        types_text = types_path.read_text(encoding="utf-8")
        total_chars += len(repo_text) + len(types_text)
        types_tree = ast.parse(types_text)
        for node in types_tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "TenantState":
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        field_name = stmt.target.id
                        if f'"{field_name}"' not in repo_text:
                            findings.append(
                                ReviewFinding(
                                    severity="BLOCK",
                                    file=str(repo_path.relative_to(ROOT)),
                                    line=1,
                                    rule="DATA-002",
                                    message=f"永続化欠落: `TenantState.{field_name}` が `repository.py` のJSONシリアライズに含まれていません",
                                    recommendation=f"`_serialize_state` / `_deserialize_state` に `{field_name}` を追加してください。",
                                )
                            )

    # 3. Check money/credit calculation files for accidental float division (`/`) in billing math
    billing_path = ROOT / cfg["coreDir"] / "billing.py"
    if billing_path.exists():
        b_text = billing_path.read_text(encoding="utf-8")
        total_chars += len(b_text)
        b_tree = ast.parse(b_text)
        for node in ast.walk(b_tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                findings.append(
                    ReviewFinding(
                        severity="WARN",
                        file=str(billing_path.relative_to(ROOT)),
                        line=node.lineno,
                        rule="DATA-003",
                        message="請求計算に浮動小数点除算 `/` が含まれています（丸め誤差リスク）",
                        recommendation="整数除算 `//` または `Decimal` を使用してください。",
                    )
                )

    has_block = any(f.severity == "BLOCK" for f in findings)
    has_warn = any(f.severity == "WARN" for f in findings)
    status = "BLOCK" if has_block else ("WARN" if has_warn else "APPROVE")
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    return SpecialistVerdict(
        specialist="data_integrity",
        status=status,
        duration_ms=dt_ms,
        estimated_tokens=max(250, total_chars // 4),
        risk_escalation="L2" if has_block else None,
        findings=findings,
        summary=(
            "永続化整合性・排他ロック・整数課金演算すべて健全"
            if not findings
            else f"{len(findings)}件のデータ整合性指摘（BLOCK={sum(f.severity == 'BLOCK' for f in findings)}）"
        ),
    )


def review_spec_alignment(changed_paths: List[str] | None = None) -> SpecialistVerdict:
    t0 = time.perf_counter()
    cfg = factory_runner.load_project_config()
    spec_path = ROOT / cfg["specPath"]
    lint = spec_linter.lint_spec(spec_path)
    findings: List[ReviewFinding] = []

    for b in lint.get("blockers", []):
        findings.append(
            ReviewFinding(
                severity="BLOCK",
                file=lint["spec_path"],
                line=int(b.get("line", 1)),
                rule=f"SPEC-{b['code']}",
                message=b["message"],
                recommendation=b.get("action", "NLSpecの曖昧性を解消してください。"),
            )
        )
    for w in lint.get("warnings", []):
        findings.append(
            ReviewFinding(
                severity="WARN",
                file=lint["spec_path"],
                line=int(w.get("line", 1)),
                rule=f"SPEC-{w['code']}",
                message=w["message"],
                recommendation=w.get("action", "仕様の明確化を推奨します。"),
            )
        )

    # Check changed code files for leftover comment-style task markers
    targets = _resolve_python_targets(changed_paths, [cfg["coreDir"], cfg["shellDir"]])
    todo_pat = re.compile(r"#\s*(TODO|FIXME|HACK|XXX)\b")
    for path in targets:
        rel = str(path.relative_to(ROOT))
        if rel == "factory/reviewers.py":
            continue
        for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if todo_pat.search(line):
                findings.append(
                    ReviewFinding(
                        severity="WARN",
                        file=rel,
                        line=idx,
                        rule="SPEC-TODO",
                        message=f"未解決マーカー残存: `{line.strip()[:80]}`",
                        recommendation="仕様確定またはIssue起票して残骸を解消してください。",
                    )
                )

    has_block = any(f.severity == "BLOCK" for f in findings)
    has_warn = any(f.severity == "WARN" for f in findings)
    status = "BLOCK" if has_block else ("WARN" if has_warn else "APPROVE")
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)
    return SpecialistVerdict(
        specialist="spec_alignment",
        status=status,
        duration_ms=dt_ms,
        estimated_tokens=350,
        risk_escalation="L2" if has_block else None,
        findings=findings,
        summary=f"Spec Pre-Flight {lint['readiness_score']}/100（BLOCK={sum(f.severity == 'BLOCK' for f in findings)}, WARN={sum(f.severity == 'WARN' for f in findings)}）",
    )


SPECIALIST_REGISTRY: Dict[str, Callable[[List[str] | None], SpecialistVerdict]] = {
    "security": review_security,
    "architecture": review_architecture,
    "data_integrity": review_data_integrity,
    "spec_alignment": review_spec_alignment,
}


DEFAULT_MAX_NITS = 5


def run_parallel_specialist_reviews(
    changed_paths: List[str] | None = None,
    specialists: List[str] | None = None,
    max_workers: int = 4,
    max_nits: int = DEFAULT_MAX_NITS,
) -> Dict[str, Any]:
    """Execute selected specialist review agents in parallel and aggregate verdicts.

    All `BLOCK` findings are preserved verbatim; non-blocking `WARN`/`INFO` (nit) findings
    are capped at `max_nits` total across specialists to prevent review fatigue.
    """
    selected = specialists or list(SPECIALIST_REGISTRY.keys())
    t0 = time.perf_counter()
    verdicts: Dict[str, SpecialistVerdict] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(selected))) as ex:
        future_map = {
            ex.submit(SPECIALIST_REGISTRY[name], changed_paths): name
            for name in selected
            if name in SPECIALIST_REGISTRY
        }
        for fut in concurrent.futures.as_completed(future_map):
            name = future_map[fut]
            verdicts[name] = fut.result()

    ordered = [verdicts[name].to_dict() for name in selected if name in verdicts]

    # Enforce global nit/WARN cap (keep 100% of BLOCK findings; cap WARN/INFO to max_nits)
    remaining_nits = max(0, int(max_nits))
    suppressed_nits = 0
    for v in ordered:
        kept: List[Dict[str, Any]] = []
        for f in v.get("findings", []):
            if f.get("severity") == "BLOCK":
                kept.append(f)
            elif remaining_nits > 0:
                kept.append(f)
                remaining_nits -= 1
            else:
                suppressed_nits += 1
        v["findings"] = kept

    blocked_by = [v["specialist"] for v in ordered if v["status"] == "BLOCK"]
    warned_by = [v["specialist"] for v in ordered if v["status"] == "WARN"]
    total_tokens = sum(v["estimated_tokens"] for v in ordered)
    wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    escalate_to_l2 = any(v.get("risk_escalation") == "L2" for v in ordered)

    return {
        "passed": len(blocked_by) == 0,
        "parallel_wall_ms": wall_ms,
        "total_estimated_tokens": total_tokens,
        "blocked_by": blocked_by,
        "warned_by": warned_by,
        "escalate_risk_to_l2": escalate_to_l2,
        "max_nits": max_nits,
        "suppressed_nit_count": suppressed_nits,
        "verdicts": ordered,
    }


if __name__ == "__main__":
    paths = sys.argv[1:] or None
    out = run_parallel_specialist_reviews(paths)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if out["passed"] else 1)
