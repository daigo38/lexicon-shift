# Lexicon Shift

日本語表現がLLM以前以後でどのように変化したか観測し、**LLM特有の語彙を明らかにする**ウェブアプリ。

GitHubから日本語Markdownを集め、SudachiPy / GiNZAで解析し、頻出ランキングと年代比較を出します。

画面は「分析（頻出ランキング / 年代比較）」×「表現単位（単語 / 連続表現 / 文節）」の組み合わせで切り替えます。並び順は出現回数（既定）・文書数・リポジトリ数。行を開くと、集計元のリポジトリ・文書・周辺文・GitHub上の行番号へ遡れます。

## 起動

必要なもの：Bun、Python、uv、Git、認証済みGitHub CLI（`gh auth login`）。

```bash
cd ~/Dev/lexicon-shift

# 初回のみ
bun install
UV_CACHE_DIR="$PWD/.cache/uv" uv sync

# UIをビルドしてAPIと同じポートで起動 → http://127.0.0.1:10010
bun run build
bun run src/server.ts

# 開発時（API 127.0.0.1:10010 + Vite 127.0.0.1:5174）
bun run dev
```

## 本文の取り出し

- 対象は公開リポジトリのデフォルトブランチに現存する `.md`。非公開・フォーク・アーカイブは除外し、1,000,000バイトを超えるファイルも除外する。
- そのファイルの最新コミット日時が `--since`〜`--until` の範囲にあるものだけを採用する。過去リビジョンは数えず、現行版1件を1文書として数える。
- markdown-it-py（commonmark）でインラインの text ノードだけを取り出す。コードブロック、インラインコード、生HTML、画像は本文に入らない。リンクの表示文字列は本文に入り、URL文字列は空白に置換する。改行は空白に潰し、NFKC正規化する。

段落 $b$ について、$\mathrm{ja}(b)$ を U+3040–30FF・U+3400–9FFF（ひらがな・カタカナ・漢字）の文字数、$\mathrm{lat}(b)$ を `[A-Za-z]` の文字数とすると、

```math
\mathrm{score}(b) = \frac{\mathrm{ja}(b)}{\mathrm{ja}(b) + \mathrm{lat}(b)} \quad (\text{分母が } 0 \text{ なら } 0)
```

段落を採用するのは $\mathrm{ja}(b) \ge 4$ かつ $\mathrm{score}(b) \ge 0.10$ のときです。採用した段落の集合を $B$ として、文書を採用する条件と、保存する文書スコアは次のとおりです。

```math
\sum_{b \in B} \mathrm{ja}(b) \ge 12
\qquad
\mathrm{japanese\_score} = \frac{\sum_{b \in B} \mathrm{ja}(b)}{\sum_{b \in B} \bigl(\mathrm{ja}(b) + \mathrm{lat}(b)\bigr)}
```

日本語段落だけを解析するため、日本語文中の `GitHub` や `TypeScript` は残り、英語だけの段落は落ちます。

## 単語ランキング（Sudachi B）

Sudachi Bモードで分割し、名詞・動詞・形容詞・副詞だけを残します。除外するのは、数詞・助動詞語幹、`analyzer.py` の `STOP_TERMS`（「する」「こと」「必要」など約70語）、記号のみ・数字のみの表層、ひらがな1文字。1段落が40,000バイトを超える場合は句読点位置で分割してから解析します。

```
key     = NFKC(正規形)                  # ラテン文字を含む語は casefold
display = その (key, 品詞) で最も出現の多かった表層（同数なら辞書順）
```

全文書の集合を $D$、語 $t$ の文書 $d$ 内での出現回数を $\mathrm{count}(t,d)$、$d$ を持つリポジトリを $\mathrm{repo}(d)$ とすると、

```math
\begin{aligned}
\mathrm{occurrences}(t)  &= \sum_{d \in D} \mathrm{count}(t, d) \\
\mathrm{documents}(t)    &= \bigl| \{\, d \in D : \mathrm{count}(t, d) > 0 \,\} \bigr| \\
\mathrm{repositories}(t) &= \bigl| \{\, \mathrm{repo}(d) : d \in D,\ \mathrm{count}(t, d) > 0 \,\} \bigr|
\end{aligned}
```

同一文書内の繰り返しも `occurrences` にすべて加算されます。活用形と表記揺れはSudachiの正規形へ統合したうえで、表示だけ代表表層に戻します。用例の保存は1文書あたり最大3件、詳細画面での表示は出現回数の多い文書順に最大40件。

集計対象はDB内の全文書です（下の連続表現・文節は10,000件のサブセットのみ）。

## 連続表現（Sudachi B・2〜6トークン）

採用した日本語段落をSudachi Bで分割し、補助記号・空白で区切られる連続トークン列を作ります。その中の長さ n = 2..6 の全部分列が候補です（句読点をまたがない）。助詞・助動詞を含んでよいので「ではない」「することができます」も候補になります。

```
候補にする ⇔ 内容語（名詞・動詞・形容詞・副詞）を1つ以上含む
           かつ 表示文字列が 3〜120文字
key        = NFKC(表示文字列)               # ラテン文字を含む場合は casefold
identity   = (key, トークン数)              # 同じ文字列でも分割数が違えば別項目
保存対象   = occurrences 降順で上位 --stored-phrases 件（既定5,000／実運用50,000）
```

候補表現の全体を $P$、解析対象の文書集合を $D$ とすると、

```math
\begin{aligned}
\mathrm{occurrences}(p)     &= \sum_{d \in D} \mathrm{count}(p, d) \\
\mathrm{candidate\_phrases} &= |P| \\
\mathrm{total\_occurrences} &= \sum_{p \in P} \mathrm{occurrences}(p) \quad (\text{年代比較の分母})
\end{aligned}
```

`total_occurrences` は候補全体の合計で、保存対象の上位N件に絞る前の値です。`documents` と `repositories` は、1リポジトリ1文書に制限しているため常に一致します。

用例は1表現あたり最大3文書、1文書につき1スニペット。

## 文節（GiNZA）

`.cache/phrases/` のMarkdownをGiNZA（`ja_ginza`）で係り受け解析し、`bunsetu_spans` の文節を単位に集計します。結果は `ginza_phrases` / `ginza_phrase_contexts` に入り、Sudachi B側のランキングには影響しません。

```
display      = 文節テキストから前後の記号を落として NFKC 正規化したもの
候補にする   ⇔ display が 2〜120文字 かつ 日本語またはラテン文字を含む
token_count  = 文節内の非記号トークン数        # 1トークンの文節も候補
occurrences  = Σ_文書 出現回数
documents    = repositories                   # 出現した文書数＝リポジトリ数
保存対象     = occurrences 降順で上位 --stored-phrases 件（既定50,000）
```

メモリ保護のため、4,000バイト単位・単一プロセスでのみ実行し、ピークRSSが `--max-rss-mb`（既定950MB）を超えたバッチで停止します。文書ごとの解析結果は `.cache/ginza/` にJSONで残るので、中断しても完了済み文書から再開します。GitHubへの再アクセスはありません。

## 年代比較（連続表現 / GiNZA文節）

新旧2つのDBの `phrases` を突き合わせます。順位はコーパス内の構成比の倍率で決めます。生の出現回数差は補助情報として保存するだけです。

```math
\begin{aligned}
\mathrm{new\_share}(p)   &= \frac{\max\bigl(\mathrm{new\_occurrences}(p),\ 1\bigr)}{\mathrm{new\_total\_occurrences}} \\[4pt]
\mathrm{old\_share}(p)   &= \frac{\max\bigl(\mathrm{old\_occurrences}(p),\ 1\bigr)}{\mathrm{old\_total\_occurrences}} \\[4pt]
\mathrm{share\_ratio}(p) &= \frac{\mathrm{new\_share}(p)}{\mathrm{old\_share}(p)}
\qquad
\mathrm{share\_delta}(p) = \mathrm{new\_share}(p) - \mathrm{old\_share}(p)
\end{aligned}
```

`max(occurrences, 1)` により、片方が0回でも倍率を計算できます。コーパス総量が同じなら 100→5,000回は50倍、10,000→15,000回は1.5倍で、前者が上位に来ます。

Sudachi連続表現がランキングに載る条件：

```
共通       : complete かつ 該当年代側で closed
増えた表現 : share_delta > 0 かつ new_occurrences >= 20
             → share_ratio 降順（同値は new_share 降順）
減った表現 : share_delta < 0 かつ old_occurrences >= 20
             → share_ratio 昇順（同値は old_share 降順）
保存件数   : 各方向 --difference-limit 件（既定10,000）

complete   : 末尾が助詞なら不採用（「として」「について」「によって」「により」
             「において」「に対して」「に関して」「を通じて」「を使って」「を用いて」は例外的に採用）
             末尾が動詞・形容詞・助動詞の未然形／連用形なら不採用
             「ではない」「ではなく」「ではありません」は常に採用
```

`closed` は、長い表現にほぼ包含される短縮形を落とす判定です。3トークン以上の表現 $L$ と、その部分列 $S$（長さ $2 \le |S| \le |L| - 1$）について、次を満たす $S$ をランキングから除外します。

```math
\mathrm{occ}(L) \ge 0.9 \times \mathrm{occ}(S)
```

GiNZA側は係り受け解析済みの文節そのものを比較するため、`complete` / `closed` 判定は適用しません。該当年代で20回以上出現した文節を、同じ構成比倍率で順位付けします。

`phrase_differences` には出現率ベースの補助列（`new_rate` = 出現リポジトリ数／文書数、`old_rate`、`delta_points`、`lift`、`z_score`）も残りますが、順位付けにもUI表示にも使っていません。

## 収集

画面下部からGitHub検索条件と取得上限を入力できます。CLIからも実行できます。

### 直接探索（大規模収集の本線）

```bash
bun run collect:direct --target-repos 10000 --since 2025-01-01
```

リポジトリをcloneせず、検索でヒットしたMarkdownだけを取得します。

```text
GitHub Repository Search（"の" in:readme created:<月範囲> archived:false fork:false を月別・新しい月から）
  → 各リポジトリの README.md
GitHub Code Search（不足分。"<機能語>" extension:md size:<バイト帯> の直積で分割）
  → GraphQL 100件バッチ（公開状態・フォーク・アーカイブ・デフォルトブランチを確認）
  → GraphQL 25件バッチでファイル最終コミット日時（失敗分は commits Atom フィードで再取得）
  → raw.githubusercontent.com（該当Markdownだけ24並列で取得）
  → markdown-it-py（本文抽出）→ SudachiPy B（形態素解析・正規化）
  → SQLite（文書別集計・用例）→ Hono API → Vite UI
```

Code Searchの検索語は助詞・丁寧表現・ストップ語（`SEARCH_TERMS`）なので、検索語自体はランキング対象外です。1リポジトリにつき候補は最大3件まで登録し、解析するのは1件だけ（リポジトリ間の普及度を見るため）。ページ・候補・検証状態はSQLiteに保存され、中断しても続きから動きます。Code Searchのレート上限は認証ユーザーで毎分10リクエストなので、候補探索には数十分以上を見込んでください。

### 連続表現を再集計

```bash
bun run collect:phrases --since 2025-01-01 --stored-phrases 50000
```

直接探索コーパスのMarkdownを再取得し、2〜6トークンの連続表現を集計します。取得内容は `文書ID + 内容ハッシュ` 単位で `.cache/phrases/` に残るため、再集計や用例抽出ではネットワークへ再アクセスせず、本文が変わったときは古いキャッシュを使いません。全候補は一時SQLiteに集約し、上位のみ本DBへ保存します。

### 文節を集計

```bash
bun run collect:ginza --since 2025-01-01 \
  --repository-limit 8873 --code-limit 1127 \
  --stored-phrases 50000 --processes 1
```

### 2022〜2023年との比較

期間コーパスは別DBへ収集し、現在のランキングへ混ぜません。`--repository-limit` / `--code-limit` で取得経路の比率を両年代で揃えます。

```bash
# 現行側
bun run collect:direct --target-repos 10000 --repository-target 8873 \
  --since 2025-01-01 --db data/lexicon.sqlite
bun run collect:phrases --since 2025-01-01 --db data/lexicon.sqlite \
  --repository-limit 8873 --code-limit 1127 --stored-phrases 50000

# 旧年代は別DBへ
bun run collect:direct --target-repos 10000 --repository-target 8873 \
  --since 2022-01-01 --until 2023-12-31 --db data/lexicon-2022-2023.sqlite
bun run collect:phrases --since 2022-01-01 --db data/lexicon-2022-2023.sqlite \
  --repository-limit 8873 --code-limit 1127 --stored-phrases 50000

# GiNZA文節も旧年代の別DBへ保存
bun run collect:ginza --since 2022-01-01 --db data/lexicon-2022-2023.sqlite \
  --repository-limit 8873 --code-limit 1127 \
  --stored-phrases 50000 --processes 1

bun run compare:phrases \
  --new-db data/lexicon.sqlite --old-db data/lexicon-2022-2023.sqlite
bun run compare:ginza \
  --new-db data/lexicon.sqlite --old-db data/lexicon-2022-2023.sqlite
```

Sudachiの比較結果は `--new-db` 側の `phrase_differences` / `phrase_comparison_meta`、GiNZAの比較結果は独立した `ginza_phrase_differences` / `ginza_phrase_comparison_meta` に入ります。どちらを再計算しても、もう一方のランキングや差分は削除しません。画面の年代比較では「連続表現」と「文節」を切り替えて確認できます。

### 小規模収集（リポジトリ単位）

`--repo`（複数可）、`--repo-file`（改行区切りまたは1列CSVの `owner/repository`）、`--search`（GitHubリポジトリ検索）、`--local`（ローカルディレクトリ）が使えます。このモードだけはbare cloneとtarball取得を使い、対象リポジトリで `--since` 以降に追加・変更された全Markdownを解析します。

```bash
bun run collect --repo Yowkees/keyball --since 2025-01-01
bun run collect --repo-file repositories.csv --max-repos 10000 --since 2025-01-01
bun run collect --search '日本語 in:readme pushed:>=2025-01-01 archived:false fork:false' --max-repos 20
bun run collect --local /path/to/markdown-directory
```

GitHub Searchは1検索あたり最大1,000件の制限があるため、この経路は試験収集や対象を絞った分析向けです。`worker/githubarchive_repositories.sql` は、BigQueryのGitHub Archive `PushEvent` から2025年以降に活動したリポジトリ名を列挙するSQLです。費用が発生し得るのでアプリからは自動実行せず、dry runと見積もりを確認してからCSVを書き出します。

## 現在のデータ（2026-08-26時点）

| | `data/lexicon.sqlite`（2025-01-01〜） | `data/lexicon-2022-2023.sqlite` |
| --- | --- | --- |
| 文書 / リポジトリ | 11,427 / 11,370 | 10,000 / 10,000 |
| 単語ランキング | 197,163語・延べ8,967,015回 | 未集計 |
| 連続表現 | 候補12,849,984・延べ26,301,714回・上位50,000件保存 | 候補7,414,174・延べ15,535,154回・上位50,000件保存 |
| 文節（GiNZA） | 候補1,682,257・延べ5,050,630回・上位50,000件保存 | 候補680,643・延べ2,461,299回・上位50,000件保存 |
| 年代比較 | 増えた表現10,000件 / 減った表現10,000件 | — |

連続表現・文節の集計母数は、README検索由来8,873件＋Code Search由来1,127件から取得できた9,996文書（旧年代は10,000文書）。単語ランキングだけは、その後追加した分を含むDB内の全文書が母数です。

## 検証

```bash
bun run typecheck
bun run build
UV_CACHE_DIR="$PWD/.cache/uv" uv run python -m unittest discover -s tests -v
```

テストは、内容語抽出、助詞除外、動詞の原形統合、コードブロック除外、日本語文中の英字技術語保持、単語ランキングの再構築、直接探索の候補管理と期間判定、連続表現の集計、GiNZAのキャッシュ鍵と分割、年代比較の順位付け（構成比の正規化、未然形・連用形の除去、closed判定、0回の扱い）を確認します。

## データとログ

- SQLite: `data/lexicon.sqlite`、`data/lexicon-2022-2023.sqlite`
- Markdownキャッシュ: `.cache/phrases/`、GiNZA解析キャッシュ: `.cache/ginza/`、bare clone: `.cache/repos/`
- 比較結果: `.cache/phrase-comparison.json` とCSV
- 全レベルログ: `logs/app-YYYY-MM-DD.jsonl`（24時間で削除）
- エラーログ: `logs/error-YYYY-MM-DD.jsonl`（7日で削除）

SQLite、キャッシュ、ログはgit管理しません。APIリクエストにはリクエストID、ステータス、処理時間を記録します。GitHub CLIの既存認証を使い、トークンをアプリ内へ保存しません。

## 網羅性について

「GitHub上の全公開Markdown」を数学的に完全に取得したとは表現できません。次は取得できない、または漏れる可能性があります。

- 非公開・削除済みリポジトリ、デフォルトブランチから削除された文書
- 検索インデックスに載らない、または1,000件上限で切られた結果
- 1,000,000バイトを超えるMarkdown
- GitHub側のAPI・検索・イベントデータの欠落

画面やレポートでは、検索収集を「限定コーパス」、GitHub Archive由来の一覧を「高網羅率コーパス」と表記します。
