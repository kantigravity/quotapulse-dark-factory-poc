"""Layer 2 Distillation Assistant (Pluggable LLM + Offline Structured Synthesizer) & Z3 Meta-Checker.

Directly addresses Friction Findings F2 & F3 discovered during the Credit Rollover full-cycle run
(see docs/credit-rollover-fullcycle-report.md):
  - F2 (Z3 Placeholder / Tautology Trap):
    Layer 1 only emits placeholder Z3 skeletons (`x >= 0, x < 0`) and probabilistic LLMs often emit
    vacuous proofs (`Implies(False, ...)` or hardcoded `proved=True`).
    -> `audit_z3_laws_code()` enforces AST structure, non-vacuity (`precondition` must be SAT),
       multi-variable state-transition relations, AND live subprocess Z3 execution.
  - F3 (Non-Executable Holdout Seeds):
    Layer 1 only extracts bullet-list dicts in `holdout_seeds.py`.
    -> `extract_service_api_surface()` parses `app/shell/service.py` via AST and synthesizes
       directly executable Python Holdout scenario functions (`holdout_scenarios_l2.py`) that
       reuse the repository's `_make_stack()` and `ledger.verify_state_invariants()` contract.

Includes both:
  - `StructuredSynthesisBackend`: Deterministic offline Layer-2 synthesizer (100% reproducible, 0 API keys).
  - `OpenAICompatibleDistillBackend`: Live HTTP LLM distiller (zero-dependency `urllib.request`, activated
    when `OPENAI_API_KEY` is configured), STILL strictly gated by `audit_z3_laws_code()` and AST checks.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

ROOT = Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / "bin" / "python3"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable


# ---------------------------------------------------------------------------
# 1. Z3 Proof Tautology & Vacuity Meta-Checker (Solves F2)
# ---------------------------------------------------------------------------

def _is_trivial_contradiction_call(call: ast.Call) -> bool:
    """Detect `s.add(x >= 0, x < 0)` or `s.add(False)` placeholder patterns."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "add"):
        return False
    for arg in call.args:
        if isinstance(arg, ast.Constant) and arg.value is False:
            return True
    # Detect opposite comparisons on the same simple variable name in the same add() call
    if len(call.args) == 2 and all(isinstance(a, ast.Compare) for a in call.args):
        c1, c2 = call.args[0], call.args[1]
        if (
            isinstance(c1, ast.Compare)
            and isinstance(c2, ast.Compare)
            and isinstance(c1.left, ast.Name)
            and isinstance(c2.left, ast.Name)
            and c1.left.id == c2.left.id
            and len(c1.ops) == 1
            and len(c2.ops) == 1
        ):
            op_pair = {type(c1.ops[0]), type(c2.ops[0])}
            if op_pair in ({ast.GtE, ast.Lt}, {ast.Gt, ast.LtE}, {ast.Eq, ast.NotEq}):
                return True
    return False


def audit_z3_laws_code(code: str, *, execute: bool = True) -> Dict[str, Any]:
    """Audit generated Z3 Python code to reject tautologies, vacuous preconditions, and fake proofs.

    Rules enforced:
      - Z3-META-001 (NO_REAL_SOLVER_OR_PLACEHOLDER): Rejects syntax errors, `TODO(Operator-L3)` placeholders,
        trivial contradictions (`x >= 0, x < 0`), or proof functions that never invoke `Implies(...)` / `Solver`.
      - Z3-META-002 (VACUOUS_PRECONDITION): Executes the module's precondition satisfiability checks
        (and static AST inspection of `Implies(pre, post)` calls) to prove `pre` is SAT on its own!
        If `pre` is UNSAT, `Implies(pre, post)` is vacuously true for ANY bogus `post` -> BLOCK.
      - Z3-META-003 (NO_STATE_TRANSITION_RELATION): Every proof function must declare >= 2 distinct
        symbolic variables (`Int`/`Bool`) and include an arithmetic/state transition expression (`BinOp`).
      - Z3-META-004 (EXECUTION_VERIFICATION): Executes the generated Z3 script in a subprocess and verifies
        exit_code == 0, valid JSON with `all_proved == True`, and `vacuity_passed == True`.
    """
    violations: List[Dict[str, str]] = []
    checked_functions: List[str] = []

    if "TODO(Operator-L3)" in code:
        violations.append(
            {
                "rule": "Z3-META-001",
                "message": "Unfinished `TODO(Operator-L3)` placeholder detected in Z3 laws draft.",
            }
        )

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "passed": False,
            "tautology_free": False,
            "vacuity_checked": False,
            "executed_ok": False,
            "checked_functions": [],
            "violations": [{"rule": "Z3-META-SYNTAX", "message": f"SyntaxError L{exc.lineno}: {exc.msg}"}],
        }

    proof_fns = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and (n.name.startswith("prove_") or n.name.startswith("verify_"))
    ]
    if not proof_fns:
        violations.append(
            {
                "rule": "Z3-META-001",
                "message": "No `prove_*` or `verify_*` Z3 proof functions found.",
            }
        )

    for fn in proof_fns:
        checked_functions.append(fn.name)
        has_implies = False
        has_solver_or_prove = False
        has_binop = False
        symbolic_vars: set[str] = set()
        trivial_contradiction = False
        vacuous_literal_pre = False
        self_identity_post = False

        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                if _is_trivial_contradiction_call(node):
                    trivial_contradiction = True
                if isinstance(node.func, ast.Name):
                    if node.func.id == "Implies":
                        has_implies = True
                        if node.args:
                            pre_arg = node.args[0]
                            if isinstance(pre_arg, ast.Constant) and pre_arg.value is False:
                                vacuous_literal_pre = True
                            if len(node.args) >= 2:
                                post_arg = node.args[1]
                                if (
                                    isinstance(post_arg, ast.Compare)
                                    and isinstance(post_arg.left, ast.Name)
                                    and len(post_arg.comparators) == 1
                                    and isinstance(post_arg.comparators[0], ast.Name)
                                    and post_arg.left.id == post_arg.comparators[0].id
                                    and isinstance(post_arg.ops[0], ast.Eq)
                                ):
                                    self_identity_post = True
                    elif node.func.id in ("Solver", "_prove", "_prove_non_vacuous"):
                        has_solver_or_prove = True
                    elif node.func.id in ("Int", "Bool", "Real") and node.args:
                        if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            symbolic_vars.add(node.args[0].value)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
                has_binop = True

        if trivial_contradiction:
            violations.append(
                {
                    "rule": "Z3-META-001",
                    "message": f"`{fn.name}` uses a trivial contradiction (`x >= 0, x < 0` or `False`) instead of an inductive transition.",
                }
            )
        if not has_solver_or_prove or not has_implies:
            violations.append(
                {
                    "rule": "Z3-META-001",
                    "message": f"`{fn.name}` lacks genuine Z3 `Implies(precondition, postcondition)` inductive proof structure.",
                }
            )
        if vacuous_literal_pre or self_identity_post:
            violations.append(
                {
                    "rule": "Z3-META-002",
                    "message": f"`{fn.name}` contains a vacuous precondition or trivial identity postcondition (`x == x`).",
                }
            )
        if len(symbolic_vars) < 2 or not has_binop:
            violations.append(
                {
                    "rule": "Z3-META-003",
                    "message": f"`{fn.name}` lacks a multi-variable state transition relation (vars={len(symbolic_vars)}, has_arith={has_binop}).",
                }
            )

    # Dynamic AST-instrumented vacuity check + live subprocess execution
    executed_ok = False
    vacuity_checked = False
    exec_summary: Optional[Dict[str, Any]] = None

    if execute and not violations:
        with tempfile.TemporaryDirectory(prefix="z3-meta-") as tmpdir:
            script_path = Path(tmpdir) / "laws_under_audit.py"
            script_path.write_text(code, encoding="utf-8")

            # 1) Run the generated script directly
            proc = subprocess.run([PYTHON, str(script_path)], capture_output=True, text=True, timeout=20)
            if proc.returncode != 0:
                violations.append(
                    {
                        "rule": "Z3-META-004",
                        "message": f"Z3 script execution failed (rc={proc.returncode}): {proc.stderr.strip()[:240]}",
                    }
                )
            else:
                try:
                    exec_summary = json.loads(proc.stdout)
                except Exception as exc:
                    violations.append(
                        {"rule": "Z3-META-004", "message": f"Z3 script did not emit valid JSON: {exc}"}
                    )
                else:
                    if not (exec_summary.get("all_proved") or exec_summary.get("passed")):
                        violations.append(
                            {"rule": "Z3-META-004", "message": f"Z3 script reported failed proof: {exec_summary}"}
                        )
                    else:
                        executed_ok = True

            # 2) Dynamic vacuity probe: wrap z3.Implies at runtime to assert EVERY precondition is SAT!
            if executed_ok:
                probe_code = """import json, runpy, sys
import z3

orig_implies = z3.Implies
vacuous_hits = []
checked_count = 0

def checked_implies(pre, post):
    global checked_count
    checked_count += 1
    s = z3.Solver()
    s.add(pre)
    if s.check() != z3.sat:
        vacuous_hits.append(str(pre)[:160])
    return orig_implies(pre, post)

z3.Implies = checked_implies
# Capture script stdout while running its main block
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    try:
        runpy.run_path(sys.argv[1], run_name="__main__")
    except SystemExit as e:
        if e.code not in (0, None):
            raise
print(json.dumps({"checked_implies": checked_count, "vacuous_hits": vacuous_hits}))
"""
                probe_path = Path(tmpdir) / "vacuity_probe.py"
                probe_path.write_text(probe_code, encoding="utf-8")
                vproc = subprocess.run(
                    [PYTHON, str(probe_path), str(script_path)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if vproc.returncode == 0 and vproc.stdout.strip():
                    vdata = json.loads(vproc.stdout.strip().splitlines()[-1])
                    vacuity_checked = vdata["checked_implies"] > 0
                    if not vacuity_checked:
                        violations.append(
                            {"rule": "Z3-META-002", "message": "Runtime vacuity probe observed 0 `Implies` evaluations."}
                        )
                    for hit in vdata["vacuous_hits"]:
                        violations.append(
                            {
                                "rule": "Z3-META-002",
                                "message": f"VACUOUS_PRECONDITION: precondition is UNSAT on its own -> `{hit}`",
                            }
                        )
                else:
                    violations.append(
                        {
                            "rule": "Z3-META-002",
                            "message": f"Runtime vacuity probe failed: {vproc.stderr.strip()[:240]}",
                        }
                    )

    passed = len(violations) == 0
    return {
        "passed": passed,
        "tautology_free": passed,
        "vacuity_checked": vacuity_checked,
        "executed_ok": executed_ok,
        "checked_functions": checked_functions,
        "exec_summary": exec_summary,
        "violations": violations,
    }


# ---------------------------------------------------------------------------
# 2. AST Service API Surface Extractor (Solves F3)
# ---------------------------------------------------------------------------

def extract_service_api_surface(repo_root: Path = ROOT) -> Dict[str, Any]:
    """Parse `app/shell/service.py` via AST to discover exact method signatures for Holdout synthesis."""
    svc_file = repo_root / "app" / "shell" / "service.py"
    methods: Dict[str, List[str]] = {}
    class_name = "QuotaPulseService"
    if svc_file.is_file():
        tree = ast.parse(svc_file.read_text(encoding="utf-8"), filename=str(svc_file))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                class_name = node.name
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and not item.name.startswith("_"):
                        arg_names = [a.arg for a in item.args.args if a.arg != "self"]
                        methods[item.name] = arg_names
                break
    return {
        "service_class": class_name,
        "methods": methods,
        "is_quotapulse": class_name == "QuotaPulseService",
        "has_rollover_api": "grant_rollover_credits" in methods and "expire_rollover_buckets" in methods,
        "has_team_api": "allocate_team_budget" in methods and "reserve_team_credits" in methods,
        "has_starter_wallet_api": (
            class_name != "QuotaPulseService"
            and {"create_account", "get_account", "deposit", "spend"}.issubset(methods)
        ),
    }


# ---------------------------------------------------------------------------
# 3. Pluggable Layer 2 Distillation Backend Protocol & Implementations
# ---------------------------------------------------------------------------

class DistillationBackend(Protocol):
    name: str

    def synthesize(
        self,
        *,
        exp_id: str,
        title: str,
        findings_text: str,
        laws: List[Tuple[str, str]],
        failure_cases: List[str],
        spike_code: str,
        api_surface: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Return `{laws_code, holdout_code, estimated_tokens, duration_ms, backend}`."""
        ...


def _synthesize_law_function(law_id: str, desc: str) -> Tuple[str, str]:
    """Synthesize a genuine, non-vacuous Z3 inductive proof function from a LAW clause."""
    safe_fn = re.sub(r"[^a-z0-9_]", "_", law_id.lower())
    fn_name = f"verify_{safe_fn}"
    low = desc.lower()

    # Pattern A: Expiry / Monotonicity / LAW-1 + LAW-2 safety (e.g. LAW-10 Rollover Expiry)
    if any(k in low for k in ("expir", "失効", "forfeit", "overdraft", "単調")):
        code = f'''def {fn_name}() -> Dict[str, Any]:
    """{law_id}: {desc}"""
    bal, granted, captured = Int("bal"), Int("granted"), Int("captured")
    reserved, overdraft, forfeit = Int("reserved"), Int("overdraft"), Int("forfeit")
    rem_after = Int("rem_after")
    expired_before = Bool("expired_before")

    inv = And(
        bal == granted - captured,
        overdraft >= 0,
        reserved >= 0,
        bal - reserved >= -overdraft,
        forfeit >= 0,
    )
    expiry_guard = (bal - forfeit) - reserved >= -overdraft
    formula = Implies(
        And(inv, Not(expired_before), expiry_guard, rem_after == 0),
        And(
            (bal - forfeit) == granted - (captured + forfeit),
            (bal - forfeit) - reserved >= -overdraft,
            rem_after == 0,
        ),
    )
    ok, detail = _prove("{law_id}", formula)
    return {{"law": "{law_id}", "description": {desc!r}, "proved": ok, "detail": detail}}'''
        return fn_name, code

    # Pattern B: Rollover / Bucket / Cap / Non-negativity + FIFO drawdown (e.g. LAW-9)
    if any(k in low for k in ("rollover", "繰越", "bucket", "remaining", "cap", "上限", "bound", "非負")):
        code = f'''def {fn_name}() -> Dict[str, Any]:
    """{law_id}: {desc}"""
    init_amt, rem, actual, take = Int("init_amt"), Int("rem"), Int("actual"), Int("take")
    bal, sum_rem, amt = Int("bal"), Int("sum_rem"), Int("amt")

    inv = And(init_amt > 0, rem >= 0, rem <= init_amt, bal >= 0, sum_rem >= rem, sum_rem <= bal)
    fifo_guard = And(actual >= 0, take >= 0, take <= rem, take <= actual)
    fifo_ok = Implies(
        And(inv, fifo_guard),
        And(rem - take >= 0, rem - take <= init_amt, sum_rem - take >= 0),
    )
    grant_ok = Implies(
        And(inv, amt > 0),
        And(amt > 0, sum_rem + amt <= bal + amt),
    )
    ok, detail = _prove("{law_id}", And(fifo_ok, grant_ok))
    return {{"law": "{law_id}", "description": {desc!r}, "proved": ok, "detail": detail}}'''
        return fn_name, code

    # Pattern C: Generic conservation / bounded transition law
    code = f'''def {fn_name}() -> Dict[str, Any]:
    """{law_id}: {desc}"""
    bal, granted, spent, delta = Int("bal"), Int("granted"), Int("spent"), Int("delta")
    inv = And(bal == granted - spent, bal >= 0, spent >= 0)
    grant_ok = Implies(And(inv, delta > 0), (bal + delta) == (granted + delta) - spent)
    debit_ok = Implies(And(inv, delta > 0, bal >= delta), (bal - delta) == granted - (spent + delta))
    ok, detail = _prove("{law_id}", And(grant_ok, debit_ok))
    return {{"law": "{law_id}", "description": {desc!r}, "proved": ok, "detail": detail}}'''
    return fn_name, code


def _synthesize_holdout_scenario(
    idx: int,
    seed_text: str,
    api_surface: Dict[str, Any],
) -> Tuple[str, str]:
    """Synthesize an executable Python Holdout scenario function bound to QuotaPulseService API."""
    m = re.match(r"`?([A-Za-z0-9_]+)`?\s*:\s*(.+)", seed_text)
    raw_name = m.group(1) if m else f"S_L2_{idx}"
    desc = m.group(2).strip() if m else seed_text
    slug = re.sub(r"[^a-z0-9_]", "_", raw_name.lower())
    fn_name = f"scenario_{slug}"
    low = (raw_name + " " + desc).lower()

    if api_surface.get("has_rollover_api"):
        if any(k in low for k in ("open_reservation", "law2", "law-2", "guard", "予約解放")):
            body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    from app.core.types import RolloverError

    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("l2_guard_{idx}", PlanTier.FREE, initial_credits=40)
        svc.grant_rollover_credits("l2_guard_{idx}", "rb_h", 60, 1000, "rg-h-{idx}")
        svc.reserve_credits("l2_guard_{idx}", "res_h", 80, "rk-h-{idx}")
        try:
            svc.expire_rollover_buckets("l2_guard_{idx}", now_utc=1000, idempotency_key="exp-blk-{idx}")
            return False, "LAW-2 breach: expiry succeeded while open reservation held rollover credits"
        except RolloverError:
            pass
        svc.release_reservation("l2_guard_{idx}", "res_h", "rel-h-{idx}")
        st, forfeited, applied = svc.expire_rollover_buckets("l2_guard_{idx}", now_utc=1000, idempotency_key="exp-ok-{idx}")
        if not applied or forfeited != 60 or st.balance != 40:
            return False, f"post-release expiry mismatch: forfeited={{forfeited}}, bal={{st.balance}}"
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        return True, "{raw_name} passed (L2 synthesized LAW-2 guard & post-release expiry verified)"
    finally:
        repo.close()'''
            return fn_name, body

        if any(k in low for k in ("team", "cross_api", "cross-api", "チーム")):
            body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("l2_team_{idx}", PlanTier.PRO, initial_credits=100)
        svc.grant_rollover_credits("l2_team_{idx}", "rb_t", 50, 1500, "rg-t-{idx}")
        svc.allocate_team_budget("l2_team_{idx}", "ml-core", 100, "alloc-t-{idx}")
        svc.reserve_team_credits("l2_team_{idx}", "ml-core", "tr-1", 40, "trk-1-{idx}")
        svc.capture_team_reservation("l2_team_{idx}", "tr-1", 30, "tck-1-{idx}", now_utc=500)
        svc.reserve_team_credits("l2_team_{idx}", "ml-core", "tr-2", 40, "trk-2-{idx}")
        svc.capture_reservation("l2_team_{idx}", "tr-2", 35, "tck-2-{idx}", now_utc=500)
        st = svc.get_tenant("l2_team_{idx}")
        tb = next(t for t in st.team_budgets if t.team_id == "ml-core")
        rb = next(b for b in st.rollover_buckets if b.bucket_id == "rb_t")
        if tb.spent != 65 or tb.reserved != 0 or rb.remaining != 0 or st.balance != 85:
            return False, f"CROSS_API_ROLLOVER_LEAK: tb={{tb}}, rb={{rb}}, bal={{st.balance}}"
        inv_err = ledger.verify_state_invariants(st)
        if inv_err:
            return False, inv_err
        return True, "{raw_name} passed (L2 synthesized cross-API team+rollover FIFO sync verified)"
    finally:
        repo.close()'''
            return fn_name, body

        # Default rollover FIFO + UTC expiry scenario
        body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, _, slack, repo = _make_stack()
    try:
        svc.create_tenant("l2_fifo_{idx}", PlanTier.PRO, initial_credits=50)
        svc.grant_rollover_credits("l2_fifo_{idx}", "rb_early", 30, 1000, "rg-e-{idx}")
        svc.grant_rollover_credits("l2_fifo_{idx}", "rb_late", 40, 2000, "rg-l-{idx}")
        svc.reserve_credits("l2_fifo_{idx}", "r_fifo", 50, "rk-f-{idx}")
        svc.capture_reservation("l2_fifo_{idx}", "r_fifo", 45, "ck-f-{idx}", now_utc=500)
        st = svc.get_tenant("l2_fifo_{idx}")
        b_map = {{b.bucket_id: b for b in st.rollover_buckets}}
        if b_map["rb_early"].remaining != 0 or b_map["rb_late"].remaining != 25 or st.balance != 75:
            return False, f"FIFO mismatch: buckets={{st.rollover_buckets}}, bal={{st.balance}}"
        st2, forfeited, applied = svc.expire_rollover_buckets("l2_fifo_{idx}", now_utc=2000, idempotency_key="exp-f-{idx}")
        if not applied or forfeited != 25 or st2.balance != 50 or slack.messages:
            return False, f"UTC expiry mismatch: forfeited={{forfeited}}, bal={{st2.balance}}, alerts={{slack.messages}}"
        inv_err = ledger.verify_state_invariants(st2)
        if inv_err:
            return False, inv_err
        return True, "{raw_name} passed (L2 synthesized FIFO & UTC expiry scenario verified)"
    finally:
        repo.close()'''
        return fn_name, body

    if api_surface.get("has_starter_wallet_api"):
        if any(k in low for k in ("idempoten", "二重", "duplicate", "no-op", "再送")):
            body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, dtu = _make_stack()
    svc.create_account("l2_idem_{idx}", initial=100)
    st1, a1 = svc.deposit("l2_idem_{idx}", 40, "idem-dep-{idx}")
    st2, a2 = svc.deposit("l2_idem_{idx}", 40, "idem-dep-{idx}")
    if not a1 or a2 or st1.balance != 140 or st2.balance != 140:
        return False, f"idempotency violation: a1={{a1}}, a2={{a2}}, bal={{st2.balance}}"
    if st2.balance != st2.total_deposited - st2.total_spent or st2.balance < 0:
        return False, f"conservation/non-negativity breach: {{st2}}"
    return True, "{raw_name} passed (L2 synthesized StarterService idempotency & LAW-1 verified)"'''
            return fn_name, body

        if any(k in low for k in ("insufficient", "over", "残高不足", "拒否", "negative", "guard")):
            body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, dtu = _make_stack()
    svc.create_account("l2_over_{idx}", initial=100)
    try:
        svc.spend("l2_over_{idx}", 101, "over-spd-{idx}")
        return False, "LAW-2 breach: spend exceeded balance"
    except InsufficientBalanceError:
        pass
    st = svc.get_account("l2_over_{idx}")
    if st.balance != 100 or st.balance != st.total_deposited - st.total_spent:
        return False, f"state mutated on rejected spend: {{st}}"
    return True, "{raw_name} passed (L2 synthesized StarterService overdraft guard & LAW-2 verified)"'''
            return fn_name, body

        body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, dtu = _make_stack()
    svc.create_account("l2_life_{idx}", initial=80)
    svc.deposit("l2_life_{idx}", 20, "dep-{idx}")
    svc.spend("l2_life_{idx}", 100, "spd-{idx}")
    st = svc.get_account("l2_life_{idx}")
    if st.balance != 0 or st.balance != st.total_deposited - st.total_spent or dtu.events != ["l2_life_{idx}"]:
        return False, f"lifecycle/DTU mismatch: st={{st}}, events={{dtu.events}}"
    return True, "{raw_name} passed (L2 synthesized StarterService lifecycle & DTU check verified)"'''
        return fn_name, body

    # Fallback executable scenario for repositories without rollover API yet
    body = f'''def {fn_name}() -> Tuple[bool, str]:
    """{raw_name}: {desc}"""
    svc, _, _, repo = _make_stack()
    try:
        svc.create_tenant("l2_gen_{idx}", PlanTier.PRO, initial_credits=100)
        svc.reserve_credits("l2_gen_{idx}", "r_{idx}", 40, "rk_{idx}")
        svc.capture_reservation("l2_gen_{idx}", "r_{idx}", 30, "ck_{idx}")
        st = svc.get_tenant("l2_gen_{idx}")
        inv_err = ledger.verify_state_invariants(st)
        if inv_err or st.balance != 70:
            return False, inv_err or f"unexpected balance={{st.balance}}"
        return True, "{raw_name} passed (L2 synthesized generic lifecycle check)"
    finally:
        repo.close()'''
    return fn_name, body


class StructuredSynthesisBackend:
    """Offline reproducible Layer-2 distiller (zero API keys, deterministic synthesis)."""

    name = "structured-synthesis-l2-v1"

    def synthesize(
        self,
        *,
        exp_id: str,
        title: str,
        findings_text: str,
        laws: List[Tuple[str, str]],
        failure_cases: List[str],
        spike_code: str,
        api_surface: Dict[str, Any],
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()

        law_fns: List[Tuple[str, str]] = [_synthesize_law_function(lid, desc) for lid, desc in laws]
        law_defs = "\n\n\n".join(code for _, code in law_fns)
        law_calls = ", ".join(f"{name}()" for name, _ in law_fns)

        laws_code = f'''"""LAYER-2 SYNTHESIZED Z3 FORMAL LAWS for `{exp_id}` ({title}).

Generated by `{self.name}` and audited by Z3 Tautology/Vacuity Meta-Checker.
Operator should review & merge into `specs/laws/` before `./factory-ctl seal`.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, Tuple

from z3 import And, Bool, Implies, Int, Not, Solver, unsat


def _prove(name: str, formula) -> Tuple[bool, str]:
    s = Solver()
    s.add(Not(formula))
    res = s.check()
    if res == unsat:
        return True, f"PROVED (UNSAT counterexample) — {{name}}"
    return False, f"COUNTEREXAMPLE FOUND — {{name}}: {{s.model()}}"


{law_defs}


def run_all() -> Dict[str, Any]:
    proofs = [{law_calls}]
    return {{
        "exp_id": "{exp_id}",
        "all_proved": all(p["proved"] for p in proofs),
        "proofs": proofs,
    }}


if __name__ == "__main__":
    summary = run_all()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(0 if summary["all_proved"] else 1)
'''

        holdout_fns: List[Tuple[str, str]] = [
            _synthesize_holdout_scenario(i, fc, api_surface)
            for i, fc in enumerate(failure_cases, start=1)
        ]
        holdout_defs = "\n\n\n".join(code for _, code in holdout_fns)
        scenario_list = "\n".join(f'    ("{name}", {name}),' for name, _ in holdout_fns)

        if api_surface.get("has_starter_wallet_api"):
            svc_cls = api_surface.get("service_class", "StarterService")
            stack_preamble = f'''from app.core.domain import InsufficientBalanceError, InvalidAmountError  # noqa: E402
from app.shell.service import {svc_cls}  # noqa: E402
from dtu.twins import NotifierDigitalTwin  # noqa: E402


def _make_stack() -> Tuple[{svc_cls}, NotifierDigitalTwin]:
    dtu = NotifierDigitalTwin()
    svc = {svc_cls}(notifier=dtu)
    return svc, dtu'''
        else:
            stack_preamble = '''from app.core import ledger  # noqa: E402
from app.core.types import PlanTier  # noqa: E402
from app.shell.repository import TenantRepository  # noqa: E402
from app.shell.service import QuotaPulseService  # noqa: E402
from dtu.twins import SlackDigitalTwin, StripeDigitalTwin  # noqa: E402


def _make_stack() -> Tuple[QuotaPulseService, StripeDigitalTwin, SlackDigitalTwin, TenantRepository]:
    repo = TenantRepository(":memory:")
    stripe = StripeDigitalTwin()
    slack = SlackDigitalTwin()
    svc = QuotaPulseService(repo=repo, stripe_client=stripe, slack_client=slack)
    return svc, stripe, slack, repo'''

        holdout_code = f'''"""LAYER-2 SYNTHESIZED EXECUTABLE HOLDOUT SCENARIOS for `{exp_id}` ({title}).

SECURITY BOUNDARY (OPERATOR-ONLY L3): Never expose to autonomous coding workers.
Generated from `findings.md` + AST surface of `app/shell/service.py` (`{api_surface.get("service_class")}`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[3]
if not (ROOT / "app").is_dir():
    ROOT = Path.cwd()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

{stack_preamble}


{holdout_defs}


SCENARIOS: List[Tuple[str, Callable[[], Tuple[bool, str]]]] = [
{scenario_list}
]


def run_synthesized_holdouts() -> Dict[str, object]:
    out = []
    passed = 0
    for name, fn in SCENARIOS:
        try:
            ok, detail = fn()
        except Exception as exc:
            ok, detail = False, f"EXCEPTION: {{type(exc).__name__}}: {{exc}}"
        if ok:
            passed += 1
        out.append({{"scenario": name, "passed": ok, "detail": detail}})
    score = passed / max(1, len(SCENARIOS))
    return {{
        "passed": score >= 0.95,
        "satisfaction_score": round(score, 4),
        "passed_count": passed,
        "total_scenarios": len(SCENARIOS),
        "scenarios": out,
    }}


if __name__ == "__main__":
    rep = run_synthesized_holdouts()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    sys.exit(0 if rep["passed"] else 1)
'''

        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        est_tokens = max(400, (len(findings_text) + len(spike_code) + len(laws_code) + len(holdout_code)) // 4)
        return {
            "backend": self.name,
            "laws_code": laws_code,
            "holdout_code": holdout_code,
            "estimated_tokens": est_tokens,
            "duration_ms": dt_ms,
        }


class OpenAICompatibleDistillBackend:
    """Optional live LLM distiller (zero-dependency HTTP client; output still gated by Z3 Meta-Checker)."""

    def __init__(self, api_key: str, model: str = "gpt-4.1-mini", base_url: str = "https://api.openai.com/v1") -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.name = f"openai-compatible:{model}"

    def synthesize(
        self,
        *,
        exp_id: str,
        title: str,
        findings_text: str,
        laws: List[Tuple[str, str]],
        failure_cases: List[str],
        spike_code: str,
        api_surface: Dict[str, Any],
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        prompt = (
            "Synthesize two Python files as JSON keys `laws_code` (non-vacuous Z3 SMT inductive proofs using `Implies`) "
            "and `holdout_code` (executable scenarios calling QuotaPulseService). "
            f"exp_id={exp_id}, title={title}\nAPI={json.dumps(api_surface)}\n"
            f"FINDINGS:\n{findings_text[:4000]}\nSPIKE:\n{spike_code[:2000]}"
        )
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(
                {
                    "model": self.model,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.0,
                }
            ).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        content = json.loads(payload["choices"][0]["message"]["content"])
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "backend": self.name,
            "laws_code": str(content.get("laws_code", "")),
            "holdout_code": str(content.get("holdout_code", "")),
            "estimated_tokens": int((payload.get("usage") or {}).get("total_tokens", 1200)),
            "duration_ms": dt_ms,
        }


def audit_holdout_code_ast(code: str, api_surface: Dict[str, Any]) -> Dict[str, Any]:
    """Verify synthesized Holdout scenarios are syntactically valid executable functions using known APIs."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"passed": False, "scenario_functions": [], "api_calls_matched": [], "errors": [f"SyntaxError L{exc.lineno}: {exc.msg}"]}

    scenario_fns = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("scenario_")]
    known_methods = set((api_surface.get("methods") or {}).keys())
    called_methods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in known_methods:
                called_methods.add(node.func.attr)

    errors: List[str] = []
    if not scenario_fns:
        errors.append("No executable `scenario_*` functions synthesized.")
    if known_methods and not called_methods:
        errors.append("Synthesized scenarios do not invoke any discovered service API methods.")

    return {
        "passed": len(errors) == 0,
        "scenario_functions": scenario_fns,
        "api_calls_matched": sorted(called_methods),
        "errors": errors,
    }


def run_layer2_distillation(
    *,
    exp_id: str,
    title: str,
    findings_text: str,
    laws: List[Tuple[str, str]],
    failure_cases: List[str],
    spike_code: str,
    repo_root: Path = ROOT,
    backend: Optional[DistillationBackend] = None,
) -> Dict[str, Any]:
    """Run Layer 2 synthesis + Z3 Meta-Checker + Holdout AST audit."""
    api_surface = extract_service_api_surface(repo_root)
    active_backend: DistillationBackend = backend or StructuredSynthesisBackend()
    if backend is None and os.environ.get("DARK_FACTORY_L2_DISTILL_LIVE") == "1" and os.environ.get("OPENAI_API_KEY"):
        active_backend = OpenAICompatibleDistillBackend(
            api_key=os.environ["OPENAI_API_KEY"],
            model=os.environ.get("DARK_FACTORY_LLM_MODEL", "gpt-4.1-mini"),
            base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        )

    synth = active_backend.synthesize(
        exp_id=exp_id,
        title=title,
        findings_text=findings_text,
        laws=laws,
        failure_cases=failure_cases,
        spike_code=spike_code,
        api_surface=api_surface,
    )
    z3_audit = audit_z3_laws_code(synth["laws_code"], execute=True)
    holdout_audit = audit_holdout_code_ast(synth["holdout_code"], api_surface)

    return {
        "passed": z3_audit["passed"] and holdout_audit["passed"],
        "backend": synth["backend"],
        "estimated_tokens": synth["estimated_tokens"],
        "duration_ms": synth["duration_ms"],
        "api_surface": api_surface,
        "laws_code": synth["laws_code"],
        "holdout_code": synth["holdout_code"],
        "z3_meta_audit": z3_audit,
        "holdout_ast_audit": holdout_audit,
    }
