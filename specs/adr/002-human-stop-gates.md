# ADR-002: ヒューマンストップゲート設計（どこで止めて人が見るか）

- **Status**: Accepted (PoC Trial v1.0)
- **Date**: 2026-12-26
- **Context**: ダークファクトリーの最大の落とし穴は「止める場所を設計せずに自律生成から始めてしまうこと」（Xリプライ `@mero_hikineet` の知見、および OpenAI / StrongDM / 広木大地氏の議論）。純粋なLevel 5（人間レビューゼロ）は低リスク領域では圧倒的なスループットを生むが、仕様の曖昧さ・課金ミス・法務/セキュリティ変更では「検証を100%通過した誤ったプロダクト」を高速量産してしまう。

## Decision: リスク階層（L0〜L3）に応じた段階的ストップゲート

| Risk Tier | 対象変更の例 | 自動ハーネス | 人間の介入（Stop Gate） | 運用モード |
| :--- | :--- | :--- | :--- | :--- |
| **L0: Trivial / Safe** | ドキュメント修正、既存テスト拡充、ログ出力改善 | Lint + Unit + Arch Fitness | **なし（自動マージ可）** | Pure Dark |
| **L1: Standard Feature** | 新規APIエンドポイント、UI改善、既存不変条件内のロジック変更 | 全4層ハーネス（Z3 + PBT + Holdout ≥ 95% + DTU） | **非同期サマリ確認（コードdiffではなくSpec差分＋Satisfactionスコア確認）** | Dark Factory (Level 4.5) |
| **L2: High-Risk Domain** | 課金計算ロジック、不変条件（`specs/laws/`）の変更、権限・テナント分離変更 | 全4層ハーネス + 改ざん検証 + Chaos DTU | **必須ストップゲート（仕様意図・ADR・Z3証明結果の人間承認後にのみマージ）** | Governed Dark Factory |
| **L3: Critical / Boundary** | `factory/` ポリシー変更、`holdout/` 変更、本番課金設定・外部シークレット変更 | CI強制ブロック | **エージェント変更禁止（人間のみ変更可）** | Hard Boundary |

## 原則：「何を見ないか」ではなく「何を見るか」を設計する

- 人間は **定型コードの1行ずつのdiff** を見ない（それは型・Linter・Z3・PBT・Arch Fitnessに委譲する）。
- 人間は **①仕様の曖昧さ（Spec Review） ②不変条件の妥当性（Laws Review） ③リスク境界の変更（Boundary Review） ④ビジネス価値仮説の検証** の4点に認知資源を集中する。
