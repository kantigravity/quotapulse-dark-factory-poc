"""Scoped Local MCP Server for the QuotaPulse Software Dark Factory.

Demonstrates Layer 6 (MCP) least-privilege context engineering:
- Exposes read-only specs, ADRs, risk-tier classification, and DTU telemetry schema.
- STRICTLY DENIES access to `holdout/` and `factory/policies/` so coding agents
  connected via MCP cannot read holdout acceptance tests or weaken boundaries.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "factory" / "policies" / "boundary-policy.json").read_text())

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "read_spec",
        "description": "Read an allowed specification or ADR document under specs/ (holdout is forbidden).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "relative_path": {
                    "type": "string",
                    "description": "Path under specs/, e.g. specs/quota-pulse-spec.md",
                }
            },
            "required": ["relative_path"],
        },
    },
    {
        "name": "classify_risk_tier",
        "description": "Classify changed repository paths into Risk Tiers (L0-L3) and report whether a Human Stop Gate is required.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "changed_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "required": ["changed_paths"],
        },
    },
    {
        "name": "list_dtu_capabilities",
        "description": "Inspect available Digital Twin Universe (Stripe/Slack) chaos modes for local verification.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _load_factory_project_paths() -> Dict[str, str]:
    """Read active project paths from factory/factory.yaml (supports QuotaPulse & standalone projects)."""
    defaults = {
        "coreDir": "app/core",
        "shellDir": "app/shell",
        "specPath": "specs/quota-pulse-spec.md",
    }
    yaml_path = ROOT / "factory" / "factory.yaml"
    if not yaml_path.is_file():
        return defaults
    try:
        import yaml  # type: ignore

        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
        proj = raw.get("project") or {}
        for key in defaults:
            if proj.get(key):
                defaults[key] = str(proj[key]).strip().rstrip("/")
    except Exception:
        pass
    return defaults


def classify_paths(changed_paths: List[str]) -> Dict[str, Any]:
    tier = "L0"
    stop_gate = False
    blocked = False
    reasons: List[str] = []

    proj = _load_factory_project_paths()
    core_prefix = proj["coreDir"].rstrip("/") + "/"
    shell_prefix = proj["shellDir"].rstrip("/") + "/"
    spec_path = proj["specPath"]

    main_forbidden = POLICY.get("mainForbiddenPrefixes", ["explore/"])
    l2_prefixes = tuple(
        dict.fromkeys(
            list(POLICY.get("requireHumanStopGateForPaths", []))
            + [core_prefix, spec_path, "specs/adr/", "factory/", "mcp-server/", ".github/", "CODEOWNERS"]
        )
    )
    for raw in changed_paths:
        p = raw[2:] if raw.startswith("./") else raw.lstrip("/")
        is_nlspec_file = p.startswith("specs/") and p.endswith("-spec.md")
        if any(p.startswith(pref) for pref in main_forbidden):
            tier = "E_EXPLORE_BLOCKED_ON_MAIN"
            stop_gate = True
            blocked = True
            reasons.append(f"EXPLORE_ARTIFACT_ON_MAIN: {p} is disposable exploration spike (distill via graduate, never merge to main)")
        elif any(p.startswith(pref) for pref in POLICY["agentForbiddenWritePrefixes"]):
            tier = "L3"
            stop_gate = True
            blocked = True
            reasons.append(f"FORBIDDEN_BOUNDARY: {p} is agent-immutable (L3)")
        elif is_nlspec_file or any(p == pref or p.startswith(pref) for pref in l2_prefixes):
            if tier not in ("L3", "E_EXPLORE_BLOCKED_ON_MAIN"):
                tier = "L2"
            stop_gate = True
            reasons.append(f"HIGH_RISK_DOMAIN: {p} requires Human Stop Gate (L2)")
        elif p.startswith(shell_prefix):
            if tier == "L0":
                tier = "L1"
            reasons.append(f"STANDARD_FEATURE: {p} (L1, async summary)")

    return {
        "risk_tier": tier,
        "human_stop_gate_required": stop_gate,
        "agent_write_blocked": blocked,
        "reasons": reasons or ["Trivial/safe change (L0, pure dark auto-merge eligible)"],
    }


def handle_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "read_spec":
        rel = str(args.get("relative_path", "")).lstrip("/")
        resolved = (ROOT / rel).resolve()
        # Enforce strict boundary: ONLY specs/ (never holdout/ or factory/policies/)
        specs_dir = (ROOT / "specs").resolve()
        if not str(resolved).startswith(str(specs_dir)) or not resolved.is_file():
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": f"ACCESS_DENIED_BY_BOUNDARY_POLICY: '{rel}' is outside allowed read-only specs/ scope.",
                    }
                ],
            }
        return {
            "isError": False,
            "content": [{"type": "text", "text": resolved.read_text(encoding="utf-8")}],
        }

    if name == "classify_risk_tier":
        result = classify_paths(args.get("changed_paths", []))
        return {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
        }

    if name == "list_dtu_capabilities":
        caps = {
            "twins": {
                "stripe": ["create_payment_intent", "confirm_and_emit_webhooks", "fail_first_n_429", "duplicate_webhook_count"],
                "slack": ["post_quota_alert", "fail_first_n_503", "duplicate_alert_detection"],
            }
        }
        return {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(caps, ensure_ascii=False, indent=2)}],
        }

    return {
        "isError": True,
        "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
    }


def handle_rpc(request: Dict[str, Any]) -> Dict[str, Any]:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "quotapulse-factory-mcp", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = handle_tool_call(params.get("name", ""), params.get("arguments") or {})
    else:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main() -> None:
    """JSON-RPC 2.0 line-delimited stdio MCP server loop."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = handle_rpc(req)
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
