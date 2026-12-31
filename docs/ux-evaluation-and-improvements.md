# ダークファクトリー UX 検証・改善レポート（3役割別監査：Phase 1 → Phase 2）

本レポートは、実地構築・実戦サイクル完走（PR #1〜#20）・横展開検証を通じて発見した UX 摩擦を、**①ファクトリー基盤 設置・運営者**、**②SaaS 開発者（探索レーン）**、**③SaaS 開発者（量産製造レーン）** の 3 ペルソナで監査し、実装した改善を記録するものです。

- 実践マニュアルは [`docs/user-guide.md`](user-guide.md) を参照してください。

---

## 1. Phase 1（初期 PoC 構築時：O1–O5 / U1–U5）

| 区分 | # | 当初のペイン（Before） | 実装した改善（After） |
| :--- | :-: | :--- | :--- |
| 設置運営者 | **O1** | L3 ハーネス保守までエージェント違反としてブロックされた | `--actor operator`（GitHub はオーナー＋`operator:harness-change` ラベル）と `./factory-ctl seal` を導入 |
| 設置運営者 | **O2** | `app/core/` の 400 行上限に達するまで予兆がなかった | 85% 到達時の `HEADROOM_WARNING` とファイル別使用率メトリクスを追加 |
| 設置運営者 | **O3** | venv・Hook・封印・MCP 遮断の健全性確認が属人的だった | `./factory-ctl doctor` で 8 項目一括自己診断を導入 |
| 設置運営者 | **O4** | 新要件追加時の 4 層同期（NLSpec / Z3 / Holdout / seal）に抜け漏れ | `./factory-ctl scaffold-feature <name>` を追加 |
| 設置運営者 | **O5** | 検証レイテンシとハーネス肥大が見えなかった | ステージ別計測と `doctor` / `telemetry` の KPI 集計を導入 |
| 利用者 | **U1** | 仕様の曖昧さにエージェント実行後まで気づけない（E6/S9） | `./factory-ctl lint-spec`（Pre-Flight 100 点採点）を導入（現行 `specs/quota-pulse-spec.md` は `100/100`） |
| 利用者 | **U2** | L2 PR レビューで結局コード全行を読んでしまう | 1 画面 Human Decision Brief（`./factory-ctl brief`＋CI 自動コメント）を導入 |
| 利用者 | **U3** | 着手前に L0/L1 自動マージか L2 停止か予測できない | `./factory-ctl triage <paths...>` を導入 |
| 利用者 | **U4** | 端末に 200 行の生 JSON が溢れる | `./factory-ctl run --format pretty|brief|json` を分離 |
| 利用者 | **U5** | 不可視 Holdout の失敗理由がブラックボックスになる不安 | テスト実装は秘匿しつつ観測症状 1 行のみ返す診断契約を明文化 |

---

## 2. Phase 2（探索レーン・Level 4.5・横展開後の厳格 UX 監査：Wave 1 + Wave 2）

3 ペルソナ別の実践ガイド再作成と実コード照合により、**「アーキテクチャの証明力（90/100）に対して日常 UX は 62/100 に留まる」** 原因となっていた具体的ギャップ（P0 3件・P1 6件・P2 5件）を特定し、以下を一括改善しました。

| 優先度 | ペルソナ | 発見した具体的 UX 欠陥（Before） | 実装した改善（After） | 検証テスト |
| :---: | :--- | :--- | :--- | :---: |
| **P0-1** | 探索レーン開発者 | `explore/<id>` ブランチ上で `explore/` をコミットしても `pre-commit-gate.sh` がブランチを見ず `EXPLORE_ARTIFACT_ON_MAIN` で自己ブロックした | `pre-commit-gate.sh` をブランチ認識化。`explore/*` ブランチでは 0.0x 税の `explore check` を実行し、`explore/` 外の混入のみ遮断（`main` 等では従来通り `explore/` を厳格ブロック） | `UX1` |
| **P0-2** | 運営者・量産開発者 | `pre-commit-gate.sh` が毎回 200 行の生 JSON を端末へ出力し、L3 拒否時の運営者向け手順も不親切だった | 既定出力を `--format pretty`（8行サマリ）へ変更し、エージェント拒否時に `FACTORY_ACTOR=operator git commit ...` の復旧ヒントを表示 | `UX1` |
| **P0-3** | 設置・運営者 | `setup-github` が GitHub Actions Workflow Permissions（`contents: write`）を設定せず、新規リポで L0 自動マージが 403 失敗し得た | `cmd_setup_github` に `actions/permissions/workflow` 設定（および権限不足時の手動 UI 案内）を追加 | `setup-github --dry-run` |
| **P1-1** | 設置・運営者 | `doctor` の Harness Tax が再利用エンジン本体（約 7,000 行）を合算するため、横展開直後に必ず `[WARN] 66.24x` が出た | **Product Harness LOC**（`specs/`+`dtu/`+`holdout/`）と **Shared Engine LOC**（`factory/`+`mcp-server/`）を分離表示し、`prod_loc >= 200` かつ `product_ratio > 2.5` 時のみ警告 | `UX6` |
| **P1-3** | 量産開発者 | `./factory-ctl --help` に 19 コマンドがフラット羅列され学習コストが高かった | 3 ペルソナ別（Explorer / Factory Builder / Platform Operator）のクイックリファレンスと最小 7 コマンドを `--help` に構造化表示 | `UX5` |
| **P1-4** | 探索レーン開発者 | `explore.yaml` を手編集しないと `killed` にできず、`findings.md` も英語見出し完全一致が必要だった | `./factory-ctl explore kill <id> [--reason]` を新設し、`graduation.py` で番号付き・日本語見出し（`## 1. 機能要件` 等）を柔軟受理 | `UX2`, `UX3` |
| **P1-5** | 量産開発者（横展開） | Decision Brief のドメイン 3 問に「課金丸め・返金方針」が固定されていた | `factory/factory.yaml` の `reviewQuestions` からプロジェクト固有のドメイン質問を差し替え可能に（`new-project` も汎用文面を出力） | `UX4` |
| **P1-6** | 運営者・量産開発者 | `.mcp.json`・`day2-heal`・`queue` の雛形がなく、ソースを読まないと使えなかった | `factory/templates/{mcp.json.example, incident.example.json, queue-manifest.example.json}` を新設し `new-project` にも自動同梱 | `UX5` |
| **P2-1** | 設置・運営者 | `./factory-ctl verify-all` を実行するたびに管理下の `experiments/results.json` が dirty になった | `run_experiments.py --out` を追加し、`verify-all` は `.factory-runs/experiments-results.json` へ出力して作業ツリーをクリーン維持 | `verify-all` |
| **P2-3/5** | 全員 | 3 役割別の実践ユーザーガイドが不在で、本ドキュメントにも旧数値が残存していた | [`docs/user-guide.md`](user-guide.md) を新設し、本レポートおよび `README.md` を最新実装へ同期 | 本 PR |

---

## 3. UX 完成度スコア推移（Before → After）

| ペルソナ | Phase 2 監査前 | Wave 1 + Wave 2 反映後 | 残る将来課題（実チーム運用フェーズ） |
| :--- | :---: | :---: | :--- |
| **1. ファクトリー基盤 設置・運営者** | 65 / 100 | **88 / 100** | ステージング成果物を L3 PR へ自動起票する `operator-promote` コマンド化 |
| **2. SaaS 開発者（探索レーン）** | 58 / 100 | **86 / 100** | 自由メモから `findings.md` を対話下書きする LLM 補助 |
| **3. SaaS 開発者（量産製造レーン）** | 64 / 100 | **87 / 100** | 実コーディングエージェント（Claude Code / Codex / Antigravity）向けプリセットラッパー |
| **総合 UX 完成度** | **62 / 100** | **87 / 100** | **PoC 粗を解消し、日常実戦・他プロダクト横展開に耐える水準へ到達** |

---

## 4. ダークファクトリー UX 設計の 5 原則

1. **Negative Review UX（「読まなくてよい範囲」の明示）**: 機械証明済み領域と、変更種別に応じた「人間のみが判断できる3つの問い」を分離提示する。
2. **Pre-Flight Shift-Left（実行前に曖昧性を潰す）**: 下流レビューではなく上流の `lint-spec`・Graduation Gate で E6 盲点を止める。
3. **レーン分離とゼロ摩擦（探索 0.0x 税 × 量産 Level 4.5）**: 探索ブランチではハーネス税を課さず、量産ブランチでは L0/L1 無人マージと L2/L3 強制停止を使い分ける。
4. **人間向け出力と機械向け出力の完全分離**: フック・CLI は既定で人間向け Pretty/Brief 出力、エージェント連携時は `--json` を明示する。
5. **再利用エンジンとプロダクト固有資産の分離**: `factory.yaml` 設定駆動・`reviewQuestions` カスタマイズ・Harness Tax 分離計測により、横展開先でもノイズなく機能させる。
