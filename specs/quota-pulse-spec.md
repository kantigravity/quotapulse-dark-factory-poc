# NLSpec: QuotaPulse — B2B API 従量課金・クレジット台帳SaaS

## 1. プロダクト概要（実証対象SaaS）
**QuotaPulse** は、AI API やデータ処理基盤を提供する B2B SaaS 企業向けの「マルチテナント従量課金・クレジット台帳・請求管理バックエンド＆管理コンソール」である。

### なぜこのSaaSをダークファクトリー実証対象に選んだか
1. **数学的不変条件が明確**: 残高保存則・非負制約・二重課金防止・状態遷移など、形式検証（Z3 / Bend 2）と Property-Based Testing が最大限に活きる。
2. **外部SaaS依存がある**: Stripe（決済・Webhook）および Slack（閾値アラート）への外部依存を持ち、**Digital Twin Universe (DTU)** による高頻度カオス検証の有効性を測定できる。
3. **仕様の曖昧さが起きやすい業務領域を含む**: プラン変更時の日割り（プロレーション）や月次リセットのタイムゾーン解釈など、**ダークファクトリーが苦手とする領域（人間ストップゲートの必要性）** も同時に実証できる。

## 2. 機能要件（Functional Specification）
1. **テナント登録 (`POST /tenants`)**:
   - プラン (`free`: overdraft=0, `pro`: overdraft=100, `enterprise`: overdraft=1000) と初期クレジットを指定して作成。
2. **クレジット付与 (`POST /tenants/{id}/grants`)**:
   - `amount > 0` かつ `idempotency_key` 必須。同一キーの再送は既存結果を返し残高を二重加算しない。
3. **クレジット確保 (`POST /tenants/{id}/reservations`)**:
   - `amount > 0`、`idempotency_key` 必須。
   - 利用可能残高 `available = balance - reserved` に対して `available - amount >= -overdraft_limit` を満たす場合のみ確保成功。不足時は `409 Conflict` (`InsufficientCreditsError`)。
4. **確定消費 (`POST /tenants/{id}/reservations/{res_id}/capture`)**:
   - 確保状態が `open` の場合のみ確定可能。`actual_amount` は `0 <= actual_amount <= reserved_amount` でなければならない。
   - 確定時、`balance -= actual_amount`、`reserved -= reserved_amount`、状態は `captured` に遷移。
   - 消費率が 80% または 100% に到達した場合、Slack DTU へアラート送信（同一請求期間・同一閾値につき1回のみ）。
5. **確保解放 (`POST /tenants/{id}/reservations/{res_id}/release`)**:
   - 確保状態が `open` の場合のみ解放可能。`reserved -= reserved_amount`、状態は `released` に遷移。
6. **請求書発行・決済 (`POST /tenants/{id}/invoices`, `POST /invoices/{id}/issue`, `POST /webhooks/stripe`)**:
   - 状態遷移: `draft` → `issued` → `paid` または `voided` のみ許可。
   - Stripe DTU で PaymentIntent を作成し、Webhook (`invoice.payment_succeeded`) 受信で `paid` へ遷移（重複Webhookでも冪等）。
   - `paid` 済み請求書の `void` は禁止（Credit Note が必要）。

## 3. 絶対に破ってはならない不変条件（Formal Laws）
- **LAW-1 (Conservation)**: 任意の操作列のあと、`balance == sum(grants) - sum(captured_actuals)` が常に成立する。
- **LAW-2 (Bounded Overdraft)**: 任意の時点で `balance - reserved >= -overdraft_limit` かつ `reserved >= 0`。
- **LAW-3 (Reservation Integrity)**: `reserved == sum(open_reservations.amount)` かつ `0 <= actual_amount <= reserved_amount`。
- **LAW-4 (Idempotency)**: 同一 `idempotency_key` の再適用は状態 `(balance, reserved, entries)` を一切変化させない。
- **LAW-5 (Invoice Monotonicity)**: 終端状態 (`paid`, `voided`) から他の状態への遷移は数学的に到達不能である。
- **LAW-6 (Tenant Isolation)**: テナントAに対する操作はテナントBの状態を一切参照・変更しない。

## 4. 仕様の曖昧点と意思決定ログ（検証実験用）
- **AMBIGUITY-1 (日割り返金丸め規則 — PR #1 にて明確化案を提示)**: 月途中で `pro` から `free` へダウングレードする際の余剰クレジット返金計算は、基本ポリシーとして `floor`（1セント未満切り捨て）を採用し、不正なポリシー文字列は `InvalidAmountError` で明示拒否する（L2人間ストップゲート承認対象）。
- **AMBIGUITY-2 (タイムゾーン境界)**: 月次クレジット枠リセット基準時刻（UTC 00:00 vs テナント契約地域 JST 00:00）— 未確定（要業務承認）。
