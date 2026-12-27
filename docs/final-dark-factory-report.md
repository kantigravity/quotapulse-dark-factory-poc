# Software Dark Factory 実証トライアル 最終総括レポート（v2: 実測条件・ばらつき・経済換算・スケール実測補強版）

> **対象リポジトリ**: `kantigravity/quotapulse-dark-factory-poc`（PR #1〜#12、計28種の制御実験＋複数回ベンチマーク＋実機 GitHub Actions 10回連続検証完了）  
> **実証目的**: AI 駆動開発の **6層エージェント環境アーキテクチャ（Software Dark Factory）** をゼロから実装・運用・攻撃・スケール検証し、第三者が導入判断に使える一次データと前提条件を整理する。

---

## 0. 用語定義（初出整理）

本レポートの結論を読むために必要な中心用語を先に定義する。

- **Level 5（完全無人ダークファクトリー）**: 仕様入力から本番マージまで人間の承認を一切挟まない運用形態。
- **Level 4.5（統制型ダークファクトリー）**: 低〜中リスク変更（`L0/L1`）は完全無人で自動マージしつつ、高リスク変更（`L2`）では人間ストップゲート、検証基盤変更（`L3`）では運営者専用 PR を強制する運用形態（`0.5` の差は「人間の役割を全行レビューから高リスク判断・ルール統治へ限定する」ことを意味する）。
- **リスク階層 `L0` / `L1` / `L2` / `L3`**: 変更ファイルとレビュー結果から機械判定する 4 段階。`L0`=テスト・ドキュメント（無条件自動マージ候補）、`L1`=標準機能・I/O シェル（全ゲート通過で自動マージ）、`L2`=中核ドメイン・仕様書または専門レビュー昇格案件（人間承認必須）、`L3`=検証資産・境界ポリシー（エージェント編集禁止・運営者のみ）。
- **DTU（Digital Twin Universe）**: Stripe や Slack 等の外部 SaaS の挙動・障害（HTTP 429/503・重複 Webhook）をローカルで決定論的に再現する高忠実度モック環境。
- **Holdout（ホールドアウト検証資産）**: コーディングエージェントから物理的・論理的に隔離された受け入れ E2E シナリオ群。エージェントがテストに合わせて帳尻合わせ（Reward Hacking）するのを防ぐ。
- **Patch Firewall**: 隔離環境から抽出された `git diff` が許可ディレクトリ（`app/**`）のみかつ symlink 脱出ゼロであることを外側検証前に検査する関所。
- **Decision Brief**: L2 人間承認時に PR へ自動投稿する 1 画面サマリ。「機械証明済み領域」と「人間が判断すべき論点」を分離表示する。
- **Harness Tax（ハーネス税）**: 検証基盤・仕様・DTU・Holdout の総コード行数（LOC）を、対象プロダクト本体（`app/core/` + `app/shell/`）の LOC で割った比率。

---

## 1. エグゼクティブサマリ（5つの核心結論）

サンプル検証対象 SaaS（**QuotaPulse**: B2B API 従量課金＆クレジット台帳、`1,291 LOC`）を題材に、再利用可能なダークファクトリー本体（`factory/`・`mcp-server/`・`./factory-ctl`・GitHub Actions）を構築し、**28種の制御実験（`E1`〜`E7`, `T1`〜`T5`, `SD1`〜`SD6`, `MQ1`〜`MQ5`, `C1`〜`C5`）＋ 複数回ベンチマーク（`experiments/benchmark_summary.json`）＋ 4言語比較 ＋ クリーンルーム再現2回** を実施した。

1. **「完全無人（Level 5）」より「統制型ダークファクトリー（Level 4.5）」が実戦最適解**
   - `L0/L1` は 5層ハーネス＋4並列専門レビューで人間レビューゼロの自動マージが成立する一方、`L2`（仕様曖昧性 `E6` や意味的契約逸脱 `C2` の 4/4 ケース）では従来の機械テストが全緑（`100%`＝全ステージ PASS）でもビジネス意図を誤る。`L3`（Holdout・Z3 法則・境界ポリシー）はエージェント編集を物理・CI 両面で禁止し、PR #3 の混在失敗を踏まえた運営者専用ラベル（`operator:harness-change`）による 2段階 PR 分離（PR #5/#6）が必須。
2. **「論理ガード」だけでは不十分 —— Docker 物理隔離の追加コストは中央値 `+945.3 ms`（約0.95秒）で割に合う**
   - MCP や `pre-commit` の論理遮断だけでは、`experiments/` ログ経由で Holdout 情報がサイドチャネル漏洩することを `SD1` で実地検知し修正した。`holdout/`・`specs/laws/`・`experiments/`・親 `.git` 履歴を物理削除し `docker --network none --cap-drop ALL` で隔離するコストは、5回実測で `workspace` 中央値 **`694.9 ms`**（範囲 `648.7–1,477.7 ms`）に対し `docker` 中央値 **`1,640.2 ms`**（範囲 `1,417.6–3,460.6 ms`、初回コールド起動含む）、差分 **`+945.3 ms`**。自律ワーカーの総実行時間に比べ十分小さく、常時 Docker 隔離をデフォルトにすべき。
3. **決定論ハーネスと意味的（LLM）レビューには明確な境界線が存在する（`C1`〜`C5`）**
   - 用意した機械的違反ケース（`C1` の SQLi・秘密鍵 2/2、`T3` の排他ロック漏れ・逆依存 2/2、計 **4/4**）は Layer 1 決定論専門レビュー（5回中央値 `137.4 ms`、範囲 `128.6–218.6 ms`）が **4/4（100%）** 検知し、Layer 2 を **0 トークンで短絡**した（非短絡時の Layer 2 推定消費 `4,706 tokens` を全額節約）。
   - 一方、用意した 4 種の意味的盲点（`C2`: NLSpec `floor` 逸脱・fail-open 例外握り潰し・テナントキー欠落・マジックナンバーバックドア）は **決定論のみ 0/4（0%）→ ハイブリッド意味的契約レビュー 4/4（100%）**。さらに低信頼（`<0.85`）の単一ノイズスタブは `WARN/L2` 軟昇格にとどめ、高信頼または 2 モデル合意のみハード `BLOCK` とすることで、検証した正常＋ノイズケース **0/2（0%）** の偽陽性ハードブロックを達成した（`C3`）。※これらはオフライン意味的契約バックエンド＋スタブによる制御検証であり、未知故障や実 LLM API モデル差への一般化は別途検証が必要。
4. **Day-2 閉ループは安定して 7 秒台、並列フリートは `N=3` で Phase 2 直列ボトルネックが顕在化**
   - Day-2 本番ドリフト（Stripe `429×3` 連発）の Docker 内閉ループ修復は 3回実測で **MTTR 中央値 `7.66秒`**（範囲 `7.43–7.74秒`）と極めて安定（`SD3`）。
   - 並列フリート（`N=1, 2, 3, 5` 実測）では Phase 1 自体は `N=3` で `2.91x`・`N=5` で `4.86x` と高速化する一方、Phase 2（投機合流セマンティック・マージキュー）の直列再検証（約 `5.5秒/件`）が **`N=3` 時点で総時間の `52.9%`（`12.47s / 23.58s`）** に達し、総実行時間ベースの実効スピードアップは `N=3` で `1.37x`・`N=5` で `2.30x` へ鈍化する。実測から外挿すると `N=10` では Phase 2 が総時間の 80% 超を占めるため（推定）、並列数 `N ≥ 5–10` ではバッチ分割・バイナリサーチ型キューが必要になる。
5. **最大の落とし穴は「Harness Tax（`4.33x`）」—— プラットフォーム償却と運営者工数が損益分岐を決める**
   - 現在の総 Harness LOC は **`5,593 LOC`（対象プロダクト `1,291 LOC` の `4.33x`）** だが、内訳は **再利用可能なファクトリー基盤 `4,612 LOC`（総ハーネスの `82.5%`）** と **プロジェクト固有資産（Spec+Laws+DTU+Holdout）`981 LOC`（`0.76x`）** に分離される。5 サービスへ横展開すれば実効 Harness Tax は **`1.47x`** まで低下する。パラメトリック経済試算（§7）では、LLM トークン代よりも **運営者保守工数（$H_{\text{ops}}$）と月間 L0/L1 自動マージ PR 数（$N_{\text{dark}}$）** が採算性を支配する。

---

## 2. 構築したダークファクトリー全体アーキテクチャと接続フロー

```mermaid
flowchart TD
    Spec["NLSpec + ADR (0-token Spec Pre-Flight)"] --> BP["Blueprint Orchestrator (Circuit Breaker)"]
    Inc["Day-2 Runtime Incident (DTU / Prod)"] --> D2["Day-2 Feedback Engine (Repro + L3 Proposal)"]
    D2 -->|"Sanitized incident.json"| MQ
    BP --> MQ["Parallel Fleet & Semantic Merge Queue"]

    subgraph Sandbox["Physical Isolation Sandboxes (Docker --network none)"]
        W1["Worker 1 (app/** only, 0 Holdout blobs)"]
        W2["Worker 2 (app/** only, 0 Holdout blobs)"]
        W3["Worker N (app/** only, 0 Holdout blobs)"]
    end

    MQ --> W1
    MQ --> W2
    MQ --> W3

    W1 --> FW["Patch Firewall (app/** only, 0 symlinks)"]
    W2 --> FW
    W3 --> FW

    FW --> Outer["Trusted Outer Speculative Verification (Real Holdout + Z3 + PBT)"]
    Outer --> L1R["Layer 1: 4 Parallel Deterministic Specialists"]
    L1R -->|"BLOCK -> Short-Circuit (0 LLM tokens)"| Reject["REJECT / DEFER"]
    L1R -->|"PASS"| L2R["Layer 2: Hybrid Semantic / LLM Reviewer (Confidence / 2-Model Consensus)"]
    L2R --> Gate{"Risk Tier Gate (L0-L3)"}
    Gate -->|"L0 / L1"| Dark["Dark Auto-Merge + Run Ledger Telemetry"]
    Gate -->|"L2"| Brief["1-Screen Human Decision Brief PR"]
    Gate -->|"L3"| Op["Operator-Only PR (operator:harness-change + seal)"]
```

### 図のテキスト代替説明（接続順序・差し戻し先・検証対応）
本アーキテクチャの入口は 2 つある。① **通常開発入口（Day-1）** では、まず `NLSpec + ADR` を 0 トークン決定論の `Spec Pre-Flight`（`./factory-ctl lint-spec`）に通し、曖昧性ブロッカーがあればエージェントを起動せず即座に人間へ差し戻す（`T5`）。通過後に `Blueprint Orchestrator` が反復上限（`3回`）・トークン上限（`120,000`）・コスト上限（`USD 1.50`）・時間上限（`120秒`）の Circuit Breaker で統制する（`T4`）。② **運用障害入口（Day-2）** では、`Day-2 Feedback Engine` が合成回帰プローブで障害を再現確認（非再現時は 0 トークン終了）した上で、運営者向け L3 Holdout 進化案を分離生成し、Holdout 非含有の `incident.json` のみをワーカー側へ渡す（`SD3`）。

両入口のタスクは `Parallel Fleet & Semantic Merge Queue`（`./factory-ctl queue`）へ入り、複数ワーカーが各自の **物理隔離サンドボックス**（`holdout/`・`specs/laws/`・`experiments/`・親 `.git` 履歴を物理削除し `Docker --network none --cap-drop ALL` で隔離、検証 `SD1`/`SD5`）で並列実行される。各ワーカーが出力した `git diff` は **Patch Firewall** を通り、`app/**` 外の変更や symlink 脱出があれば外側検証前に `PATCH_BOUNDARY_VIOLATION` で即却下される（`SD2`, `MQ5`）。通過したパッチのみが本物の封印済み Holdout・Z3 法則を持つ **信頼済み外側環境** へ投機適用され、**5層ハーネス**（Boundary / Arch Fitness / Z3 / Hypothesis PBT / Holdout+DTU、検証 `E1`〜`E7`）→ **Layer 1: 4並列決定論専門レビュー**（Security / Architecture / Data Integrity / Spec Alignment、検証 `T1`〜`T3`）の順に検査される。Layer 1 で `BLOCK` された場合は **0 LLM トークンで短絡却下**（`C1`）され、並列キュー上での合流失敗（テキスト衝突・意味的衝突）は投機ブランチをロールバックして先行承認済みタスクへのリベース待ち（`DEFERRED_*`）へ差し戻される（`MQ2`〜`MQ4`）。Layer 1 を通過した変更のみが **Layer 2: ハイブリッド意味的／LLM レビュー**（信頼度 `>=0.85` または 2 モデル合意で `BLOCK`、低信頼単独は `WARN/L2` 軟昇格、検証 `C2`〜`C3`）へ進み、最終 **Risk Tier Gate（L0–L3）** で `L0/L1` は自動マージ＋Run Ledger 記録、`L2` は 1画面 Decision Brief 付き人間承認待ち、`L3` は運営者専用 PR（`operator:harness-change`＋`./factory-ctl seal`）へ振り分けられる。

---

## 3. 計測条件と複数回ベンチマーク（ばらつき・再現環境）

### 3.1 計測環境・前提条件（`experiments/benchmark_summary.json`）
- **ローカル検証環境**: `Linux 6.18.65` (`x86_64`), `4 vCPU`, `15 GiB RAM`, `Python 3.12.16`, `Docker 29.10.0`（イメージ: `python:3.12-slim`）。
- **GitHub Actions CI 環境**: `ubuntu-latest`（`Python 3.12`）。直近 10 回の実機実行（PR #7〜#11 の `pull_request` および `main` `push`）は **10/10 SUCCESS**、ワークフロー総所要時間は **中央値 `26.5秒`**（範囲 `22–42秒`）、`5-Stage Harness & Risk Gate` ジョブ単体（PR #8〜#11 の 4回）は **中央値 `17.5秒`**（範囲 `16–23秒`）。
- **トークン数・モデル条件**: 再現性確保のため、`T1`〜`T5`・`SD1`〜`SD6`・`MQ1`〜`MQ5`・`C1`〜`C5` の全自動テストは外部 LLM API を叩かず、オフライン決定論の `SpecContractSemanticBackend` およびノイズ検証用 `_StubNoisyLLMBackend` で実行している。トークン数は `chars // 3` の決定論プロキシ（Layer 1 クリーン実行時 `15,932 est. tokens`、Layer 2 非短絡時 `4,706 est. tokens`、Layer 1 `BLOCK` 短絡時 Layer 2 `0 tokens`）であり、実 LLM API（`OpenAICompatibleLLMBackend`, `temperature=0` 対応済み）接続時の実トークン・モデル別精度は別途実測が必要。
- **故障ケースの性質**: 全 28 実験は「意図的に設計・注入した制御故障ケース（Synthetic Fault Injection）」に対する結果であり、未知の本番障害一般に対して同じ検知率を保証するものではない。

### 3.2 主要ベンチマークの複数回実測（中央値・範囲）

| 計測項目 | 試行回数 | 中央値 | 範囲（最小〜最大） | ばらつきの主因・注記 |
| :--- | :---: | :---: | :---: | :--- |
| **隔離コスト: `workspace` モード合計** | `n=5` | **`694.9 ms`** | `648.7 – 1,477.7 ms` | 初回キャッシュコールド `1,477.7 ms`、2回目以降 `648.7–719.0 ms` |
| **隔離コスト: `docker` モード合計**（`--network none`） | `n=5` | **`1,640.2 ms`** | `1,417.6 – 3,460.6 ms` | 初回コンテナ起動 `3,460.6 ms`、ウォーム `1,417.6–1,646.0 ms`（差分中央値 **`+945.3 ms`**） |
| **Blueprint 全体**（5層ハーネス＋4専門レビュー） | `n=5` | **`5,243.0 ms`** | `5,096.0 – 6,443.0 ms` | Hypothesis PBT（約 4秒）が全体の約 8割を占有 |
| **Layer 1: 4並列決定論専門レビュー** | `n=5` | **`137.4 ms`** | `128.6 – 218.6 ms` | `ThreadPoolExecutor(4)` 並列実行、推定 `15,932 tokens` |
| **ハイブリッドレビュー全体（Layer 1 + Layer 2 オフライン）** | `n=5` | **`162.4 ms`** | `147.6 – 189.9 ms` | Layer 2 単体中央値 `6.0 ms`（`5.8–7.8 ms`）、推定 `+4,706 tokens` |
| **Day-2 閉ループ修復 MTTR（Docker 内）** | `n=3` | **`7,655.3 ms`** | `7,431.3 – 7,744.5 ms` | Docker 修復 `904.2 ms`＋外側信頼検証 `5,812.1 ms`（ばらつき `<0.32秒`） |
| **GitHub Actions PR CI（`5-Stage Harness & Risk Gate`）** | `n=4` | **`17.5 s`** | `16 – 23 s` | PR #8 (`18s`), #9 (`23s`), #10 (`17s`), #11 (`16s`) |
| **クリーンルーム `new-project → init → verify-all`** | `n=2` | — | Blueprint `2.21–2.35s` / Docker `1.79–2.73s` | 2/2 通過（`BillingShield`・`LedgerWatch` の別名・別ディレクトリ追試） |

### 3.3 全28件の実証実験マトリクス（母数明記）

| カテゴリ | 実験スイート | 通過数 | 主な検証ケース（制御注入） | 実測結果（母数付き） |
| :--- | :--- | :---: | :--- | :--- |
| **基礎6層＆境界監査** | `E1`〜`E7` (`run_experiments.py`) | **7/7** | 過貸越・20並列競合・DTU障害・Arch違反・テスト報酬ハック・Holdout改ざん・仕様曖昧性 | **7/7（100%）** 期待通り判定（L4.5 は `E1`–`E5b` の **6/6** を遮断＋`E6` の **1/1** を L2 停止；ユニットテストのみは `E2`/`E4`/`E5b`/`E6` の **4/7** を見逃し） |
| **Blueprint ＆ 4専門レビュー** | `T1`〜`T5` (`test_blueprint_and_reviewers.py`) | **5/5** | 5ノード完走、SQLi+秘密鍵(`L1→L2`昇格)、ロック漏れ+逆依存、Circuit Breaker 2種、曖昧仕様0トークン短絡 | **5/5（100%）** PASS（`T4a` 2回上限、`T4b` USD 0.25上限で強制停止、`T5` `0 tokens`） |
| **物理隔離＆Day-2閉ループ** | `SD1`〜`SD6` (`test_sandbox_and_day2.py`) | **6/6** | Docker `--network none` 5種攻撃、Patch Firewall 2種、実 `429×3` 修復、不正修復遮断、隔離比較、Run Ledger | **6/6（100%）** PASS（`SD1` 攻撃 **5/5** 物理遮断、`SD2` 越境/symlink **2/2** 遮断、MTTR 中央値 `7.66s` `n=3`） |
| **並列フリート＆意味的マージキュー** | `MQ1`〜`MQ5` (`test_merge_queue.py`) | **5/5** | 並列クリーン合流、テキスト衝突、クロスファイル API 契約衝突、加算行数予算衝突（399+399→402）、不正ワーカー隔離 | **5/5（100%）** PASS（用意した意味的衝突 **2/2** を git 衝突 0 のまま自動退避） |
| **決定論 vs 意味的レビュー境界** | `C1`〜`C5` (`test_semantic_review_boundary.py`) | **5/5** | 機械違反 0トークン短絡、4種意味的盲点、正常PR+単一低信頼ノイズ防御+2モデル合意、CLI 連携 | **5/5（100%）** PASS（機械違反 Layer 1 検知＋LLM `0 tokens`、意味的盲点 **決定論 0/4 → ハイブリッド 4/4**、偽陽性ハードBLOCK **0/2**） |

---

## 4. 決定論レビュー vs 意味的（LLM）レビューの境界と L2 停止の定量基準

### 4.1 レビュー方式比較（実測と推定を厳格に区別）

| 評価軸 | Layer 1: 決定論のみ（実測: `C1`–`C3`, `T3`） | 単一 LLM レビューのみ（※すべて**推定**） | 推奨: ハイブリッド2層（実測: `C1`–`C5` オフライン契約＋スタブ） |
| :--- | :---: | :---: | :---: |
| **用意した機械的違反の検知**（SQLi・秘密鍵・ロック漏れ・逆依存） | **4/4（100%）**（実測 `C1` 2/2 + `T3` 2/2） | **推定: 80–95%相当**（プロンプト・文脈長依存で見落としあり） | **4/4（100%）**（Layer 1 で即遮断） |
| **用意した意味的盲点の検知**（NLSpec逸脱・fail-open・スコープ欠落・バックドア） | **0/4（0%）**（実測 `C2`） | **推定: 3/4〜4/4 相当**（モデル性能・仕様プロンプト品質に依存） | **4/4（100%）**（実測 `C2` オフライン契約解析） |
| **偽陽性による CI ハードブロック** | **0/1（0%）**（実測 `C3a` 正常 PR） | **推定: 発生あり**（単一低信頼推論を直接 `BLOCK` に接続した場合；`C3b` スタブでは 1/1 誤ブロックを再現） | **0/2（0%）**（実測 `C3a` 正常 0/1 + `C3b` 低信頼 0.62 スタブを `WARN/L2` へ軟昇格し誤ブロック 0/1） |
| **機械違反時の Layer 2 トークン消費** | **0 tokens** | **推定: 毎回全量消費**（数千〜数万 tokens/PR） | **0 tokens**（実測 `C1`: Layer 1 短絡により `4,706 est. tokens` を節約） |
| **レイテンシ（クリーン PR）** | **中央値 `137.4 ms`**（`n=5`, `128.6–218.6 ms`） | **推定: 数秒〜十数秒**（外部 LLM API RTT 依存） | **中央値 `162.4 ms`**（`n=5` オフライン）／**推定: 数秒**（実 LLM API 接続時） |

> **注記（実測と推定の区別）**: 「単一 LLM レビューのみ」列は外部 LLM API を本環境から直接呼び出していないため、すべて一般的な公開ベンチマーク・運用知見に基づく **推定** である。一方、ハイブリッド列の `4/4`・`0/2`・`162.4 ms` はオフライン `SpecContractSemanticBackend` と `_StubNoisyLLMBackend` による **再現可能な制御実測** であり、実 LLM API（`OpenAICompatibleLLMBackend`）を接続する際は次節の定量閾値で運用調整する必要がある。

### 4.2 L0–L3 判定および L2 人間ストップゲートの定量基準（第三者がそのまま判定可能な仕様）

第三者が任意の PR を 1 件取り上げたとき、以下の決定論ルールで「自動マージ（L0/L1）」か「人間停止（L2）」か「運営者専用（L3）」かを一意に判定できる（実装: `factory/spec_linter.py`・`mcp-server/factory_mcp_server.py`・`factory/semantic_reviewer.py`）。

| 判定レイヤー | 決定論ルール・定量閾値 | 判定結果 | 根拠・調整方法 |
| :--- | :--- | :--- | :--- |
| **1. `lint-spec`（着手前ゲート）** | 初期 `100点` から Blocker `1件=-20点`（上限 `-60`）、Warning `1件=-10点`（上限 `-30`）。**Blocker `>= 1`（スコア `<= 80`）** で `ready_for_autonomous_run=False`。 | **着手禁止（0トークン停止）**。Warning のみ（スコア `70–90`）は着手可だが L2 確認推奨。 | Blocker は `AMBIGUITY-*` / `TBD/TODO` / 必須4章欠落。`E6` の再発を 0 トークンで事前遮断。 |
| **2. `triage`（変更パス判定）** | `holdout/**`, `specs/laws/**`, `factory/policies/**`, `factory/hooks/**` → **`L3`**。<br>`app/core/**`, `specs/quota-pulse-spec.md` → **`L2`**。<br>`app/shell/**` → **`L1`**。その他（`docs/**`, `app/tests/**`） → **`L0`**。 | `L3`=エージェント書込禁止、`L2`=**人間停止必須**、`L0/L1`=自動マージ候補。 | `boundary-policy.json` のパス定義で固定（最大リスク階層が優先）。 |
| **3. Layer 1 専門レビュー昇格** | 4並列専門レビュー（Security / Arch / Data / Spec）のいずれかが `BLOCK` を返した場合、元の Risk Tier が `L0/L1` でも **`L2` へ自動昇格＋CI 失敗**。 | **自動マージ不可（修正＋L2確認）** | `T2`（L1 ファイルへの SQLi/秘密鍵注入 → `L1→L2` 昇格）で実測確認済み。 |
| **4. Layer 2 意味的レビュー閾値** | 単一モデルの `confidence >= 0.85` または **独立 2 モデル以上の合意** → ハード `BLOCK`＋`L2`。<br>単一モデル `confidence < 0.85` → ソフト `WARN`＋**`L2` 人間確認へ昇格**（CI は落とさない）。 | `>=0.85` / 2合意 = 修正強制、`WARN` = Decision Brief 確認。 | `0.85` は **初期仮置き値**（`high_confidence_block_threshold` 引数で変更可）。実運用では直近 50 PR の偽陽性率を見ながら `0.80–0.92` で校正する。 |

- **`E6` と `C2` での L2 停止実測内訳**: `E6`（`specs/quota-pulse-spec.md` 曖昧仕様）は変更パスが `L2` に該当し **1/1 で L2 停止**（PR #4 以降は `lint-spec` が着手前 0 トークンで停止）。`C2`（4種の意味的盲点）のうち `app/core/` への 2 件（`F1`, `F4`）はパス判定でも `L2` かつ意味的レビューで `BLOCK`、`app/shell/`（本来 `L1` 自動マージ対象）への 2 件（`F2` fail-open, `F3` テナントキー欠落）は **Layer 2 意味的レビューが `BLOCK`＋`L1→L2` 自動昇格を発火**したことで自動マージを阻止した（**4/4 阻止**）。
- **L2 停止過多によるボトルネック化条件（運用警戒線）**: 全 PR に占める L2 停止率が **約 30–50% を超える** と、人間の承認待ちキューが滞留しダークファクトリーの速度優位が失われる（経験則・運用試算）。停止率が警戒線を超えた場合は、`Run Ledger`（`./factory-ctl telemetry`）で頻出 L2 要因を特定し、① 仕様の事前確定（`lint-spec` 化）と ② 頻繁な L2 領域の決定論法則化（Z3/AST ルール昇格）により L1 自動化比率を引き上げる運用が必要である。

---

## 5. 4言語技術選定（TypeScript 含む実測比較）・UX 総括

PR #2（[docs/polyglot-comparison-report.md](https://github.com/kantigravity/quotapulse-dark-factory-poc/blob/main/docs/polyglot-comparison-report.md)、単回実測）では、同一の QuotaPulse 中核ドメインと 5 種の同一故障（`M1` 保存則・`M2` 状態遷移・`M3` `-limit-1` 境界バグ・`M4` コア I/O 汚染・`M5` 仕様曖昧性）を **4言語すべてで実機実装・比較**した。

| 言語・検証スタック | 総検証時間（単回実測） | Core / 検証 LOC（比） | 形式証明・静的ガードの実測結果（`M1`–`M5`） | エージェント親和性・実務採用評価 |
| :--- | :---: | :---: | :--- | :--- |
| **Python + Z3 + Hypothesis**（本 PoC 採用） | `2,881.6 ms` | `566 / 402` (`0.71x`) | `M1`/`M2`/`M3` を Z3+PBT で捕捉（`M3` 決定論捕捉）、`M4` は外部 AST Linter 必須、`M5` 見逃し | 生成速度・Z3 統合が最速だが検証時間が最も遅く動的型付けの補完に AST 必須。 |
| **TypeScript (`strict` + Branded + Zod + `fast-check`)** | **`415.4 ms`**（tsc `222ms` + fc `194ms`） | `311 / 134` (`0.43x`) | `M2`（`Paid→Voided`）を `tsc` (`TS2345`)、`M4` をコア専用 `tsconfig`（`@types/node` 除外）で **コンパイル時遮断**。ただし **`M3`（`-limit-1` 境界バグ）は 200回ランダム PBT で見逃し**。`M5` 見逃し。 | Web/SaaS 実務エコシステムと AI 生成精度は最強。ただしランダム PBT 単体では境界バグを漏らすため、重要課金計算のみ Z3 または境界値テストの併用が必須。 |
| **Rust (`#![no_std]` + Typestate + PBT)** | `473.6 ms` | `295 / 129` (`0.44x`) | `M2`（`E0599`＋Move による二重発行 `E0382` 防止）・`M4`（`#![no_std]`）を **外部ツールゼロでコンパイル時物理遮断**、`M1`/`M3` は 25,000step PBT 捕捉、`M5` 見逃し。 | 2026–2027 年の高信頼コア実戦最適解。検証は Python より約 6 倍速いが、エージェントの初回生成・借用チェッカ修正コストがやや高い。 |
| **Bend 2.0.41（依存型証明）** | **`282.6 ms`** | `70 / 155` (`2.21x`) | 4言語中唯一 **`M1`・`M2`・`M3`・`M4` の 4/4 を単一コンパイル時証明（`ALL PROOFS CHECK`）で決定論遮断**。`M5` のみ見逃し。 | 理論上の理想形だが、手動帰納法による証明コスト（`2.21x`）・標準ライブラリ不足・`--verdict` に Lean v4.34.0 が必要な点から商用 SaaS 全面採用は時期尚早。 |

**UX 設計の総括（PR #4〜#7）**: 設置運営者向けに `./factory-ctl doctor`・`seal`・`setup-github`・`telemetry` と `operator:harness-change` 2段階 PR 分離を、利用者向けに `./factory-ctl lint-spec`・`triage`・1画面 Decision Brief を整備し、「ルール進化の安全性」と「レビュー認知負荷の最小化」を両立した。

---

## 6. 並列フリート・スケール限界の実測曲線（`N=1, 2, 3, 5` 実測 ＋ `N=10` 数理推定）

`experiments/run_empirical_benchmarks.py` により、独立クリーンタスク（Docker `--network none` コンテナ同時稼働）を並列数 `N = 1, 2, 3, 5` と変化させて Phase 1（並列サンドボックス＋個別検証）と Phase 2（投機合流セマンティック・マージキューの直列再検証）を分離実測した（各 `N` 単回実測、`4 vCPU` 環境）。

| 並列数 `N` | 種別 | Phase 1 並列実時間 | Phase 1 逐次合計 | Phase 1 倍率 | Phase 2 直列キュー時間 | 総所要時間 | 実効トータル倍率 | Phase 2 占有率 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`N=1`** | 実測 (`n=1`) | `7.22 s` | `7.17 s` | `0.99x` | `0.27 s`（fast-path） | `7.49 s` | `0.96x` | `3.6%` |
| **`N=2`** | 実測 (`n=1`) | `8.71 s` | `17.15 s` | `1.97x` | `5.48 s`（1回再検証） | `14.19 s` | `1.21x` | `38.6%` |
| **`N=3`** | 実測 (`n=1`) | `11.10 s` | `32.32 s` | `2.91x` | `12.47 s`（2回再検証） | `23.58 s` | `1.37x` | **`52.9%`** |
| **`N=5`** | 実測 (`n=1`) | `20.01 s`（※4 vCPU 競合） | `97.32 s` | `4.86x` | `22.21 s`（4回再検証） | `42.22 s` | `2.30x` | **`52.6%`** |
| **`N=10`** | **推定（外挿）** | 約 `10–12 s`（16 vCPU 想定） | 約 `100 s` | 約 `8–9x` | **約 `49.5 s`**（`9 × 5.5s`） | **約 `60 s`** | **約 `1.6x` 頭打ち** | **約 `82%`** |

**実測から判明したスケーリング限界**:
- **Phase 2 は `N=3` で既に総時間の過半（`52.9%`）を占有する**。1 件追加するごとに直列再検証が約 `5.5秒`（`(N-1) × 5.5s`）線形増加するため、CPU コアを十分増やして Phase 1 を 10 秒に抑えても、`N=10` では Phase 2 が約 `50秒`（総時間の 80% 超）を占めて完全に頭打ちになる（アムダールの法則による推定）。
- また、独立に編集した PR 間の衝突確率はペア数 $\binom{N}{2} = N(N-1)/2$ に比例して二次的に増えるため、`N ≥ 5–10` の量産規模では **「バッチ一括投機マージ → 失敗時のみバイナリサーチ（二分探索）で原因 PR を切り離す」** 方式（GitHub Merge Queue 型）への移行が不可欠である。

---

## 7. Harness Tax の経済換算・償却モデルと導入判断基準

### 7.1 LOC 内訳と複数サービス償却（実測値）
`./factory-ctl doctor` の最新実測（PR #11 時点）では、総ハーネス `5,593 LOC` / プロダクト本体 `1,291 LOC` = **`4.33x`** だが、これを **再利用プラットフォーム層** と **サービス固有層** に分離すると構造が一変する。

- **再利用可能なファクトリー本体**（`factory/` + `mcp-server/`）: **`4,612 LOC`**（総ハーネスの `82.5%`、初回のみ構築し `./factory-ctl new-project` で横展開）
- **サービス固有の検証資産**（`specs/` + `specs/laws/` + `dtu/` + `holdout/`）: **`981 LOC`**（プロダクト本体に対し **`0.76x`**）

| 横展開サービス数 `S`（各 `1,291 LOC` 想定） | 1サービスあたり実効ハーネス LOC | 実効 Harness Tax |
| :---: | :---: | :---: |
| `S = 1`（単発アプリ） | `4,612 + 981 = 5,593 LOC` | **`4.33x`**（過剰投資） |
| `S = 3` | `1,537 + 981 = 2,518 LOC` | **`1.95x`** |
| `S = 5` | `922 + 981 = 1,903 LOC` | **`1.47x`** |
| `S = 10` | `461 + 981 = 1,442 LOC` | **`1.12x`**（下限 `0.76x` へ漸近） |

### 7.2 パラメトリック損益分岐モデル（試算・前提明記）
以下の変数を自組織の値に置き換えることで導入採算を計算できる（※人件費・保守時間・障害損失は実運用データではなく **試算モデル** である）。

- 変数定義: $W_{\text{hr}}$=エンジニア時間単価、$N_{\text{dark}}$=サービスあたり月間 L0/L1 自動マージ PR 数、$h_{\text{rev}}$=1 PR あたり削減レビュー時間、$H_{\text{ops}}$=サービスあたり月間運営者保守時間（仕様・法則・DTU 更新）、$c_{\text{run}}$=1 PR あたり LLM＋CI 実行コスト、$B_{\text{inc}}$=月間期待障害回避額、$C_{\text{init}}(S) = C_{\text{plat}}/S + C_{\text{proj}}$=1 サービスあたり初期構築費。
- **月次純便益（1サービスあたり）**:
  $$\text{NetMonthly} = (N_{\text{dark}} \cdot h_{\text{rev}} - H_{\text{ops}}) \cdot W_{\text{hr}} + B_{\text{inc}} - N_{\text{dark}} \cdot c_{\text{run}}$$
- **代表前提での試算**（仮定: $W_{\text{hr}} = \$100/\text{h}$、$h_{\text{rev}} = 0.5\text{h/PR}$、$H_{\text{ops}} = 8\text{h/月}$、実 LLM 併用時の実行費 $c_{\text{run}} = \$1.50/\text{PR}$［本 PoC のオフライン推定プロキシは `\$0.13–\$0.52/run`］、初期費 $C_{\text{plat}} = 80\text{h} (\$8,000)$、$C_{\text{proj}} = 24\text{h} (\$2,400)$）：
  1. **小規模単発ツール（`S=1`, `N_dark=10 PR/月`, `B_inc=$0`）**: 月次純便益 `-\$315/月` → **永遠に回収不能（非推奨）**。
  2. **高頻度変更の中核課金サービス（`S=1`, `N_dark=40 PR/月`, 障害回避 `B_inc=\$1,000/月`）**: 月次純便益 `(20 - 8)\times\$100 + \$1,000 - \$60 = +\$2,140/\text{月}$ → 初期費 `\$10,400` を **約 4.9 か月で回収**。
  3. **共通プラットフォーム横展開（`S=5`, 各 `N_dark=30 PR/月`, `B_inc=\$500/月`）**: 1 サービス初期費 `\$4,000`、月次純便益 `+\$1,155/\text{月}` → **約 3.5 か月で回収**（5 サービス合計で月 `+\$5,775` 純益）。
- **感度分析**: LLM API 単価が半分（$c_{\text{run}}: \$1.50 \to \$0.75$）になっても月 40 PR での差額はわずか `\$30/月` に過ぎない。つまり **採算の損益分岐を支配するのは LLM トークン代ではなく、「月間自動マージ PR 数（$N_{\text{dark}} > H_{\text{ops}}/h_{\text{rev}}$、上記前提で 16 PR/月超）」と「運営者保守工数（$H_{\text{ops}}$）の抑制」** である。

---

## 8. 1コマンド再現性の検証結果（2回クリーンルーム追試済み）

1. **本リポジトリ（QuotaPulse PoC）再現**:
   ```bash
   git clone https://github.com/kantigravity/quotapulse-dark-factory-poc.git
   cd quotapulse-dark-factory-poc
   ./factory-ctl init               # .venv・Z3/Hypothesis/pytest・pre-commit導入＋Doctor
   ./factory-ctl verify-all         # 5ステージ一括検証（--full で全28実験を完全実行）
   .venv/bin/python3 experiments/run_empirical_benchmarks.py  # 複数回ベンチマーク再計測
   ```
2. **ファクトリー本体＋独自検証プロジェクトの新規生成（`2/2` クリーンルーム通過）**:
   - **1回目（`BillingShield`）**: Doctor PASS / Spec Pre-Flight `100/100` / Blueprint `2.35s`（4並列専門 `27.1ms`＋Hybrid Semantic `APPROVE`）/ Docker `--network none` 物理隔離 `1.79s` → **PASS**。
   - **2回目（`LedgerWatch`, 別ディレクトリ `/tmp/df-repro-2`, 別オーナー）**: Doctor PASS / Spec Pre-Flight `100/100` / Blueprint `2.21s`（4並列専門 `29.6ms`＋Hybrid Semantic `APPROVE`）/ Docker `--network none` 物理隔離 `2.73s` → **PASS**。

---

## 9. 実証 PR 履歴（PR #1〜#12 全件・欠番なし）

- **PR #1（MERGED）**: `AMBIGUITY-1` 仕様明確化（L2 人間ストップゲート実証）
- **PR #2（MERGED）**: 4言語比較ベンチマーク（Python+Z3 / TypeScript / Rust / Bend 2.0.41）
- **PR #3（CLOSED — 設計検証後に意図的クローズ）**: 自律ワーカー 1 本で L3（Holdout/Laws）と L2（App）を混在変更した初回デモ PR。単一 PR 混在では L3 改ざん防止と自律実装が衝突する課題を実地確認し、2段階分離パイプライン（PR #5 Operator L3 PR ＋ PR #6 Isolated Agent L2 PR）へ置き換えるためクローズ。
- **PR #4（MERGED）**: 設置運営者×利用者 UX v2（`./factory-ctl`・Spec Pre-Flight・85%余力警告・1画面 Decision Brief）
- **PR #5（MERGED）＆ PR #6（MERGED）**: L3 Operator PR（`operator:harness-change`）と L2 隔離自律ワーカー PR の 2段階分離パイプライン実証（Team Sub-Budgets 実装＆S9 自律自己修復）
- **PR #7（MERGED）**: 設定駆動ランナー `factory.yaml`・`init`・`verify-all`・`new-project`・`setup-github` による第三者再現性確立
- **PR #8（MERGED）**: 宣言的 Blueprint オーケストレータ（Cost/Retry Circuit Breaker）＆ 4並列専門レビューエージェント（`T1`〜`T5`）
- **PR #9（MERGED）**: Docker 物理隔離サンドボックス（`--network none`）＆ Day-2 閉ループフィードバック＋Run Ledger テレメトリ（`SD1`〜`SD6`）
- **PR #10（MERGED）**: 並列マルチワーカーフリート＆投機合流セマンティック・マージキュー（`MQ1`〜`MQ5`）
- **PR #11（MERGED）**: ハイブリッド決定論×意味的（LLM）レビュー境界実証（`C1`〜`C5`）・`verify-all` 5ステージ統合・最終総括レポート初版
- **PR #12（本改訂）**: Muse レビュー全11項目反映（複数回ベンチマーク `n=3–5`・`N=1,2,3,5` 並列スケール実測・TypeScript 比較・PR #3 経緯・L2 定量基準・Harness Tax 経済換算モデル・2回目クリーンルーム追試）
