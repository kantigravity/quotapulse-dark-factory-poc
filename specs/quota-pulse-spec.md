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
7. **チーム単位のサブ予算枠管理（Team Sub-Budgets）**:
   - テナント内に名前付きチーム予算 `TeamBudget(team_id, cap_credits, reserved=0, spent=0)` を割り当て、チーム別の上限付きクレジット予約・確定・解放を行う。
   - **Pure Core モジュール**: `app/core/budgets.py`（副作用・I/O禁止、400行以下）および `app/core/types.py` に `TeamBudget`・`TeamBudgetError`（`DomainError` のサブクラス）と `TenantState.team_budgets: Tuple[TeamBudget, ...] = ()`、`Reservation.team_id: str = ""` を追加する。
   - **Core 純粋関数 (`app/core/budgets.py`)**:
     - `allocate_team_budget(state, team_id, cap_credits, idempotency_key) -> Tuple[TenantState, TeamBudget, bool]`
     - `reserve_team_credits(state, team_id, reservation_id, amount, idempotency_key) -> Tuple[TenantState, Reservation, bool]`
     - `capture_team_reservation(state, reservation_id, actual_amount, idempotency_key) -> Tuple[TenantState, Tuple[AlertEvent, ...], bool]`（チーム消費率90%以上で期間・チームごとに1回 `AlertEvent` を返却）
     - `release_team_reservation(state, reservation_id, idempotency_key) -> Tuple[TenantState, bool]`
   - **クロスAPI整合性ルール（既存APIとの相互作用）**:
     - チーム紐づき予約（`Reservation.team_id != ""`）に対して既存の `ledger.capture_reservation` / `ledger.release_reservation` が直接呼ばれた場合でも、必ず `TeamBudget.reserved` / `TeamBudget.spent` および90%チームアラートが同期更新される Single Source of Truth 構造を維持する（`team.reserved` リーク禁止）。
   - **Imperative Shell (`app/shell/repository.py`, `app/shell/service.py`)**:
     - SQLite で `team_budgets` と `Reservation.team_id` を永続化・復元し、`QuotaPulseService` にスレッドセーフな4メソッド（`allocate_team_budget`, `reserve_team_credits`, `capture_team_reservation`, `release_team_reservation`）を公開する。

8. **繰越クレジットと有効期限管理（Credit Rollover & Expiration — Graduated from `exp-credit-rollover`, Receipt `e1ac6ebde05a1dc8`）**:
   - テナント内に有効期限（整数 UTC epoch 秒）付き繰越クレジット枠 `RolloverBucket(bucket_id, initial_amount, remaining, expires_at_utc, expired=False)` を付与・FIFO消費・不可逆失効する。
   - **Pure Core モジュール**: `app/core/rollover.py`（副作用・I/O・システム時刻呼び出し禁止、400行以下）および `app/core/types.py` に `RolloverBucket`・`RolloverError`（`DomainError` のサブクラス）と `TenantState.rollover_buckets: Tuple[RolloverBucket, ...] = ()` を追加する。また `app/core/ledger.py` の肥大化（397/400行）を防ぐため、チーム精算ヘルパーの分離を併用して 360 行未満・関数 110 行未満を維持する。
   - **Core 純粋関数 (`app/core/rollover.py`)**:
     - `grant_rollover_credits(state, bucket_id, amount, expires_at_utc, idempotency_key) -> Tuple[TenantState, RolloverBucket, bool]`（`amount > 0`、`expires_at_utc > 0`、`idempotency_key` 必須で冪等。`ledger.grant_credits` 経由で `balance` と `total_granted` を同期更新）
     - `consume_rollover_fifo(buckets, actual_amount, now_utc=0) -> Tuple[Tuple[RolloverBucket, ...], int]`（`not expired` かつ `expires_at_utc > now_utc` のバケットを `(expires_at_utc, bucket_id)` 昇順で FIFO 控除し、更新済みバケット列と繰越充当額を返却）
     - `expire_rollover_buckets(state, now_utc, idempotency_key) -> Tuple[TenantState, int, bool]`（`expires_at_utc <= now_utc` の未失効バケットを一括失効。`balance - total_forfeit - reserved < -overdraft_limit` の場合は `RolloverError` で禁止遷移として拒否し、許可時は `balance -= total_forfeit`・`total_captured += total_forfeit`・`LedgerEntry(kind="expire", delta=-total_forfeit)` を記録する。失効処理は利用アラートを発火しない）
   - **クロスAPI整合性ルール（既存APIとの相互作用）**:
     - 既存の `ledger.capture_reservation(..., now_utc=0)` および `budgets.capture_team_reservation(..., now_utc=0)` が呼ばれた際も、単一ソースとして `rollover.consume_rollover_fifo` を経由し、`RolloverBucket.remaining`・`balance`・`TeamBudget.spent` が同期更新されること（二重控除および `RolloverBucket` 取り残しリーク禁止）。
   - **Imperative Shell (`app/shell/repository.py`, `app/shell/service.py`)**:
     - SQLite で `rollover_buckets` を後方互換永続化・復元し、`QuotaPulseService` にスレッドセーフな `grant_rollover_credits`・`expire_rollover_buckets` および `capture_reservation(..., now_utc=0)` / `capture_team_reservation(..., now_utc=0)` を公開する。

## 3. 絶対に破ってはならない不変条件（Formal Laws）
- **LAW-1 (Conservation)**: 任意の操作列のあと、`balance == sum(grants) - sum(captured_actuals)` が常に成立する（失効消却 `kind="expire"` を含む）。
- **LAW-2 (Bounded Overdraft)**: 任意の時点で `balance - reserved >= -overdraft_limit` かつ `reserved >= 0`。
- **LAW-3 (Reservation Integrity)**: `reserved == sum(open_reservations.amount)` かつ `0 <= actual_amount <= reserved_amount`。
- **LAW-4 (Idempotency)**: 同一 `idempotency_key` の再適用は状態 `(balance, reserved, entries)` を一切変化させない。
- **LAW-5 (Invoice Monotonicity)**: 終端状態 (`paid`, `voided`) から他の状態への遷移は数学的に到達不能である。
- **LAW-6 (Tenant Isolation)**: テナントAに対する操作はテナントBの状態を一切参照・変更しない。
- **LAW-7 (Team Budget Allocation Cap)**: 任意の時点で `sum(team.cap_credits for team in team_budgets) <= total_granted`。
- **LAW-8 (Team Spend & Reservation Bound)**: 任意のチームについて `team.spent >= 0`、`team.reserved >= 0`、かつ `team.spent + team.reserved <= team.cap_credits`。
- **LAW-9 (Rollover Non-Negativity & Cap Bound)**: 任意の繰越バケットについて `0 <= bucket.remaining <= bucket.initial_amount`、かつ全未失効バケット残高合計は `max(0, balance)` 以下。
- **LAW-10 (Rollover Expiry Monotonicity & LAW-2 Safety)**: `expired == True` のバケットは必ず `remaining == 0` かつ再復活・消費不能であり、`expire_rollover_buckets` は `(balance - total_forfeit) - reserved >= -overdraft_limit` を満たす場合のみ遷移を許可する。

## 4. 確定済みビジネス意思決定ログ（課金・運用ポリシー）
- **日割り返金丸め規則（PR #1 承認済み）**: 月途中で `pro` から `free` へダウングレードする際の余剰クレジット返金計算は `floor`（1セント未満切り捨て）を採用し、不正なポリシー文字列は `InvalidAmountError` で明示拒否する。
- **タイムゾーン境界（承認済み）**: 月次クレジット枠リセットおよび請求期間境界は `UTC 00:00` を基準とする。
- **繰越クレジット失効・消費方針（`exp-credit-rollover` 昇格承認）**: 消費順序は FIFO（`(expires_at_utc, bucket_id)` 昇順）、有効期限判定は `expires_at_utc <= now_utc` を失効済みとし、`LAW-1`/`LAW-7` 保存のため失効消却は `total_captured` 加算（`kind="expire"`）かつ `LAW-2` 違反時は `RolloverError` で明示拒否する。

