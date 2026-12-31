# Findings Log: Credit Rollover & Expiration (`exp-credit-rollover`)

> プロトタイプ（`spike/proto.py`）で R1〜R4 の4つの曖昧性を実地検証し、確定した仕様・不変条件・クロスAPI規約を記録。

## Functional Summary
- テナントに有効期限付き繰越クレジット枠 `RolloverBucket(bucket_id, initial_amount, remaining, expires_at_utc, expired=False)` を付与・失効・FIFO消費する機能を追加する。
- Pure Core モジュール `app/core/rollover.py`（副作用・I/O・システム時刻呼び出しゼロ、400行以下）および `app/core/types.py` に `RolloverBucket`・`RolloverError`（`DomainError` のサブクラス）と `TenantState.rollover_buckets: Tuple[RolloverBucket, ...] = ()` を追加する。
- Core 純粋関数（`app/core/rollover.py`）:
  - `grant_rollover_credits(state, bucket_id, amount, expires_at_utc, idempotency_key) -> Tuple[TenantState, RolloverBucket, bool]`（`amount > 0`、`expires_at_utc > 0`、`idempotency_key` 必須で冪等。`ledger.grant_credits` を経由し `balance` と `total_granted` を同期更新）
  - `consume_rollover_fifo(buckets, actual_amount, now_utc=0) -> Tuple[Tuple[RolloverBucket, ...], int]`（`not expired` かつ `expires_at_utc > now_utc` のバケットを `(expires_at_utc, bucket_id)` 昇順で FIFO 控除）
  - `expire_rollover_buckets(state, now_utc, idempotency_key) -> Tuple[TenantState, int, bool]`（`expires_at_utc <= now_utc` の未失効バケットを一括失効。`balance - total_forfeit - reserved < -overdraft_limit` の場合は `RolloverError` で禁止遷移として拒否し、許可時は `balance -= total_forfeit`・`total_captured += total_forfeit`・`LedgerEntry(kind="expire", delta=-total_forfeit)` を記録）
- Imperative Shell（`app/shell/repository.py`, `app/shell/service.py`）:
  - SQLite で `rollover_buckets` を永続化・復元し、`QuotaPulseService` にスレッドセーフな `grant_rollover_credits`・`expire_rollover_buckets`（および `capture_reservation` / `capture_team_reservation` の任意 `now_utc: int = 0` 引数）を公開する。

## Decisions
- **R1（UTC 境界規則）**: 有効期限および月次リセット境界は `UTC 00:00` 基準の整数 UTC epoch 秒（`expires_at_utc`, `now_utc`）で表し、`expires_at_utc <= now_utc` を失効済み、`expires_at_utc > now_utc` のみ有効とする（Pure Core での `time` / システム時計呼び出しは全面禁止）。
- **R2（保存則 LAW-1 と LAW-7 の両立）**: 失効クレジットの消却は `total_granted` を減算せず（`LAW-7` 維持）、`LedgerEntry(kind="expire", delta=-forfeited)` と `total_captured += forfeited` として記帳することで `LAW-1 (balance == total_granted - total_captured)` を全遷移で保存する（失効は利用アラートを発火しない）。
- **R3（open 状態の予約保護ガード）**: 失効による残高減算が `LAW-2 (balance - reserved >= -overdraft_limit)` を破る場合は部分失効させず `RolloverError` で明示拒否する。
- **端数丸め規則**: 繰越上限算出を含む課金端数は既存方針どおり `floor`（切り捨て）を採用する。

## Ubiquitous Language
- `RolloverBucket` (`RolloverBucket`): 有効期限（UTC epoch 秒）と残額・失効フラグを持つ繰越クレジット枠。
- `RolloverGrant` (`grant_rollover_credits`): 有効期限付き繰越クレジットを台帳残高およびバケットへ冪等付与する操作。
- `RolloverExpiry` (`expire_rollover_buckets`): `expires_at_utc <= now_utc` の未消費繰越枠を `LAW-1`/`LAW-2` を保ちつつ不可逆失効させる操作。
- `Tenant` (`TenantId`): 既存用語と整合（テナント分離を維持）。

## Cross-API & Invariants
- **LAW-9 (Rollover Non-Negativity & Cap Bound)**: 任意の繰越バケットについて `0 <= bucket.remaining <= bucket.initial_amount`、かつ全未失効バケット残高合計 `sum(b.remaining for b in rollover_buckets if not b.expired) <= max(0, balance)`（オーバードラフトでない通常残高範囲内）。
- **LAW-10 (Rollover Expiry Monotonicity & LAW-2 Safety)**: `expired == True` のバケットは必ず `remaining == 0` であり再復活・消費不能。また `expire_rollover_buckets` は `(balance - total_forfeit) - reserved >= -overdraft_limit` を満たす場合のみ遷移を許可する。
- **クロスAPI整合性ルール**: 既存の `ledger.capture_reservation` および `budgets.capture_team_reservation` が呼ばれた際も、単一ソースとして `rollover.consume_rollover_fifo` を経由し、`RolloverBucket.remaining`・`balance`・`TeamBudget.spent` が同期更新されること（二重控除および `RolloverBucket` 取り残しリーク禁止）。

## Failure Cases (Holdout Seeds)
- `S10_rollover_fifo_and_utc_expiry`: 異なる期限の2バケットに対して FIFO 順で消費され、`expires_at_utc == now_utc` の境界で正確に失効・SQLite 永続化・冪等リプレイが成立すること。
- `S11_rollover_open_reservation_law2_guard`: open 状態の予約が繰越残高に依存している状態で `expire_rollover_buckets` を呼ぶと `RolloverError` で拒否されて `LAW-2` が守られ、予約解放後の失効は成功し `LAW-1` が保存されること。
- `S12_rollover_cross_api_team_capture_sync`: チーム予算予約の確定（`capture_team_reservation` および直接 `capture_reservation`）で `RolloverBucket.remaining` と `TeamBudget.spent` が同期し、かつ `verify_state_invariants` がエラーゼロであること。

## External Dependencies (DTU)
- 既存 Slack DTU への追加依存なし（失効処理は課金使用率アラートを発火しない）。

## Pure Core / Shell Sketch
- **重要な既存制約**: `app/core/ledger.py` が現在 `397/400行 (99.2%)` で `HEADROOM_WARNING`・`ARCH-003` (`capture_reservation` 127行) が出ているため、繰越ロジックは必ず独立モジュール `app/core/rollover.py` に配置し、あわせて `capture_reservation` のチーム精算ブロックを `app/core/budgets.py` のヘルパーへ移管して `ledger.py` を 360 行未満・110 行未満へスリム化する。
- Imperative Shell (`app/shell/repository.py`, `app/shell/service.py`): JSON 永続化スキーマに `rollover_buckets`（後方互換デフォルト `[]`）を追加し、スレッドロック下で純粋関数を呼び出す。
