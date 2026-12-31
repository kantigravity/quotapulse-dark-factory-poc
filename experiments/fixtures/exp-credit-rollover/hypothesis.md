# Hypothesis: Credit Rollover & Expiration (`exp-credit-rollover`)

## Problem & Intent (`/in-your-own-words`)
- B2B テナントが月次契約クレジットを使い切れなかった際、未使用分を有効期限付き `RolloverBucket` として次期へ繰り越し、期限の近い枠から FIFO 消費しつつ失効処理まで安全に管理したい。
- Non-Goals: 複数回繰越（ロールオーバーの再繰越）や手動の任意消費順指定（LIFO切替）は今回スコープ外。

## Vocabulary Draft (`/reframe`)
- `RolloverBucket`: 有効期限（UTC epoch 秒）と残額を持つ繰越クレジット枠。
- `FIFO Drawdown`: 失効期限が最も早い有効バケットから順に消費する引当方式。
- `Forfeiture Guard`: 未確定予約（`reserved`）が依存する繰越枠を失効させて `LAW-2`（オーバードラフト上限）を破ることを防ぐ事前条件。

## Kill Criteria（捨てる条件）
- 失効処理が既存 `LAW-1`（保存則）や `LAW-7`（チーム予算上限）と両立不能、または `app/core/ledger.py`（現在 397/400 行）を肥大化させずに組み込めない場合は再設計または棄却する。

## Open Ambiguities（探索中にプロトタイプで決める問い）
- AMBIGUITY-R1: `expires_at_utc == now_utc` の境界は有効か失効済みか？
- AMBIGUITY-R2: 失効クレジットを `balance` から引くとき、`LAW-1 (balance == total_granted - total_captured)` と `LAW-7 (sum(team caps) <= total_granted)` をどう両立するか？
- AMBIGUITY-R3: `reserved > 0` の状態で繰越バケットが期限到達したとき、失効させてよいか（`LAW-2` 違反リスク）？
- AMBIGUITY-R4: 既存の `capture_reservation` / `capture_team_reservation` が呼ばれた際、繰越残高は自動連動すべきか？
