# 言語・検証スタック別 比較検証レポート（Python+Z3 vs TypeScript vs Rust vs Bend 2.0.41）

同一の QuotaPulse ドメイン（クレジット保存則 LAW-1、残高/オーバードラフト上限 LAW-2、請求状態機械 LAW-5、純粋コアI/O分離）を **4つの言語・検証スタック** で実機実装し、実行時間・検証コード比率・同一故障注入（M1〜M5）に対する検知フェーズを実測した（生データ: [`benchmarks/polyglot_results.json`](file:///home/antigravity/dark-factory-poc/benchmarks/polyglot_results.json)）。

---

## 1. 定量比較マトリクス（実測値）

| 比較項目 | **Python + Z3 + Hypothesis** | **TypeScript (strict + Branded + Zod + fast-check)** | **Rust (`#![no_std]` + Typestate + PBT)** | **Bend 2.0.41 (`LAWS.bend` + `PROOF.bend`)** |
| :--- | :---: | :---: | :---: | :---: |
| **検証ツール構成** | Z3 SMT + Hypothesis + AST Fitness | `tsc --strict` + Zod + `fast-check` (200回) | `rustc` (`no_std`, `compile_fail`) + 25,000step PBT | `bend PROOF.bend --check-only` (全7法則) |
| **総検証時間 (実測)** | `2,881.6 ms`<br/>(Z3 193ms / PBT 2,593ms / Arch 96ms) | `415.4 ms`<br/>(tsc 222ms / fc 194ms) | `473.6 ms`<br/>(check 170ms / test 304ms) | **`282.6 ms`**<br/>(型検査＋全7法則証明) |
| **Core LOC / 検証LOC** | 566 / 402 (**0.71x**) | 311 / 134 (**0.43x**) | 295 / 129 (**0.44x**) | 70 / 155 (**2.21x**) |
| **M1: LAW-1 保存則破壊**<br/>(`balance += amt + 1`) | Runtime PBT | Runtime PBT | Runtime PBT | **Compile-Time Proof**<br/>(`SOME PROOFS FAIL`) |
| **M2: LAW-5 状態機械違反**<br/>(`Paid -> Voided`) | Formal Z3 + PBT<br/>(外部/実行時) | **Compile-Time**<br/>(`tsc` TS2345) | **Compile-Time**<br/>(`rustc` E0599 + E0382二重遷移防止) | **Compile-Time Proof**<br/>(`SOME PROOFS FAIL`) |
| **M3: LAW-2 境界バグ**<br/>(`-limit - 1` Off-by-one) | **Formal Z3 + PBT**<br/>(100%決定論) | **MISSED (見逃し!)**<br/>(200回ランダムPBTで未到達) | Runtime PBT<br/>(25,000試行で捕捉) | **Compile-Time Proof**<br/>(100%決定論) |
| **M4: 純粋コアI/O汚染**<br/>(`sqlite3` / `node:fs` / `std::fs`) | 外部AST Linter必須 | **Compile-Time**<br/>(`@types/node` 除外時のみ) | **Compile-Time**<br/>(`#![no_std]` で物理遮断) | **Compile-Time**<br/>(`IO` モナド型で遮断) |
| **M5: 仕様曖昧性逸脱**<br/>(`AMBIGUITY-1`) | 見逃し (L2人間ゲート必須) | 見逃し (L2人間ゲート必須) | 見逃し (L2人間ゲート必須) | 見逃し (L2人間ゲート必須) |

---

## 2. 実機検証で判明した5つの核心的発見

### 発見1: Bend 2.0.41 は「AIミスをコンパイル時に全遮断する」理想形を本当に実現している
- 4言語の中で唯一、**M1（保存則）・M2（状態遷移）・M3（境界バグ）・M4（I/O汚染）のすべてを単一のコンパイラ実行（282.6ms）で決定論的にブロック**した。
- ただし実機検証で以下の**明確な制約（2026年12月時点）**も確認した:
  - **証明コストが最も高い（Proof/Core比 2.21x）**: 自動証明戦術（Tactics / SMT）がないため、`Nat` の結合律 `add_assoc` 等の補題を手動帰納法で記述する必要がある。
  - **実用基盤の未成熟さ**: `if` 構文未実装（`Bool` への `match` 必須）、型推論ほぼなし、`Base` に符号付き整数 `Int` がなく負のオーバードラフト表現に独自エンコードが必要。また `bend --verdict`（Lean証明済み独立カーネルでの数学的健全性保証）には別途 **Lean v4.34.0** の導入が要求される。

### 発見2: PBT（サンプリング）だけでは形式検証の代わりにならない（TypeScript M3見逃し実証）
- TypeScript の `fast-check`（200試行）は、M3（`projectedAvailable < -limit - 1` の1クレジット超過バグ）を**実測で見逃した**。
- ランダムサンプリングは「ちょうど `-limit - 1` を踏む操作列」を引けなければ通過してしまう。これに対し **Z3 SMT（Python）と Bend 2 は全整数空間に対して反例不在を証明するため100%決定論的に捕捉**した。

### 発見3: Rust の `#![no_std]` × Typestate × アフィン所有権は「2026–2027年実戦の最適解」
- Rust は [`benchmarks/rust-typestate/src/lib.rs`](file:///home/antigravity/dark-factory-poc/benchmarks/rust-typestate/src/lib.rs) で以下の3点を**外部ツールゼロ・ランタイムコストゼロ**で実現した:
  1. `#![no_std]` + 依存ゼロ `Cargo.toml` により、AIがコアへ `std::fs` / `std::net` / DB を混入すると `rustc` が物理的にコンパイル拒否。
  2. Typestate（`Invoice<Draft>` → `Invoice<Issued>` → `Invoice<Paid>`）で `paid.void()` と `draft.pay()` をコンパイルエラー（`E0599`）化。
  3. Moveセマンティクス（`self` 消費）により、TypeScriptでは防げない **同一インボイスの二重発行（`draft.issue()` の2回呼び出し）すら `E0382` でコンパイル拒否**。
- 検証速度も **473.6ms**（Python＋Hypothesisの約6倍高速）で、エージェント反復ループの回転効率が極めて高い。

### 発見4: TypeScript でも「コア専用 `tsconfig.json`（`types: []`）」でI/O遮断が可能
- 通常 `@types/node` が有効なNodeプロジェクトでは `import "node:fs"` が通過してしまうが、純粋コアを別パッケージ/別 `tsconfig.json` にして `@types/node` を外すことで、Rustの `#![no_std]` に近いコンパイル時I/O遮断を実現できることが確認できた。

### 発見5: どの言語を選んでも「仕様の曖昧性（M5）」は解決できない
- Bend 2 の依存型証明であっても、`LAWS.bend` に書かれていないビジネスルール（返金丸め規則等）の逸脱は100%通過する。**「強い型・形式検証言語」と「リスク階層付き人間ストップゲート（L2/L3）」は代替関係ではなく補完関係**である。

---

## 3. 2026–2027年 推奨ハイブリッド構成（実践ガイド）

| プロダクトフェーズ / 領域 | 推奨スタック | 理由 |
| :--- | :--- | :--- |
| **Web SaaS 業務全般（最速・現実解）** | **TypeScript (strict + Branded + Zod)** ＋ コア専用 `tsconfig` ＋ **重要計算のみ Z3 / 境界テスト** | 採用・エコシステム・AI学習データ量が最大。M3対策として境界値PBT＋重要課金のみSMTを併用。 |
| **高信頼課金・金融・インフラコア（最強バランス）** | **Rust (`#![no_std]` 純粋コア + Typestate + Kani/Z3)** ＋ 薄いAPIシェル | コンパイル時ガードレール密度・実行速度・本番エコシステムの3拍子が揃う。 |
| **プロトタイプ / AI・データ基盤連携** | **Python + Z3 SMT + Hypothesis + Arch Fitness AST** | 動的型付けの弱さをZ3とASTハーネスで補完可能（ただし実行速度とHarness保守費がやや高い）。 |
| **次世代R&D / 極限の不変条件コア** | **Bend 2（コア検証モジュール）を C/JS/Sidecar 経由で呼び出し** | 現時点ではフルSaaS全面採用は時期尚早だが、数学的法則が厳密な極小コアの先行検証・学習価値は極めて高い。 |
