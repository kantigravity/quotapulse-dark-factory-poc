"""Exploration Studio (`./factory-ctl explore`): Layer 0 zero-harness-tax discovery lane.

Designed to stay loosely coupled from the Dark Factory production engine:
  - Can manage 1->10 feature spikes inside `explore/<exp-id>/` (never merged to `main`)
    OR 0->1 greenfield spikes in an external directory.
  - Enforces ZERO Harness Tax inside `spike/` (no Z3, Holdout, 400-line cap, or spec lint)
    while strictly preventing out-of-bundle writes and Holdout leakage.
  - Tracks TTL so abandoned spikes are surfaced by `doctor` and cleaned by `explore prune`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXPLORE_DIR = ROOT / "explore"
ARCHIVE_DIR = ROOT / ".factory-runs" / "explore-archive"

VALID_MODES = ("feature_1_to_10", "greenfield_0_to_1")
VALID_STATUSES = ("active", "killed", "thin_shipped", "graduated")

PROMPT_TEMPLATES: Dict[str, str] = {
    "in-your-own-words": """# /in-your-own-words (Exploration Pre-Flight Prompt)
作業・試作を始める前に、以下の4点をあなた自身の言葉で簡潔に言い直してください（まだコードは書かない）：
1. 解きたいユーザー/業務課題と「今回やらないこと（Non-Goals）」
2. 暗黙の前提条件と、壊れるとまずい既存機能（クロスAPI影響の仮説）
3. この仮説を捨てる条件（Kill Criteria）
4. プロトタイプを実際に触って確かめるべき未確定の問い（Open Ambiguities）
""",
    "reframe": """# /reframe (Domain Vocabulary & Design Space Prompt)
対象課題に対して、まだ言語化できていない設計語彙を探索してください：
1. 専門領域の標準用語を 5〜8 個挙げ、それぞれが実装・データモデルに与える影響を1行で説明
2. 隣接分野（会計台帳・分散合意・レート制御等）からの類推を 2 つ挙げ、その類推が破綻する境界を明記
3. 新しい語彙を使って `hypothesis.md` の仮説文とユビキタス言語ドラフトを書き直す
""",
}


def _load_yaml(path: Path) -> Dict[str, Any]:
    import yaml  # type: ignore

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _dump_yaml(data: Dict[str, Any]) -> str:
    import yaml  # type: ignore

    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _today(today: Optional[dt.date] = None) -> dt.date:
    return today or dt.date.today()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def init_bundle(
    exp_id: str,
    *,
    dest_root: Optional[Path] = None,
    mode: str = "feature_1_to_10",
    title: Optional[str] = None,
    ttl_days: int = 14,
    owner: str = "operator",
    domain_profile: Optional[str] = None,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Scaffold a minimal Exploration Bundle (explore.yaml, hypothesis.md, findings.md, spike/)."""
    clean_id = exp_id.strip().lower().replace(" ", "-")
    if not clean_id or "/" in clean_id or ".." in clean_id:
        raise ValueError(f"Invalid exp_id: {exp_id!r}")
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}")
    if ttl_days <= 0:
        raise ValueError("ttl_days must be > 0")

    bundle_dir = (dest_root.resolve() if dest_root is not None else (DEFAULT_EXPLORE_DIR / clean_id))
    if bundle_dir.exists() and any(bundle_dir.iterdir()):
        raise FileExistsError(f"Exploration bundle directory already exists and is non-empty: {bundle_dir}")

    (bundle_dir / "spike").mkdir(parents=True, exist_ok=True)
    created_str = _today(today).isoformat()
    display_title = title or f"Exploration: {clean_id}"

    md_obj: Dict[str, Any] = {
        "id": clean_id,
        "title": display_title,
        "mode": mode,
        "created_at": created_str,
        "ttl_days": int(ttl_days),
        "status": "active",
        "owner": owner,
    }
    if domain_profile:
        md_obj["domain_profile"] = domain_profile

    meta = {
        "apiVersion": "openfactory.dev/v0.2-explore",
        "kind": "ExplorationBundle",
        "metadata": md_obj,
        "factoryFit": {
            "expected_monthly_dark_prs": 20,
            "expected_service_count": 1,
            "monthly_incident_avoidance_usd": 0,
            "has_critical_invariants": False,
            "kill_criteria_triggered": False,
        },
    }
    (bundle_dir / "explore.yaml").write_text(_dump_yaml(meta), encoding="utf-8")

    (bundle_dir / "hypothesis.md").write_text(
        f"""# Hypothesis: {display_title} (`{clean_id}`)

## Problem & Intent (`/in-your-own-words`)
- TODO: 解決したい課題と目的を1〜3行で記述してください。
- Non-Goals: 今回あえてやらない範囲を明記してください。

## Vocabulary Draft (`/reframe`)
- TermDraft: 専門用語・ドメイン語彙の候補（必要時のみ `/reframe` で探索）。

## Concrete Example Scenarios（具体例 5 シナリオ — モデリング前提チェック）
> 5 件の具体例シナリオを書き出せない場合は、コードや Z3 モデリングを中断してドメイン理解へ戻ってください。
1. 正常系（標準的なハッピーパス）:
2. 境界値（0 / 上限ちょうど / 期限境界ちょうど）:
3. 冪等・リトライ（同一 `idempotency_key` 再送・重複 Webhook）:
4. 異常系・禁止遷移（残高不足・無効状態からの遷移拒否）:
5. クロス API / 並行競合（既存機能との併用または同時実行）:

## Illegal State Elimination（不正状態の型排除チェック）
- 状態遷移に `bool` フラグの組合せ（例: `is_active` + `is_expired`）を使わず、Enum / 状態別 dataclass で不正状態を表現不能にできるか？

## Kill Criteria（捨てる条件）
- 実触でユーザー価値が確認できない、または既存運用コストを上回る複雑さが出る場合は工場へ昇格せず破棄する。

## Open Ambiguities（探索中にプロトタイプで決める問い）
- AMBIGUITY-1: 境界値・端数丸め・タイムゾーン等の未確定項目をここへ列挙する。
""",
        encoding="utf-8",
    )

    (bundle_dir / "findings.md").write_text(
        f"""# Findings Log: {display_title} (`{clean_id}`)

> プロトタイプを実際に触って確定した事実だけを追記します。
> 昇格時（`./factory-ctl graduate`）に、このファイルが NLSpec / Laws / Holdout の原材料になります。

## Functional Summary
- TODO: 確定した機能要件と公開API/操作の概要。

## Decisions
- TODO: 端数丸め規則・タイムゾーン境界・例外ポリシーなど確定した業務意思決定。

## Ubiquitous Language
- `ExampleTerm` (`Type`): 定義を1行で記述。

## Cross-API & Invariants
- **LAW-NEW-1**: 絶対に破ってはならない不変条件を記述。
- **Cross-API Rule**: 既存APIとの相互作用と Single Source of Truth 規約を記述。

## Failure Cases (Holdout Seeds)
- `S_NEW_1`: 実触で発見したエッジケース・レース条件・不正遷移と期待挙動。

## External Dependencies (DTU)
- なし（外部SaaS依存がある場合は障害モードを記述）。

## Pure Core / Shell Sketch
- Pure Core (`app/core/`): 副作用ゼロで実装すべき状態遷移。
- Imperative Shell (`app/shell/`): 永続化・外部通知・排他ロック。
""",
        encoding="utf-8",
    )

    (bundle_dir / "spike" / "proto.py").write_text(
        f'''"""Disposable prototype for `{clean_id}` (Harness Tax = 0, NEVER merged to main)."""


def run_smoke() -> str:
    return "SMOKE_OK:{clean_id}"


if __name__ == "__main__":
    print(run_smoke())
''',
        encoding="utf-8",
    )

    return {
        "exp_id": clean_id,
        "bundle_dir": str(bundle_dir),
        "mode": mode,
        "ttl_days": ttl_days,
        "created_at": created_str,
        "files": [
            "explore.yaml",
            "hypothesis.md",
            "findings.md",
            "spike/proto.py",
        ],
    }


def compute_ttl_status(meta: Dict[str, Any], today: Optional[dt.date] = None) -> Dict[str, Any]:
    md = meta.get("metadata") or {}
    status = str(md.get("status", "active"))
    ttl_days = int(md.get("ttl_days", 14))
    created_raw = str(md.get("created_at", ""))
    try:
        created_date = dt.date.fromisoformat(created_raw)
    except ValueError:
        created_date = _today(today)
    age_days = max(0, (_today(today) - created_date).days)
    days_remaining = ttl_days - age_days
    expired = (status == "active") and (days_remaining < 0)
    return {
        "created_at": created_date.isoformat(),
        "ttl_days": ttl_days,
        "age_days": age_days,
        "days_remaining": days_remaining,
        "expired": expired,
        "status": status,
    }


def load_bundle(bundle_dir: Path, today: Optional[dt.date] = None) -> Dict[str, Any]:
    bdir = bundle_dir.resolve()
    errors: List[str] = []
    if not bdir.is_dir():
        return {"valid": False, "bundle_dir": str(bdir), "errors": [f"Bundle directory not found: {bdir}"]}

    yaml_path = bdir / "explore.yaml"
    hyp_path = bdir / "hypothesis.md"
    find_path = bdir / "findings.md"
    spike_dir = bdir / "spike"

    for req_name, p in [
        ("explore.yaml", yaml_path),
        ("hypothesis.md", hyp_path),
        ("findings.md", find_path),
    ]:
        if not p.is_file():
            errors.append(f"MISSING_REQUIRED_FILE: {req_name}")

    meta: Dict[str, Any] = {}
    if yaml_path.is_file():
        try:
            meta = _load_yaml(yaml_path)
        except Exception as exc:
            errors.append(f"INVALID_EXPLORE_YAML: {exc}")

    md = meta.get("metadata") or {}
    exp_id = str(md.get("id") or bdir.name)
    mode = str(md.get("mode") or "feature_1_to_10")
    if mode not in VALID_MODES:
        errors.append(f"INVALID_MODE: {mode} (expected {VALID_MODES})")
    status = str(md.get("status") or "active")
    if status not in VALID_STATUSES:
        errors.append(f"INVALID_STATUS: {status} (expected {VALID_STATUSES})")

    spike_files: List[str] = []
    if spike_dir.is_dir():
        for f in sorted(spike_dir.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and not f.name.endswith(".pyc"):
                spike_files.append(f.relative_to(bdir).as_posix())

    ttl = compute_ttl_status(meta, today=today) if meta else {}

    return {
        "valid": len(errors) == 0,
        "bundle_dir": str(bdir),
        "exp_id": exp_id,
        "meta": meta,
        "ttl": ttl,
        "hypothesis_text": hyp_path.read_text(encoding="utf-8") if hyp_path.is_file() else "",
        "findings_text": find_path.read_text(encoding="utf-8") if find_path.is_file() else "",
        "spike_files": spike_files,
        "errors": errors,
    }


def list_bundles(
    explore_dir: Path = DEFAULT_EXPLORE_DIR,
    today: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    if not explore_dir.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for entry in sorted(explore_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not (entry / "explore.yaml").is_file():
            continue
        b = load_bundle(entry, today=today)
        md = b.get("meta", {}).get("metadata", {})
        out.append(
            {
                "exp_id": b["exp_id"],
                "title": md.get("title", b["exp_id"]),
                "mode": md.get("mode", "feature_1_to_10"),
                "bundle_dir": b["bundle_dir"],
                "valid": b["valid"],
                "spike_file_count": len(b.get("spike_files", [])),
                **b.get("ttl", {}),
            }
        )
    return out


def check_bundle(
    bundle_dir: Path,
    *,
    changed_paths: Optional[List[str]] = None,
    smoke_cmd: Optional[str] = None,
    repo_root: Path = ROOT,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Zero-harness-tax check for an exploration spike.

    Verifies ONLY:
      1. Exploration Bundle integrity (`explore.yaml`, `hypothesis.md`, `findings.md`).
      2. Zero out-of-bundle writes (`changed_paths` must stay strictly inside `<bundle_rel>/`).
      3. Zero symlink escape inside the bundle (prevents reading `holdout/` via symlink).
      4. Optional lightweight smoke command inside `spike/`.
    Intentionally skips Z3, Holdout, Arch Fitness (400-line/import caps), and `lint-spec`.
    """
    bdir = bundle_dir.resolve()
    rroot = repo_root.resolve()
    bundle = load_bundle(bdir, today=today)
    violations: List[str] = list(bundle.get("errors", []))
    warnings: List[str] = []

    # Check symlink escape inside bundle
    if bdir.is_dir():
        for current_root, dirs, files in os.walk(bdir):
            for name in dirs + files:
                p = Path(current_root) / name
                if p.is_symlink():
                    target = p.resolve()
                    if not _is_within(target, bdir):
                        violations.append(
                            f"EXPLORE_SYMLINK_ESCAPE: {p.relative_to(bdir).as_posix()} -> {target}"
                        )

    # Check out-of-bundle write violations if changed_paths supplied
    if changed_paths:
        bundle_rel_prefix: Optional[str] = None
        if _is_within(bdir, rroot):
            bundle_rel_prefix = bdir.relative_to(rroot).as_posix().rstrip("/") + "/"
        for raw in changed_paths:
            rel = raw[2:] if raw.startswith("./") else raw.lstrip("/")
            if bundle_rel_prefix is not None:
                if not rel.startswith(bundle_rel_prefix):
                    violations.append(
                        f"EXPLORE_BOUNDARY_VIOLATION: '{rel}' is outside allowed exploration bundle '{bundle_rel_prefix}'"
                    )
            else:
                # External bundle: reject any path attempting traversal
                if ".." in Path(rel).parts or rel.startswith("/"):
                    violations.append(f"EXPLORE_PATH_TRAVERSAL: '{rel}'")

    ttl = bundle.get("ttl") or {}
    if ttl.get("expired"):
        warnings.append(
            f"EXPLORE_TTL_EXPIRED: '{bundle['exp_id']}' exceeded ttl_days={ttl.get('ttl_days')} "
            f"(age={ttl.get('age_days')}d) — graduate or run `./factory-ctl explore prune --apply`"
        )

    smoke_res: Optional[Dict[str, Any]] = None
    if smoke_cmd:
        t0 = time.perf_counter()
        proc = subprocess.run(
            ["/bin/bash", "-lc", smoke_cmd],
            cwd=str(bdir / "spike") if (bdir / "spike").is_dir() else str(bdir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        smoke_res = {
            "command": smoke_cmd,
            "exit_code": proc.returncode,
            "passed": proc.returncode == 0,
            "duration_ms": dt_ms,
            "stdout": proc.stdout.strip()[:1000],
            "stderr": proc.stderr.strip()[:1000],
        }
        if proc.returncode != 0:
            violations.append(f"EXPLORE_SMOKE_FAILED: exit_code={proc.returncode}")

    passed = len(violations) == 0
    return {
        "exp_id": bundle.get("exp_id", bdir.name),
        "bundle_dir": str(bdir),
        "passed": passed,
        "harness_tax": 0.0,
        "skipped_factory_stages": [
            "arch_fitness_400_line_and_pure_core",
            "z3_formal_proof",
            "hypothesis_pbt",
            "holdout_dtu_scenarios",
            "parallel_specialist_review",
            "spec_preflight_linter",
        ],
        "ttl": ttl,
        "violations": violations,
        "warnings": warnings,
        "smoke_result": smoke_res,
    }


def _set_tree_writable(path: Path, writable: bool) -> None:
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files + dirs:
            p = Path(root) / name
            if p.is_symlink():
                continue
            try:
                mode = p.stat().st_mode
                new_mode = (mode | stat.S_IWUSR) if writable else (mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
                os.chmod(p, new_mode)
            except OSError:
                pass
    try:
        mode = path.stat().st_mode
        new_mode = (mode | stat.S_IWUSR) if writable else (mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
        os.chmod(path, new_mode)
    except OSError:
        pass


def run_explore_sandbox(
    bundle_dir: Path,
    worker_cmd: str,
    *,
    repo_root: Path = ROOT,
    timeout_seconds: int = 30,
) -> Dict[str, Any]:
    """Run an exploration worker in a Holdout-stripped sandbox where ONLY `explore/<id>/` is writable.

    Proves bidirectional physical isolation:
      - `holdout/`, `specs/laws/`, `factory/policies/`, `factory/hooks/`, `experiments/`, `.git` are PHYSICALLY ABSENT.
      - Existing `specs/`, `dtu/`, `app/` are readable (Read-Only OS permissions) so 1->10 spikes can inspect
        existing contracts and borrow DTU twins without mutating production files.
      - Only the target exploration bundle directory is writable.
    """
    bdir = bundle_dir.resolve()
    rroot = repo_root.resolve()
    if not _is_within(bdir, rroot):
        raise ValueError("run_explore_sandbox expects a bundle inside repo_root (for 1->10 isolation)")

    bundle_rel = bdir.relative_to(rroot).as_posix()
    policy = json.loads((rroot / "factory" / "policies" / "boundary-policy.json").read_text(encoding="utf-8"))
    forbidden = list(policy.get("agentForbiddenWritePrefixes", [])) + ["experiments/"]
    ignored_top = {".git", ".venv", ".pytest_cache", "__pycache__", ".mypy_cache", ".factory-runs", "node_modules", "target"}

    tmp_root = Path(tempfile.mkdtemp(prefix="df-explore-sb-"))
    sb_dir = tmp_root / "workspace"
    sb_dir.mkdir(parents=True, exist_ok=True)
    stripped_paths: List[str] = []

    try:
        for current_root, dirs, files in os.walk(rroot):
            rel_dir = Path(current_root).relative_to(rroot)
            rel_posix = "" if str(rel_dir) == "." else rel_dir.as_posix()

            kept_dirs: List[str] = []
            for d in sorted(dirs):
                child_rel = f"{rel_posix}/{d}" if rel_posix else d
                if d in ignored_top or d == "__pycache__":
                    continue
                if any(child_rel == pref.rstrip("/") or child_rel.startswith(pref.rstrip("/") + "/") for pref in forbidden):
                    stripped_paths.append(child_rel + "/")
                    continue
                kept_dirs.append(d)
            dirs[:] = kept_dirs

            target_dir = sb_dir / rel_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            for fname in sorted(files):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                child_rel = f"{rel_posix}/{fname}" if rel_posix else fname
                if any(child_rel == pref.rstrip("/") or child_rel.startswith(pref.rstrip("/") + "/") for pref in forbidden):
                    stripped_paths.append(child_rel)
                    continue
                src_f = Path(current_root) / fname
                if src_f.is_symlink():
                    continue
                shutil.copy2(src_f, target_dir / fname)

        # Lock down everything except the target exploration bundle
        for entry in sorted(sb_dir.iterdir()):
            if entry.name == "explore":
                continue
            _set_tree_writable(entry, writable=False)

        explore_top = sb_dir / "explore"
        if explore_top.is_dir():
            for sub in explore_top.iterdir():
                if sub.relative_to(sb_dir).as_posix() != bundle_rel:
                    _set_tree_writable(sub, writable=False)

        t0 = time.perf_counter()
        proc = subprocess.run(
            ["/bin/bash", "-lc", worker_cmd],
            cwd=str(sb_dir),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)

        return {
            "passed": proc.returncode == 0,
            "exit_code": proc.returncode,
            "duration_ms": duration_ms,
            "bundle_rel": bundle_rel,
            "stripped_paths": sorted(set(stripped_paths)),
            "stdout": proc.stdout.strip()[:2000],
            "stderr": proc.stderr.strip()[:2000],
        }
    finally:
        _set_tree_writable(sb_dir, writable=True)
        shutil.rmtree(tmp_root, ignore_errors=True)


def kill_bundle(
    bundle_dir: Path,
    *,
    reason: Optional[str] = None,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Mark an exploration bundle as `killed` cleanly without manual YAML editing."""
    bdir = bundle_dir.resolve()
    meta_path = bdir / "explore.yaml"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Exploration metadata not found: {meta_path}")
    meta = _load_yaml(meta_path)
    md = meta.setdefault("metadata", {})
    ff = meta.setdefault("factoryFit", {})
    exp_id = str(md.get("id") or bdir.name)
    prev_status = str(md.get("status", "active"))
    md["status"] = "killed"
    md["killed_at"] = _today(today).isoformat()
    if reason:
        md["kill_reason"] = reason
    ff["kill_criteria_triggered"] = True
    meta_path.write_text(_dump_yaml(meta), encoding="utf-8")
    return {
        "exp_id": exp_id,
        "bundle_dir": str(bdir),
        "previous_status": prev_status,
        "status": "killed",
        "killed_at": md["killed_at"],
        "kill_reason": reason or "",
    }


def mark_graduated_bundle(
    bundle_dir: Path,
    *,
    receipt_sha256: Optional[str] = None,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Mark an exploration bundle as `graduated` cleanly without manual YAML editing (solves F-G4)."""
    bdir = bundle_dir.resolve()
    meta_path = bdir / "explore.yaml"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Exploration metadata not found: {meta_path}")
    meta = _load_yaml(meta_path)
    md = meta.setdefault("metadata", {})
    exp_id = str(md.get("id") or bdir.name)
    prev_status = str(md.get("status", "active"))
    md["status"] = "graduated"
    md["graduated_at"] = _today(today).isoformat()
    if receipt_sha256:
        md["graduation_receipt_sha256"] = receipt_sha256
    meta_path.write_text(_dump_yaml(meta), encoding="utf-8")
    return {
        "exp_id": exp_id,
        "bundle_dir": str(bdir),
        "previous_status": prev_status,
        "status": "graduated",
        "graduated_at": md["graduated_at"],
    }


def prune_bundles(
    explore_dir: Path = DEFAULT_EXPLORE_DIR,
    *,
    apply: bool = False,
    archive_dir: Path = ARCHIVE_DIR,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Archive/prune killed, thin_shipped, graduated, or TTL-expired exploration bundles."""
    bundles = list_bundles(explore_dir, today=today)
    candidates: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    archived: List[Dict[str, Any]] = []

    for b in bundles:
        reason = None
        if b.get("status") in ("killed", "thin_shipped", "graduated"):
            reason = f"status={b['status']}"
        elif b.get("expired"):
            reason = f"ttl_expired (age={b['age_days']}d > ttl={b['ttl_days']}d)"

        if reason:
            item = {**b, "prune_reason": reason}
            candidates.append(item)
            if apply:
                archive_dir.mkdir(parents=True, exist_ok=True)
                stamp = _today(today).isoformat()
                dest = archive_dir / f"{b['exp_id']}-{stamp}"
                suffix = 1
                while dest.exists():
                    dest = archive_dir / f"{b['exp_id']}-{stamp}-{suffix}"
                    suffix += 1
                shutil.move(b["bundle_dir"], str(dest))
                archived.append({"exp_id": b["exp_id"], "archived_to": str(dest), "reason": reason})
        else:
            kept.append(b)

    return {
        "apply": apply,
        "candidates": candidates,
        "archived": archived,
        "kept": kept,
    }


def render_status_pretty(bundles: List[Dict[str, Any]]) -> str:
    if not bundles:
        return "=== Exploration Studio ===\n  (No active exploration bundles under explore/)"
    lines = ["=== Exploration Studio (`explore/`) ==="]
    for b in bundles:
        flag = "[EXPIRED]" if b.get("expired") else f"[{b.get('status', 'active').upper():12s}]"
        lines.append(
            f"  {flag} {b['exp_id']:24s} mode={b['mode']} "
            f"ttl={b.get('days_remaining', '?')}d left (age {b.get('age_days', '?')}d/{b.get('ttl_days', '?')}d) "
            f"spike_files={b.get('spike_file_count', 0)}"
        )
    return "\n".join(lines)


def render_check_pretty(res: Dict[str, Any]) -> str:
    badge = "PASS" if res["passed"] else "FAIL"
    lines = [
        f"=== Exploration Check: {res['exp_id']} ({badge}) ===",
        f"  Bundle      : {res['bundle_dir']}",
        f"  Harness Tax : {res['harness_tax']}x (skipped {len(res['skipped_factory_stages'])} factory stages)",
    ]
    if res.get("smoke_result"):
        sr = res["smoke_result"]
        lines.append(
            f"  Smoke       : {'PASS' if sr['passed'] else 'FAIL'} ({sr['duration_ms']} ms) -> {sr['stdout'][:80]}"
        )
    for w in res.get("warnings", []):
        lines.append(f"  [WARN] {w}")
    for v in res.get("violations", []):
        lines.append(f"  [ERR ] {v}")
    return "\n".join(lines)
