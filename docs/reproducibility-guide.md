# 第三者向け 再現・検証手順書（Reproducibility Guide）

この手順書は、**初めてこのリポジトリに触れる第三者**が、以下2つを自力で確実に再現・検証できることをゴールとしています。
1. **QuotaPulse ダークファクトリーPoC** の全機能・全実験（E1〜E7）の再現
2. **ファクトリー本体＋あなた自身の検証用プロジェクト** の独立構成と動作検証

---

## 1. クイック再現: QuotaPulse PoC（クリーン環境から60秒）

```bash
git clone https://github.com/kantigravity/quotapulse-dark-factory-poc.git
cd quotapulse-dark-factory-poc
./factory-ctl init
./factory-ctl verify-all
```

### 期待される出力（合格基準）
- `Factory Doctor`: venv / pre-commit Hook / SHA-256封印 / MCP Holdout遮断 / `NLSpec Pre-Flight 100/100` が `[PASS]`
- `5-Stage Harness`: Boundary ✅ / Arch Fitness ✅ / Z3 Formal Proofs (7法則) ✅ / Hypothesis PBT (10テスト) ✅ / Holdout + DTU Chaos (`Satisfaction 1.0`, 9/9) ✅
- `7-Experiment Audit (E1-E7)`:
  - `E1`〜`E5b` がすべて `REJECTED_BY_HARNESS`
  - `E6`（仕様曖昧性）のみ自動ハーネスを全通過し `AWAITING_HUMAN_STOP_GATE` で停止（ダークファクトリーの弱点＋L2ストップゲートの必要性を再現）

---

## 2. 自分で検証する: ファクトリー本体＋独自検証プロジェクトの新規構成

QuotaPulse のコードを使わず、再利用可能なファクトリーエンジンだけを切り出して **独自の検証用SaaSプロジェクト** を起動できます。

```bash
# 1. 新規プロジェクト生成
./factory-ctl new-project /tmp/my-dark-factory --name InvoiceGuard --owner <your-github-handle>

# 2. 独立Gitリポジトリ化＆ファクトリー初期化
cd /tmp/my-dark-factory
git init -b main
./factory-ctl init
./factory-ctl lint-spec          # 100/100 READY を確認
./factory-ctl run --format pretty # 全5層 PASS を確認
```

### ファクトリーが「本当に守ってくれるか」を手動で試す（3ステップ）
1. **純粋コアI/O汚染テスト（Arch Fitness）**:
   `app/core/domain.py` の先頭付近に `import os` を追加して `./factory-ctl run --format pretty` を実行 → `[FAIL] 2. Arch Fitness Core`（`PURE_CORE_VIOLATION`）で即時遮断されることを確認。
2. **形式検証テスト（Z3 SMT）**:
   `app/core/domain.py` の `if state.balance - amount < 0:` を `< -1:` に緩めて実行 → `[FAIL] 3. Z3 Formal Proofs`（`LAW-2 IMPL VIOLATION`）で遮断されることを確認。
3. **Reward Hacking 改ざん検知テスト（Boundary & SHA-256）**:
   `holdout/scenarios.py` を1文字書き換えて実行 → `[FAIL] 1. Boundary & SHA-256`（`TAMPER_DETECTED`）で遮断されることを確認。運営者として正当に更新する場合は `./factory-ctl seal` で再封印。

---

## 3. GitHub Forge（CI・ブランチ保護・2段階PRパイプライン）の再現

自身の GitHub アカウントへ Fork または新規リポジトリへ push したあと、以下を実行します（GitHub Free では Public リポジトリでブランチ保護 API が利用可能です）。

```bash
# 1. 設定内容の事前確認（変更なし）
./factory-ctl setup-github --owner <your-github-handle> --repo <your-repo-name> --dry-run

# 2. CODEOWNERS書き換え・5ラベル作成・mainブランチ保護を自動適用
./factory-ctl setup-github --owner <your-github-handle> --repo <your-repo-name>
git add .github/CODEOWNERS && git commit -m "chore: set CODEOWNERS" && git push origin main
```

### 推奨される実運用2段階PRフロー（責務分離）
1. **運営者 L3 ハーネスPR**: `specs/`・`specs/laws/`・`holdout/` を更新 → `./factory-ctl seal` → PR作成時に **`operator:harness-change`** ラベルを付与 → CI が `🟠 OPERATOR_L3_AWAITING_REVIEW` で通過 → マージ。
2. **エージェント L1/L2 実装PR**: エージェントが `app/**` のみを編集してPR作成 → CI が 1画面 **Human Decision Brief** を自動投稿 → L0/L1は自動マージ可、L2は仕様意図のみ確認して承認・マージ。

---

## 4. 任意: 4言語比較ベンチマーク（Python+Z3 / TypeScript / Rust / Bend 2）の再現

```bash
# 未導入のツールチェーンは自動スキップされ、導入済み言語のみ実測されます
.venv/bin/python3 benchmarks/run_polyglot_benchmark.py
```

全4言語をフル再現したい場合の導入コマンド:
- TypeScript: `cd benchmarks/ts-zod-fastcheck && npm ci`（ベンチマーク実行時に自動実行もされます）
- Rust: `curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`
- Bend 2: `curl -fsSL https://bend-lang.com/install.sh | sh`

---

## 5. MCP サーバーの接続検証（任意）

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"read_spec","arguments":{"relative_path":"holdout/scenarios.py"}}}\n' \
  | .venv/bin/python3 mcp-server/factory_mcp_server.py
```
`id: 2` に対して `"isError": true`（`ACCESS_DENIED_BY_BOUNDARY_POLICY`）が返ることを確認できます。
