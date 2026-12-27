# QuotaPulse Software Dark Factory PoC

X投稿（`@cu30rry_`）で議論されている **「エージェント環境全体（ADE / Git Forge / Software Factory / Harness / Plugin / MCP）のアーキテクチャと技術選定」**、形式検証（Bend 2 / Z3 SMT）、および **ヒューマンストップゲート設計** の実証トライアルプロジェクトです。

## 開発対象サンプルSaaS: QuotaPulse
B2B向け **API従量課金・マルチテナントクレジット台帳・請求管理SaaS**。
- 純粋関数型コア: `app/core/`（残高保存則・オーバードラフト上限・冪等性・請求状態機械）
- インペラティブシェル: `app/shell/`（SQLite永続化・テナント排他制御・Stripe/Slack連携）

## 6層エージェント環境構成
1. **ADE**: Antigravity + 非対話CLIランナー (`factory/runner/factory_runner.py`)
2. **Git Forge**: ローカルGit + 保護パス境界・署名付きハーネスレシート
3. **Software Factory Spec**: Open Factory Spec (OFS v0.2) 風 `factory/factory.yaml` + NLSpec (`specs/quota-pulse-spec.md`)
4. **Harness**:
   - 境界・改ざん検知 (`holdout/manifest.sha256`)
   - Architecture Fitness（`app/core/` 純粋性・行数制限）
   - Z3 SMT形式検証 (`specs/laws/credit_ledger_laws.py`, 参考Bend 2仕様 `credit_ledger_laws.bend`)
   - Hypothesis Stateful Property-Based Testing (`app/tests/test_core.py`)
   - 隔離Holdout E2Eシナリオ (`holdout/scenarios.py`) + Stripe/Slack Digital Twin Universe (`dtu/twins.py`)
5. **Plugin / Hooks**: `factory/policies/boundary-policy.json`, `factory/hooks/pre-commit-gate.sh`
6. **MCP**: 最小権限ローカルMCPサーバー (`mcp-server/factory_mcp_server.py`)

## クイックスタート

```bash
# 1. ベースラインの全5ステージハーネス実行
.venv/bin/python3 factory/runner/factory_runner.py --changed app/shell/service.py

# 2. L2リスク階層（コア変更）のストップゲート挙動確認
.venv/bin/python3 factory/runner/factory_runner.py --changed app/core/ledger.py

# 3. 7種の故障注入・改ざん・仕様曖昧性実験を一括実行
.venv/bin/python3 experiments/run_experiments.py
```

検証結果レポートは `docs/validation-report.md` および `experiments/results.json` を参照してください。

## 多言語・検証スタック比較ベンチマーク (`benchmarks/`)
Python+Z3 / TypeScript (strict+Zod+fast-check) / Rust (`#![no_std]`+Typestate) / Bend 2.0.41 の4スタック比較は `benchmarks/run_polyglot_benchmark.py` および `docs/polyglot-comparison-report.md` を参照してください。

