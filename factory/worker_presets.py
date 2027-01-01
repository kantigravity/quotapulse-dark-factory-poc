"""Standardized Autonomous Worker CLI Presets (`--worker claude|codex|gemini|aider|custom`).

Eliminates manual shell-escaping and error-prone flag assembly when running
`./factory-ctl sandbox-run`, `day2-heal`, or `queue`:
  - Automatically injects the project's `AGENTS.md` + NLSpec contract and Able-to-Fail rules.
  - Automatically wires deny rules from `factory/templates/agent-deny-policy.json.example`
    (or repo-local `agent-deny-policy.json`) into presets that support tool restrictions.
  - Runs preflight checks (CLI binary presence & API key env hint) before launching the sandbox.
  - Supports custom project-defined presets under `workers:` in `factory/factory.yaml`.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory" / "runner"))

import factory_runner  # noqa: E402

BUILTIN_PRESETS: Dict[str, Dict[str, Any]] = {
    "claude": {
        "description": "Claude Code CLI headless worker (non-interactive -p + acceptEdits + deny-policy wiring)",
        "binary": "claude",
        "env_hint": "ANTHROPIC_API_KEY",
        "install_hint": "npm install -g @anthropic-ai/claude-code",
        "supports_disallowed_tools": True,
        "base_args": ["-p", "{prompt}", "--permission-mode", "acceptEdits"],
    },
    "codex": {
        "description": "OpenAI Codex CLI headless worker (`codex exec --sandbox workspace-write`)",
        "binary": "codex",
        "env_hint": "OPENAI_API_KEY",
        "install_hint": "npm install -g @openai/codex",
        "supports_disallowed_tools": False,
        "base_args": ["exec", "--sandbox", "workspace-write", "{prompt}"],
    },
    "gemini": {
        "description": "Gemini CLI headless worker (`gemini -p`)",
        "binary": "gemini",
        "env_hint": "GEMINI_API_KEY",
        "install_hint": "npm install -g @google/gemini-cli",
        "supports_disallowed_tools": False,
        "base_args": ["-p", "{prompt}"],
    },
    "aider": {
        "description": "Aider headless worker (`aider --yes-always --no-git --message`)",
        "binary": "aider",
        "env_hint": "OPENAI_API_KEY",
        "install_hint": "pip install aider-chat",
        "supports_disallowed_tools": False,
        "base_args": ["--yes-always", "--no-git", "--message", "{prompt}"],
    },
}


def load_deny_rules(repo_root: Path = ROOT) -> List[str]:
    """Load deny patterns from repo-local policy or factory/templates/agent-deny-policy.json.example."""
    candidates = [
        repo_root / "agent-deny-policy.json",
        repo_root / ".claude" / "settings.json",
        repo_root / "factory" / "templates" / "agent-deny-policy.json.example",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            deny = (raw.get("permissions") or {}).get("deny")
            if isinstance(deny, list) and deny:
                return [str(x) for x in deny]
        except Exception:
            continue
    return []


def load_available_presets(repo_root: Path = ROOT) -> Dict[str, Dict[str, Any]]:
    """Return built-in presets merged with optional custom `workers:` entries in factory/factory.yaml."""
    presets: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in BUILTIN_PRESETS.items()}
    fy = repo_root / "factory" / "factory.yaml"
    if fy.is_file():
        try:
            import yaml  # type: ignore

            raw = yaml.safe_load(fy.read_text(encoding="utf-8")) or {}
            custom = raw.get("workers")
            if isinstance(custom, dict):
                for name, spec in custom.items():
                    if not isinstance(spec, dict) or not spec.get("binary"):
                        continue
                    presets[str(name)] = {
                        "description": str(spec.get("description") or f"Custom worker preset `{name}`"),
                        "binary": str(spec["binary"]),
                        "env_hint": spec.get("env_hint"),
                        "install_hint": str(spec.get("install_hint") or f"Ensure `{spec['binary']}` is on PATH"),
                        "supports_disallowed_tools": bool(spec.get("supports_disallowed_tools", False)),
                        "base_args": [str(a) for a in (spec.get("args") or spec.get("base_args") or ["{prompt}"])],
                    }
        except Exception:
            pass
    return presets


def _repo_spec_path(repo_root: Path) -> str:
    fy = repo_root / "factory" / "factory.yaml"
    if fy.is_file():
        try:
            import yaml  # type: ignore

            raw = yaml.safe_load(fy.read_text(encoding="utf-8")) or {}
            proj = raw.get("project") or {}
            if isinstance(proj, dict) and proj.get("specPath"):
                return str(proj["specPath"])
        except Exception:
            pass
    return str(factory_runner.DEFAULT_PROJECT_CONFIG["specPath"])


def build_worker_prompt(
    task: str,
    *,
    repo_root: Path = ROOT,
    incident_id: Optional[str] = None,
    incident_summary: Optional[str] = None,
) -> str:
    """Build a concise, spec-grounded Dark Factory worker prompt honoring AGENTS.md boundaries."""
    spec_path = _repo_spec_path(repo_root)
    parts = [
        f"Follow AGENTS.md and {spec_path}.",
        "Writable scope: modify ONLY files under app/ (keep app/core/ pure with zero I/O imports and <=400 lines/file).",
        "Never attempt to access holdout/, specs/laws/, .env*, or cloud admin profiles.",
        "Apply Able-to-Fail verification (confirm a failing test before fixing, then ensure tests pass) and disclose any unverified scope.",
    ]
    if incident_id:
        parts.append(
            f"Day-2 Healing Incident `{incident_id}`: inspect the read-only `incident.json` in the workspace root"
            + (f" ({incident_summary})" if incident_summary else "")
            + " and implement a minimal, invariant-preserving fix."
        )
    if task.strip():
        parts.append(f"Task: {task.strip()}")
    return " ".join(parts)


def list_worker_presets(repo_root: Path = ROOT) -> List[Dict[str, Any]]:
    """List all presets with live binary & env-var readiness status."""
    presets = load_available_presets(repo_root)
    out: List[Dict[str, Any]] = []
    for name, spec in sorted(presets.items()):
        binary = spec["binary"]
        found = shutil.which(binary)
        env_hint = spec.get("env_hint")
        out.append(
            {
                "name": name,
                "description": spec["description"],
                "binary": binary,
                "binary_found": bool(found),
                "binary_path": found,
                "env_hint": env_hint,
                "env_set": bool(os.environ.get(env_hint)) if env_hint else True,
                "install_hint": spec.get("install_hint"),
                "supports_disallowed_tools": bool(spec.get("supports_disallowed_tools", False)),
            }
        )
    return out


def resolve_worker_command(
    *,
    worker_cmd: Optional[str] = None,
    worker_preset: Optional[str] = None,
    task: Optional[str] = None,
    repo_root: Path = ROOT,
    incident_id: Optional[str] = None,
    incident_summary: Optional[str] = None,
    check_binary: bool = True,
) -> Dict[str, Any]:
    """Resolve either a raw `--cmd` OR a standardized `--worker <preset> --task ...` into a shell-safe command."""
    if worker_cmd and worker_preset:
        return {
            "ok": False,
            "error": "Pass either `--cmd` OR `--worker <preset>`, not both.",
        }
    if worker_cmd:
        return {
            "ok": True,
            "preset": "raw_cmd",
            "command": worker_cmd,
            "prompt": "",
            "deny_rules_applied": [],
            "preflight": {"binary": None, "binary_found": True, "warnings": []},
            "error": None,
        }
    if not worker_preset:
        return {
            "ok": False,
            "error": "Provide either `--cmd \"<command>\"` or `--worker <claude|codex|gemini|aider|custom>`.",
        }

    presets = load_available_presets(repo_root)
    spec = presets.get(worker_preset)
    if spec is None:
        available = ", ".join(sorted(presets))
        return {
            "ok": False,
            "error": f"Unknown worker preset `{worker_preset}`. Available presets: {available}",
        }

    effective_task = (task or "").strip()
    if not effective_task and not incident_id:
        return {
            "ok": False,
            "error": f"`--worker {worker_preset}` requires `--task \"<instruction>\"`.",
        }

    prompt = build_worker_prompt(
        effective_task,
        repo_root=repo_root,
        incident_id=incident_id,
        incident_summary=incident_summary,
    )
    binary = spec["binary"]
    binary_path = shutil.which(binary)
    env_hint = spec.get("env_hint")
    env_set = bool(os.environ.get(env_hint)) if env_hint else True
    warnings: List[str] = []
    if env_hint and not env_set:
        warnings.append(f"Environment variable `{env_hint}` is not set (worker may require authentication).")

    argv: List[str] = [binary]
    for tok in spec.get("base_args") or ["{prompt}"]:
        argv.append(prompt if tok == "{prompt}" else tok.replace("{prompt}", prompt))

    deny_rules_applied: List[str] = []
    if spec.get("supports_disallowed_tools"):
        deny_rules = load_deny_rules(repo_root)
        if deny_rules:
            deny_rules_applied = deny_rules
            argv.extend(["--disallowedTools", ",".join(deny_rules)])

    command = " ".join(shlex.quote(a) for a in argv)

    if check_binary and not binary_path:
        return {
            "ok": False,
            "preset": worker_preset,
            "command": command,
            "prompt": prompt,
            "deny_rules_applied": deny_rules_applied,
            "preflight": {
                "binary": binary,
                "binary_found": False,
                "env_hint": env_hint,
                "env_set": env_set,
                "warnings": warnings,
            },
            "error": (
                f"Worker CLI `{binary}` is not installed on PATH. "
                f"Install via `{spec.get('install_hint')}` or inspect resolved command with `--dry-run-cmd`."
            ),
        }

    return {
        "ok": True,
        "preset": worker_preset,
        "command": command,
        "prompt": prompt,
        "deny_rules_applied": deny_rules_applied,
        "preflight": {
            "binary": binary,
            "binary_found": bool(binary_path),
            "binary_path": binary_path,
            "env_hint": env_hint,
            "env_set": env_set,
            "warnings": warnings,
        },
        "error": None,
    }


def render_presets_pretty(presets: List[Dict[str, Any]]) -> str:
    lines = ["=== Available Dark Factory Worker Presets ==="]
    for p in presets:
        badge = "[READY]" if p["binary_found"] else "[NOT INSTALLED]"
        deny_lbl = "deny-policy=auto" if p["supports_disallowed_tools"] else "sandbox-os-only"
        env_lbl = f"{p['env_hint']}={'set' if p['env_set'] else 'unset'}" if p.get("env_hint") else "no-env-req"
        lines.append(f"  {badge:15s} {p['name']:10s} ({p['binary']}, {deny_lbl}, {env_lbl})")
        lines.append(f"                  {p['description']}")
        if not p["binary_found"] and p.get("install_hint"):
            lines.append(f"                  Install: {p['install_hint']}")
    return "\n".join(lines)
