# Lexicon Shift

公開テキストの語彙・表現が時代とともにどう変わるかを観測するローカルWebアプリです。現在の実装では、2025年以降に変更された公開GitHubリポジトリのMarkdownを収集し、日本語本文をランキングと年代差分で分析します。

ランキングは標準で総出現回数順です。同じ文書内に複数回登場した場合も、その回数をすべて数えます。文書数・リポジトリ数順にも切り替えられ、ランキング語を開くと集計元のリポジトリ、文書、周辺文、GitHub上の行番号へ遡れます。

画面では内容語の「単語」と、助詞・助動詞を含むSudachiの隣接2〜6トークンを数えた「連続表現」を切り替えられます。連続表現は句読点をまたがず、記号だけの列と内容語を含まない列を除外します。「ではない」「することができます」のような言い回しも集計対象です。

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
cd ~/Dev/lexicon-shift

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

### 連続表現を再集計

```bash
bun run collect:phrases --since 2025-01-01
```

既存の直接探索コーパスからMarkdownを再取得し、2〜6トークンの連続表現を集計します。取得内容は文書ハッシュ単位で `.cache/phrases/` に保存されるため、候補の正確な再集計と用例抽出ではネットワークへ再アクセスせず、本文更新後に古いキャッシュも使い回しません。全表現をディスク上のSQLiteへ集約し、総出現回数が多い上位表現を保存します。同じ文書にしか現れない表現でも、繰り返された回数はすべて集計されます。

### GiNZA文節を集計

```bash
bun run collect:ginza --since 2025-01-01 \
  --repository-limit 8873 --code-limit 1127 \
  --stored-phrases 50000 --processes 1
```

既存のMarkdownキャッシュをGiNZAで係り受け解析し、文節単位のランキングを作ります。結果は専用の `ginza_phrases` / `ginza_phrase_contexts` テーブルへ保存されるため、Sudachi Bの単語・連続表現ランキングには影響しません。文書ごとの解析結果は `.cache/ginza/` に保存され、処理を中断しても完了済み文書から再開します。GitHubからの再取得はありません。GiNZAのメモリ消費を抑えるため、4KB単位・単一プロセスでのみ実行し、ピークRSSが950MBを超えたバッチで停止します。

### 2022〜2023年との比較

期間コーパスは別DBへ収集し、現在のランキングへ混ぜません。

```bash
# 現行側も比較用の取得経路比率へ揃える
bun run collect:direct --target-repos 10000 --repository-target 8873 \
  --since 2025-01-01 --db data/lexicon.sqlite

bun run collect:phrases --since 2025-01-01 \
  --db data/lexicon.sqlite \
  --repository-limit 8873 --code-limit 1127 \
  --stored-phrases 50000

# 旧年代は別DBへ保存
bun run collect:direct --target-repos 10000 --repository-target 8873 \
  --since 2022-01-01 --until 2023-12-31 \
  --db data/lexicon-2022-2023.sqlite

bun run collect:phrases --since 2022-01-01 \
  --db data/lexicon-2022-2023.sqlite \
  --repository-limit 8873 --code-limit 1127 \
  --stored-phrases 50000

bun run compare:phrases \
  --new-db data/lexicon.sqlite \
  --old-db data/lexicon-2022-2023.sqlite
```

期間指定では、現在も公開されているMarkdownのうち、ファイルの最新コミット日時が指定範囲内にあるものが対象です。比較用コーパスは両年代とも、README検索由来8,873件・Code Search由来1,127件の同一構成に固定しています。順位の基準は、各年代で抽出された全2〜6トークン表現の総出現数を分母にした構成比の倍率です。コーパス総量が同じ場合、100→5,000回は50倍、10,000→15,000回は1.5倍となり、前者が上位に並びます。片方の出現数が0回なら、倍率計算に限って1回として扱います。同じ文書内の繰り返しもすべて数え、生の出現回数差は補助情報として保存。未然形・連用形で途切れた候補や、より長い表現にほぼ包含される短縮形は比較ランキングから除外されます。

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
