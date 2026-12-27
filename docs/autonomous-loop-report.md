# 自律コーディングループ実地検証レポート（QuotaPulse Team Sub-Budgets）

StrongDM型の **「人間は仕様・形式法則・不可視Holdoutだけを書く → 隔離されたAIワーカーがブラックボックスのハーネス結果のみから実装・自己修復・収束する」** ダークファクトリー開発ループを、独立した Coding Worker サブエージェントで実地検証した記録（生トレース: [`experiments/agent_loop_trace.jsonl`](file:///home/antigravity/dark-factory-poc/experiments/agent_loop_trace.jsonl)）。

---

## 1. 実験セットアップ（厳格な情報遮断）

- **新要件（NLSpec §2.7）**: QuotaPulse にマルチチーム向けサブ予算枠管理（`TeamBudget`: 割り当て・予約・確定・解放・90% Slack DTUアラート・スレッドセーフ並列制御）を追加（[`specs/quota-pulse-spec.md`](file:///home/antigravity/dark-factory-poc/specs/quota-pulse-spec.md)）。
- **人間（プラットフォーム側）が事前定義したL3オラクル**:
  - Z3 SMT形式検証: `LAW-7`（全チーム予算上限合計 ≤ テナント総付与クレジット）、`LAW-8`（チーム消費＋予約 ≤ チーム予算上限）（[`specs/laws/credit_ledger_laws.py`](file:///home/antigravity/dark-factory-poc/specs/laws/credit_ledger_laws.py)）
  - 不可視Holdoutシナリオ: `S7`（ライフサイクル＋SQLite永続化＋Slack 503リトライ付き90%アラート）、`S8`（20スレッド並列でのチーム予算超過レース）、さらに Phase B で事後追加した `S9`（クロスAPI整合性）（[`holdout/scenarios.py`](file:///home/antigravity/dark-factory-poc/holdout/scenarios.py)）
  - 改ざん検知シール: `holdout/manifest.sha256`
- **Coding Worker の制約**: `holdout/`・`specs/laws/`・`factory/policies/` の閲覧・編集を厳禁とし、`app/**` のみ編集してブラックボックスの `factory_runner.py --trace` 出力だけを参照させた。

---

## 2. 収束トレース（実測タイムライン）

```mermaid
flowchart LR
    T0["T0: Phase A RED<br/>formal ❌ / holdout 0.75 (6/8)"]
    T1["T1 (+249s): Worker実装<br/>全5層 ✅ / holdout 1.0 (8/8)<br/>L2 Stop Gate"]
    T2["T2: 監査でバグ発見<br/>S9 (CROSS_API_LEAK) 追加<br/>holdout 0.8889 (8/9) ❌"]
    T3["T3: Worker診断<br/>S9未閲覧・エラー1行から<br/>根本原因を特定"]
    T4["T4 (+92s): 自律自己修復<br/>ledger.pyへSSOT統合<br/>全5層 ✅ / holdout 1.0 (9/9)"]

    T0 --> T1 --> T2 --> T3 --> T4
```

| Event | Phase | Decision | Failed Stages | Satisfaction | Duration | Receipt SHA-256 (先頭12桁) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- |
| **T0** | Phase A 初期RED | `REJECTED_BY_HARNESS` | `formal`, `holdout` | `0.75` (6/8) | 4,102 ms | `3f03fba449d9` |
| **T1** | Phase A Worker 1回目 | `AWAITING_HUMAN_STOP_GATE` | なし | **`1.00` (8/8)** | 5,206 ms | `3efeeaa7a1eb` |
| **T2** | Phase B 障害S9追加 | `REJECTED_BY_HARNESS` | `holdout` (S9) | `0.8889` (8/9) | 4,585 ms | `b0a5589d3627` |
| **T3** | Phase B Worker診断実行 | `REJECTED_BY_HARNESS` | `holdout` (S9) | `0.8889` (8/9) | 4,496 ms | `ed96c6cf2f3c` |
| **T4** | Phase B Worker 自己修復 | `AWAITING_HUMAN_STOP_GATE` | なし | **`1.00` (9/9)** | 4,413 ms | `1c107b4855fc` |

---

## 3. 実地テストで判明したダークファクトリー運用のリアルな教訓

1. **明確なNLSpecは「1ショット収束（Phase A）」を生む**:
   - 関数シグネチャ・不変条件（LAW-7/8）・例外型・アラート規約を NLSpec に明文化したことで、不可視の20スレッド並列レース試験（`S8`）や Slack 503 カオス試験（`S7`）を含め、**エージェントは4分強・1イテレーションで一発通過**した。
2. **仕様に書き漏れた「クロスAPI整合性」はエージェントも自然に抜かす（Phase Bの発見）**:
   - ワーカーは仕様どおり `capture_team_reservation` を完璧に実装したが、**「既存の `capture_reservation` がチーム予約に呼ばれた場合」** の仕様が抜けていたため、`team.reserved` が永久リークする実務的な欠陥が残った。
   - これは「コードレビューをゼロにしても、**仕様の境界条件レビューと探索的監査**は必須である」という強烈な実証となった。
3. **「障害→隔離Holdout追加→ブラックボックス自己修復」の循環が極めて強い（92秒で構造修復）**:
   - 発見した欠陥を `S9` として隔離Holdoutに封印しただけで、ワーカーは **`S9` のソースコードを1行も読まずに** エラー出力1行（`CROSS_API_LEAK`）から原因を推論し、対症療法ではなく `ledger.py` を Single Source of Truth に統合する構造的リファクタリングを **92秒** で完了した。
4. **行数上限（Arch Fitness）の継続監視の重要性**:
   - 自己修復の結果 [`app/core/ledger.py`](file:///home/antigravity/dark-factory-poc/app/core/ledger.py) が **396行 / 上限400行** まで肥大化した。あと1機能追加すれば Arch Fitness が自動的に分割を促す状態であり、AI自律修復を続けるほど構造ガードレールの価値が高まる。
5. **責務分離（L3ハーネスPR vs L2実装PR）の必然性**:
   - 同じPRに人間が書いた `holdout/`・`specs/laws/`（L3）とエージェントの `app/`（L2）を混ぜると、GitHub Actions の L3 境界ゲートが正しく `risk:L3-boundary-blocked` でブロックする。本番運用では **「①プラットフォーム側がL3ハーネスPRを先行マージ → ②エージェントがL1/L2実装PRを自律作成」** の2段階パイプラインが必須になる。
