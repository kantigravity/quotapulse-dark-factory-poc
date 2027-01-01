# Software Dark Factory PoC（QuotaPulse 検証環境 & 再現スターター）

AI駆動開発の **6層エージェント環境アーキテクチャ（ADE / Git Forge / Software Factory / Harness / Plugin・Hooks / MCP）** を、誰でも手元および自身のGitHubリポジトリで **1コマンド構成・実動検証** できる実証プロジェクトです。

- **リポジトリ構成の分離**:
  - **ファクトリー本体（再利用可能）**: `factory/`（`factory.yaml` 設定駆動ランナー・`cli.py`・`spec_linter.py`・`project_generator.py`・境界ポリシー・Hook）、`mcp-server/`、`factory-ctl`、`.github/workflows/`
  - **サンプル検証対象SaaS（QuotaPulse）**: `app/`（純粋関数型コア＋SQLite/DTUシェル）、`specs/`（NLSpec＋ADR＋Z3形式法則）、`dtu/`（Stripe/Slack Digital Twin）、`holdout/`（隔離E2Eシナリオ＋SHA-256封印）

---

## 前提要件
- **必須**: Python 3.10+ (`python3`, `venv`), `git`
- **GitHub連携検証時（任意）**: GitHub CLI (`gh`)
- **4言語ベンチマーク再現時（任意）**: Node.js 20+ (`npm`), Rust (`cargo`), Bend 2 (`curl -fsSL https://bend-lang.com/install.sh | sh`)

---

## パスA: このリポジトリ（QuotaPulse PoC）をゼロから再現・検証する（約60秒）

```bash
git clone https://github.com/kantigravity/quotapulse-dark-factory-poc.git
cd quotapulse-dark-factory-poc

# 1. 仮想環境(.venv)・Z3/Hypothesis・git pre-commitフックを一括セットアップ＆診断
./factory-ctl init

# 2. 全検証を一括再現（Doctor + Spec Pre-Flight + 5層ハーネス + 7種故障注入実験 E1-E7）
./factory-ctl verify-all
```

---

## パスB: ファクトリー自体＋独自の検証用プロジェクトをゼロから新規構成して動かす

QuotaPulse に依存せず、**あなた自身のダークファクトリーと最小検証用SaaSプロジェクト**を別ディレクトリに生成し、ゼロから稼働・検証できます。

```bash
# 1. 再利用可能なファクトリー本体＋独自プロジェクト一式を生成
./factory-ctl new-project ../my-dark-factory --name InvoiceGuard --owner <your-github-handle>

# 2. 生成先へ移動して初期化＆5層ハーネス稼働確認
cd ../my-dark-factory
git init -b main
./factory-ctl init
./factory-ctl lint-spec
./factory-ctl run --format pretty

# 3. 動作確認: app/core/domain.py にバグ（または import os）を入れて ./factory-ctl run で即座に阻止されることを体感！
```

---

## パスC: 自分の GitHub リポジトリで CI・ブランチ保護・L0–L3 ストップゲートを再現する

```bash
# Dry-run で設定内容を確認
./factory-ctl setup-github --owner <your-github-handle> --repo <your-repo-name> --dry-run

# CODEOWNERS書き換え・5ラベル作成・mainブランチ保護を一括適用（要 gh auth login）
./factory-ctl setup-github --owner <your-github-handle> --repo <your-repo-name>
```

---

## 日常コマンド一覧 (`./factory-ctl`)

| 対象 | コマンド | 用途 |
| :--- | :--- | :--- |
| **環境構築・再現** | `./factory-ctl init` | `.venv`・依存パッケージ・pre-commitフック一括導入＋Doctor実行 |
| **環境構築・再現** | `./factory-ctl verify-all [--full]` | Doctor + Spec Pre-Flight + Blueprint/ハイブリッドレビュー + 物理隔離スモーク + 実証実験（`--full`で全39実験）を一括実行 |
| **環境構築・再現** | `./factory-ctl new-project <dir> --name <App> [--from-explore <path>]` | 独立したファクトリー＋独自検証プロジェクトを新規生成（0→1 探索バンドルからの蒸留投入に対応） |
| **探索・蒸留** | `./factory-ctl explore init\|status\|check\|kill\|prune\|prompt` | Layer 0 ゼロ・ハーネスタックス探索レーン（Exploration Bundle 生成・越境検査・撤退`kill`・TTL管理・`/in-your-own-words`/`/reframe` 雛形） |
| **探索・蒸留** | `./factory-ctl graduate --from <id-or-path> [--deep-distill]` | Factory Fit 経済判定 → 4層仕様蒸留（日本語/英語見出し対応）→ `lint-spec 100/100` → Receipt 発行（`--deep-distill` で Layer 2 Z3帰納式合成＋恒真証明メタ検証＋実行可能Holdout生成） |
| **設置運営者** | `./factory-ctl doctor` | 8項目健全性診断（MCP Holdout遮断・封印・Arch余力85%警告・Product/Engine分離Harness Tax・探索TTL衛生） |
| **設置運営者** | `./factory-ctl seal` | L3保護ファイル更新後の SHA-256 マニフェスト差分再封印 |
| **設置運営者** | `./factory-ctl setup-github --owner U --repo R` | `CODEOWNERS`・5ラベル・Actions書込権限・Level 4.5 `main`ブランチ保護の自動構築 |
| **設置運営者** | `./factory-ctl scaffold-feature <name>` | 新要件追加時の4層同期チェックリスト出力 |
| **利用者** | `./factory-ctl lint-spec` | エージェント起動前の仕様曖昧性・クロスAPI規約チェック（100点採点） |
| **利用者** | `./factory-ctl triage <paths...>` | 着手前の Risk Tier（L0–L3）＆ストップゲート事前プレビュー |
| **利用者** | `./factory-ctl blueprint --changed <paths...>` | 宣言的 Blueprint オーケストレータ（Circuit Breaker 予算統制＋5層ハーネス＋4並列専門レビュー） |
| **利用者** | `./factory-ctl review [--semantic] --changed <paths...>` | 4並列専門レビューエージェント（`--semantic` で Layer 2 意味的/LLMハイブリッドレビュー＋合意ゲートを追加） |
| **隔離・Day-2** | `./factory-ctl sandbox-run --cmd "<worker>" --mode auto\|docker\|workspace` | `holdout/` 物理除外＆`--network none` 隔離環境でワーカー実行→Patch Firewall→外側Blueprint検証 |
| **隔離・Day-2** | `./factory-ctl day2-heal --incident <json> --cmd "<worker>"` | Day-2閉ループ（雛形: `factory/templates/incident.example.json`） |
| **並列フリート** | `./factory-ctl queue --manifest <tasks.json>` | 複数隔離サンドボックス並列稼働＋投機合流セマンティック・マージキュー（雛形: `factory/templates/queue-manifest.example.json`） |
| **設置運営者** | `./factory-ctl telemetry` | Factory Run Ledger（`.factory-runs/history.jsonl`）のKPI・MTTR・隔離コスト集計表示 |
| **利用者** | `./factory-ctl run --format pretty\|brief\|json` | 5層ハーネス実行（人間向け8行サマリ / 1画面Decision Brief / JSON） |
| **利用者** | `./factory-ctl brief --changed <paths...>` | L2人間承認用の1画面 Decision Brief 生成（変更カテゴリ自動切替＋`factory.yaml` カスタマイズ対応） |

---

## ユーザーガイド・実証レポート
- **最小エージェント契約（逆ピラミッド原則・30行）**: `AGENTS.md`
- **3役割別 実践ユーザーガイド（設置運営者 / 探索レーン開発者 / 量産製造レーン開発者）**: `docs/user-guide.md`
- **3役割別 UX 監査・改善レポート（Phase 1 → Phase 2 Wave 1+2）**: `docs/ux-evaluation-and-improvements.md`
- **IDE/MCP・権限制御・Day-2・Queue 設定雛形**: `factory/templates/`（`mcp.json.example`, `agent-deny-policy.json.example`, `incident.example.json`, `queue-manifest.example.json`）
- **最終総括レポート（全実証統合・良し悪し評価・導入判断基準）**: `docs/final-dark-factory-report.md`
- **探索レーン＆Layer 2 仕様蒸留ゲート実証レポート（`EX1`–`EX11`・Trial A/B）**: `docs/exploration-lane-validation-report.md`
- **実戦フルサイクル＆摩擦ログレポート（Credit Rollover: Explore → PR #14 → PR #15）**: `docs/credit-rollover-fullcycle-report.md`
- 第三者向け再現・検証手順書: `docs/reproducibility-guide.md`
- 6層アーキテクチャ＆7種実験検証レポート: `docs/validation-report.md`
- 4言語比較レポート（Python+Z3 / TypeScript / Rust / Bend 2.0.41）: `docs/polyglot-comparison-report.md`
- 自律コーディングループ実地レポート: `docs/autonomous-loop-report.md`
- ADR（技術選定・ストップゲート・探索レーン）: `specs/adr/001-agent-environment-stack.md`, `specs/adr/002-human-stop-gates.md`, `specs/adr/003-exploration-lane-and-graduation-gate.md`
