# GitHub 日本語語彙地図

2025年以降に変更された公開GitHubリポジトリのMarkdownを収集し、日本語本文から内容語を抽出してランキング表示するローカルWebアプリです。

ランキングは標準で「その語が登場したリポジトリ数」順です。一つの巨大な文書やリポジトリに順位を左右されにくくしつつ、総出現回数・文書数も比較できます。ランキング語を開くと、集計元のリポジトリ、文書、周辺文、GitHub上の行番号へ遡れます。

## 現在の集計仕様

- 公開リポジトリのデフォルトブランチに現在存在する `.md` を対象にする
- そのファイルが `2025-01-01` 以降のコミットで追加・変更されていることを条件にする
- 同一ファイルの過去リビジョンは重複して数えず、現行版を一文書として数える
- Markdownのコードブロック、インラインコード、HTML、画像、URLを本文集計から除外する
- 日本語を含む段落だけを解析する。日本語文中の `GitHub` や `TypeScript` などは保持する
- Sudachi Bモードで分割し、名詞・動詞・形容詞・副詞を抽出する
- 助詞・助動詞・丁寧表現・一般的なストップ語をランキングから除外する
- 活用形と表記揺れはSudachiの正規形へ統合し、表示には原文の代表表記を使う
- フォークとアーカイブ済みリポジトリは収集しない
- 1MBを超えるMarkdownは除外する

## 構成

```text
GitHub README Search（2025年以降に作成されたリポジトリを月別探索）
  → README.mdを直接取得
GitHub Code Search（不足分の日本語 .md を直接探索）
  → GraphQL batch（公開状態・フォーク・アーカイブを確認）
  → file commit Atom feed（2025年以降の変更を検証）
  → raw.githubusercontent.com（該当Markdownだけ並列取得）
  → markdown-it-py（本文抽出）
  → SudachiPy B mode（形態素解析・正規化）
  → SQLite（文書別集計・用例）
  → Hono API
  → Vite UI
```

大規模収集ではリポジトリをcloneせず、検索に該当したMarkdownだけを取得します。最初に2025年以降の作成月ごとに日本語READMEを探索し、不足分はCode Searchを機能語・ファイルサイズ帯で分割して補います。この機能語はランキング対象外なので、検索語そのものが順位を押し上げません。ページ・候補・検証状態はSQLiteへ保存され、中断後も続きから動かせます。リポジトリ情報は100件単位のGraphQL、ファイル更新日は小さなAtomフィードで確認します。

従来のリポジトリ一覧モードも、対象リポジトリの全Markdownを調べたい小規模収集用として残しています。

## 起動

必要なもの：Bun、Python、uv、Git、認証済みGitHub CLI。

```bash
cd ~/Dev/github-japanese-lexicon

# 初回のみ
npm install
UV_CACHE_DIR="$PWD/.cache/uv" uv sync

# UIをビルドしてAPIと同じポートで起動
bun run build
bun run src/server.ts
```

ブラウザで <http://127.0.0.1:10010> を開きます。開発時は次でも起動できます。

```bash
bun run dev
```

- API: `127.0.0.1:10010`
- Vite開発画面: `127.0.0.1:5174`

## 収集

画面下部からGitHub検索条件と取得上限を入力できます。CLIからも実行できます。

### 1万リポジトリを直接探索

```bash
bun run collect:direct --target-repos 10000 --since 2025-01-01
```

このモードは各リポジトリから、Code Searchで直接発見できた日本語Markdownを代表文書として1件解析します。狙いは、リポジトリ間で語がどれほど普及しているかを調べることです。GitHub全域の全Markdownを完全列挙したコーパスではありません。Code Searchのレート上限は認証ユーザーで毎分10リクエストなので、候補探索には数十分以上を見込んでください。

### 特定リポジトリ

```bash
bun run collect --repo Yowkees/keyball --since 2025-01-01
```

`--repo`は複数指定できます。

```bash
bun run collect \
  --repo Yamato-Security/suzaku \
  --repo aws-samples/remote-swe-agents \
  --max-repos 2 \
  --since 2025-01-01
```

### GitHubリポジトリ検索

```bash
bun run collect \
  --search '日本語 in:readme pushed:>=2025-01-01 archived:false fork:false' \
  --max-repos 20 \
  --since 2025-01-01
```

GitHub Searchには1検索あたり最大1,000件などの制限があります。検索方式は試験収集や対象を絞った分析向けであり、GitHub全域の完全列挙には使いません。

### リポジトリ一覧

改行区切り、または1列CSVの `owner/repository` を読み込めます。

```bash
bun run collect \
  --repo-file repositories.csv \
  --max-repos 10000 \
  --since 2025-01-01
```

`worker/githubarchive_repositories.sql` は、BigQuery上のGitHub Archive `PushEvent`から2025年以降に活動したリポジトリ名を列挙するためのSQLです。大規模クエリは費用が発生し得るため、アプリから自動実行せず、BigQueryのdry runと見積もりを確認してからCSVを書き出す設計にしています。

## ローカルMarkdownの解析

収集器を使わず、任意のローカルMarkdown群で解析品質を確認できます。

```bash
bun run collect --local /path/to/markdown-directory
```

## 検証

```bash
bun run typecheck
bun run build
UV_CACHE_DIR="$PWD/.cache/uv" uv run python -m unittest discover -s tests -v
```

テストでは、内容語抽出、助詞除外、動詞の原形統合、コードブロック除外、日本語文中の英字技術語保持を確認します。

## データとログ

- SQLite: `data/lexicon.sqlite`
- Gitキャッシュ: `.cache/repos/`
- 全レベルログ: `logs/app-YYYY-MM-DD.jsonl`
- エラーログ: `logs/error-YYYY-MM-DD.jsonl`

SQLite、キャッシュ、ログはgit管理しません。APIリクエストにはリクエストID、ステータス、処理時間を記録します。GitHub CLIの認証情報は既存の認証を利用し、アプリ内へ保存しません。

## 網羅性について

「GitHub上の全公開Markdown」を数学的に完全に取得したとは表現できません。次は取得できません、または漏れる可能性があります。

- 非公開・削除済みリポジトリ
- GitHub Archiveに公開イベントが残らないリポジトリ
- デフォルトブランチから削除された文書
- 1MBを超えるMarkdown
- GitHub側のAPI・検索・イベントデータの欠落

そのため画面やレポートでは、検索収集を「限定コーパス」、GitHub Archive由来の一覧を「高網羅率コーパス」と表記してください。
