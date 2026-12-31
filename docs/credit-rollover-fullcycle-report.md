# 実戦フルサイクル検証レポート: Credit Rollover & Expiration（Explore → Graduate → Operator L3 PR → Isolated Worker）

PR #13 で導入した **Exploration Studio（Layer 0）＋ Graduation Gate** と、既存の **6層ダークファクトリー（2段階パイプライン：Operator L3 PR → 隔離ワーカー L2 PR）** を、実在の 1→10 機能追加（**Credit Rollover & Expiration**）で一気通貫で回した実地レポート。

あわせて、次フェーズ（**Layer 2 LLM 蒸留アシスタント**）の設計インプットとなる **実地摩擦ログ（Friction Log）** を記録する。

---

## 1. フルサイクル実行結果サマリ

| フェーズ | ブランチ / 実行形態 | 実測結果 | 証跡 / KPI |
| :--- | :--- | :--- | :--- |
| **Phase 1: Exploration Studio** | `explore/exp-credit-rollover`（`main` 未マージ・後で `prune`） | 4つの曖昧性（R1: UTC境界, R2: LAW-1/LAW-7両立, R3: open予約時のLAW-2保護, R4: クロスAPI FIFO同期）を `spike/proto.py` で実地検証 | `harness_tax = 0.0x`, Smoke `202.5 ms` PASS |
| **Phase 2: Graduation Gate** | `./factory-ctl graduate --from exp-credit-rollover` | Factory Fit 採算通過（`NetMonthly = \$1,546/mo`, 回収 `3.28 mo`）→ 4層蒸留 → `lint-spec 100/100` | Receipt `e1ac6ebde05a1dc8`, `LAW-9/10`, Holdout種 3件, L3未改変 |
| **Phase 3: Operator L3 PR (1/2)** | `ops/l3-credit-rollover-harness` → **PR #14** (`operator:harness-change`) | NLSpec §2.8・ユビキタス言語・Z3 `LAW-9/10`・Holdout `S10`–`S12` を先行封印（`./factory-ctl seal`） | `OPERATOR_L3_AWAITING_REVIEW`, Z3 `9/9` PASS, Holdout `9/9` PASS |
| **Phase 4: Isolated Worker (2/2)** | `feat/credit-rollover-worker`（`./factory-ctl sandbox-run --apply`） | `holdout/`・`specs/laws/`・`explore/` が**物理不在**の隔離サンドボックス内で `app/**` のみ実装 → 外側検証通過後に自動適用 | Patch 7ファイル (`26,104 B`), Firewall PASS, 総計 `3.18 s` |
| **Phase 5: Outer Full Verification** | Blueprint + Hybrid Semantic + Doctor | Z3 `9/9`（`LAW-9/10` 実装適合性自動有効化）・Holdout `12/12`（`S10`–`S12` 自動有効化）・`ledger.py` `396行 → 331行 (82.8%)` で `HEADROOM_WARNING` & `ARCH-003` 解消 | 4+1 専門レビュー全 `APPROVE`（WARN=0, BLOCK=0）, Receipt 署名済み |

---

## 2. 探索フェーズで事前に潰せた「3つの本質的ドメイン罠」

1. **`LAW-1`（保存則）× `LAW-7`（チーム予算上限）の衝突回避（R2）**:
   - 失効クレジットを `total_granted` から減算すると `LAW-7 (sum(team caps) <= total_granted)` が破綻する。スパイク段階で「失効は `LedgerEntry(kind="expire", delta=-forfeited)` かつ `total_captured += forfeited`（アラート非発火）」と確定できたため、既存 `LAW-1`〜`LAW-8` と 100% 無矛盾に統合できた。
2. **open 状態の予約が繰越クレジットに依存する際の `LAW-2` 破綻防止（R3）**:
   - `balance=100`（うち繰越60）・`reserved=80`・`overdraft=0` で盲目的に失効させると `balance - reserved = -40 < 0` となる罠を探索中に特定し、`expire_rollover_buckets` の事前条件ガード（違反時は `RolloverError`）として `LAW-10` および `S11` へ直接落とし込めた。
3. **`app/core/ledger.py` の 397/400 行肥大化制約の同時解消**:
   - 同一リポ探索により `HEADROOM_WARNING`（99.2%）と `ARCH-003`（`capture_reservation` 127行）を最初から把握できたため、`Pure Core / Shell Sketch` に「`app/core/rollover.py` 新設＋チーム精算ヘルパーの `budgets.py` 移管」を明記。結果、`ledger.py` は `331/400行 (82.8%)` までスリム化し、警告がゼロになった。

---

## 3. 実地で発覚した摩擦ログ（Friction Log → 次期 Layer 2 LLM 蒸留の設計要件）

今回 Layer 1（決定論パーサ）だけで 1 周完走したことで、**机上では気づけなかった 4 つの実地摩擦** が明らかになった。これがそのまま **Layer 2 LLM 蒸留アシスタント** と **Linter 改善** の設計仕様になる。

| # | 実地で遭遇した摩擦 | 根本原因 | 次期（Layer 2 / Linter 改善）での解決策 |
| :-: | :--- | :--- | :--- |
| **F1** | **日本語ドメイン語「未確定予約」で `GRADUATION_BLOCKED_AMBIGUITY` が誤発火** | `spec_linter.py` / `graduation.py` が単純部分一致 `未確定` で曖昧性検出しており、確定済み用語「未確定予約」にヒットした | ① `未確定予約` 等の複合名詞を除外する文脈正規表現へ改善 ② ユビキタス言語チェックで「`open` 状態の予約」等の正式語への統一をサジェスト |
| **F2** | **`laws_draft.py` がプレースホルダ Z3（`x >= 0, x < 0` の恒真証明）しか出せず、Operator が帰納式を手書きした** | Layer 1 決定論蒸留は `LAW-9` の見出しと説明文の抽出までしかできない | **Layer 2 LLM 蒸留** で `findings.md` + `spike/proto.py` から本物の Z3 遷移式を自動合成し、**「恒真証明（Tautology）検知メタチェック」**（変数が制約に含まれない・遷移前後の結合がない式を弾く）をゲート化 |
| **F3** | **`holdout_seeds.py` が辞書リスト止まりで、`S10`–`S12` の Python シナリオ実装は Operator が手書きした** | Layer 1 は箇条書きの抽出のみで、既存 `QuotaPulseService` / `_make_stack()` の呼び出しコードを生成できない | **Layer 2 LLM 蒸留** で既存 `service.py` シグネチャと `findings.md` から実行可能な `S10`–`S12` ドラフトを自動生成し、Operator はレビュー＆`./factory-ctl seal` に集中する構造へ |
| **F4** | **2段階 PR（Operator L3 PR → Worker L2 PR）のローカル切り替え手順が手動** | PR #14（L3）の承認待ち中に Worker（L2）を先行検証する際のブランチ運用・スタック管理が CLI 化されていない | 将来的に `./factory-ctl graduate --open-operator-pr` やスタック実行ガイドを整備 |

---

## 4. Layer 2 評価用ゴールデンデータセット（本実戦の副産物）

本フルサイクルにより、次フェーズ（Layer 2 LLM 蒸留アシスタント）を定量評価するための **入力・正解ペア（Golden Benchmark）** が確定した：
* **入力（Exploration Bundle）**: `exp-credit-rollover`（`explore.yaml`, `hypothesis.md`, `findings.md`, `spike/proto.py`）
* **正解（Golden Ground Truth）**:
  * NLSpec §2.8（`lint-spec 100/100`）
  * Z3 帰納証明 `verify_law9_rollover_bounds` / `verify_law10_rollover_expiry_monotonicity`（`specs/laws/credit_ledger_laws.py`）
  * 隠蔽 Holdout シナリオ `S10` / `S11` / `S12`（`holdout/scenarios.py`）
  * 隔離ワーカー実装（`app/core/rollover.py` 等 7 ファイル、全 12/12 Holdout & 9/9 Z3 通過）
