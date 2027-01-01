"""Operator L3 Promotion Assistant (`./factory-ctl operator-promote`).

Eliminates manual copy/paste when promoting a graduated Exploration Bundle
(`.factory-runs/graduation/<exp-id>/`) into L3 sealed Dark Factory assets:
  1. Verifies `graduation_receipt.json` SHA-256 & every staged artifact hash (fail-closed).
  2. Enforces Layer-2 Z3 meta-audit + live UNSAT execution and Holdout AST checks.
  3. Enforces 2-stage pipeline hygiene (blocks if any `app/` file is dirty or `explore/` is staged).
  4. Dry-Run by default; with `--apply`, atomically & idempotently promotes:
     - NLSpec patch (`<!-- BEGIN GRADUATED: <exp-id> -->` markers, verified 100/100 by `lint-spec`)
     - Minimal Ontology rows in `specs/ubiquitous-language.md` (if present)
     - Sealed Z3 laws module (`specs/laws/promoted_<id>_laws.py`)
     - Sealed Holdout scenarios module (`holdout/promoted_<id>_scenarios.py`, with optional `--when-exists`)
     - Comment-preserving `factory/factory.yaml` registration (`sealedFiles`, `extraFormalScripts`, `extraHoldoutScripts`)
     - Tamper-evident `holdout/manifest.sha256` re-seal
     - Full post-apply 5-stage operator verification (auto-rolls back on any failure!)
  5. Optional `--commit` (branch `ops/promote-<id>` + `FACTORY_ACTOR=operator git commit`)
     and `--open-pr` (`git push` + `gh pr create --label operator:harness-change`).
"""
from __future__ import annotations

import ast
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml  # type: ignore

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import factory_runner  # noqa: E402
import spec_linter  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_slug(exp_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", exp_id.strip().lower()).strip("_")
    return slug or "feature"


def _repo_python(repo_root: Path) -> str:
    venv_py = repo_root / ".venv" / "bin" / "python3"
    if venv_py.is_file():
        return str(venv_py)
    root_venv = ROOT / ".venv" / "bin" / "python3"
    if root_venv.is_file():
        return str(root_venv)
    return sys.executable


def _load_repo_project_config(repo_root: Path) -> Dict[str, Any]:
    cfg = dict(factory_runner.DEFAULT_PROJECT_CONFIG)
    fy = repo_root / "factory" / "factory.yaml"
    if fy.is_file():
        raw = yaml.safe_load(fy.read_text(encoding="utf-8")) or {}
        proj = raw.get("project")
        if isinstance(proj, dict):
            cfg.update(proj)
    return cfg


def resolve_staging_dir(source: str, repo_root: Path = ROOT) -> Path:
    p = Path(source)
    if p.is_dir():
        return p.resolve()
    cand = repo_root / ".factory-runs" / "graduation" / source
    if cand.is_dir():
        return cand.resolve()
    return cand.resolve()


def verify_graduation_staging(staging_dir: Path, *, repo_root: Path = ROOT) -> Dict[str, Any]:
    """Fail-closed verification of graduation_receipt.json, artifact hashes, Z3 meta-audit & Holdout AST."""
    errors: List[Dict[str, str]] = []
    sdir = staging_dir.resolve()
    receipt_path = sdir / "graduation_receipt.json"
    if not receipt_path.is_file():
        return {
            "valid": False,
            "errors": [{"code": "MISSING_RECEIPT", "message": f"graduation_receipt.json not found in {sdir}"}],
        }

    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "valid": False,
            "errors": [{"code": "INVALID_RECEIPT_JSON", "message": f"Failed to parse graduation_receipt.json: {exc}"}],
        }

    if not receipt.get("graduated"):
        errors.append({"code": "NOT_GRADUATED", "message": f"Receipt status is `{receipt.get('status')}` (graduated=False)."})

    # 1. Verify receipt_sha256 integrity
    recorded_digest = str(receipt.get("receipt_sha256") or "")
    payload_copy = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    expected_digest = _sha256_bytes(json.dumps(payload_copy, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    if not recorded_digest or recorded_digest != expected_digest:
        errors.append(
            {
                "code": "RECEIPT_HASH_MISMATCH",
                "message": (
                    f"graduation_receipt.json integrity check failed "
                    f"(recorded={recorded_digest[:12] or 'missing'}, actual={expected_digest[:12]})."
                ),
            }
        )

    # 2. Verify every staged artifact SHA-256
    staged_hashes = receipt.get("staged_artifacts_sha256") or {}
    if not isinstance(staged_hashes, dict) or not staged_hashes:
        errors.append({"code": "MISSING_ARTIFACT_HASHES", "message": "Receipt contains no staged_artifacts_sha256 entries."})
    else:
        for fname, exp_hash in staged_hashes.items():
            fpath = sdir / fname
            if not fpath.is_file():
                errors.append({"code": "STAGED_ARTIFACT_MISSING", "message": f"Missing staged file: {fname}"})
                continue
            actual_hash = _sha256_bytes(fpath.read_bytes())
            if actual_hash != exp_hash:
                errors.append(
                    {
                        "code": "STAGED_ARTIFACT_TAMPERED",
                        "message": f"SHA-256 mismatch for `{fname}` (expected {str(exp_hash)[:12]}, got {actual_hash[:12]}).",
                    }
                )

    # 3. Require Layer-2 verified artifacts (--deep-distill)
    laws_path = sdir / "laws_l2_verified.py"
    holdout_path = sdir / "holdout_scenarios_l2.py"
    patch_path = sdir / "nlspec_patch.md"
    if not patch_path.is_file():
        errors.append({"code": "MISSING_NLSPEC_PATCH", "message": "nlspec_patch.md missing from staging directory."})
    if not laws_path.is_file() or not holdout_path.is_file():
        exp_id = receipt.get("exp_id", sdir.name)
        errors.append(
            {
                "code": "MISSING_L2_ARTIFACTS",
                "message": (
                    f"Layer-2 verified artifacts (`laws_l2_verified.py`, `holdout_scenarios_l2.py`) not found. "
                    f"Re-run `./factory-ctl graduate --from {exp_id} --deep-distill` before promoting."
                ),
            }
        )

    # 4. Z3 meta-audit + live Z3 proof check on laws_l2_verified.py
    z3_summary: Dict[str, Any] = {}
    if laws_path.is_file() and not any(e["code"].startswith("STAGED_ARTIFACT") for e in errors):
        laws_code = laws_path.read_text(encoding="utf-8")
        meta_viols = factory_runner.audit_formal_script_integrity(laws_code)
        for v in meta_viols:
            errors.append({"code": "Z3_META_AUDIT_FAILED", "message": v})
        if not meta_viols:
            py = _repo_python(repo_root)
            proc = subprocess.run([py, str(laws_path)], cwd=str(repo_root), capture_output=True, text=True, timeout=30)
            try:
                z3_out = json.loads(proc.stdout)
            except Exception:
                z3_out = {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
            if proc.returncode != 0 or not z3_out.get("all_proved"):
                errors.append(
                    {
                        "code": "Z3_EXECUTION_FAILED",
                        "message": f"laws_l2_verified.py failed Z3 execution (rc={proc.returncode}): {proc.stderr.strip()[:200]}",
                    }
                )
            else:
                z3_summary = {
                    "all_proved": True,
                    "proof_count": len(z3_out.get("proofs") or []),
                }

    # 5. AST check on holdout_scenarios_l2.py
    holdout_summary: Dict[str, Any] = {}
    if holdout_path.is_file() and not any(e["code"].startswith("STAGED_ARTIFACT") for e in errors):
        h_code = holdout_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(h_code)
            fn_names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("scenario_")]
            has_runner = any(
                isinstance(n, ast.FunctionDef) and n.name == "run_synthesized_holdouts"
                for n in tree.body
            )
            if not fn_names or not has_runner:
                errors.append(
                    {
                        "code": "HOLDOUT_AST_INVALID",
                        "message": "holdout_scenarios_l2.py must define `scenario_*` functions and `run_synthesized_holdouts()`.",
                    }
                )
            else:
                holdout_summary = {"scenario_functions": fn_names}
        except SyntaxError as exc:
            errors.append({"code": "HOLDOUT_SYNTAX_ERROR", "message": f"SyntaxError L{exc.lineno}: {exc.msg}"})

    return {
        "valid": len(errors) == 0,
        "receipt": receipt,
        "staging_dir": str(sdir),
        "z3_verification": z3_summary,
        "holdout_verification": holdout_summary,
        "errors": errors,
    }


def _check_git_hygiene(repo_root: Path) -> List[Dict[str, str]]:
    """Enforce 2-stage pipeline hygiene: no dirty `app/` files and no staged `explore/` files."""
    if not (repo_root / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    violations: List[Dict[str, str]] = []
    dirty_app: List[str] = []
    staged_explore: List[str] = []
    for raw in proc.stdout.splitlines():
        if len(raw) < 4:
            continue
        idx_st = raw[0]
        path_part = raw[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        path_part = path_part.strip('"')
        if path_part.startswith("app/"):
            dirty_app.append(path_part)
        if path_part.startswith("explore/") and idx_st not in (" ", "?"):
            staged_explore.append(path_part)

    if dirty_app:
        violations.append(
            {
                "code": "DIRTY_APP_FILES_FORBIDDEN",
                "message": (
                    f"2-stage pipeline violation: dirty `app/` files detected ({', '.join(dirty_app[:5])}). "
                    f"Commit/stash product changes separately; Operator L3 PR must never mix `app/` edits."
                ),
            }
        )
    if staged_explore:
        violations.append(
            {
                "code": "STAGED_EXPLORE_FILES_FORBIDDEN",
                "message": (
                    f"Staged `explore/` files detected ({', '.join(staged_explore[:5])}). "
                    f"Unstage `explore/` before promoting to L3."
                ),
            }
        )
    return violations


def _merge_nlspec(existing_text: str, patch_text: str, exp_id: str) -> str:
    """Idempotently append or update the graduated NLSpec patch using explicit HTML markers."""
    begin = f"<!-- BEGIN GRADUATED: {exp_id} -->"
    end = f"<!-- END GRADUATED: {exp_id} -->"
    block = f"{begin}\n{patch_text.strip()}\n{end}"
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(existing_text):
        return pattern.sub(lambda _: block, existing_text).rstrip() + "\n"
    return existing_text.rstrip() + "\n\n" + block + "\n"


def _merge_ontology(
    existing_text: str,
    patch_text: str,
    exp_id: str,
    owner: str = "platform-arch",
) -> Tuple[str, List[str]]:
    """Idempotently append new Minimal Ontology rows to specs/ubiquitous-language.md."""
    existing_terms: set[str] = set()
    for line in existing_text.splitlines():
        m = re.match(r"^\|\s*\*\*([^*]+)\*\*", line)
        if m:
            existing_terms.add(m.group(1).strip().lower())

    today = _dt.date.today().isoformat()
    owner_handle = owner if owner.startswith("@") else f"@{owner}"
    added_terms: List[str] = []
    new_rows: List[str] = []

    for line in patch_text.splitlines():
        s = line.strip()
        if not s.startswith(("- ", "* ")):
            continue
        body = s[2:].strip()
        if body.startswith(("New terms:", "Overlaps with existing glossary")):
            continue
        # Parse "`Term` (hint): Definition" or "**Term**: Definition" or "Term: Definition"
        m = re.match(r"^[`*]*([A-Za-z0-9_\- \u3000-\u9fff]+?)[`*]*\s*(?:\(([^)]+)\))?\s*[:：]\s*(.+)$", body)
        if not m:
            continue
        term = m.group(1).strip()
        ident = (m.group(2) or term).strip()
        defn = m.group(3).strip().replace("|", "/")
        if not term or term.lower() in existing_terms:
            continue
        existing_terms.add(term.lower())
        added_terms.append(term)
        new_rows.append(
            f"| **{term}** | `{ident}` | {defn} | `{owner_handle}` | `Graduated {exp_id}` | `active` | `{today}..open` (`rec: {today}`) |"
        )

    if not new_rows:
        return existing_text, []
    updated = existing_text.rstrip() + "\n" + "\n".join(new_rows) + "\n"
    return updated, added_terms


def _rewrite_holdout_root(code: str) -> str:
    """Rewrite ROOT depth when moving holdout_scenarios_l2.py from .factory-runs/graduation/<id>/ to holdout/."""
    return code.replace(
        "ROOT = Path(__file__).resolve().parents[3]",
        "ROOT = Path(__file__).resolve().parents[1]",
    )


def _find_yaml_list_span(lines: List[str], key: str, parent_indent: int = 2) -> Optional[Tuple[int, int]]:
    """Return (key_line_idx, end_exclusive_idx) for a YAML list key at `parent_indent` spaces."""
    prefix = " " * parent_indent + f"{key}:"
    for i, line in enumerate(lines):
        if line.startswith(prefix) and line[len(prefix):].strip() in ("", "[]"):
            j = i + 1
            while j < len(lines):
                raw = lines[j]
                if not raw.strip() or raw.lstrip().startswith("#"):
                    j += 1
                    continue
                indent = len(raw) - len(raw.lstrip(" "))
                if indent <= parent_indent:
                    break
                j += 1
            # Trim trailing blank lines from span so insertions stay tight
            while j > i + 1 and not lines[j - 1].strip():
                j -= 1
            return i, j
    return None


def _update_factory_yaml_preserving_comments(
    yaml_text: str,
    *,
    sealed_additions: List[str],
    formal_addition: str,
    holdout_script: str,
    when_exists: Optional[str] = None,
) -> str:
    """Surgically update project.sealedFiles / extraFormalScripts / extraHoldoutScripts preserving all comments."""
    parsed = yaml.safe_load(yaml_text) or {}
    proj = parsed.get("project") or {}
    existing_sealed = set(proj.get("sealedFiles") or [])
    existing_formal = set(proj.get("extraFormalScripts") or [])
    existing_holdout_scripts: set[str] = set()
    for entry in proj.get("extraHoldoutScripts") or []:
        if isinstance(entry, str):
            existing_holdout_scripts.add(entry)
        elif isinstance(entry, dict) and entry.get("script"):
            existing_holdout_scripts.add(str(entry["script"]))

    lines = yaml_text.splitlines()

    # 1. sealedFiles
    to_add_sealed = [s for s in sealed_additions if s not in existing_sealed]
    span = _find_yaml_list_span(lines, "sealedFiles", parent_indent=2)
    if span is None:
        raise ValueError("factory/factory.yaml is missing `project.sealedFiles` list")
    key_idx, end_idx = span
    if lines[key_idx].rstrip().endswith("[]") and to_add_sealed:
        lines[key_idx] = "  sealedFiles:"
    if to_add_sealed:
        insert_lines = [f"    - {item}" for item in to_add_sealed]
        lines[end_idx:end_idx] = insert_lines
        end_idx += len(insert_lines)

    # 2. extraFormalScripts
    if formal_addition not in existing_formal:
        f_span = _find_yaml_list_span(lines, "extraFormalScripts", parent_indent=2)
        if f_span is not None:
            fk, fe = f_span
            if lines[fk].rstrip().endswith("[]"):
                lines[fk] = "  extraFormalScripts:"
            lines[fe:fe] = [f"    - {formal_addition}"]
        else:
            _, s_end = _find_yaml_list_span(lines, "sealedFiles", parent_indent=2)  # type: ignore[misc]
            lines[s_end:s_end] = ["  extraFormalScripts:", f"    - {formal_addition}"]

    # 3. extraHoldoutScripts
    if holdout_script not in existing_holdout_scripts:
        if when_exists:
            h_lines = [f"    - script: {holdout_script}", f"      whenExists: {when_exists}"]
        else:
            h_lines = [f"    - {holdout_script}"]
        h_span = _find_yaml_list_span(lines, "extraHoldoutScripts", parent_indent=2)
        if h_span is not None:
            hk, he = h_span
            if lines[hk].rstrip().endswith("[]"):
                lines[hk] = "  extraHoldoutScripts:"
            lines[he:he] = h_lines
        else:
            anchor_span = _find_yaml_list_span(lines, "extraFormalScripts", parent_indent=2) or _find_yaml_list_span(
                lines, "sealedFiles", parent_indent=2
            )
            assert anchor_span is not None
            _, a_end = anchor_span
            lines[a_end:a_end] = ["  extraHoldoutScripts:", *h_lines]

    updated_text = "\n".join(lines).rstrip() + "\n"
    # Verify resulting YAML parses cleanly
    reloaded = yaml.safe_load(updated_text)
    if not isinstance(reloaded, dict) or not isinstance(reloaded.get("project"), dict):
        raise ValueError("Updated factory/factory.yaml failed YAML parse verification")
    return updated_text


def _write_repo_manifest(repo_root: Path) -> Dict[str, str]:
    cfg = _load_repo_project_config(repo_root)
    targets = list(cfg["sealedFiles"])
    lines: List[str] = []
    hashes: Dict[str, str] = {}
    for rel in targets:
        h = _sha256_bytes((repo_root / rel).read_bytes())
        hashes[rel] = h
        lines.append(f"{h}  {rel}")
    manifest_path = repo_root / "holdout" / "manifest.sha256"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return hashes


def _run_git_commit_and_pr(
    repo_root: Path,
    *,
    exp_id: str,
    safe_id: str,
    title: str,
    receipt_sha: str,
    promoted_files: List[str],
    branch_name: Optional[str],
    open_pr: bool,
    extracted_laws: List[str],
    when_exists: Optional[str],
) -> Dict[str, Any]:
    cur_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    target_branch = branch_name or (f"ops/promote-{safe_id}" if cur_branch in ("main", "master") else cur_branch)
    branch_created = False
    if target_branch != cur_branch:
        exists_proc = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{target_branch}"],
            cwd=str(repo_root),
        )
        if exists_proc.returncode == 0:
            subprocess.run(["git", "checkout", target_branch], cwd=str(repo_root), check=True, capture_output=True, text=True)
        else:
            subprocess.run(["git", "checkout", "-b", target_branch], cwd=str(repo_root), check=True, capture_output=True, text=True)
            branch_created = True

    subprocess.run(["git", "add", "--", *promoted_files], cwd=str(repo_root), check=True, capture_output=True, text=True)

    # Check if there is actually anything staged to commit
    diff_cached = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(repo_root))
    commit_sha: Optional[str] = None
    committed = False
    if diff_cached.returncode != 0:
        env = dict(os.environ)
        env["FACTORY_ACTOR"] = "operator"
        msg = f"ops(harness): promote graduated {exp_id} laws and holdout (Receipt {receipt_sha[:12]})"
        c_proc = subprocess.run(
            ["git", "commit", "-m", msg],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
        )
        if c_proc.returncode != 0:
            return {
                "ok": False,
                "branch": target_branch,
                "error": f"Operator git commit failed (rc={c_proc.returncode}): {(c_proc.stderr or c_proc.stdout).strip()}",
            }
        committed = True
        commit_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    pr_url: Optional[str] = None
    if open_pr:
        push_proc = subprocess.run(
            ["git", "push", "-u", "origin", target_branch],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
        )
        if push_proc.returncode != 0:
            return {
                "ok": False,
                "branch": target_branch,
                "committed": committed,
                "commit_sha": commit_sha,
                "error": f"git push failed: {(push_proc.stderr or push_proc.stdout).strip()}",
            }
        pr_title = f"ops(harness): promote {exp_id} ({title}) L3 laws & holdout"
        files_md = "\n".join(f"- `{p}`" for p in promoted_files)
        activation_note = (
            f"Deferred until `{when_exists}` is created in Stage 2 PR"
            if when_exists
            else "Active immediately in Stage 1"
        )
        pr_body = (
            f"## Operator L3 Promotion (Stage 1 of 2-Stage Pipeline)\n\n"
            f"- **Exploration ID**: `{exp_id}` ({title})\n"
            f"- **Graduation Receipt SHA-256**: `{receipt_sha}`\n"
            f"- **Promoted Laws**: {', '.join(f'`{l}`' for l in extracted_laws) or '(see promoted script)'}\n"
            f"- **Holdout Activation**: {activation_note}\n"
            f"- **Product Code (`app/`) Mixed**: None (enforced mechanically)\n\n"
            f"### Promoted Files\n{files_md}\n\n"
            f"### Next Step After Merge\n"
            f"Run the isolated coding worker (Stage 2) against the sealed spec & holdout:\n"
            f"```bash\n"
            f"./factory-ctl sandbox-run --cmd \"<your-worker-command>\" --mode auto --apply\n"
            f"```\n"
        )
        pr_proc = subprocess.run(
            ["gh", "pr", "create", "--label", "operator:harness-change", "--title", pr_title, "--body", pr_body],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
        )
        if pr_proc.returncode != 0:
            return {
                "ok": False,
                "branch": target_branch,
                "committed": committed,
                "commit_sha": commit_sha,
                "error": f"gh pr create failed: {(pr_proc.stderr or pr_proc.stdout).strip()}",
            }
        pr_url = pr_proc.stdout.strip().splitlines()[-1].strip() if pr_proc.stdout.strip() else None

    return {
        "ok": True,
        "branch": target_branch,
        "branch_created": branch_created,
        "committed": committed,
        "commit_sha": commit_sha,
        "pr_url": pr_url,
    }


def promote_graduation(
    source: str,
    *,
    repo_root: Path = ROOT,
    apply: bool = False,
    commit: bool = False,
    open_pr: bool = False,
    branch_name: Optional[str] = None,
    when_exists: Optional[str] = None,
    owner: str = "platform-arch",
) -> Dict[str, Any]:
    """Verify & promote a graduated exploration staging bundle into L3 sealed Dark Factory assets."""
    rroot = repo_root.resolve()
    sdir = resolve_staging_dir(source, repo_root=rroot)
    if open_pr:
        commit = True
    if commit and not apply:
        return {
            "status": "INVALID_OPTIONS",
            "promoted": False,
            "applied": False,
            "errors": [{"code": "COMMIT_REQUIRES_APPLY", "message": "`--commit` / `--open-pr` requires `--apply`."}],
        }

    # 1. Verify graduation receipt, artifact hashes, Z3 meta-audit & Holdout AST
    v = verify_graduation_staging(sdir, repo_root=rroot)
    errors = list(v.get("errors") or [])

    # 2. Enforce 2-stage pipeline git hygiene (no dirty app/, no staged explore/)
    errors.extend(_check_git_hygiene(rroot))

    if errors:
        return {
            "status": "PROMOTION_BLOCKED",
            "promoted": False,
            "applied": False,
            "staging_dir": str(sdir),
            "errors": errors,
        }

    receipt = v["receipt"]
    exp_id = str(receipt["exp_id"])
    title = str(receipt.get("title") or exp_id)
    safe_id = _safe_slug(exp_id)
    receipt_sha = str(receipt["receipt_sha256"])

    cfg = _load_repo_project_config(rroot)
    spec_rel = str(cfg["specPath"])
    spec_path = rroot / spec_rel
    ontology_rel = "specs/ubiquitous-language.md"
    ontology_path = rroot / ontology_rel
    laws_rel = f"specs/laws/promoted_{safe_id}_laws.py"
    holdout_rel = f"holdout/promoted_{safe_id}_scenarios.py"
    factory_yaml_rel = "factory/factory.yaml"
    manifest_rel = "holdout/manifest.sha256"

    # 3. Prepare merged NLSpec & pre-validate 100/100 via spec_linter
    patch_text = (sdir / "nlspec_patch.md").read_text(encoding="utf-8")
    existing_spec = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else ""
    merged_spec = _merge_nlspec(existing_spec, patch_text, exp_id)

    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tmp:
        tmp.write(merged_spec)
        tmp_spec_path = Path(tmp.name)
    try:
        lint_preview = spec_linter.lint_spec(tmp_spec_path, domain_profile=spec_linter.load_domain_profile(rroot))
    finally:
        tmp_spec_path.unlink(missing_ok=True)

    if not lint_preview["ready_for_autonomous_run"] or lint_preview["readiness_score"] < 100 or lint_preview["warnings"]:
        lint_errs = [
            {"code": f"SPEC_LINT:{b['code']}", "message": b["message"]} for b in lint_preview["blockers"]
        ] + [
            {"code": f"SPEC_WARN:{w['code']}", "message": w["message"]} for w in lint_preview["warnings"]
        ]
        return {
            "status": "PROMOTION_BLOCKED_SPEC_LINT",
            "promoted": False,
            "applied": False,
            "exp_id": exp_id,
            "staging_dir": str(sdir),
            "spec_lint": lint_preview,
            "errors": lint_errs,
        }

    # 4. Prepare Minimal Ontology rows (if specs/ubiquitous-language.md exists)
    ontology_added_terms: List[str] = []
    merged_ontology: Optional[str] = None
    if ontology_path.is_file() and (sdir / "ubiquitous_language_patch.md").is_file():
        existing_ont = ontology_path.read_text(encoding="utf-8")
        ont_patch = (sdir / "ubiquitous_language_patch.md").read_text(encoding="utf-8")
        cand_ont, ontology_added_terms = _merge_ontology(existing_ont, ont_patch, exp_id, owner=owner)
        if ontology_added_terms:
            merged_ontology = cand_ont

    # 5. Prepare promoted laws, holdout, and factory.yaml contents
    laws_code = (sdir / "laws_l2_verified.py").read_text(encoding="utf-8")
    holdout_code = _rewrite_holdout_root((sdir / "holdout_scenarios_l2.py").read_text(encoding="utf-8"))
    fy_path = rroot / factory_yaml_rel
    updated_fy = _update_factory_yaml_preserving_comments(
        fy_path.read_text(encoding="utf-8"),
        sealed_additions=[laws_rel, holdout_rel],
        formal_addition=laws_rel,
        holdout_script=holdout_rel,
        when_exists=when_exists,
    )

    promoted_files: List[str] = [spec_rel]
    if merged_ontology is not None:
        promoted_files.append(ontology_rel)
    promoted_files.extend([laws_rel, holdout_rel, factory_yaml_rel, manifest_rel])

    plan = {
        "exp_id": exp_id,
        "title": title,
        "receipt_sha256": receipt_sha,
        "staging_dir": str(sdir),
        "spec_lint_preview": {
            "readiness_score": lint_preview["readiness_score"],
            "blockers": len(lint_preview["blockers"]),
            "warnings": len(lint_preview["warnings"]),
        },
        "z3_verification": v["z3_verification"],
        "holdout_verification": v["holdout_verification"],
        "holdout_when_exists": when_exists,
        "ontology_terms_added": ontology_added_terms,
        "promoted_files": promoted_files,
    }

    if not apply:
        return {
            "status": "DRY_RUN_READY",
            "promoted": True,
            "applied": False,
            **plan,
            "next_commands": [
                f"./factory-ctl operator-promote --from {exp_id} --apply"
                + (f" --when-exists {when_exists}" if when_exists else ""),
                f"./factory-ctl operator-promote --from {exp_id} --apply --commit"
                + (f" --when-exists {when_exists}" if when_exists else ""),
            ],
        }

    # 6. Atomic apply with full rollback on any post-apply failure
    write_targets: List[Tuple[Path, str]] = [
        (spec_path, merged_spec),
        (rroot / laws_rel, laws_code),
        (rroot / holdout_rel, holdout_code),
        (fy_path, updated_fy),
    ]
    if merged_ontology is not None:
        write_targets.append((ontology_path, merged_ontology))

    manifest_path = rroot / manifest_rel
    snapshots: Dict[Path, Optional[bytes]] = {
        p: (p.read_bytes() if p.is_file() else None)
        for p, _ in write_targets
    }
    snapshots[manifest_path] = manifest_path.read_bytes() if manifest_path.is_file() else None

    def _rollback() -> None:
        for path, old_bytes in snapshots.items():
            if old_bytes is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(old_bytes)

    try:
        for target_path, content in write_targets:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(content, encoding="utf-8")

        sealed_hashes = _write_repo_manifest(rroot)

        # Post-apply full 5-stage operator verification inside the target repository
        py = _repo_python(rroot)
        runner_script = rroot / "factory" / "runner" / "factory_runner.py"
        ver_proc = subprocess.run(
            [py, str(runner_script), "--actor", "operator", "--format", "json", "--changed", *promoted_files],
            cwd=str(rroot),
            capture_output=True,
            text=True,
            timeout=120,
        )
        try:
            ver_json = json.loads(ver_proc.stdout)
        except Exception:
            ver_json = {"all_harness_green": False, "raw_stdout": ver_proc.stdout[:400], "raw_stderr": ver_proc.stderr[:400]}

        if ver_proc.returncode != 0 or not ver_json.get("all_harness_green"):
            _rollback()
            return {
                "status": "PROMOTION_ROLLED_BACK",
                "promoted": False,
                "applied": False,
                **plan,
                "post_verify": ver_json,
                "errors": [
                    {
                        "code": "POST_VERIFY_FAILED",
                        "message": "5-stage operator verification failed after promotion — all file changes rolled back.",
                    }
                ],
            }
    except Exception as exc:
        _rollback()
        return {
            "status": "PROMOTION_ROLLED_BACK",
            "promoted": False,
            "applied": False,
            **plan,
            "errors": [{"code": "APPLY_EXCEPTION", "message": f"Promotion failed and rolled back: {exc}"}],
        }

    git_result: Optional[Dict[str, Any]] = None
    if commit:
        git_result = _run_git_commit_and_pr(
            rroot,
            exp_id=exp_id,
            safe_id=safe_id,
            title=title,
            receipt_sha=receipt_sha,
            promoted_files=promoted_files,
            branch_name=branch_name,
            open_pr=open_pr,
            extracted_laws=list(receipt.get("extracted_laws") or []),
            when_exists=when_exists,
        )
        if not git_result.get("ok"):
            return {
                "status": "PROMOTED_GIT_ACTION_FAILED",
                "promoted": False,
                "applied": True,
                **plan,
                "sealed_files_count": len(sealed_hashes),
                "git": git_result,
                "errors": [{"code": "GIT_ACTION_FAILED", "message": str(git_result.get("error"))}],
            }

    return {
        "status": "PROMOTED_AND_SEALED",
        "promoted": True,
        "applied": True,
        **plan,
        "sealed_files_count": len(sealed_hashes),
        "post_verify": {
            "decision": ver_json.get("decision"),
            "all_harness_green": ver_json.get("all_harness_green"),
            "formal_laws_count": len((ver_json.get("stages", {}).get("formal", {}).get("result") or {}).get("proofs") or []),
            "holdout_satisfaction": (ver_json.get("stages", {}).get("holdout", {}).get("result") or {}).get("satisfaction_score"),
            "deferred_holdouts": (ver_json.get("stages", {}).get("holdout", {}).get("result") or {}).get("deferred_holdouts", []),
        },
        "git": git_result,
        "next_commands": (
            []
            if (git_result and git_result.get("pr_url"))
            else [
                f"git checkout -b ops/promote-{safe_id}",
                "git add " + " ".join(promoted_files),
                f'FACTORY_ACTOR=operator git commit -m "ops(harness): promote {exp_id} laws and holdout"',
                'gh pr create --label "operator:harness-change"',
            ]
        ),
    }


def render_promote_pretty(res: Dict[str, Any]) -> str:
    mode = "APPLIED" if res.get("applied") else "DRY-RUN"
    lines = [
        f"=== Operator L3 Promotion ({mode}): {res.get('exp_id', '?')} ===",
        f"  Status  : {res.get('status')} (promoted={res.get('promoted')})",
    ]
    if res.get("receipt_sha256"):
        lines.append(f"  Receipt : {res['receipt_sha256'][:16]} (SHA-256 verified)")
    sl = res.get("spec_lint_preview")
    if sl:
        lines.append(
            f"  NLSpec  : {sl['readiness_score']}/100 (blockers={sl['blockers']}, warnings={sl['warnings']})"
        )
    z3v = res.get("z3_verification")
    if z3v:
        lines.append(f"  Z3 Laws : PASS ({z3v.get('proof_count', 0)} law(s) proved UNSAT + meta-audit clean)")
    hv = res.get("holdout_verification")
    if hv:
        defer = f" | deferred until `{res['holdout_when_exists']}` exists" if res.get("holdout_when_exists") else " | active immediately"
        lines.append(f"  Holdout : {len(hv.get('scenario_functions') or [])} scenario(s){defer}")
    if res.get("ontology_terms_added"):
        lines.append(f"  Ontology: +{len(res['ontology_terms_added'])} active term(s): {', '.join(res['ontology_terms_added'])}")
    if res.get("promoted_files"):
        lines.append("  Files   :")
        for p in res["promoted_files"]:
            lines.append(f"    - {p}")
    pv = res.get("post_verify")
    if isinstance(pv, dict) and pv.get("all_harness_green"):
        lines.append(
            f"  Verify  : {pv.get('decision')} | laws={pv.get('formal_laws_count')} "
            f"| holdout_satisfaction={pv.get('holdout_satisfaction')} | sealed={res.get('sealed_files_count')}"
        )
    g = res.get("git")
    if isinstance(g, dict) and g.get("ok"):
        lines.append(
            f"  Git/PR  : branch={g.get('branch')} | committed={g.get('committed')}"
            + (f" ({str(g.get('commit_sha'))[:8]})" if g.get("commit_sha") else "")
            + (f" | PR={g.get('pr_url')}" if g.get("pr_url") else "")
        )
    for err in res.get("errors") or []:
        lines.append(f"  [BLOCK] ({err['code']}) {err['message']}")
    if res.get("next_commands") and not res.get("errors"):
        lines.append("  Next    :")
        for c in res["next_commands"]:
            lines.append(f"    $ {c}")
    return "\n".join(lines)
