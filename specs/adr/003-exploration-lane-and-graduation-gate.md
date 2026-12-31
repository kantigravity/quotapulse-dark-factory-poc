# ADR-003: Exploration Studio（探索レーン）と Graduation Gate（仕様蒸留ゲート）

- **Status**: Accepted (PoC Validation v1.0)
- **Date**: 2026-12-31
- **Context**: `quotapulse-dark-factory-poc` の実証により、ダークファクトリー（6層アーキテクチャ）は仕様・不変条件が確定した中核ドメイン（$N_{\text{dark}} \ge 16$ PR/月、または複数サービス横展開）において高い品質・スループットを発揮する一方、① 仕様確定前の探索段階では Harness Tax が足かせになりやすく、② 単発・低頻度・仮説検証前の実験に工場を適用すると採算が赤字化（レポート §7）、③ 探索用の使い捨てスパイクコードを `app/` や `main` に混ぜると工場の規律・コンテキストが汚染される、という構造的課題が明確になった。

## Decision

量産側（Dark Factory）の規律を一切緩めず、探索側（Exploration Studio）の速度（Harness Tax = `0.0x`）を両立させるため、以下の **3レーン分離＋双方向隔離＋蒸留ゲート** を採用する。

1. **Exploration Bundle 共通契約（`explore.yaml`, `hypothesis.md`, `findings.md`, `spike/`）**
   - 既存プロダクトの機能探索（`feature_1_to_10`）は同一リポ内の隔離レーン `explore/<exp-id>/`（原則 `explore/<exp-id>` ブランチ上で作業）で実施し、既存 `specs/`・`dtu/` を Read-Only 参照しながらクロスAPI相互作用を早期発見する。
   - 新規プロダクト探索（`greenfield_0_to_1`）は別リポジトリ／外部ディレクトリで実施し、昇格時のみ `./factory-ctl graduate --from <external-path>` および `./factory-ctl new-project --from-explore <external-path>` で新品ダークファクトリーへ蒸留投入する。
2. **双方向物理隔離と `MAIN_POLLUTION_GUARD`**
   - **探索 → `main` 遮断**: `boundary-policy.json` に `mainForbiddenPrefixes: ["explore/"]` を定義し、`stage_boundary()` および CI で `explore/**` の `main` マージを無条件ブロックする（Operator モード含む）。
   - **探索 ↔ 量産の相互不可視化**: 量産 `factory/sandbox.py` の `IGNORED_TOP_DIRS` に `"explore"` を追加し、量産ワーカーからスパイクコードを物理除外する。一方、探索サンドボックス（`explore.run_explore_sandbox`）は `holdout/`・`specs/laws/` を物理除外し、`app/`・`specs/` を OS レベル Read-Only に固定する。
3. **Graduation Gate（採算判定 → 4層仕様蒸留 → `lint-spec 100/100` → Operator L3 ステージング）**
   - レポート §7.2 の損益分岐式をコード化し、探索成果を `KILL` / `THIN_SHIP` / `GRADUATE_TO_FACTORY` の3分岐へ決定論判定する。
   - 昇格時、プロトタイプコードは直接コピーせず、`findings.md` から NLSpec・語彙・Z3法則ドラフト・Holdout種を `.factory-runs/graduation/<exp-id>/` へステージングする（L3 本番ファイルは未改変）。
   - 蒸留 NLSpec が `spec_linter.lint_spec()` で **100/100（Blocker 0 / Warning 0）** を達成した場合のみ SHA-256 署名付き `graduation_receipt.json` を発行し、PR #5（Operator L3 PR）→ PR #6（隔離自律実装）の2段階パイプラインへ接続する。
4. **TTL による腐敗防止**
   - 全探索バンドルに `ttl_days`（既定14日）を必須化し、`./factory-ctl doctor` で期限切れを警告、`./factory-ctl explore prune --apply` で `.factory-runs/explore-archive/` へ安全アーカイブする。

## Consequences

- **Positive**: 探索コスト（Harness Tax = `0.0x`）と量産品質（5層ハーネス＋L3封印）が衝突せず共存する。外れた仮説は工場投入前にコスト0で棄却でき、当たった仮説は実触で見つけたクロスAPI・エッジケースごと高精度な NLSpec/Holdout として工場へ投入できる。
- **Trade-off**: 探索から量産への移行時に「スパイクを捨てて仕様から工場にクリーン実装させる」心理的切り替えが必要になるが、Pure Core/Shell の長期健全性を守るため意図的にこの原則を強制する。
