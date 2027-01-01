# QuotaPulse ユビキタス言語定義（Minimal Ontology / Ubiquitous Language）

業務要件・NLSpec・Z3形式仕様・Python実装（`app/core/`）のすべてで以下の用語を厳密に統一する。
各用語は **持ち主（Owner）・根拠（Source）・状態（`active` / `deprecated`）・二重時間（有効期間 / 記録日）** を持ち、`deprecated` 用語の NLSpec 混入は `./factory-ctl lint-spec` で自動警告される。

| 用語 (Term) | 型 / 識別子 | 定義 | Owner | Source | Status | Valid Period (valid_from..until / recorded) |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **Tenant** | `TenantId` (`str`) | B2B契約企業アカウント。データは他Tenantから完全に論理分離される。 | `@platform-arch` | `NLSpec §1` / `LAW-6` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Plan** | `PlanTier` (`free`, `pro`, `enterprise`) | テナントの契約プラン。月間基準クレジット枠とオーバードラフト上限（`overdraft_limit`）を決定する。 | `@billing-owner` | `NLSpec §1` / `LAW-2` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Credit Ledger** | `LedgerAccount` | テナントごとのクレジット残高台帳。すべての増減は追記専用の `LedgerEntry` によって表現される。 | `@billing-owner` | `NLSpec §2` / `LAW-1` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Grant** | `grant_credits` | 契約付与・チャージ・返金によるクレジット増加操作（金額 > 0）。 | `@billing-owner` | `NLSpec §2.1` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Reserve (Hold)** | `reserve_credits` | 非同期AI推論・ジョブ実行前に利用可能残高からクレジットを一時確保する操作。 | `@billing-owner` | `NLSpec §2.2` / `LAW-2` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Capture (Settle)** | `capture_reservation` | 確保済みクレジットから実消費額を確定させ、余剰分があれば即座に解放する操作。 | `@billing-owner` | `NLSpec §2.2` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Release** | `release_reservation` | 失敗・キャンセルされたジョブの確保済みクレジットを全額利用可能残高へ戻す操作。 | `@billing-owner` | `NLSpec §2.2` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Idempotency Key** | `idempotency_key` (`str`) | 同一リクエストの再送（リトライ・Webhook重複）による二重計上を防ぐ一意キー。 | `@platform-arch` | `NLSpec §2.3` / `LAW-4` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Invoice** | `Invoice` (`draft` → `issued` → `paid` / `voided`) | 月次または都度請求書。状態遷移は一方向かつ有限状態機械に従う。 | `@billing-owner` | `NLSpec §2.4` / `LAW-5` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Quota Alert** | `AlertThreshold` (80%, 100%) | 消費率が閾値を超えた際に外部通知（Slack DTU）へ発火される冪等なアラートイベント。 | `@platform-arch` | `NLSpec §2.5` | `active` | `2026-11-01..open` (`rec: 2026-11-01`) |
| **Rollover Bucket** | `RolloverBucket` | 有効期限（UTC epoch 秒）と残額・失効フラグを持つ繰越クレジット枠。 | `@billing-owner` | `NLSpec §2.8` / `LAW-9` | `active` | `2026-12-31..open` (`rec: 2026-12-31`) |
| **Rollover Grant** | `grant_rollover_credits` | 有効期限付き繰越クレジットを台帳残高およびバケットへ冪等付与する操作。 | `@billing-owner` | `NLSpec §2.8` / `LAW-9` | `active` | `2026-12-31..open` (`rec: 2026-12-31`) |
| **Rollover Expiry** | `expire_rollover_buckets` | `expires_at_utc <= now_utc` の未消費繰越枠を `LAW-1`/`LAW-2` を保ちつつ不可逆失効させる操作。 | `@billing-owner` | `NLSpec §2.8` / `LAW-10` | `active` | `2026-12-31..open` (`rec: 2026-12-31`) |
| **未確定予約** | `ReservationStatus.OPEN` へ統一推奨 | 業務慣用表現（非ブロッキング表記推奨）。新規仕様では `open` 状態の予約（`ReservationStatus.OPEN`）表記を推奨する。 | `@billing-owner` | `ADR-003 / PR #16` | `alias` | `2026-11-01..open` (`rec: 2027-01-01`) |
| **無料枠超過** | `overdraft_limit` へ統一 | 廃止用語。プラン別許容負残高の厳密定義は `overdraft_limit` を使用すること。 | `@billing-owner` | `NLSpec §2 / LAW-2` | `deprecated` | `2026-11-01..2026-12-31` (`rec: 2027-01-01`) |
| **無制限繰越** | `RolloverBucket` へ統一 | 廃止用語。期限付き繰越枠は必ず `expires_at_utc` を持つ `RolloverBucket` として定義すること。 | `@billing-owner` | `NLSpec §2.8 / LAW-9` | `deprecated` | `2026-11-01..2026-12-31` (`rec: 2027-01-01`) |
