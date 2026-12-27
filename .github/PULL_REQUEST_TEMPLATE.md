## Spec / ADR Reference
- **Target Spec / ADR**: `specs/quota-pulse-spec.md` (or link to ADR)
- **Risk Tier** (auto-labeled by Dark Factory CI): `L0` / `L1` / `L2` / `L3`

## Summary of Behavioral Change
- 

## Human Stop Gate Checklist (L2 / L3 のみ人間が確認)
> L0 / L1 は 5層ハーネス通過で自動マージ対象（人間はコードdiffを読まない）。
> L2 変更時は、コード細部ではなく以下の **仕様・不変条件・ビジネス意図** を確認する。

- [ ] 仕様の曖昧性（例: 課金丸め規則・タイムゾーン境界・返金ルール）がNLSpecに明文化されている
- [ ] Z3形式検証（LAW-1〜LAW-6）および Holdout Satisfaction Score ≥ 0.95 がグリーンである
- [ ] 変更に伴うビジネス価値・法務/課金影響に違和感がない
