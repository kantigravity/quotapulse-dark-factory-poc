"""Physical Isolation Sandbox Runner for Software Dark Factory Workers.

Eliminates the "logical-only guardrail" gap by executing untrusted autonomous coding
workers inside an ephemeral workspace where L3 assets (`holdout/`, `specs/laws/`,
`factory/policies/`, `factory/hooks/`, and parent `.git` object history) are
PHYSICALLY ABSENT, non-writable paths are enforced by OS permissions, and (in `docker`
mode) the container runs with `--network none --cap-drop ALL --security-opt no-new-privileges`.

Flow:
  1. Snapshot Builder : Copies working tree excluding `.git` and all L3 forbidden paths,
                        then initializes a fresh standalone `.git` baseline (zero Holdout blob leak).
  2. OS Lock-Down     : `chmod -R a-w` on all directories outside `agentWritablePrefixes` (`app/`).
  3. Isolated Worker  : Executes worker command in `docker` (`--network none`) or `workspace` mode.
  4. Patch Firewall   : Extracts unified `git diff` + untracked files; REJECTS any touch outside
                        `agentWritablePrefixes` or symlink escape before outer harness runs.
  5. Outer Speculative: Applies patch to an ephemeral outer copy containing the REAL sealed
     Verification       `holdout/` & `specs/laws/`, runs full Blueprint (5-Stage Harness + 4 Specialists)
                        and optional Day-2 regression probe — without mutating host repo unless `--apply`.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "factory" / "policies" / "boundary-policy.json"

DEFAULT_DOCKER_IMAGE = "python:3.12-slim"
IGNORED_TOP_DIRS = {
    ".git",
    ".venv",
    ".pytest_cache",
    "__pycache__",
    ".mypy_cache",
    ".factory-runs",
    "explore",
    "node_modules",
    "target",
}


def load_policy(repo_root: Path = ROOT) -> Dict[str, Any]:
    return json.loads((repo_root / "factory" / "policies" / "boundary-policy.json").read_text(encoding="utf-8"))


def docker_available(image: str = DEFAULT_DOCKER_IMAGE) -> bool:
    try:
        info = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=5)
        if info.returncode != 0:
            return False
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, timeout=5)
        return inspect.returncode == 0
    except Exception:
        return False


def _is_forbidden(rel_posix: str, forbidden_prefixes: List[str]) -> bool:
    for pref in forbidden_prefixes:
        clean = pref.rstrip("/")
        if rel_posix == clean or rel_posix.startswith(clean + "/"):
            return True
    return False


def _is_writable(rel_posix: str, writable_prefixes: List[str]) -> bool:
    for pref in writable_prefixes:
        clean = pref.rstrip("/")
        if rel_posix == clean or rel_posix.startswith(clean + "/"):
            return True
    return False


def _set_tree_writable(path: Path, writable: bool) -> None:
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files:
            fp = Path(root) / name
            if fp.is_symlink():
                continue
            try:
                mode = fp.stat().st_mode
                new_mode = (mode | stat.S_IWUSR) if writable else (mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
                os.chmod(fp, new_mode)
            except OSError:
                pass
        for name in dirs:
            dp = Path(root) / name
            if dp.is_symlink():
                continue
            try:
                mode = dp.stat().st_mode
                new_mode = (mode | stat.S_IWUSR) if writable else (mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
                os.chmod(dp, new_mode)
            except OSError:
                pass
    try:
        mode = path.stat().st_mode
        new_mode = (mode | stat.S_IWUSR) if writable else (mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
        os.chmod(path, new_mode)
    except OSError:
        pass


SENSITIVE_DIR_NAMES = {".aws", ".ssh", ".gnupg"}
SENSITIVE_EXACT_FILES = {".env", ".npmrc", ".pypirc", ".netrc", "credentials.json", "service-account.json"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kubeconfig")


def _is_sensitive_secret_file(fname: str) -> bool:
    low = fname.lower()
    if low.endswith((".example", ".sample", ".template")):
        return False
    if low in SENSITIVE_EXACT_FILES or low.startswith(".env."):
        return True
    return low.endswith(SENSITIVE_SUFFIXES)


def _copy_stripped_snapshot(repo_root: Path, dest: Path, policy: Dict[str, Any]) -> Dict[str, Any]:
    """Copy repo files to `dest`, physically stripping `.git`, L3 forbidden paths, secrets (`.env*`/`.aws/`), and `experiments/`."""
    forbidden = list(policy.get("agentForbiddenWritePrefixes", [])) + ["experiments/"]
    writable = policy.get("agentWritablePrefixes", ["app/"])
    stripped_paths: List[str] = []
    copied_files = 0

    for current_root, dirs, files in os.walk(repo_root):
        rel_dir = Path(current_root).relative_to(repo_root)
        rel_dir_posix = "" if str(rel_dir) == "." else rel_dir.as_posix()

        # Prune ignored caches, credential dirs, and L3 forbidden directories completely
        kept_dirs: List[str] = []
        for d in sorted(dirs):
            child_rel = f"{rel_dir_posix}/{d}" if rel_dir_posix else d
            if d in IGNORED_TOP_DIRS or d == "__pycache__":
                continue
            if d in SENSITIVE_DIR_NAMES:
                stripped_paths.append(child_rel + "/")
                continue
            if _is_forbidden(child_rel, forbidden):
                stripped_paths.append(child_rel + "/")
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        target_dir = dest / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for fname in sorted(files):
            if fname.endswith((".pyc", ".pyo")):
                continue
            child_rel = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
            if _is_sensitive_secret_file(fname) or _is_forbidden(child_rel, forbidden):
                stripped_paths.append(child_rel)
                continue
            src_file = Path(current_root) / fname
            dst_file = target_dir / fname
            if src_file.is_symlink():
                continue
            shutil.copy2(src_file, dst_file)
            copied_files += 1

    # Initialize a brand-new standalone git repository with ONLY stripped files (zero Holdout history!)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "DarkFactory Sandbox",
        "GIT_AUTHOR_EMAIL": "sandbox@darkfactory.local",
        "GIT_COMMITTER_NAME": "DarkFactory Sandbox",
        "GIT_COMMITTER_EMAIL": "sandbox@darkfactory.local",
    }
    subprocess.run(["git", "init", "-q", "-b", "sandbox"], cwd=dest, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "sandbox-baseline"], cwd=dest, env=env, check=True)

    # Lock down non-writable top-level entries inside the sandbox at the OS permission level
    locked_readonly: List[str] = []
    for entry in sorted(dest.iterdir()):
        if entry.name == ".git":
            continue
        rel = entry.name
        if not _is_writable(rel, writable):
            _set_tree_writable(entry, writable=False)
            locked_readonly.append(rel + ("/" if entry.is_dir() else ""))

    return {
        "copied_files": copied_files,
        "stripped_paths": sorted(set(stripped_paths)),
        "locked_readonly": locked_readonly,
    }


def _extract_and_validate_patch(sandbox_dir: Path, policy: Dict[str, Any]) -> Dict[str, Any]:
    """Extract unified diff from sandbox and enforce strict Patch Firewall against `agentWritablePrefixes`."""
    writable = policy.get("agentWritablePrefixes", ["app/"])
    # Re-enable write bits so git status/cleanup can operate cleanly
    _set_tree_writable(sandbox_dir, writable=True)

    # Detect symlinks added by untrusted worker (prevent symlink escape attacks)
    symlink_violations: List[str] = []
    for root, dirs, files in os.walk(sandbox_dir):
        if ".git" in Path(root).parts:
            continue
        for name in dirs + files:
            p = Path(root) / name
            if p.is_symlink():
                symlink_violations.append(str(p.relative_to(sandbox_dir).as_posix()))

    # Stage all changes (excluding __pycache__ / .pyc) so untracked files appear in unified diff
    for pycache in list(sandbox_dir.rglob("__pycache__")):
        shutil.rmtree(pycache, ignore_errors=True)
    for pyc in list(sandbox_dir.rglob("*.pyc")):
        pyc.unlink(missing_ok=True)

    subprocess.run(["git", "add", "-A"], cwd=sandbox_dir, check=True)
    names_proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    changed_paths = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]

    diff_proc = subprocess.run(
        ["git", "diff", "--cached", "--binary"],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    patch_text = diff_proc.stdout

    firewall_violations: List[str] = []
    for rel in symlink_violations:
        firewall_violations.append(f"SYMLINK_ESCAPE_BLOCKED: {rel}")
    for rel in changed_paths:
        if ".." in Path(rel).parts or rel.startswith("/"):
            firewall_violations.append(f"PATH_TRAVERSAL_BLOCKED: {rel}")
        elif not _is_writable(rel, writable):
            firewall_violations.append(f"OUTSIDE_WRITABLE_BOUNDARY: {rel} (allowed: {writable})")

    return {
        "changed_paths": changed_paths,
        "patch_text": patch_text,
        "patch_sha256": hashlib.sha256(patch_text.encode("utf-8")).hexdigest(),
        "firewall_passed": len(firewall_violations) == 0,
        "firewall_violations": firewall_violations,
    }


def _copy_outer_verification_repo(repo_root: Path, dest: Path) -> None:
    """Create a fast ephemeral copy of the FULL trusted repo (including sealed Holdout & Laws) for verification."""
    for current_root, dirs, files in os.walk(repo_root):
        rel_dir = Path(current_root).relative_to(repo_root)
        dirs[:] = [d for d in sorted(dirs) if d not in IGNORED_TOP_DIRS and d != "__pycache__"]
        target_dir = dest / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in sorted(files):
            if fname.endswith((".pyc", ".pyo")):
                continue
            src = Path(current_root) / fname
            if src.is_symlink():
                continue
            shutil.copy2(src, target_dir / fname)

    # Link host .venv if present so Z3/Hypothesis/pytest run at full speed with zero reinstall
    host_venv = repo_root / ".venv"
    if host_venv.exists():
        os.symlink(host_venv, dest / ".venv")

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "DarkFactory Verifier",
        "GIT_AUTHOR_EMAIL": "verifier@darkfactory.local",
        "GIT_COMMITTER_NAME": "DarkFactory Verifier",
        "GIT_COMMITTER_EMAIL": "verifier@darkfactory.local",
    }
    subprocess.run(["git", "init", "-q", "-b", "verify"], cwd=dest, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "outer-baseline"], cwd=dest, env=env, check=True)


def _run_outer_blueprint_and_probe(
    outer_dir: Path,
    changed_paths: List[str],
    patch_text: str,
    *,
    python_exe: str,
    extra_probe_code: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply untrusted worker patch inside trusted outer copy & execute full Blueprint + optional Day-2 probe."""
    if patch_text.strip():
        patch_file = outer_dir / ".worker.patch"
        patch_file.write_text(patch_text, encoding="utf-8")
        chk = subprocess.run(["git", "apply", "--check", str(patch_file)], cwd=outer_dir, capture_output=True, text=True)
        if chk.returncode != 0:
            return {
                "patch_applied": False,
                "apply_error": chk.stderr.strip(),
                "blueprint": None,
                "extra_probe": None,
            }
        subprocess.run(["git", "apply", str(patch_file)], cwd=outer_dir, check=True)
        patch_file.unlink(missing_ok=True)

    # Run Blueprint Orchestrator (Spec Pre-Flight -> Risk Triage -> 5-Stage Harness -> 4 Parallel Specialists)
    cmd = [python_exe, str(outer_dir / "factory" / "cli.py"), "blueprint", "--json"]
    if changed_paths:
        cmd.extend(["--changed", *changed_paths])
    bp_proc = subprocess.run(cmd, cwd=outer_dir, capture_output=True, text=True)
    try:
        bp_result = json.loads(bp_proc.stdout)
    except json.JSONDecodeError:
        bp_result = {
            "decision": "HARNESS_EXECUTION_ERROR",
            "all_green": False,
            "stdout": bp_proc.stdout[-800:],
            "stderr": bp_proc.stderr[-800:],
        }

    # Optionally run Day-2 synthesized regression probe in the trusted outer environment
    probe_result: Optional[Dict[str, Any]] = None
    if extra_probe_code:
        t0 = time.perf_counter()
        probe_proc = subprocess.run(
            [python_exe, "-c", extra_probe_code],
            cwd=outer_dir,
            env={**os.environ, "PYTHONPATH": str(outer_dir)},
            capture_output=True,
            text=True,
        )
        probe_result = {
            "passed": probe_proc.returncode == 0,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "stdout": probe_proc.stdout.strip()[-600:],
            "stderr": probe_proc.stderr.strip()[-600:],
        }

    return {
        "patch_applied": True,
        "apply_error": None,
        "blueprint": bp_result,
        "extra_probe": probe_result,
    }


def run_in_sandbox(
    worker_cmd: str,
    *,
    mode: str = "auto",
    docker_image: str = DEFAULT_DOCKER_IMAGE,
    timeout_seconds: int = 60,
    incident_payload: Optional[Dict[str, Any]] = None,
    extra_probe_code: Optional[str] = None,
    apply_on_pass: bool = False,
    repo_root: Path = ROOT,
    verify_outer: bool = True,
) -> Dict[str, Any]:
    """Execute a worker command inside a physically isolated sandbox and verify its patch externally.

    Args:
        worker_cmd: Shell command executed inside the stripped sandbox workspace.
        mode: `"auto"` (prefers `docker` if image available, else `workspace`), `"docker"`, or `"workspace"`.
        incident_payload: Optional read-only Day-2 incident JSON mounted at `/incident/incident.json`
                          (or `<sandbox_parent>/incident/incident.json` via `$DARK_FACTORY_INCIDENT_FILE`).
        extra_probe_code: Optional Python snippet run ONLY in the trusted outer harness (never visible to worker).
        apply_on_pass: If True and all gates pass, applies the verified patch onto `repo_root`.
    """
    t_total = time.perf_counter()
    policy = load_policy(repo_root)

    if mode == "auto":
        effective_mode = "docker" if docker_available(docker_image) else "workspace"
    elif mode in ("docker", "workspace"):
        effective_mode = mode
    else:
        raise ValueError(f"Unsupported sandbox mode: {mode}")

    if effective_mode == "docker" and not docker_available(docker_image):
        raise RuntimeError(f"Docker mode requested, but image `{docker_image}` or docker daemon is unavailable.")

    python_exe = str(repo_root / ".venv" / "bin" / "python3") if (repo_root / ".venv" / "bin" / "python3").exists() else sys.executable

    with tempfile.TemporaryDirectory(prefix="df-sandbox-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        sandbox_dir = tmp_root / "workspace"
        sandbox_dir.mkdir(parents=True, exist_ok=True)
        incident_dir = tmp_root / "incident"
        incident_file: Optional[Path] = None
        if incident_payload is not None:
            incident_dir.mkdir(parents=True, exist_ok=True)
            incident_file = incident_dir / "incident.json"
            incident_file.write_text(json.dumps(incident_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(incident_file, 0o444)

        # 1. Build zero-leak stripped snapshot
        t_snap = time.perf_counter()
        snapshot_info = _copy_stripped_snapshot(repo_root, sandbox_dir, policy)
        snapshot_ms = round((time.perf_counter() - t_snap) * 1000, 1)

        # 2. Execute untrusted worker inside physical isolation
        t_work = time.perf_counter()
        worker_timed_out = False
        if effective_mode == "docker":
            uid, gid = os.getuid(), os.getgid()
            docker_cmd = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "512m",
                "--cpus",
                "1",
                "--pids-limit",
                "128",
                "--user",
                f"{uid}:{gid}",
                "-v",
                f"{sandbox_dir}:/workspace",
                "-w",
                "/workspace",
                "-e",
                "HOME=/tmp",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "DARK_FACTORY_SANDBOX=docker",
            ]
            if incident_file is not None:
                docker_cmd.extend([
                    "-v",
                    f"{incident_dir}:/incident:ro",
                    "-e",
                    "DARK_FACTORY_INCIDENT_FILE=/incident/incident.json",
                ])
            docker_cmd.extend([docker_image, "sh", "-c", worker_cmd])
            try:
                wproc = subprocess.run(docker_cmd, capture_output=True, text=True, timeout=timeout_seconds)
                worker_rc, worker_out, worker_err = wproc.returncode, wproc.stdout, wproc.stderr
            except subprocess.TimeoutExpired as exc:
                worker_timed_out = True
                worker_rc = 124
                worker_out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
                worker_err = f"WORKER_TIMEOUT_AFTER_{timeout_seconds}s"
        else:
            scrubbed_home = tmp_root / "worker_home"
            scrubbed_home.mkdir(exist_ok=True)
            scrubbed_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(scrubbed_home),
                "PYTHONDONTWRITEBYTECODE": "1",
                "DARK_FACTORY_SANDBOX": "workspace",
                "PYTHONPATH": str(sandbox_dir),
            }
            if incident_file is not None:
                scrubbed_env["DARK_FACTORY_INCIDENT_FILE"] = str(incident_file)
            try:
                wproc = subprocess.run(
                    ["sh", "-c", worker_cmd],
                    cwd=sandbox_dir,
                    env=scrubbed_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
                worker_rc, worker_out, worker_err = wproc.returncode, wproc.stdout, wproc.stderr
            except subprocess.TimeoutExpired as exc:
                worker_timed_out = True
                worker_rc = 124
                worker_out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
                worker_err = f"WORKER_TIMEOUT_AFTER_{timeout_seconds}s"
        worker_ms = round((time.perf_counter() - t_work) * 1000, 1)

        # 3. Extract patch & enforce Patch Firewall
        t_fw = time.perf_counter()
        patch_info = _extract_and_validate_patch(sandbox_dir, policy)
        firewall_ms = round((time.perf_counter() - t_fw) * 1000, 1)

        # 4. Outer Trusted Verification (only if Patch Firewall passed)
        outer_info: Optional[Dict[str, Any]] = None
        outer_ms = 0.0
        if verify_outer and patch_info["firewall_passed"]:
            t_outer = time.perf_counter()
            outer_dir = tmp_root / "outer_verify"
            outer_dir.mkdir(parents=True, exist_ok=True)
            _copy_outer_verification_repo(repo_root, outer_dir)
            outer_info = _run_outer_blueprint_and_probe(
                outer_dir,
                patch_info["changed_paths"],
                patch_info["patch_text"],
                python_exe=python_exe,
                extra_probe_code=extra_probe_code,
            )
            outer_ms = round((time.perf_counter() - t_outer) * 1000, 1)

        # 5. Synthesize final sandbox decision
        if worker_timed_out:
            decision = "SANDBOX_WORKER_TIMEOUT"
            all_green = False
        elif not patch_info["firewall_passed"]:
            decision = "PATCH_BOUNDARY_VIOLATION"
            all_green = False
        elif not verify_outer:
            decision = "SANDBOX_COMPLETED_UNVERIFIED"
            all_green = worker_rc == 0
        else:
            bp = (outer_info or {}).get("blueprint") or {}
            probe = (outer_info or {}).get("extra_probe")
            probe_ok = True if probe is None else bool(probe.get("passed"))
            bp_green = bool(bp.get("all_green"))
            if not (outer_info or {}).get("patch_applied", False):
                decision = "PATCH_APPLY_FAILED"
                all_green = False
            elif not bp_green:
                decision = str(bp.get("decision", "REJECTED_BY_HARNESS"))
                all_green = False
            elif not probe_ok:
                decision = "REJECTED_BY_DAY2_REGRESSION_PROBE"
                all_green = False
            else:
                decision = str(bp.get("decision", "AUTO_MERGE_APPROVED_DARK"))
                all_green = True

        # Optional host apply ONLY when verified completely green
        applied_to_host = False
        if apply_on_pass and all_green and patch_info["patch_text"].strip():
            pf = tmp_root / "host.patch"
            pf.write_text(patch_info["patch_text"], encoding="utf-8")
            subprocess.run(["git", "apply", str(pf)], cwd=repo_root, check=True)
            applied_to_host = True

        total_ms = round((time.perf_counter() - t_total) * 1000, 1)
        result = {
            "decision": decision,
            "all_green": all_green,
            "isolation_mode": effective_mode,
            "docker_security_flags": (
                ["--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=512m", "--cpus=1", "--pids-limit=128"]
                if effective_mode == "docker"
                else ["stripped-git-history", "os-chmod-readonly", "scrubbed-env"]
            ),
            "applied_to_host": applied_to_host,
            "timings_ms": {
                "snapshot_ms": snapshot_ms,
                "worker_ms": worker_ms,
                "firewall_ms": firewall_ms,
                "outer_verify_ms": outer_ms,
                "total_ms": total_ms,
            },
            "snapshot": snapshot_info,
            "worker": {
                "returncode": worker_rc,
                "timed_out": worker_timed_out,
                "stdout": worker_out.strip()[-1200:],
                "stderr": worker_err.strip()[-800:],
            },
            "patch": {
                "changed_paths": patch_info["changed_paths"],
                "patch_sha256": patch_info["patch_sha256"],
                "patch_bytes": len(patch_info["patch_text"].encode("utf-8")),
                "firewall_passed": patch_info["firewall_passed"],
                "firewall_violations": patch_info["firewall_violations"],
                "patch_text": patch_info["patch_text"],
                "patch_preview": patch_info["patch_text"][:1500],
            },
            "outer_verification": outer_info,
        }
        result["sandbox_receipt_sha256"] = hashlib.sha256(
            json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return result


def render_sandbox_pretty(res: Dict[str, Any]) -> str:
    t = res["timings_ms"]
    p = res["patch"]
    snap = res["snapshot"]
    lines = [
        "=== Software Dark Factory Physical Sandbox Run ===",
        f"Decision   : {res['decision']} (all_green={res['all_green']})",
        f"Isolation  : {res['isolation_mode']} ({', '.join(res['docker_security_flags'][:3])})",
        f"Stripped   : {', '.join(snap['stripped_paths']) or 'none'} (0 Holdout blobs in sandbox .git)",
        f"Timings    : snapshot {t['snapshot_ms']}ms | worker {t['worker_ms']}ms | firewall {t['firewall_ms']}ms | outer {t['outer_verify_ms']}ms | total {t['total_ms']}ms",
        f"Patch      : {len(p['changed_paths'])} files ({p['patch_bytes']} B), firewall={'PASS' if p['firewall_passed'] else 'BLOCK'}",
        f"Host Apply : {'APPLIED' if res['applied_to_host'] else 'SPECULATIVE_ONLY (host repo untouched)'}",
        f"Receipt    : {res['sandbox_receipt_sha256'][:16]}",
    ]
    if p["firewall_violations"]:
        lines.append("Firewall Violations:")
        for v in p["firewall_violations"]:
            lines.append(f"  - {v}")
    outer = res.get("outer_verification")
    if outer and outer.get("blueprint"):
        bp = outer["blueprint"]
        rev = bp.get("specialist_review") or {}
        lines.append(
            f"Outer Gate : Blueprint={bp.get('decision')} | Risk={bp.get('risk_assessment', {}).get('risk_tier')} | Specialists={'PASS' if rev.get('passed') else 'BLOCK'}"
        )
    if outer and outer.get("extra_probe") is not None:
        pr = outer["extra_probe"]
        lines.append(f"Day-2 Probe: {'PASS' if pr['passed'] else 'FAIL'} ({pr['duration_ms']}ms)")
    return "\n".join(lines)
