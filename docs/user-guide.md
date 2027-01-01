# Software Dark Factory ユーザーガイド（3役割別・実践マニュアル）

本ガイドは、Software Dark Factory（Level 4.5 Governed Dark Factory + Exploration Studio）を日常運用するための実践マニュアルです。
利用者の体験は役割によって大きく異なるため、以下の **3つのペルソナ** に分けて解説します。

1. **ファクトリー基盤 設置・運営者（Platform Operator）**: 基盤構築・GitHub ガバナンス・L3 封印資産保守・Day-2 運用
2. **SaaS 開発者 — 探索レーン（Explorer: 0→1 / 1→10）**: ゼロ・ハーネスタックスでの仮説検証・試作・仕様蒸留
3. **SaaS 開発者 — 量産製造レーン（Factory Builder）**: Spec-First 実装・隔離ワーカー実行・L0/L1 自動マージ＆L2 Decision Brief 承認

---

## 0. 全体ワークフローと境界設計

```mermaid
flowchart LR
    subgraph P2["開発者（探索レーン: 0.0x Harness Tax）"]
        E1["explore init / prompt"]
        E2["explore/<id> ブランチで自由試作"]
        E3["explore check & findings.md"]
        E4["graduate --deep-distill"]
        E1 --> E2 --> E3 --> E4
    end

    subgraph P1["ファクトリー設置・運営者（Operator L3）"]
        O1["new-project / init / setup-github"]
        O2["ステージング精査・L3統合・seal"]
        O3["Operator L3 PR (先行マージ)"]
        O4["doctor / telemetry / day2-heal / prune"]
        O1 -. 基盤構築 .-> O2
        O2 --> O3
        O3 -. 常時監視 .-> O4
    end

    subgraph P3["開発者（量産製造レーン: Level 4.5）"]
        B1["triage / lint-spec (100点)"]
        B2["実装 (IDE / sandbox-run)"]
        B3["blueprint / review --semantic"]
        B4["PR -> L0/L1無人マージ or L2 brief承認"]
        B1 --> B2 --> B3 --> B4
    end

    E4 -- "Receipt + 4層ステージング" --> O2
    O3 -- "封印済みNLSpec/Z3/Holdout" --> B1
    B4 -- "本番障害 / 仕様課題" --> O4
```

### 日常で覚えるべき最小 7 コマンド

`./factory-ctl --help` には全機能が揃っていますが、日常で使うのは役割ごとに数コマンドだけです。

| ペルソナ | 日常の最小コマンド |
| :--- | :--- |
| **探索レーン開発者** | `explore init` → `explore check` → `graduate --deep-distill`（捨てる時は `explore kill` → `explore prune --apply`） |
| **量産レーン開発者** | `triage` → `lint-spec` → `blueprint`（PR 時は CI が `brief` を自動投稿） |
| **設置・運営者** | `doctor` / `seal`（初回のみ `init`・`new-project`・`setup-github`） |

---

## Chapter 1: ファクトリー基盤 設置・運営者ガイド（Platform Operator）

### 1.1 初回設置・他プロダクト横展開

```bash
# A. このリポジトリをセットアップする場合
./factory-ctl init
./factory-ctl doctor

# B. 別プロダクトへ独立ファクトリーを横展開する場合
./factory-ctl new-project ../my-saas --name "My SaaS" --owner <github-handle>
# 0->1 探索バンドルから蒸留して新規生成する場合:
./factory-ctl new-project ../my-saas --name "My SaaS" --owner <github-handle> --from-explore ../exp-new-saas

cd ../my-saas
git init -b main
./factory-ctl init
./factory-ctl verify-all
```

GitHub 上に Level 4.5 ガバナンス（L0/L1 無人マージ＋L2/L3 `CODEOWNERS` 強制＋Actions 書き込み権限）を適用します：

```bash
# まず Dry-Run で内容を確認
./factory-ctl setup-github --owner <owner> --repo <repo> --dry-run

# CODEOWNERS・5ラベル・allow_auto_merge・Actions権限・main保護を一括適用
./factory-ctl setup-github --owner <owner> --repo <repo>
```

IDE / ADE から最小権限 MCP サーバーへ接続する場合は [`factory/templates/mcp.json.example`](../factory/templates/mcp.json.example) を `.mcp.json` としてコピーし、エージェント側の危険コマンド遮断（AWS `*-admin` / `aws sso` / `.env*` / `holdout/` 遮断）には [`factory/templates/agent-deny-policy.json.example`](../factory/templates/agent-deny-policy.json.example) を導入してください。
リポジトリ直下の最小エージェント契約は [`AGENTS.md`](../AGENTS.md)（約 30 行・逆ピラミッド原則）に集約されており、横展開先にも自動同梱されます。

### 1.2 対象 SaaS に合わせたドメイン質問のカスタマイズ

非課金系 SaaS（ワークフロー・権限管理・在庫管理など）へ横展開した場合は、`factory/factory.yaml` の `reviewQuestions` を書き換えるだけで、L2 ドメイン変更時の Decision Brief「3つの問い」を自社ドメイン専用に差し替えられます：

```yaml
reviewQuestions:
  domainTitle: "人間のみが判断できる3つの問い（自社ドメイン仕様意図を確認）"
  domainItems:
    - "**状態遷移と権限境界**: 承認フロー・RBAC 権限の意図しない緩和やバイパスはないか？"
    - "**クロスAPI整合性**: 既存 API と併用されたときに状態不整合やリークを生まないか？"
    - "**不変条件との整合性**: `LAW-*` の前提緩和が含まれていないか？"
```

### 1.3 探索からの昇格受入と L3 ハーネス先行 PR（2段階パイプライン前半）

探索レーンの `./factory-ctl graduate --deep-distill` が通ると、`.factory-runs/graduation/<exp-id>/` に以下がステージングされます：
- `nlspec_patch.md` / `nlspec_candidate.md`（100/100 検証済み）
- `ubiquitous_language_patch.md`
- `laws_l2_verified.py`（Z3 恒真/空虚メタ監査通過済み）
- `holdout_scenarios_l2.py`（実行可能 Holdout シナリオ候補）
- `graduation_receipt.json`

運営者はプロダクト実装（`app/`）を一切混ぜず、L3 ハーネス資産のみを先行 PR としてマージします：

```bash
# 1. ステージング成果物をレビューし、specs/*-spec.md / specs/laws/ / holdout/scenarios.py へ統合
# 2. Spec 100/100 確認 & SHA-256 封印更新
./factory-ctl lint-spec
./factory-ctl seal

# 3. 運営者モードでコミット（通常の git commit はエージェント境界として L3 を拒否します）
FACTORY_ACTOR=operator git commit -m "ops(harness): register <feature> laws and holdout"

# 4. operator:harness-change ラベル付きで PR 作成・承認マージ
gh pr create --label "operator:harness-change" ...
```

### 1.4 Day-2 運用・監視・障害修復

| 運用タスク | コマンド | 確認ポイント |
| :--- | :--- | :--- |
| 健全性・余力診断 | `./factory-ctl doctor` | 封印整合 / MCP 遮断 / `app/core/` 85% 行数余力 / **プロダクト固有 Harness Tax** / 探索 TTL |
| 実行 KPI 確認 | `./factory-ctl telemetry` | 自律通過率・MTTR・推定トークン／コスト・Circuit Breaker 発動率 |
| 本番障害の閉ループ修復 | `./factory-ctl day2-heal --incident <json> --cmd "<worker>"` | 雛形は [`factory/templates/incident.example.json`](../factory/templates/incident.example.json) |
| 複数ワーカー並列合流 | `./factory-ctl queue --manifest <json>` | 雛形は [`factory/templates/queue-manifest.example.json`](../factory/templates/queue-manifest.example.json) |
| 終了・期限切れ探索の退避 | `./factory-ctl explore prune --apply` | `killed` / `graduated` / TTL 超過バンドルを `.factory-runs/explore-archive/` へアーカイブ |

---

## Chapter 2: SaaS 開発者ガイド — 探索レーン（Explorer: 0→1 / 1→10）

### 2.1 探索レーンを使う条件
- 仕様・エッジケース・既存 API との相互作用がまだ曖昧で、**動くプロトタイプを触りながら仕様を発見したい** とき。
- 逆に、NLSpec が 100 点で確定済みなら直接 **Chapter 3（量産製造レーン）** へ進みます。

### 2.2 探索 → 実触 → 蒸留・昇格（または撤退）

```bash
# 1. 探索専用ブランチを切ってバンドル作成（1->10 既存リポ内機能探索）
git checkout -b explore/my-idea
./factory-ctl explore init my-idea --mode feature --title "My Idea" --ttl 14

# （0->1 新規プロダクト探索はリポ外ディレクトリに作成）
./factory-ctl explore init new-saas --mode greenfield --dest ../exp-new-saas --title "New SaaS"

# 2. 思考整理・語彙発見プロンプト（任意だが有効）
./factory-ctl explore prompt in-your-own-words
./factory-ctl explore prompt reframe

# 3. explore/my-idea/spike/ で自由に試作（Z3・400行上限・I/O禁止は一切なし）
#    explore/* ブランチ上では pre-commit も 0.0x Harness Tax の explore check を自動実行し、
#    explore/<id>/ 配下のコミットを許可しつつ app/ や holdout/ への混入だけをブロックします。
./factory-ctl explore check my-idea --smoke "python3 proto.py"
git add explore/my-idea && git commit -m "explore(my-idea): spike findings"

# 4. 実触で確定した事実を explore/my-idea/findings.md に記入
#    英語見出し（## Functional Summary 等）でも、番号付き日本語見出し
#    （## 1. 機能要件 / ## 2. 意思決定 / ## 3. 形式不変条件 / ## 4. 失敗ケース）でも受理されます。

# 5. 蒸留ゲートで Factory Fit 判定＋100/100 検査＋Layer 2 合成を実行
./factory-ctl graduate --from my-idea --deep-distill
```

### 2.3 仮説が外れたとき（高速撤退）

探索の半分は捨てて正常です。YAML を手編集する必要はありません：

```bash
./factory-ctl explore kill my-idea --reason "想定ユースケースでは需要が薄いことを確認"
./factory-ctl explore prune --apply
```

---

## Chapter 3: SaaS 開発者ガイド — 量産製造レーン（Factory Builder）

### 3.1 日常開発の 4 ステップ

```bash
# Step 1: 変更予定ファイルのリスク階層を事前確認
./factory-ctl triage app/shell/service.py    # -> L1（CI 通過で完全無人自動マージ）
./factory-ctl triage app/core/rollover.py    # -> L2（人間による Decision Brief 承認が必要）

# Step 2: NLSpec の曖昧性ゼロを確認（100/100）
./factory-ctl lint-spec

# Step 3: 実装（自律ワーカーを使う場合は Holdout 物理除外サンドボックスで実行）
./factory-ctl sandbox-run --cmd "<your-worker-command>" --mode auto --apply

# Step 4: ローカル最終検証（5層ハーネス + 4並列専門レビュー + 予算ガード）
./factory-ctl blueprint --changed app/shell/service.py
# （意味的バグまで検証したい場合）
./factory-ctl review --semantic --changed app/core/rollover.py
```

ローカルで `git commit` すると、pre-commit フックが **8 行の人間向けサマリ（`--format pretty`）** で 5 層検証結果を即時表示します（機械向け JSON が必要な場合のみ `FACTORY_HOOK_FORMAT=json` を指定）。

### 3.2 PR 作成後の体験（Level 4.5 の自動出し分け）

| 変更対象 | Risk Tier | CI の動き | 人間のアクション |
| :--- | :---: | :--- | :--- |
| `docs/`, `README.md`, テストのみ | **L0** | 5層＋4専門通過 → **完全無人 Squash マージ** | **操作不要** |
| `app/shell/**`（非コア実装） | **L1** | 5層＋4専門通過 → **完全無人 Squash マージ** | **操作不要**（非同期サマリ確認のみ） |
| `app/core/**`, `specs/*-spec.md`, `factory/`, `mcp-server/`, `.github/` | **L2** | 自動マージを停止し、**文脈適応型 Decision Brief** を自動投稿 | コード 1 行ずつ読まず、**「3つの問い」だけ** を確認して Approve & Merge |
| `holdout/`, `specs/laws/`, `factory/policies/`, `factory/hooks/` | **L3** | エージェント PR は **即ブロック** | 運営者 L3 PR（`operator:harness-change`）へ分離 |

L2/L3 Decision Brief の「3つの問い」は **機械で検査できる項目（L3↔`app/` 2段階分離・Z3 恒真/空虚化・`holdout/` 隔離・横展開整合性など）をすべてハーネス側へ昇格済み** で、変更カテゴリに応じて **本当に人間しか判断できない価値判断だけ** を自動切替します：
- **ドメインコア / NLSpec**: `factory.yaml` の `reviewQuestions`（顧客契約・法務との合致、既存機能との業務フロー違和感、外部契約・後方互換性）
- **ファクトリー基盤・ガバナンス**: 組織のリスク許容度と自律度の線引き、人的迂回を招く過剰摩擦の有無、複雑性に対する横展開・保守 ROI
- **Operator L3**: 現実リスクの代表性（法則・シナリオの妥当性）、境界変更の運用上の正当性、AI ワーカーに対する抜け道／過剰制約バランス
- **複合変更（ドメイン＋基盤）**: 顧客期待との一致、個別プロダクト都合による原則の特例化チェック、同時マージの合理的理由
