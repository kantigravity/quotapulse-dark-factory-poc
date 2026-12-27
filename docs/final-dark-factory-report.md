# Software Dark Factory 実証トライアル 最終総括レポート

> **対象リポジトリ**: `kantigravity/quotapulse-dark-factory-poc`（PR #1〜#11、全28件の制御実験＆実機 GitHub Actions 検証完了）  
> **実証目的**: AI 駆動開発の **6層エージェント環境アーキテクチャ（Software Dark Factory）** をゼロから実装・運用・攻撃・スケール検証し、「何が本当に機能し、どこに構造的な限界・コストがあるのか」を一次データで明らかにする。

---

## 1. エグゼクティブサマリ（結論）

本トライアルでは、サンプル検証対象 SaaS（**QuotaPulse**: B2B API 従量課金＆クレジット台帳）を題材に、再利用可能なダークファクトリー本体（`factory/`・`mcp-server/`・`./factory-ctl`・GitHub Actions）を段階的に構築し、**28種の制御実験（`E1`〜`E7`, `T1`〜`T5`, `SD1`〜`SD6`, `MQ1`〜`MQ5`, `C1`〜`C5`）＋ 4言語比較 ＋ 自律コーディング実地運用 ＋ クリーンルーム再現検証** を実施した。

### 実証から導かれた 5 つの核心結論

1. **「完全無人（Level 5）」より「統制型ダークファクトリー（Level 4.5）」が実戦最適解**
   - `L0/L1`（テスト・シェル・定型修正）は 5層ハーネス＋4並列専門レビューで **人間レビューゼロの自動マージ** が安全に成立。
   - 一方、`L2`（中核ドメイン・仕様曖昧性）では機械テストが 100% グリーンでもビジネス意図を誤る（`E6`, `C2`）。`L3`（Holdout・Z3 法則・境界ポリシー）はエージェント編集を物理・CI 両面で禁止し、運営者専用ラベル（`operator:harness-change`）で2段階 PR 分離するのが必須。
2. **「論理ガード」だけでは不十分 —— Docker 物理隔離は `+0.52秒` で圧倒的に割に合う**
   - MCP や `pre-commit` の論理遮断だけでは、自律ワーカーがローカル FS や `experiments/` ログ経由で Holdout を覗き見するサイドチャネルが残った（`SD1` で実地検知し修正）。
   - `holdout/`・`specs/laws/`・`experiments/`・親 `.git` 履歴を物理削除し、`docker --network none --cap-drop ALL` で隔離する追加コストは **`workspace` 612.9 ms → `docker` 1137.4 ms（+524.5 ms）** のみ。常時 Docker 隔離をデフォルトにすべき。
3. **決定論ハーネスと意味的（LLM）レビューには明確な境界線が存在する**
   - 機械的違反（SQLi・秘密鍵・排他ロック漏れ・逆依存）は **Layer 1 決定論専門レビューが 100% 検知（~150 ms）し、Layer 2（LLM）を 0 トークンで短絡** できる（`C1`）。
   - 一方、NLSpec 確定方針からのデフォルト値逸脱（`floor`→`ceil`）・fail-open 例外握り潰し・テナントスコープ欠落・マジックナンバーバックドアの 4 種は **決定論のみ 0/4 → ハイブリッド意味的レビュー 4/4**（`C2`）。さらに「単一低信頼 LLM（`<0.85`）は `WARN/L2` 軟昇格にとどめ、高信頼または2モデル合意でのみハード `BLOCK`」とすることで偽陽性ブロックを **0%** に抑えられた（`C3`）。
4. **Day-2 閉ループと並列フリートは「物理隔離＋投機合流マージキュー」でスケールする**
   - Day-2 本番ドリフト（Stripe `429×3` 連発）に対し、障害再現→L3 Holdout 進化案分離→Docker 内自律修復→外側検証までを **MTTR 7.15 秒** で完結（`SD3`）。
   - 3コンテナ並列フリートでは Phase 1 で **2.93倍（9.39s vs 27.51s）** の線形に近い高速化を達成しつつ、単体グリーン＆`git` コンフリクトゼロの **クロスファイル意味的衝突（`MQ3`）および加算行数予算衝突（`MQ4`）** を投機合流ゲートで正確に退避できた。
5. **最大の落とし穴は「Harness Tax（現在 3.99x）」—— プラットフォーム償却が前提**
   - 再利用可能なファクトリー基盤＋仕様＋DTU＋Holdout の総規模は **5,155+ LOC**（対象サンプル SaaS 1,291 LOC に対し **約 4倍**）。単発の小規模アプリ専用に作ると完全に過剰投資であり、`./factory-ctl new-project` のように **複数サービスへ横展開して償却するプラットフォーム投資** として位置づける必要がある。

---

## 2. 構築したダークファクトリー全体アーキテクチャ

```mermaid
flowchart TD
    Spec["NLSpec + ADR<br/>(./factory-ctl lint-spec: 0-token Pre-Flight)"] --> BP["Declarative Blueprint Orchestrator<br/>(Circuit Breaker: iter<=3, cost<=$1.50, tokens<=120k)"]
    Inc["Day-2 Runtime Incident<br/>(DTU / Production Telemetry)"] --> D2["Day-2 Feedback Engine<br/>(Baseline Repro + L3 Operator Proposal)"]
    D2 -->|"Sanitized incident.json<br/>(Holdout-free)"| MQ
    BP --> MQ["Parallel Fleet & Semantic Merge Queue<br/>(./factory-ctl queue)"]

    subgraph Sandbox["Physical Isolation Sandboxes (Docker --network none / stripped workspace)"]
        W1["Worker 1<br/>app/** only<br/>0 Holdout blobs"]
        W2["Worker 2<br/>app/** only<br/>0 Holdout blobs"]
        W3["Worker N<br/>app/** only<br/>0 Holdout blobs"]
    end

    MQ --> W1
    MQ --> W2
    MQ --> W3

    W1 --> FW["Patch Firewall<br/>(app/** only, 0 symlinks)"]
    W2 --> FW
    W3 --> FW

    FW --> Outer["Trusted Outer Speculative Verification<br/>(Real Sealed Holdout + Z3 Laws + 5-Stage Harness)"]
    Outer --> L1R["Layer 1: 4 Parallel Deterministic Specialists<br/>(Security / Arch / Data Integrity / Spec Alignment)"]
    L1R -->|"BLOCK -> Short-Circuit (0 LLM tokens)"| Reject["REJECT / DEFER"]
    L1R -->|"PASS"| L2R["Layer 2: Hybrid Semantic / LLM Reviewer<br/>(Confidence >= 0.85 or 2-Model Consensus)"]
    L2R --> Gate{"Risk Tier Gate<br/>(L0-L3)"}
    Gate -->|"L0 / L1"| Dark["Dark Auto-Merge + Run Ledger Telemetry"]
    Gate -->|"L2"| Brief["1-Screen Human Decision Brief PR"]
    Gate -->|"L3"| Op["Operator-Only PR (operator:harness-change + seal)"]
```

---

## 3. 全28件の実証実験マトリクス（一次計測結果）

| カテゴリ | 実験スイート | 件数 | 主な検証対象 | 実測結果・数値 |
| :--- | :--- | :---: | :--- | :--- |
| **基礎6層＆境界監査** | `E1`〜`E7` (`experiments/run_experiments.py`) | 7 | 過貸越バグ・20並列競合・DTU障害・Arch違反・テスト報酬ハック・Holdout改ざん・仕様曖昧性盲点 | **7/7 期待通り検知**（L4.5 は `E1`–`E5b` 遮断＋`E6` L2人間停止、従来ユニットテストのみは `E2`/`E3`/`E4`/`E5a` 見逃し） |
| **Blueprint ＆ 4専門レビュー** | `T1`〜`T5` (`test_blueprint_and_reviewers.py`) | 5 | 5ノード Blueprint、Security SQLi/秘密鍵（`L1→L2`昇格）、排他ロック漏れ・逆依存、Circuit Breaker（反復上限/コスト上限）、曖昧仕様 0トークン短絡 | **5/5 PASS**（4並列レビュー `72–128 ms`、`T4a` 2回上限・`T4b` \$0.25上限で強制停止、`T5` 0トークン遮断） |
| **物理隔離＆Day-2閉ループ** | `SD1`〜`SD6` (`test_sandbox_and_day2.py`) | 6 | Docker `--network none` 5種攻撃遮断、Patch Firewall（境界外/symlink）、実 `429×3` 障害の Docker 内閉ループ修復、不正修復遮断、隔離コスト比較、Run Ledger | **6/6 PASS**（`workspace` 612.9ms vs `docker` 1137.4ms = **+524.5ms**、Day-2 MTTR **7.15s**、ホスト無変更） |
| **並列フリート＆意味的マージキュー** | `MQ1`〜`MQ5` (`test_merge_queue.py`) | 5 | Docker 2–3並列クリーン合流、テキスト衝突退避、**クロスファイル API 契約意味的衝突（git 衝突 0）**、**加算行数予算衝突（399+399→402/400）**、不正ワーカー隔離 | **5/5 PASS**（3コンテナ並列 Phase 1 **2.93x** 高速化：`9.39s` vs `27.51s`、意味的衝突 2 種を 100% 自動退避） |
| **決定論 vs 意味的レビュー境界** | `C1`〜`C5` (`test_semantic_review_boundary.py`) | 5 | 機械違反の 0トークン短絡、4種意味的盲点（NLSpec `floor`逸脱・例外握り潰し・テナントキー欠落・マジックナンバー）、単一低信頼LLMノイズ防御 vs 2モデル合意 | **5/5 PASS**（機械違反 Layer 1 100%＆LLM 0トークン、意味的盲点 **決定論 0/4 → ハイブリッド 4/4**、偽陽性ハードBLOCK **0%**） |

---

## 4. 決定論レビュー vs 意味的（LLM）レビューの役割分担（実験 `C1`〜`C5` の結論）

| 評価軸 | Layer 1: 決定論のみ（4並列専門レビュー＋5層ハーネス） | 単一 LLM レビューのみ | **推奨: ハイブリッド2層（Layer 1 短絡 ＋ Layer 2 合意ゲート）** |
| :--- | :---: | :---: | :---: |
| **機械的違反検知率**（SQLi・秘密鍵・ロック漏れ・逆依存・不変条件） | **100%** | 80–95%（見落とし・揺らぎあり） | **100%**（Layer 1 で即遮断） |
| **意味的盲点検知率**（NLSpec方針逸脱・fail-open握り潰し・スコープ欠落・バックドア） | **0%（0/4）** | 高（モデル依存） | **100%（4/4）** |
| **偽陽性による CI 誤ブロック率** | **0%** | 中〜高（プロンプト・温度揺らぎ） | **0%**（低信頼 `<0.85` は `WARN/L2` 軟昇格、2モデル合意時のみ `BLOCK`） |
| **機械違反時の LLM トークン消費** | 0 | 毎回全量消費 | **0**（Layer 1 で短絡終了） |
| **実測レイテンシ（クリーン PR）** | ~150 ms | 数秒〜十数秒 | ~175 ms（オフライン契約解析）〜数秒（実 LLM 接続時） |

**運用ルール（そのまま他プロジェクトへ転用可能）**:
1. **数学・構文・構造・境界で書けるものは必ず決定論（Layer 1 / Z3 / AST / Patch Firewall）へ落とす。**
2. **仕様の意図・暗黙のビジネス契約・fail-open・バックドアなど形式化しきれない領域だけを Layer 2（意味的 / LLM）に任せる。**
3. **単一 LLM の低信頼指摘には「CI を止める権限（BLOCK）」を与えず、「L2 人間確認へエスカレーションする権限（WARN）」に限定する。**

---

## 5. 4言語技術選定・UX・最新事例との比較総括

### 5.1 検証対象ドメインにおける 4 言語比較（PR #2 実測）
- **Python + Z3 + Hypothesis（本 PoC 採用）**: エージェント生成速度・エコシステム・Z3 による全整数証明のバランスが最良。ただし型安全性が弱いため Arch Fitness（AST検査）と PBT での補完が必須。
- **TypeScript + Zod + fast-check**: Web/SaaS の標準実装と相性が良いが、状態機械の不正遷移防止はコンパイル時強制力が Rust より弱い。
- **Rust（Typestate パターン）**: 不正な状態遷移（例: `Paid` 請求書の `void()`）を **コンパイルエラーで物理的に記述不能** にできる最強の静的ガード。ただしエージェントのイテレーション速度・ビルド時間が重い。
- **Bend 2.0.41（実機検証済み）**: 依存型により言語ネイティブで形式証明（`ALL PROOFS CHECK`）が可能。将来の理想像だが、現時点ではエコシステム・外部I/O・Lean連携要件の面で商用 SaaS 採用は時期尚早。

### 5.2 設置運営者 × 利用者の UX 最適化（PR #4〜#7）
- **設置運営者**: `./factory-ctl doctor`（7項目健全性＋85%余力警告＋Harness Tax）、`./factory-ctl seal`、`./factory-ctl setup-github`、`./factory-ctl telemetry`、および `operator:harness-change` による L3/L2 の2段階 PR 分離で「安全にルールを進化させられる運用」を確立。
- **利用者**: `./factory-ctl lint-spec`（着手前の仕様曖昧性100点採点）、`./factory-ctl triage`（事前リスク判定）、PR コメントの **1画面 Decision Brief**（機械証明済み領域と人間が判断すべき領域の明確な分離）により、レビュー認知負荷を最小化。

---

## 6. 1コマンド再現性の検証結果

本リポジトリは **第三者が自分のマシン／GitHub でゼロからファクトリーと検証プロジェクトを構成・再現できること** を完了条件として維持している。

1. **このリポジトリ自体の再現（2コマンド）**:
   ```bash
   ./factory-ctl init            # .venv・Z3/Hypothesis/pytest・git pre-commit フック導入＋Doctor
   ./factory-ctl verify-all      # Doctor + Spec Pre-Flight + Blueprint/ハイブリッドレビュー + 物理隔離スモーク + 実証実験
   ./factory-ctl verify-all --full  # 全28実験（E1-E7, T1-T5, SD1-SD6, MQ1-MQ5, C1-C5）を完全実行
   ```
2. **ファクトリー本体＋独自検証プロジェクトの新規生成（`./factory-ctl new-project`）**:
   - `factory/factory.yaml` 設定駆動アーキテクチャにより、`blueprint.py`・`reviewers.py`・`semantic_reviewer.py`・`sandbox.py`・`day2.py`・`merge_queue.py`・`mcp-server/`・CI ワークフロー一式を QuotaPulse 非依存の別ディレクトリへそのまま複製生成可能。
   - 生成直後のクリーンディレクトリで `git init -b main && ./factory-ctl init && ./factory-ctl verify-all` が1回で完全グリーン通過することを実測確認済み。

---

## 7. ダークファクトリーの「良し悪し」最終評価と導入判断基準

| 観点 | 強い点（Pros） | 弱い点・現実的コスト（Cons） |
| :--- | :--- | :--- |
| **品質・安全性** | 決定論5層＋Docker物理隔離＋4並列専門＋意味的レビュー＋投機マージキューの多層防御で、人間レビューなしでも `L0/L1` を高信頼に自動出荷可能 | 仕様そのものが曖昧な領域（`E6`）や、Holdout/Law に書かれていない価値判断は絶対に自動化できない（L2 人間ストップゲートが不可欠） |
| **開発速度・スケール** | 3コンテナ並列で `2.93x` 高速化、Day-2 障害修復も MTTR `7.15秒`。人間は 1画面 Decision Brief の判断だけに集中できる | 並列数が増えると Phase 2 投機マージキューが直列ボトルネック化（10体超ではバッチ分割・バイナリサーチ型キューが必要） |
| **経済性・維持コスト** | 一度プラットフォーム化すれば `new-project` で複数サービスへ横展開でき、レビュー工数・障害再発コストを長期圧縮 | **Harness Tax が高い（本 PoC で 3.99x）**。仕様・Z3法則・DTU・Holdout 自体を保守する「ファクトリー運営者ロール」の投資が必須 |

### 導入すべき領域 vs 見送るべき領域
- **強く推奨（ROI が高い）**: 課金・決済・在庫・権限・データパイプラインなど **不変条件が明確でバグ単価が高く、高頻度に機能追加・運用修正が走る中核サービス**、または **複数プロダクトで共通ファクトリー基盤を償却できるプラットフォーム組織**。
- **非推奨（過剰投資）**: 要件が毎日変わる使い捨て MVP、UI/UX の定性的な見た目が主価値のフロントエンド試作、1,000 行規模の単発ツール（まずは軽量な `lint-spec`＋決定論 CI＋単体サンドボックスのみの部分導入が現実的）。

---

## 8. 実証 PR 履歴（`kantigravity/quotapulse-dark-factory-poc`）

- **PR #1**: `AMBIGUITY-1` 仕様明確化（L2 人間ストップゲート実証）
- **PR #2**: 4言語比較ベンチマーク（Python+Z3 / TypeScript / Rust / Bend 2.0.41）
- **PR #4**: 設置運営者×利用者 UX v2（`./factory-ctl`・Spec Pre-Flight・85%余力警告・1画面 Decision Brief）
- **PR #5 & PR #6**: L3 Operator PR（`operator:harness-change`）と L2 隔離自律ワーカー PR の 2段階分離パイプライン実証（Team Sub-Budgets 実装＆S9 自律自己修復）
- **PR #7**: 設定駆動ランナー `factory.yaml`・`init`・`verify-all`・`new-project`・`setup-github` による第三者再現性確立
- **PR #8**: 宣言的 Blueprint オーケストレータ（Cost/Retry Circuit Breaker）＆ 4並列専門レビューエージェント（`T1`〜`T5`）
- **PR #9**: Docker 物理隔離サンドボックス（`--network none`）＆ Day-2 閉ループフィードバック＋Run Ledger テレメトリ（`SD1`〜`SD6`）
- **PR #10**: 並列マルチワーカーフリート＆投機合流セマンティック・マージキュー（`MQ1`〜`MQ5`・3並列 `2.93x`）
- **PR #11**: ハイブリッド決定論×意味的（LLM）レビュー境界実証（`C1`〜`C5`）・`verify-all` 5ステージ統合・最終総括レポート
