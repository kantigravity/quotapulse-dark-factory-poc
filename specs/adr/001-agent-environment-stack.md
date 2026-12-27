# ADR-001: ソフトウェアダークファクトリー環境全体の6層アーキテクチャと技術選定

- **Status**: Accepted (PoC Trial v1.0)
- **Date**: 2026-12-26
- **Context**: AI駆動開発の主戦場が「コードベースの技術選定」から「エージェントが関わる開発環境全体のアーキテクチャ選定」へ移行している（参考: `@cu30rry_` X投稿、StrongDM Software Factory / Attractor、Warp Open Factory Spec v0.2、Bend 2、広木大地『ソフトウェアダークファクトリー』）。

## Decision: 6層エージェント環境アーキテクチャ

コードベース単体ではなく、以下の **6層すべて** をバージョン管理されたアーキテクチャとして設計・選定する。

| Layer | 役割 | 2026年末の主要選択肢 | 本PoCでの選定 | 選定理由・トレードオフ |
| :--- | :--- | :--- | :--- | :--- |
| **1. ADE** (Agentic Development Environment) | 人間とエージェントが協働する開発・指揮環境 | Antigravity, Cursor, Zed/Delta, Claude Code, Codex, Devin, Warp | Antigravity + Headless CLI Runner (`factory_runner.py`) | 対話設計はADE、反復収束は非対話ランナーへ分離。ベンダーロックインを避けるため仕様（Spec）を中心に据える。 |
| **2. Git Forge** | 変更履歴・隔離ブランチ・PR・ガバナンス基盤 | GitHub, GitLab, Forgejo/Gitea, Rbit, Jujutsu / pstack (Stacked PR) | ローカルGit + GitHub互換ワークフロー（ブランチ保護＋署名検証） | エージェント並列実行には worktree / stacked diff とパス単位の書き込み制御（CODEOWNERS相当）が必須。 |
| **3. Software Factory Tool / Spec** | 仕様→タスク分解→実装→検証→出荷の宣言的パイプライン | Warp **Open Factory Spec (OFS)**, StrongDM **Attractor (NLSpec)**, Factory Droids, Mastra Factory, Port | **OFS準拠風 `factory/factory.yaml`** + **NLSpec (`specs/*.md`)** のハイブリッド | 純粋なNLSpec（Attractor型）は自由度が高いが再現性・監査性が弱い。宣言的YAML（OFS型）でゲート・権限・SLAを固定し、業務仕様をNLSpecで記述する。 |
| **4. Harness** (検証・隔離・探索基盤) | コードを読まずに正しさを担保する機械的ガードレール | **形式検証** (Bend 2, Z3/SMT, Quint/TLA+, Lean 4, Kani), **PBT** (Hypothesis, fast-check), **Holdout Scenarios**, **Digital Twin Universe (DTU)**, Architecture Fitness Functions | **4層多層ハーネス**: ①Z3 SMT形式検証 (+ Bend 2参考仕様) ②Hypothesis PBT ③Arch Fitness (Pure Core検査) ④隔離Holdout + Stripe/Slack DTU | 単体テストだけではAIの「仕様の抜け穴・Reward Hacking」を防げない。数理証明（SMT）＋エージェント不可視のHoldout＋外部SaaSのDTUを組み合わせる。 |
| **5. Plugin / Skills / Hooks** | エージェントの振る舞い制約・再利用手順・ツール実行前フック | Agent Skills, Claude Code Hooks (`PreToolUse`/`Stop`), ADE Plugins | `factory/policies/boundary-policy.json` + `pre-commit-gate.sh` | プロンプトで「Holdoutを編集するな」とお願いしても破られる。ファイル境界・コマンド制限は必ず決定論的Hook/Policyで強制する。 |
| **6. MCP** (Model Context Protocol) | エージェントへ文脈・ツールを最小権限で渡す標準プロトコル | Scoped/Virtual MCP Servers (Port, GitHub MCP, Context Lake) | カスタムローカルMCP (`mcp-server/factory_mcp_server.py`) | エージェントに「仕様・ADR・DTU状態・リスク階層」のみを公開し、Holdoutシナリオの中身は意図的に非公開（最小権限の情報遮断）にする。 |

## コードベース設計原則（AIを制御しやすい構造）

1. **Functional Core / Imperative Shell**: ドメインロジック（`app/core/`）を副作用ゼロの純粋関数と不変データ型に閉じ込め、DB/HTTP/外部API連携（`app/shell/`）と厳密に分離する。
2. **Laws-as-Code（形式不変条件）**: 絶対に破ってはならない業務法則をコードから独立した形式仕様（`specs/laws/credit_ledger_laws.py` / `credit_ledger_laws.bend`）に定義し、Z3ソルバで反例が存在しないことを自動証明する。
3. **Zero-Trust Testing（Holdout分離）**: エージェントが編集可能な `app/tests/` に加え、編集不可・不可視の `holdout/scenarios.py` と改ざん検知ハッシュ（`manifest.sha256`）を分離配置する。
