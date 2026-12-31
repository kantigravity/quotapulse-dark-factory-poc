# QuotaPulse ユビキタス言語定義（Ubiquitous Language）

業務要件・NLSpec・Z3形式仕様・Python実装（`app/core/`）のすべてで以下の用語を厳密に統一する。

| 用語 (Term) | 型 / 識別子 | 定義 |
| :--- | :--- | :--- |
| **Tenant** | `TenantId` (`str`) | B2B契約企業アカウント。データは他Tenantから完全に論理分離される。 |
| **Plan** | `PlanTier` (`free`, `pro`, `enterprise`) | テナントの契約プラン。月間基準クレジット枠とオーバードラフト上限（`overdraft_limit`）を決定する。 |
| **Credit Ledger** | `LedgerAccount` | テナントごとのクレジット残高台帳。すべての増減は追記専用の `LedgerEntry` によって表現される。 |
| **Grant** | `grant_credits` | 契約付与・チャージ・返金によるクレジット増加操作（金額 > 0）。 |
| **Reserve (Hold)** | `reserve_credits` | 非同期AI推論・ジョブ実行前に利用可能残高からクレジットを一時確保する操作。 |
| **Capture (Settle)** | `capture_reservation` | 確保済みクレジットから実消費額を確定させ、余剰分があれば即座に解放する操作。 |
| **Release** | `release_reservation` | 失敗・キャンセルされたジョブの確保済みクレジットを全額利用可能残高へ戻す操作。 |
| **Idempotency Key** | `idempotency_key` (`str`) | 同一リクエストの再送（リトライ・Webhook重複）による二重計上を防ぐ一意キー。 |
| **Invoice** | `Invoice` (`draft` → `issued` → `paid` / `voided`) | 月次または都度請求書。状態遷移は一方向かつ有限状態機械に従う。 |
| **Quota Alert** | `AlertThreshold` (80%, 100%) | 消費率が閾値を超えた際に外部通知（Slack DTU）へ発火される冪等なアラートイベント。 |
| **Rollover Bucket** | `RolloverBucket` | 有効期限（UTC epoch 秒）と残額・失効フラグを持つ繰越クレジット枠。 |
| **Rollover Grant** | `grant_rollover_credits` | 有効期限付き繰越クレジットを台帳残高およびバケットへ冪等付与する操作。 |
| **Rollover Expiry** | `expire_rollover_buckets` | `expires_at_utc <= now_utc` の未消費繰越枠を `LAW-1`/`LAW-2` を保ちつつ不可逆失効させる操作。 |
