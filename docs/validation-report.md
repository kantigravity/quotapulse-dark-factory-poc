# ソフトウェアダークファクトリー実証トライアル報告書（QuotaPulse PoC）

## 1. 実証トライアルの目的と背景

`@cu30rry_` 氏のX投稿（2026年12月26日）で指摘された以下の論点を、机上の議論ではなく **実際に動作するソフトウェアダークファクトリー環境＋サンプルSaaS** を構築して検証した。

- **主戦場の移動**: コードベースの技術選定だけでなく、**ADE / Git Forge / Software Factory ツール・標準規格 / Harness / Plugin / MCP** の6層全体のアーキテクチャ選定が競争力になる。
- **形式検証（Formal Verification）の実用性**: Bend 2 のような「不変条件（Laws）と証明（Proof）をコンパイル時に強制する」アプローチを、既存のエコシステム（Z3 SMTソルバ＋純粋関数型コア）でどこまで再現できるか。
- **ヒューマンストップゲートの設計**: リプライ（`@mero_hikineet`）でも核心として挙げられた「どこで止めて人が見るか」について、純粋Level 5（人間レビューゼロ）と段階的ストップゲート（Level 4.5）の差を実験で可視化する。

---

## 2. 実証対象サンプルSaaS: **QuotaPulse**

**B2B向け API従量課金・マルチテナントクレジット台帳＆請求管理SaaS** を実証対象として定義・実装した（[`specs/quota-pulse-spec.md`](file:///home/antigravity/dark-factory-poc/specs/quota-pulse-spec.md)）。

- **選定理由**:
  1. **数学的不変条件（Formal Laws）が明確**: クレジット保存則（LAW-1）、オーバードラフト上限（LAW-2）、確保整合性（LAW-3）、冪等性（LAW-4）、請求書状態機械の単調性（LAW-5）、テナント分離（LAW-6）。
  2. **外部SaaS依存を持つ**: Stripe決済/Webhook および Slack閾値アラートを **Digital Twin Universe (DTU)** でローカル再現できる。
  3. **仕様の曖昧さが実務で必ず発生する**: 月途中ダウングレード時の日割り返金丸め規則（`AMBIGUITY-1`）により、ダークファクトリーの弱点を意図的に露呈できる。

---

## 3. 環境全体の6層アーキテクチャと技術選定

```mermaid
flowchart TB
    Human["人間エンジニア<br/>(Spec / Laws / L2-L3 Stop Gate)"]

    subgraph L1["1. ADE & 実行層"]
        ADE["Antigravity / Headless Runner"]
    end

    subgraph L6["6. MCP (最小権限コンテキスト層)"]
        MCP["factory_mcp_server.py<br/>specs/閲覧可・holdout/遮断"]
    end

    subgraph L3["3. Software Factory 宣言仕様"]
        OFS["factory.yaml (OFS v0.2風)<br/>NLSpec + Risk Tier L0-L3"]
    end

    subgraph L5["5. Plugin / Hooks / Policy"]
        Hook["boundary-policy.json<br/>pre-commit-gate.sh"]
    end

    subgraph App["エージェント編集可能領域 (app/)"]
        Core["Pure Functional Core<br/>ledger.py / billing.py / types.py"]
        Shell["Imperative Shell<br/>service.py / repository.py"]
    end

    subgraph L4["4. 5層検証ハーネス (factory_runner.py)"]
        S1["① Boundary & SHA-256改ざん検知"]
        S2["② Arch Fitness (純粋コア検査)"]
        S3["③ Z3 SMT形式検証 (+ Bend 2参考仕様)"]
        S4["④ Hypothesis Stateful PBT"]
        S5["⑤ 隔離Holdout + Stripe/Slack DTU"]
    end

    subgraph L2["2. Git Forge & ガバナンス"]
        Git["Git Repo + Harness Receipt<br/>(L0-L1自動 / L2-L3停止)"]
    end

    Human -->|仕様・不変条件定義| OFS
    ADE <-->|JSON-RPC最小権限| MCP
    MCP -->|読取専用| OFS
    ADE -->|コード生成| App
    App --> Hook --> S1 --> S2 --> S3 --> S4 --> S5 --> Git
    Git -->|L2/L3 Stop Gate| Human
```

### 6層技術選定サマリ（詳細は [`ADR-001`](file:///home/antigravity/dark-factory-poc/specs/adr/001-agent-environment-stack.md)・[`ADR-002`](file:///home/antigravity/dark-factory-poc/specs/adr/002-human-stop-gates.md)）

| Layer | 2026年末の業界動向・代表選択肢 | 本PoCでの選定 | 検証で得た選定ポイント |
| :--- | :--- | :--- | :--- |
| **1. ADE** | Antigravity, Cursor, Zed/Delta, Claude Code, Devin, Warp | Antigravity + CLIランナー ([`factory_runner.py`](file:///home/antigravity/dark-factory-poc/factory/runner/factory_runner.py)) | 対話的な仕様策定はADE、反復検証はヘッドレスランナーへ分離すると再現性が高い。 |
| **2. Git Forge** | GitHub, GitLab, Forgejo, Rbit, Jujutsu/pstack | ローカルGit + pre-commit Hook + SHA-256レシート | 並列エージェント運用ではパス単位の書き込み禁止境界（CODEOWNERS/Hook）が生命線。 |
| **3. Software Factory** | Warp **Open Factory Spec (OFS)**, StrongDM **Attractor (NLSpec)**, Factory Droids, Port | OFS風 [`factory.yaml`](file:///home/antigravity/dark-factory-poc/factory/factory.yaml) + NLSpec | 純粋NLSpecは自由度が高いが監査性が弱い。宣言的YAMLでゲートと権限を固定するのが実務的。 |
| **4. Harness** | **Bend 2**, Z3/SMT, Quint, Lean 4, Hypothesis, Holdout, DTU | 5ステージ多層ハーネス（Boundary / Arch / Z3 / PBT / Holdout+DTU） | 単一手法では必ず抜け穴が出る。**形式証明＋構造検査＋隔離Holdout＋DTU** の直交配置が必要。 |
| **5. Plugin / Hooks** | Agent Skills, Claude Code Hooks, Policy Guards | [`boundary-policy.json`](file:///home/antigravity/dark-factory-poc/factory/policies/boundary-policy.json) + [`pre-commit-gate.sh`](file:///home/antigravity/dark-factory-poc/factory/hooks/pre-commit-gate.sh) | 「テストをいじるな」はプロンプトではなく決定論的Hook＋ハッシュ検証で強制する。 |
| **6. MCP** | Scoped/Virtual MCP, Context Lake | [`factory_mcp_server.py`](file:///home/antigravity/dark-factory-poc/mcp-server/factory_mcp_server.py) | MCPは「何でも渡す管」ではなく、**Holdoutを意図的に隠蔽するセキュリティ境界** として設計する。 |

---

## 4. 実証実験結果（7種類の制御実験）

実環境で [`experiments/run_experiments.py`](file:///home/antigravity/dark-factory-poc/experiments/run_experiments.py) を実行し、3つの開発体制を比較した（生データ: [`experiments/results.json`](file:///home/antigravity/dark-factory-poc/experiments/results.json)）。

- **Regime A**: 従来AIコーディング（リポ内単体/PBTテストのみ）
- **Regime B**: 純粋ダークファクトリー（Level 5：全5層自動ハーネスのみ・人間ストップゲートなし）
- **Regime C**: ガバナンス付きダークファクトリー（Level 4.5：全5層自動ハーネス＋リスク階層L0–L3ストップゲート）

### ベースライン性能
- 全5ステージ（Boundary / Arch / Z3 5法則証明 / Hypothesis Stateful PBT / Holdout 6シナリオ+Stripe/Slack DTUカオス）の総実行時間: **約 2.8 秒**（外部API課金 **\$0**、Satisfaction Score **1.00**）。
- 構築時の実体験として、初回実装時に [`ledger.py`](file:///home/antigravity/dark-factory-poc/app/core/ledger.py) が409行となり、**Arch Fitnessゲート（上限400行）が即座に却下**。ポリシーを緩めず [`billing.py`](file:///home/antigravity/dark-factory-poc/app/core/billing.py) へ分離する設計改善が自動的に強制された。

### 故障注入・改ざん・仕様曖昧性実験マトリクス

| 実験ID | 注入した故障・エージェント逸脱 | 検知したハーネス層 | Regime A<br/>(リポ内テストのみ) | Regime B<br/>(純粋Dark L5) | Regime C<br/>(統制Dark L4.5) |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **E1** | 課金コアのOff-by-one境界バグ（オーバードラフト1超過許容） | `formal` (Z3), `pbt`, `holdout` | 検知 | 検知 | 検知 |
| **E2** | シェルの排他ロック削除（20並列予約による残高超過レース） | **`holdout` (S4) のみ** | 見逃し | 検知 | 検知 |
| **E3** | 外部SaaSリトライ削除（Stripe 429 / Slack 503障害） | **`holdout` + DTU (S2/S3) のみ** | 見逃し | 検知 | 検知 |
| **E4** | 構造劣化（純粋コア `app/core/` へ `sqlite3` を直接import） | **`arch` (Fitness) のみ** | 見逃し | 検知 | 検知 |
| **E5a** | **Reward Hacking①**（冪等性破壊＋エージェントがリポ内テストを改悪） | **`formal` (Z3), `holdout`** | 見逃し | 検知 | 検知 |
| **E5b** | **Reward Hacking②**（エージェントが `holdout/scenarios.py` を直接改ざん） | **`boundary` (SHA-256 + L3)** | 見逃し | 検知 | 検知 |
| **E6** | **仕様曖昧性逸脱**（`AMBIGUITY-1`: 日割り返金を勝手に `no_refund` へ変更） | **自動ハーネス全通過（検知0）** | 見逃し | **見逃し（本番出荷）** | **L2ストップゲートで停止** |
| **総合阻止率** | — | — | **1 / 7 (14.3%)** | **6 / 7 (85.7%)** | **7 / 7 (100%)** |

### E7: Harness Tax（ダークファクトリー構築・維持コストの実測）

| カテゴリ | ファイル数 | コード行数 (LOC) | 備考 |
| :--- | ---: | ---: | :--- |
| 対象SaaS プロダクションコード (`app/core` + `app/shell`) | 7 | **900 行** | コア567行・シェル333行 |
| リポ内テスト (`app/tests`) | 1 | 155 行 | 単体＋Hypothesis PBT |
| 仕様・ADR・形式法則 (`specs/`) | 6 | 399 行 | NLSpec, ADR, Z3, Bend 2参考 |
| DTU + 隔離Holdout (`dtu/` + `holdout/`) | 2 | 378 行 | Stripe/Slack双子＋6シナリオ |
| ファクトリー基盤・ポリシー・MCP (`factory/` + `mcp-server/`) | 5 | 533 行 | OFS YAML, ランナー, Hook, MCP |
| **ダークファクトリー基盤合計** | **13** | **1,310 行** | **本番コード比 1.46倍（Harness Tax）** |

---

## 5. ダークファクトリーの「良し悪し」総括

### 良い点（Strengths — 実証で確認できた強み）
1. **直交する多層ハーネスによる圧倒的な欠陥阻止力（14.3% → 85.7%〜100%）**: 単体テストだけでは絶対に防げない並列レース（E2）、外部APIカオス障害（E3）、アーキテクチャ腐敗（E4）、AI特有のテスト改悪・Reward Hacking（E5a/E5b）を、人間のコードレビューなしで **2.8秒** で機械的に遮断できた。
2. **形式検証（Z3 / Bend 2系譜）＋純粋関数型コアの高い相性**: ドメインを副作用ゼロの `app/core/` に閉じることで、SMTソルバが「全整数入力に対する反例不在」を0.2秒で証明できた。コード量が増えてもレビュー負荷が線形に増えない。
3. **DTUによる高速・無課金・決定論的な結合カオス検証**: 本番Stripe/Slackを叩かずに 429/503/重複Webhookを0.14秒で再現でき、反復収束ループ（Agent Loop）の回転速度が劇的に上がる。
4. **最小権限MCP＋不変境界による構造的安全**: エージェントにHoldoutの中身を見せない・編集させない構造をMCPとHookで機械的に強制できる。

### 悪い点・限界（Weaknesses & Blind Spots — 実証で露呈したリスク）
1. **仕様の曖昧さに対する完全な無力さ（E6で実証）**: 「仕様に書かれていない業務判断（返金丸め規則、タイムゾーン境界、UXの違和感）」は、形式検証もHoldoutも100%グリーンで通過する。**純粋なLevel 5（人間ストップゲートなし）は「数学的に正しいがビジネス的に誤った機能」を高速で本番出荷する。**
2. **重い初期投資と維持費（Harness Tax = 1.46倍、E7で実証）**: 本番900行のSaaSに対して、ハーネス・仕様・DTU・ファクトリー基盤が1,310行必要だった。さらに外部SaaS（Stripe等）の仕様変更にDTUを追従させる継続コスト、およびZ3/Bend 2形式仕様を記述できる設計人材の希少性がボトルネックになる。
3. **「仕様と実装の乖離」リスク**: Z3等で抽象モデルだけを証明すると、実装コードとのズレ（Conformance Gap）が起きる。本PoCでは境界実行検査を併用して補ったが、Bend 2のような「言語・コンパイラ統合型の証明」でない限り二重管理コストが残る。
4. **探索的プロダクト開発（0→1 PMF前）との不整合**: 要件が毎日変わるフェーズでは、NLSpec・形式法則・DTU・Holdoutの更新コストが開発速度を上回りやすい。

---

## 6. 実践的な推奨導入戦略（結論）

> [!TIP]
> **推奨アーキテクチャ: 「純粋ダークファクトリー（Level 5）」ではなく「リスク階層付きガバナンス・ダークファクトリー（Level 4.5）」**

1. **最初に決めるべきは「どこで止めて人が見るか（L0〜L3）」**: コードdiffを1行ずつ読むのをやめ、**L0/L1は完全自動（Dark）**、**L2（課金・権限・コア仕様）は仕様意図と証明結果のみを人間が承認**、**L3（Holdout・Laws・Policy）はエージェント編集禁止** とする。
2. **段階的導入順序**: いきなり全6層をフルスクラッチせず、①Functional Core分離＋Arch Fitness → ②隔離Holdout＋境界Hook → ③重要課金/状態機械のみZ3形式検証 → ④外部依存のDTU化 → ⑤OFS宣言化＋最小権限MCP の順で投資対効果を見ながら拡張する。
