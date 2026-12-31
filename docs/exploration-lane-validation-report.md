# Exploration Studio & Graduation Gate 実証検証レポート（ADR-003）

`quotapulse-dark-factory-poc`（6層ダークファクトリー量産基盤）の前段として実装した **Layer 0: Exploration Studio（探索レーン）** および **Graduation Gate（仕様蒸留ゲート）** の実地検証結果を記録する。

---

## 1. 実装したコンポーネント（疎結合構成）

| コンポーネント | 役割 | 工場本体との結合度 |
| :--- | :--- | :--- |
| `factory/explore.py` | Exploration Bundle（`explore.yaml`, `hypothesis.md`, `findings.md`, `spike/`）生成・TTL管理・ゼロハーネスタックス検証・Holdout物理除外探索サンドボックス・プロンプト雛形（`/in-your-own-words`, `/reframe`） | **疎結合（Factory非依存）** |
| `factory/graduation.py` | §7.2 経済モデルによる Factory Fit 3分岐判定（`KILL` / `THIN_SHIP` / `GRADUATE_TO_FACTORY`）・4層仕様蒸留・`spec_linter 100/100` ゲート・SHA-256 署名付き `graduation_receipt.json` 発行（`--from <path>` で同一リポ 1→10 と別リポ 0→1 両対応） | **入力契約のみ結合（アダプタ）** |
| 境界・隔離拡張 | `boundary-policy.json`（`mainForbiddenPrefixes: ["explore/"]`・SHA-256再封印）、`factory_runner.py`（`MAIN_POLLUTION_GUARD`）、`sandbox.py`（`IGNORED_TOP_DIRS` に `"explore"` 追加）、`factory_mcp_server.py`（`E_EXPLORE_BLOCKED_ON_MAIN`）、`project_generator.py`（`--from-explore` 対応）、`cli.py`（`explore` / `graduate` / `doctor` TTL診断） | 最小侵襲 |
| `specs/adr/003-exploration-lane-and-graduation-gate.md` | 設計意思決定記録（ADR-003） | 仕様層 |

---

## 2. 自動実証実験結果（全35実験オールグリーン）

`./factory-ctl verify-all --full` により、既存 28 実験（`E1`–`E6`［7故障注入］＋`T1`–`T5`＋`SD1`–`SD6`＋`MQ1`–`MQ5`＋`C1`–`C5`）に新設 7 実験（`EX1`–`EX7`）を加えた **全 35 実験** がリグレッションゼロで通過した（28 pytest 項目 `45.42s`、`EX1`–`EX7` 単体 `0.63s`）。

| 実験 ID | 検証内容 | 実測結果 |
| :---: | :--- | :---: |
| **`EX1`** | 禁止import（`os`, `sqlite3`, `subprocess`, `random`）・460行超・曖昧仮説を含む `spike/` に対するゼロ・ハーネスタックス通過、および `app/core/` 越境・シンボリックリンク脱出の即時阻止 | **PASS**（`harness_tax=0.0`, 越境・symlink 即 `BLOCK`） |
| **`EX2`** | `MAIN_POLLUTION_GUARD`: `explore/**` を含む変更で `factory_runner` を実行した際、`agent` だけでなく `operator` でも `EXPLORE_ARTIFACT_ON_MAIN` で強制遮断（MCP も `E_EXPLORE_BLOCKED_ON_MAIN`） | **PASS** |
| **`EX3`** | 双方向物理隔離: ①探索サンドボックスから `holdout/`・`specs/laws/` が物理不在（`specs/`・`dtu/` は Read-Only 参照可、`app/` 書き込みは `PermissionError`） ②量産 `sandbox-run` から `explore/` が物理不在 | **PASS** |
| **`EX4`** | Factory Fit 経済ゲート 3 分岐: `kill_criteria_triggered` → `KILL`、単発低頻度 ($N_{\text{dark}}=8, S=1$, 非クリティカル) → `THIN_SHIP`（`NetMonthly < 0`）、高頻度コア ($N_{\text{dark}}=40, S=3, B_{\text{inc}}=\$500$) → `GRADUATE_TO_FACTORY` | **PASS** |
| **`EX5`** | シフトレフト昇格ブロック: `findings.md` に未解決 `TODO` や必須項目欠落が残る状態で `graduate` を実行すると `GRADUATION_BLOCKED_AMBIGUITY` で拒否され Receipt 非発行 | **PASS** |
| **`EX6`** | 1→10 仕様蒸留＆L3非改変: 完備された `findings.md` から NLSpec差分（`lint-spec 100/100`）・語彙衝突監査・Z3法則ドラフト・Holdout種・SHA-256 Receipt を生成し、`holdout/manifest.sha256` と `specs/` が完全無傷 | **PASS** |
| **`EX7`** | 0→1 外部リポ昇格（`--from-explore`）＋ TTL 衛生管理: 外部ディレクトリの 0→1 バンドルから新品ダークファクトリーを生成（`app-spec.md` `100/100`・封印正常）、および期限切れバンドルの検知・dry-run・archive 移動 | **PASS** |

---

## 3. 実地 E2E トライアル実測値（Trial A / Trial B）

### Trial A: 1→10 既存サービス機能探索（QuotaPulse「繰越クレジット & 有効期限」）

| ステップ | コマンド / 操作 | 実測結果 | 所要時間 |
| :--- | :--- | :--- | :---: |
| 1. 探索開始 | `./factory-ctl explore init exp-credit-rollover --mode feature --ttl 14` | Bundle 4ファイル生成 | `118.6 ms` |
| 2. 使い捨て試作＋確認 | FIFO 消費・UTC 00:00 境界スパイク（`import os, datetime` 使用）＋ `explore check --smoke` | **PASS**（`harness_tax = 0.0`） | `314.8 ms` |
| 3. `main` 直入れ耐性 | `./factory-ctl run --changed explore/exp-credit-rollover/spike/proto.py` | **BLOCK**（`EXPLORE_ARTIFACT_ON_MAIN`） | — |
| 4. 未確定での早計昇格 | `findings.md` に `TODO` 残存のまま `graduate` | **BLOCK**（`GRADUATION_BLOCKED_AMBIGUITY`, 6 blockers） | — |
| 5. 仕様蒸留＆昇格 | 実触で確定した FIFO・`floor`・`UTC 00:00`・クロスAPI規約を記入し `graduate` | **GRADUATED**（`lint-spec 100/100`, `NetMonthly=\$1,546/mo`, 回収 `3.28 mo`, `LAW-9/10`, Holdout種 2件, Receipt `ad6b6f075c1f289d`, 生成 Z3 `all_proved=True`） | `123.5 ms` |
| 6. 衛生管理 | `status: graduated` 後に `./factory-ctl explore prune --apply` | `.factory-runs/explore-archive/` へ安全アーカイブ、`explore/` 汚染 0 件 | — |

### Trial B: 0→1 外部リポ探索 → 新品ダークファクトリー立ち上げ（`EntitlementGuard`）

| ステップ | コマンド / 操作 | 実測結果 | 所要時間 |
| :--- | :--- | :--- | :---: |
| 1. 外部 0→1 探索初期化 | `./factory-ctl explore init exp-entitlement-guard --mode greenfield --dest /tmp/...` | 外部ディレクトリへ独立生成 | `112.7 ms` |
| 2. 赤字案件の投入阻止 | $N_{\text{dark}}=8, S=1$, 非クリティカルで `graduate --from` | **`THIN_SHIP_RECOMMENDED`**（赤字工場化を防止） | — |
| 3. 昇格＆工場新設 | $N_{\text{dark}}=32, S=4, B_{\text{inc}}=\$500$＋`findings.md` 確定後に `new-project --from-explore` | 蒸留済み `app-spec.md` / `ubiquitous-language.md` / `graduation_seeds.py` / Receipt 付きで独立工場を生成 | `123.1 ms` |
| 4. クリーンルーム起動 | 新工場で `init` → `doctor` → `lint-spec` → `blueprint` | `doctor healthy=True`, **`lint-spec 100/100`**, **`AUTO_MERGE_APPROVED_DARK`** | `778.2 ms` |

---

## 4. 検証から得られた実務的知見

1. **「探索の速度（`0.0x`）」と「量産の規律（`100/100`＋L3封印）」は、双方向隔離＋蒸留ゲートで完全に両立する**
   - 探索開始〜スモーク稼働まで **0.43 秒**、仕様蒸留＆100点検査まで **0.12 秒**。探索中のストレスをほぼゼロにしつつ、`main` 汚染・Holdout リーク・スパイクコードの量産混入をすべて **0 件** に抑え込めた。
2. **「机上で NLSpec を書く苦痛」が「触って決めたことを `findings.md` に箇条書きして蒸留する体験」へ転換された**
   - 特に Trial A で `app/core/ledger.py` が 396/400 行（99%）に達している事実に探索中から気づき、`Pure Core / Shell Sketch` に「`app/core/rollover.py` へ分離」と明記して蒸留できた点は、1→10 同一リポ探索ならではの大きな利点だった。
3. **残る限界と次のステップ**
   - 現行の `laws_draft.py` は Z3 スケルトン生成まで（実ドメイン遷移式の記述は Operator L3 PR で人間または補助LLMが詰める前提）。Layer 2（LLM 蒸留アシスタント）を接続すれば、Z3 制約式と Holdout シナリオ実装案まで自動補完できる。
   - 今回 `explore.py` / `graduation.py` を追加したことで単体リポの見かけの Harness Tax は `4.33x → 5.44x` に増えたが、増分（プラットフォーム層）は `new-project` 経由で複数サービスに償却されるため、$S \ge 3\sim5$ 展開時の実効効率は変わらない。
