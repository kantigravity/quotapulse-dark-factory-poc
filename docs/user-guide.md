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
| **設置・運営者** | `doctor` / `operator-promote` / `seal`（初回のみ `init`・`new-project`・`setup-github`） |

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
リポジトリ直下の最小エージェント契約は [`AGENTS.md`](../AGENTS.md)（26 行・逆ピラミッド原則）に集約されており、横展開先にも自動同梱されます。

### 1.2 対象 SaaS に合わせたドメイン設定・証明前提・ARE 設定のカスタマイズ

非課金系 SaaS（ワークフロー・権限管理・在庫管理など）へ横展開した場合は、`factory/factory.yaml` の以下の 4 セクションを自社ドメインに合わせて調整します：

```yaml
# 1. L2 Decision Brief「人間のみが判断できる3つの問い」（機械検査可能な項目は書かない）
reviewQuestions:
  domainTitle: "人間のみが判断できる3つの問い（コード細部ではなく業務意図・顧客契約を確認）"
  domainItems:
    - "**顧客契約・業務規定との合致**: 承認フロー・権限境界の決定値は、利用規約・社内規程の期待と一致しているか？"
    - "**既存機能との業務フロー違和感**: 既存 API と併用したとき、仕様書に書き忘れた顧客体験上の違和感がないか？"
    - "**外部契約と後方互換性**: 公開 API 仕様・エラー挙動・テナント権限モデルに意図しない破壊的変化や権限拡大が含まれていないか？"

# 2. Z3 証明・Holdout が成立する環境前提（Formal Methods Theater 防止：前提変更時は再検証必須）
environmentAssumptions:
  - "単一プロセス内ロック + 単一 DB 永続化による直列化を前提とする"

# 3. Decision Brief に明示する未検証スコープ（0件パス＝完全安全の誤認を防止）
unverifiedScope:
  - "セマンティック認可・Web境界脆弱性（IDOR / CSRF / SSRF）は自動検証の射程外"

# 4. AI Reliability Engineering (ARE) Error Budget & 自動降格・昇格条件
are:
  maxWeeklyRevertRatePct: 5.0          # 週次 Revert 率の上限
  demoteOnL0Incident: true             # L0 無人マージ起因インシデント発生時は即時自動降格
  consecutiveBreachWeeksToDemote: 2    # 2 週連続バジェット超過で自動降格勧告
  cleanWeeksToPromote: 4               # 4 週連続クリーンで自律度昇格候補
```

あわせて [`specs/ubiquitous-language.md`](../specs/ubiquitous-language.md) に **ミニマル・オントロジー**（`Owner | Source | Status (active/alias/deprecated) | Valid Period`）を定義しておくと、廃止済み用語（`deprecated`）の NLSpec 混入を `./factory-ctl lint-spec` が機械的にブロックします。

### 1.3 探索からの昇格受入と L3 ハーネス先行 PR（2段階パイプライン前半）

探索レーンの `./factory-ctl graduate --deep-distill` が通ると、`.factory-runs/graduation/<exp-id>/` に 4 層成果物と SHA-256 署名付き `graduation_receipt.json` がステージングされます。
運営者は手作業コピー不要で、`./factory-ctl operator-promote` により改ざん検証・L3 統合・`factory.yaml` 登録・`seal`・5 層検証・運営者コミット／PR 作成まで一括実行できます（`app/` に未コミット変更がある場合は 2 段階パイプライン違反として自動ブロック）：

```bash
# 1. まず安全な Dry-Run で Receipt SHA-256 / NLSpec 100点 / Z3 メタ監査 / 対象ファイルを確認
./factory-ctl operator-promote --from <exp-id>

# 2. L3 資産へアトミック昇格 + factory.yaml 登録 + SHA-256 再封印 + 5層検証（失敗時は自動ロールバック）
#    ※ Stage 2 の実装ファイルができるまで Holdout 実行を待機させたい場合は --when-exists を指定
./factory-ctl operator-promote --from <exp-id> --apply
# （Stage 2 実装ファイル作成後に Holdout を自動有効化する場合）
./factory-ctl operator-promote --from <exp-id> --apply --when-exists app/core/<new_module>.py

# 3. 運営者ブランチ作成・FACTORY_ACTOR=operator コミット・L3 PR 作成まで一気通貫で行う場合
./factory-ctl operator-promote --from <exp-id> --apply --commit --open-pr
```

### 1.4 Day-2 運用・監視・障害修復

| 運用タスク | コマンド | 確認ポイント |
| :--- | :--- | :--- |
| 健全性・余力診断（9 項目） | `./factory-ctl doctor` | 封印整合 / MCP 遮断 / `app/core/` 85% 行数余力 / **プロダクト固有 Harness Tax** / 探索 TTL / **ARE Error Budget ＆ 自動降格判定**（`DEMOTE_AUTOMATION_IMMEDIATELY` / `PROMOTE_CANDIDATE`） |
| 実行 KPI & GitHub ARE 同期 | `./factory-ctl telemetry --sync-github` | GitHub マージ済み PR・`Revert` PR・`risk:L0/L1` ラベルを自動集計し、L0 起因 Revert や 2 週連続超過で自動降格発報（CI では `--fail-on-demote`） |
| 本番障害の閉ループ修復 | `./factory-ctl day2-heal --incident <json> --worker claude --apply` | プリセット（`claude` / `codex` / `gemini` / `aider`）または `--cmd` 指定可。雛形は [`factory/templates/incident.example.json`](../factory/templates/incident.example.json) |
| 複数ワーカー並列合流 | `./factory-ctl queue --manifest <json>` | `QueueTask` に `worker_preset` + `task` または `worker_cmd` を指定可。雛形は [`factory/templates/queue-manifest.example.json`](../factory/templates/queue-manifest.example.json) |
| 終了・期限切れ探索の退避 | `./factory-ctl explore prune --apply` | `killed` / `graduated` / TTL 超過バンドルを `.factory-runs/explore-archive/` へアーカイブ |

**CI サプライチェーン保護と週次自己診断**:
- `.github/workflows/` のすべての外部 Action は **40 桁フルコミット SHA でピン固定**、`requirements-harness.txt` も厳密バージョン固定されています。
- `.github/workflows/harness-self-test.yml` が週次スケジュールで全 11 スイートの回帰テストと **実 GitHub PR 履歴に対する ARE Error Budget 監査（`telemetry --sync-github --fail-on-demote`）** を自動実行し、ハーネス劣化や無人マージ品質低下を即検知します。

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

# 3. hypothesis.md に「具体例シナリオ 5 ケース」と「不正状態の型レベル排除」を整理しつつ、
#    explore/my-idea/spike/ で自由に試作（Z3・400行上限・I/O禁止は一切なし）。
#    ※ 具体例を 5 ケース書けない段階では抽象モデリングを止め、まず spike で実触します。
#    ※ explore/* ブランチ上では pre-commit も 0.0x Harness Tax の explore check を自動実行し、
#      explore/<id>/ 配下のコミットを許可しつつ app/ や holdout/ への混入だけをブロックします。
./factory-ctl explore check my-idea --smoke "python3 proto.py"
git add explore/my-idea && git commit -m "explore(my-idea): spike findings"

# 4. 実触で確定した事実を explore/my-idea/findings.md に記入
#    英語見出し（## Functional Summary 等）でも、番号付き日本語見出し
#    （## 1. 機能要件 / ## 2. 意思決定 / ## 3. 形式不変条件 / ## 4. 失敗ケース）でも受理されます。
#    不正な状態の組み合わせは bool フラグ乱立を避け、Enum や状態別 dataclass で型レベル排除する設計を記述します。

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

# Step 2: NLSpec の曖昧性ゼロ＆オントロジー整合性を確認（100/100）
#         ※ specs/ubiquitous-language.md で Status=deprecated の用語が混入すると
#           DEPRECATED_ONTOLOGY_TERM で自動ブロックされます（alias は非ブロッキング推奨）。
./factory-ctl lint-spec

# Step 3: 実装（自律ワーカーは Holdout + .env* / .aws/ / 秘密鍵を物理除外したサンドボックスで実行）
#         ※ プリセット（claude / codex / gemini / aider）を使うと AGENTS.md・NLSpec・deny-policy が自動配線されます。
./factory-ctl sandbox-run --list-workers
./factory-ctl sandbox-run --worker claude --task "specs/quota-pulse-spec.md §2.8 を実装" --dry-run-cmd
./factory-ctl sandbox-run --worker claude --task "specs/quota-pulse-spec.md §2.8 を実装" --mode auto --apply
# （生シェルコマンドを直接渡す場合）
./factory-ctl sandbox-run --cmd "<your-worker-command>" --mode auto --apply

# Step 4: ローカル最終検証（5層ハーネス + 4並列専門レビュー + 予算ガード）
#         ※ 専門レビューの WARN/nit は上位最大 5 件にキャップ（超過分は suppressed_nit_count で集計）され、
#           重大な BLOCK のみ 100% 全件表示されるためレビュー疲れを防ぎます。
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
| `app/core/**`, `specs/*-spec.md`, `factory/`, `mcp-server/`, `.github/` | **L2** | 自動マージを停止し、**文脈適応型 Decision Brief** を自動投稿 | コード 1 行ずつ読まず、**「3つの問い」と「未検証スコープ」** を確認して Approve & Merge |
| `holdout/`, `specs/laws/`, `factory/policies/`, `factory/hooks/` | **L3** | エージェント PR は **即ブロック** | 運営者 L3 PR（`operator:harness-change`）へ分離 |

L2/L3 Decision Brief の **「3つの問い」** は **機械で検査できる項目（L3↔`app/` 2段階分離・Z3 恒真/空虚化・`holdout/` 隔離・横展開整合性など）をすべてハーネス側へ昇格済み** で、変更カテゴリに応じて **本当に人間しか判断できない価値判断だけ** を自動切替します：
- **ドメインコア / NLSpec**: `factory.yaml` の `reviewQuestions`（顧客契約・法務との合致、既存機能との業務フロー違和感、外部契約・後方互換性）
- **ファクトリー基盤・ガバナンス**: 組織のリスク許容度と自律度の線引き、人的迂回を招く過剰摩擦の有無、複雑性に対する横展開・保守 ROI
- **Operator L3**: 現実リスクの代表性（法則・シナリオの妥当性）、境界変更の運用上の正当性、AI ワーカーに対する抜け道／過剰制約バランス
- **複合変更（ドメイン＋基盤）**: 顧客期待との一致、個別プロダクト都合による原則の特例化チェック、同時マージの合理的理由

さらに Decision Brief には毎回 **「🔍 4. Unverified Scope & 証明前提」** セクションが自動添付され、自動検証の射程外（IDOR/CSRF/SSRF・実外部 API 通信・負荷特性など）と Z3/Holdout が依存する `environmentAssumptions` が明示されるため、「チェック 0 件＝完全安全」という誤認を防げます。
