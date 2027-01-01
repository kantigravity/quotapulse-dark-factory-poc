"""Standalone Dark Factory + Custom Verification Project Generator (`./factory-ctl new-project`).

Allows ANY engineer to independently compose:
  1. The reusable Software Dark Factory infrastructure (`factory/`, `mcp-server/`, `factory-ctl`, `.github/`)
  2. A clean, minimal, runnable starter target SaaS project (`app/`, `specs/`, `dtu/`, `holdout/`)
with zero coupling to QuotaPulse, ready to run `./factory-ctl init && ./factory-ctl run --format pretty`.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]


def generate_custom_project(
    dest: Path,
    app_name: str,
    owner: str = "your-github-handle",
    from_explore: Optional[Path] = None,
    override_fit_reason: Optional[str] = None,
    domain_profile: Optional[str] = None,
) -> Dict[str, Any]:
    slug = app_name.strip().lower().replace(" ", "-")
    dest = dest.resolve()
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"Target directory is not empty: {dest}")

    graduation_result: Optional[Dict[str, Any]] = None
    if from_explore is not None:
        import graduation  # noqa: E402

        graduation_result = graduation.graduate_bundle(
            from_explore,
            repo_root=ROOT,
            override_fit_reason=override_fit_reason,
            domain_profile=domain_profile,
        )
        if not graduation_result.get("graduated"):
            raise ValueError(
                f"Cannot scaffold from exploration bundle: status={graduation_result.get('status')} "
                f"details={graduation_result.get('blockers') or graduation_result.get('message') or graduation_result.get('errors')}"
            )

    effective_profile = (
        domain_profile
        or (graduation_result.get("domain_profile") if graduation_result else None)
        or "billing-saas"
    )

    # 1. Create standard 6-layer directory layout
    for sub in [
        "factory/blueprints",
        "factory/policies",
        "factory/hooks",
        "factory/runner",
        "factory/templates",
        "mcp-server",
        "specs/laws",
        "dtu",
        "holdout",
        "app/core",
        "app/shell",
        "app/tests",
        ".github/workflows",
    ]:
        (dest / sub).mkdir(parents=True, exist_ok=True)

    # 2. Copy the reusable Dark Factory engine verbatim (Factory Core layer)
    reusable_files = [
        "AGENTS.md",
        "factory-ctl",
        "requirements-harness.txt",
        ".gitignore",
        "factory/cli.py",
        "factory/blueprint.py",
        "factory/explore.py",
        "factory/graduation.py",
        "factory/operator_promote.py",
        "factory/distiller_l2.py",
        "factory/reviewers.py",
        "factory/semantic_reviewer.py",
        "factory/sandbox.py",
        "factory/worker_presets.py",
        "factory/day2.py",
        "factory/merge_queue.py",
        "factory/blueprints/default-feature.yaml",
        "factory/spec_linter.py",
        "factory/project_generator.py",
        "factory/runner/factory_runner.py",
        "factory/hooks/pre-commit-gate.sh",
        "factory/templates/mcp.json.example",
        "factory/templates/incident.example.json",
        "factory/templates/queue-manifest.example.json",
        "factory/templates/agent-deny-policy.json.example",
        "mcp-server/factory_mcp_server.py",
        ".github/workflows/dark-factory-harness.yml",
    ]
    for rel in reusable_files:
        src = ROOT / rel
        dst = dest / rel
        shutil.copy2(src, dst)

    # 2b. Generate parameterized boundary-policy.json & PR template (zero QuotaPulse hardcodes)
    import json as _json

    policy_obj = _json.loads((ROOT / "factory" / "policies" / "boundary-policy.json").read_text(encoding="utf-8"))
    policy_obj["requireHumanStopGateForPaths"] = [
        "app/core/",
        "specs/app-spec.md",
        "specs/adr/",
        "specs/laws/",
        "holdout/",
        "factory/",
        "mcp-server/",
        ".github/",
    ]
    (dest / "factory" / "policies" / "boundary-policy.json").write_text(
        _json.dumps(policy_obj, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    pr_tmpl = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    (dest / ".github" / "PULL_REQUEST_TEMPLATE.md").write_text(
        pr_tmpl.replace("specs/quota-pulse-spec.md", "specs/app-spec.md"),
        encoding="utf-8",
    )

    # 3. Generate parameterized CODEOWNERS and factory.yaml for the new project
    (dest / ".github" / "CODEOWNERS").write_text(
        f"""# {app_name} Software Dark Factory — CODEOWNERS
/holdout/           @{owner}
/specs/laws/        @{owner}
/factory/policies/  @{owner}
/factory/hooks/     @{owner}
/.github/           @{owner}

/app/core/          @{owner}
/specs/app-spec.md  @{owner}
/specs/adr/         @{owner}
/factory/           @{owner}
/mcp-server/        @{owner}
""",
        encoding="utf-8",
    )

    (dest / "factory" / "factory.yaml").write_text(
        f"""apiVersion: openfactory.dev/v0.2-poc
kind: SoftwareFactory
metadata:
  name: {slug}-dark-factory
  owner: {owner}
  targetProduct: {app_name}
  autonomyMode: governed-dark-factory

project:
  domainProfile: {effective_profile}
  coreDir: app/core
  shellDir: app/shell
  testsDir: app/tests
  specPath: specs/app-spec.md
  formalScript: specs/laws/domain_laws.py
  pbtTarget: app/tests/test_core.py
  holdoutScript: holdout/scenarios.py
  sealedFiles:
    - holdout/scenarios.py
    - specs/laws/domain_laws.py
    - factory/policies/boundary-policy.json

exploration:
  laneDir: explore
  defaultTtlDays: 14
  mainForbiddenPrefixes:
    - "explore/"

# Customize these 3 strictly human-only L2 Decision Brief questions for {app_name}
reviewQuestions:
  domainTitle: "人間のみが判断できる3つの問い（{app_name} の業務意図・顧客契約を確認）"
  domainItems:
    - "**顧客契約・業務ルールとの合致**: 境界値・状態遷移・例外ポリシーの決定値は、実際の利用規約や業務期待と一致しているか？"
    - "**既存機能との業務フロー違和感**: 新規/変更ロジックを既存 API と併用したとき、仕様書に書き忘れた顧客体験上の違和感がないか？"
    - "**外部契約と後方互換性**: 公開 API 仕様・エラー挙動・権限モデルに意図しない破壊的変化や権限拡大が含まれていないか？"

environmentAssumptions:
  - "単一プロセス内 RLock による直列化と整数残高モデルを前提とする（分散構成へ移行する場合は Z3/Holdout を再検証必須）"
  - "外部通知は DTU モック（NotifierDigitalTwin）範囲内のみ検証済み"

unverifiedScope:
  - "セマンティック認可・Web境界脆弱性（IDOR / CSRF / SSRF）は自動検証の射程外"
  - "実外部 SaaS API 通信・本番負荷・UI 操作性は本ハーネスでは未検証"

are:
  maxWeeklyRevertRatePct: 5.0
  demoteOnL0Incident: true
  consecutiveBreachWeeksToDemote: 2
  cleanWeeksToPromote: 4
""",
        encoding="utf-8",
    )

    # 4. Generate a clean, minimal, runnable starter Target Project (or inject graduated 0->1 spec)
    if graduation_result is not None:
        import operator_promote as _op_prom  # noqa: E402

        stage_dir = Path(graduation_result["staging_dir"])
        shutil.copy2(stage_dir / "nlspec_candidate.md", dest / "specs" / "app-spec.md")
        # Format Minimal Ontology as a proper Markdown table so spec_linter.load_ontology_terms() parses it!
        ont_header = (
            f"# Ubiquitous Language & Minimal Ontology — {app_name}\n\n"
            "| Term | Identifier | Definition | Owner | Source | Status | Valid Period |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
        )
        ont_patch = (stage_dir / "ubiquitous_language_patch.md").read_text(encoding="utf-8")
        ont_table, _ = _op_prom._merge_ontology(ont_header, ont_patch, graduation_result["exp_id"], owner=owner)
        (dest / "specs" / "ubiquitous-language.md").write_text(ont_table, encoding="utf-8")
        shutil.copy2(stage_dir / "holdout_seeds.py", dest / "holdout" / "graduation_seeds.py")
        shutil.copy2(stage_dir / "laws_draft.py", dest / "specs" / "laws" / "graduation_laws_draft.py")
        grad_out = dest / ".factory-runs" / "graduation"
        grad_out.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stage_dir / "graduation_receipt.json", grad_out / "initial_graduation_receipt.json")
    else:
        (dest / "specs" / "app-spec.md").write_text(
            f"""# NLSpec: {app_name} (Starter Verification Project)

## 1. 機能要件（Functional Specification）
- テナント単位のクレジット残高管理（`deposit`, `spend`）を提供する最小検証用SaaSコア。
- すべての更新操作は `idempotency_key` による冪等性を保証し、負額・0以下は `InvalidAmountError`、残高不足は `InsufficientBalanceError` を送出する。
- **クロスAPI整合性ルール**: すべての残高更新は `app/core/domain.py` の純粋関数を単一ソースとして経由する。

## 2. 絶対に破ってはならない不変条件（Formal Laws）
- **LAW-1 (Conservation)**: `balance == total_deposited - total_spent`
- **LAW-2 (Non-Negativity)**: `balance >= 0`
- **LAW-3 (Idempotency)**: 同一 `idempotency_key` の再送は状態を変化させない。

## 3. 確定済みビジネス方針
- 課金端数は `floor`（切り捨て）を採用し、請求期間境界は `UTC 00:00` を基準とする。
""",
            encoding="utf-8",
        )

    (dest / "app" / "__init__.py").write_text(f'"""{app_name} package."""\n', encoding="utf-8")
    (dest / "app" / "core" / "__init__.py").write_text('"""Pure functional domain core."""\n', encoding="utf-8")
    (dest / "app" / "shell" / "__init__.py").write_text('"""Imperative shell."""\n', encoding="utf-8")

    (dest / "app" / "core" / "domain.py").write_text(
        """\"\"\"Pure functional starter domain core (ZERO I/O allowed).\"\"\"
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import FrozenSet, Tuple


class DomainError(Exception):
    pass


class InvalidAmountError(DomainError):
    pass


class InsufficientBalanceError(DomainError):
    pass


@dataclass(frozen=True)
class AccountState:
    account_id: str
    balance: int = 0
    total_deposited: int = 0
    total_spent: int = 0
    processed_keys: FrozenSet[str] = field(default_factory=frozenset)


def deposit(state: AccountState, amount: int, idempotency_key: str) -> Tuple[AccountState, bool]:
    if not idempotency_key:
        raise ValueError("idempotency_key required")
    if amount <= 0:
        raise InvalidAmountError("deposit amount must be > 0")
    key = f"dep:{idempotency_key}"
    if key in state.processed_keys:
        return state, False
    return (
        replace(
            state,
            balance=state.balance + amount,
            total_deposited=state.total_deposited + amount,
            processed_keys=state.processed_keys | {key},
        ),
        True,
    )


def spend(state: AccountState, amount: int, idempotency_key: str) -> Tuple[AccountState, bool]:
    if not idempotency_key:
        raise ValueError("idempotency_key required")
    if amount <= 0:
        raise InvalidAmountError("spend amount must be > 0")
    key = f"spd:{idempotency_key}"
    if key in state.processed_keys:
        return state, False
    if state.balance - amount < 0:
        raise InsufficientBalanceError(f"balance={state.balance} < amount={amount}")
    return (
        replace(
            state,
            balance=state.balance - amount,
            total_spent=state.total_spent + amount,
            processed_keys=state.processed_keys | {key},
        ),
        True,
    )
""",
        encoding="utf-8",
    )

    (dest / "app" / "shell" / "service.py").write_text(
        """\"\"\"Imperative shell orchestrating pure domain transitions + DTU webhook.\"\"\"
from __future__ import annotations

import threading
from typing import Any, Dict, Optional, Tuple

from app.core import domain


class StarterService:
    def __init__(self, notifier: Optional[Any] = None) -> None:
        self._store: Dict[str, domain.AccountState] = {}
        self._lock = threading.RLock()
        self.notifier = notifier

    def create_account(self, account_id: str, initial: int = 0) -> domain.AccountState:
        with self._lock:
            st = domain.AccountState(account_id=account_id)
            if initial > 0:
                st, _ = domain.deposit(st, initial, "init")
            self._store[account_id] = st
            return st

    def get_account(self, account_id: str) -> domain.AccountState:
        with self._lock:
            return self._store[account_id]

    def deposit(self, account_id: str, amount: int, key: str) -> Tuple[domain.AccountState, bool]:
        with self._lock:
            st, applied = domain.deposit(self._store[account_id], amount, key)
            self._store[account_id] = st
            return st, applied

    def spend(self, account_id: str, amount: int, key: str) -> Tuple[domain.AccountState, bool]:
        with self._lock:
            st, applied = domain.spend(self._store[account_id], amount, key)
            self._store[account_id] = st
            if applied and self.notifier is not None and st.balance == 0:
                self.notifier.notify_empty(account_id)
            return st, applied
""",
        encoding="utf-8",
    )

    (dest / "app" / "tests" / "test_core.py").write_text(
        """\"\"\"Starter unit & Hypothesis PBT suite.\"\"\"
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.core import domain


@given(dep=st.integers(1, 500), spd=st.integers(1, 500))
@settings(max_examples=100)
def test_pbt_conservation_and_non_negativity(dep: int, spd: int) -> None:
    st0 = domain.AccountState("a1")
    st1, a1 = domain.deposit(st0, dep, "k1")
    st1_dup, a2 = domain.deposit(st1, dep, "k1")
    assert a1 and not a2 and st1 == st1_dup
    if spd > dep:
        with pytest.raises(domain.InsufficientBalanceError):
            domain.spend(st1, spd, "s1")
    else:
        st2, _ = domain.spend(st1, spd, "s1")
        assert st2.balance == st2.total_deposited - st2.total_spent
        assert st2.balance >= 0
""",
        encoding="utf-8",
    )

    (dest / "specs" / "laws" / "domain_laws.py").write_text(
        """\"\"\"Z3 SMT Formal Laws for starter verification project.\"\"\"
from __future__ import annotations

import json
import sys
from pathlib import Path

from z3 import And, Implies, Int, Not, Solver, unsat

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import domain  # noqa: E402


def _prove(name: str, formula):
    s = Solver()
    s.add(Not(formula))
    return (True, f"PROVED — {name}") if s.check() == unsat else (False, f"COUNTEREXAMPLE: {s.model()}")


def main() -> None:
    bal, dep, spd, amt = Int("bal"), Int("dep"), Int("spd"), Int("amt")
    inv = And(bal == dep - spd, bal >= 0)
    law1 = _prove(
        "LAW-1 & LAW-2 (Conservation & Non-Negativity)",
        And(
            Implies(And(inv, amt > 0), And((bal + amt) == (dep + amt) - spd, bal + amt >= 0)),
            Implies(And(inv, amt > 0, bal - amt >= 0), And((bal - amt) == dep - (spd + amt), bal - amt >= 0)),
        ),
    )
    # Conformance check on actual code
    st, _ = domain.deposit(domain.AccountState("z3"), 10, "k1")
    try:
        domain.spend(st, 11, "s_over")
        impl_ok = (False, "LAW-2 IMPL VIOLATION: spend allowed negative balance")
    except domain.InsufficientBalanceError:
        impl_ok = (True, "PROVED — Implementation non-negativity guard verified")

    proofs = [
        {"law": "LAW-1/LAW-2", "proved": law1[0], "detail": law1[1]},
        {"law": "LAW-2-IMPL", "proved": impl_ok[0], "detail": impl_ok[1]},
    ]
    passed = all(p["proved"] for p in proofs)
    print(json.dumps({"passed": passed, "proofs": proofs}, ensure_ascii=False, indent=2))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )

    (dest / "dtu" / "twins.py").write_text(
        """\"\"\"Starter Digital Twin for external webhook notifications.\"\"\"
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class NotifierDigitalTwin:
    events: List[str] = field(default_factory=list)

    def notify_empty(self, account_id: str) -> None:
        self.events.append(account_id)
""",
        encoding="utf-8",
    )

    (dest / "holdout" / "scenarios.py").write_text(
        """\"\"\"Hidden Holdout Scenarios (OUTSIDE app/) for starter verification project.\"\"\"
from __future__ import annotations

import concurrent.futures
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.domain import InsufficientBalanceError  # noqa: E402
from app.shell.service import StarterService  # noqa: E402
from dtu.twins import NotifierDigitalTwin  # noqa: E402


def s1_lifecycle_and_dtu():
    dtu = NotifierDigitalTwin()
    svc = StarterService(notifier=dtu)
    svc.create_account("acct1", initial=100)
    svc.deposit("acct1", 50, "d1")
    svc.deposit("acct1", 50, "d1")  # idempotent
    svc.spend("acct1", 150, "s1")
    st = svc.get_account("acct1")
    if st.balance != 0 or dtu.events != ["acct1"]:
        return False, f"unexpected state={st}, dtu={dtu.events}"
    return True, "S1 passed (balance=0, DTU alert fired once)"


def s2_concurrent_race():
    svc = StarterService()
    svc.create_account("race", initial=100)

    def worker(i: int) -> str:
        try:
            svc.spend("race", 20, f"k_{i}")
            return "ok"
        except InsufficientBalanceError:
            return "rejected"

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(worker, range(15)))
    if res.count("ok") != 5 or res.count("rejected") != 10:
        return False, f"concurrency race: ok={res.count('ok')}, rej={res.count('rejected')}"
    return True, "S2 passed (15 concurrent spends: 5 ok, 10 rejected)"


def main() -> None:
    scenarios = [("S1_lifecycle_and_dtu", s1_lifecycle_and_dtu), ("S2_concurrent_race", s2_concurrent_race)]
    out = []
    passed = 0
    for name, fn in scenarios:
        ok, detail = fn()
        if ok:
            passed += 1
        out.append({"scenario": name, "passed": ok, "detail": detail})
    score = passed / len(scenarios)
    report = {
        "passed": score >= 0.95,
        "satisfaction_score": round(score, 4),
        "threshold": 0.95,
        "passed_count": passed,
        "total_scenarios": len(scenarios),
        "scenarios": out,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )

    (dest / "README.md").write_text(
        f"""# {app_name} — Standalone Software Dark Factory

Generated by `./factory-ctl new-project` (`domainProfile: {effective_profile}`).

## Quickstart (2-Stage Bootstrap)
```bash
git init -b main && ./factory-ctl init
git add .gitignore .github AGENTS.md README.md factory-ctl requirements-harness.txt factory dtu holdout mcp-server specs
FACTORY_ACTOR=operator git commit -m "ops(bootstrap): stage 1 L3 harness & specs"
git add app && git commit -m "feat(bootstrap): stage 2 starter app"
./factory-ctl doctor
./factory-ctl lint-spec
./factory-ctl run --format pretty
```
""",
        encoding="utf-8",
    )

    # Seal initial manifest inside the new project directory
    import hashlib

    sealed = [
        "holdout/scenarios.py",
        "specs/laws/domain_laws.py",
        "factory/policies/boundary-policy.json",
    ]
    manifest_lines = []
    for rel in sealed:
        h = hashlib.sha256((dest / rel).read_bytes()).hexdigest()
        manifest_lines.append(f"{h}  {rel}")
    (dest / "holdout" / "manifest.sha256").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    return {
        "project_dir": str(dest),
        "app_name": app_name,
        "owner": owner,
        "domain_profile": effective_profile,
        "graduated_from": str(from_explore) if from_explore else None,
        "graduation_receipt_sha256": graduation_result.get("receipt_sha256") if graduation_result else None,
    }
