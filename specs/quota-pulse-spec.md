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

## 3. 絶対に破ってはならない不変条件（Formal Laws）
- **LAW-1 (Conservation)**: 任意の操作列のあと、`balance == sum(grants) - sum(captured_actuals)` が常に成立する。
- **LAW-2 (Bounded Overdraft)**: 任意の時点で `balance - reserved >= -overdraft_limit` かつ `reserved >= 0`。
- **LAW-3 (Reservation Integrity)**: `reserved == sum(open_reservations.amount)` かつ `0 <= actual_amount <= reserved_amount`。
- **LAW-4 (Idempotency)**: 同一 `idempotency_key` の再適用は状態 `(balance, reserved, entries)` を一切変化させない。
- **LAW-5 (Invoice Monotonicity)**: 終端状態 (`paid`, `voided`) から他の状態への遷移は数学的に到達不能である。
- **LAW-6 (Tenant Isolation)**: テナントAに対する操作はテナントBの状態を一切参照・変更しない。
- **LAW-7 (Team Budget Allocation Cap)**: 任意の時点で `sum(team.cap_credits for team in team_budgets) <= total_granted`。
- **LAW-8 (Team Spend & Reservation Bound)**: 任意のチームについて `team.spent >= 0`、`team.reserved >= 0`、かつ `team.spent + team.reserved <= team.cap_credits`。

## 4. 確定済みビジネス意思決定ログ（課金・運用ポリシー）
- **日割り返金丸め規則（PR #1 承認済み）**: 月途中で `pro` から `free` へダウングレードする際の余剰クレジット返金計算は `floor`（1セント未満切り捨て）を採用し、不正なポリシー文字列は `InvalidAmountError` で明示拒否する。
- **タイムゾーン境界（承認済み）**: 月次クレジット枠リセットおよび請求期間境界は `UTC 00:00` を基準とする。

