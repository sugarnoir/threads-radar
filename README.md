# Threads Growth Radar（Python版 CLIツール）

Threads の**公開ページ**から、通話・恋愛・メンタル・地域系などの日本語投稿とアカウントを集めて、SQLite に履歴を保存し、nk-dash 風の分析結果を **CSV** と **1ファイル完結の静的HTMLダッシュボード**（output/index.html）に出力するツールです。
Apify などの外部サービス・APIキー・ログインは不要です。Python 3.10 以上の標準ライブラリだけで動きます。

初回から見られるように、2026-12-19 のスキャン実データ（82アカウント・963投稿）を data/threads_radar.db に取り込み済みです。

## できること

- 監視キーワードの公開検索ページ（threads.com/search?q=...）から投稿と新しいアカウント候補を収集
- 追跡アカウントの公開プロフィールページ（threads.com/@ユーザー名）から、プロフィール・フォロワー数・直近の投稿といいね/返信/リポスト数を収集
- 取得のたびにスナップショットを保存 → 2回以上実行すると **伸び速度（いいね/時）の実測値** や **フォロワーの3日・7日成長** が計算されます
- 未成年を明記したアカウント（未成年・中学生・高校生・JK/JC/SJK/LJK/FJK・女子校 など）は自動で除外し、その投稿は保存しません
- DM誘導パターンのタグ付け、誘導手法10分類（LINE誘導 / リンク集 / ASP・アフィ / DM誘導 / Instagram誘導 / Discord誘導 / note・有料コンテンツ / X誘導 / 外部予約・LP / 広告/PR）
- 分析: 概要KPIとTOP5、タグ/トピックスコア（0〜100）とライフサイクル（新興/上昇中/ピーク/下降）、急上昇投稿・少フォロワーバズ投稿（いいね÷フォロワー）と自動の要因メモ、アカウントランキング（タグ/トピック主体で伸びている垢・少フォロワー急成長垢）、自動化疑いスコア（0〜100・7シグナル）、地域別（東京/大阪/名古屋/福岡/札幌/その他）、同一運営疑いペア、候補・除外リスト

## セットアップ

~~~bash
# 1. zip を展開してフォルダへ移動
cd threads-radar-cli

# 2. （任意）仮想環境
python3 -m venv .venv
source .venv/bin/activate        # Windows は .venv\Scripts\activate

# 3. 依存関係（追加ライブラリなし）
pip install -r requirements.txt
~~~

Windows で python3 が見つからない場合は python に読み替えてください。

## 使い方

~~~bash
python3 run.py                      # 収集 → 分析 → CSV/HTML出力
python3 run.py --skip-collect       # 収集せず、SQLite のデータから分析・出力だけやり直す
python3 run.py --limit 15           # 少ない件数でお試し実行（検索3語＋プロフィール最大15件）
python3 run.py --add @username      # 追跡アカウントを追加
python3 run.py --exclude @username  # 除外リストに追加（--reason "理由" も指定可）
python3 run.py --restore @username  # 除外を解除
python3 run.py --list               # 登録・除外アカウントの一覧
python3 run.py --import-json latest_scan.json   # 既存スキャンデータを取り込む
~~~

終わったら output/index.html をブラウザでダブルクリックして開いてください（オフラインでも表示できます）。

出力ファイル:
- output/index.html … ダッシュボード（概要 / タグ / 投稿 / 垢 / 地域 / つながり / 候補・除外 / 解説 の8タブ、検索・絞り込み・並び替え対応、ライト/ダーク切替）
- output/accounts.csv, output/posts.csv, output/tags.csv … UTF-8 BOM付きCSV（Excelでそのまま開けます）
- output/analytics.json … 分析結果のJSON
- data/threads_radar.db … SQLite（runs / accounts / account_snapshots / posts / post_snapshots / exclusions / candidates など）

## 設定（config.json）

| キー | 説明 |
|---|---|
| keywords | 監視する検索キーワード |
| seed_accounts | 追跡するアカウント（12/19 スキャンの82件を登録済み） |
| excluded_accounts | 除外リスト（--exclude / --restore でも更新されます） |
| request_delay_sec | リクエスト間隔（秒）。サーバーに負荷をかけないよう 1.2 秒以上を推奨 |
| max_accounts_per_run | 1回の実行で巡回するプロフィール数の上限 |
| max_discovered_profiles_per_run | 検索で見つかった新規候補のうち、1回で巡回する件数 |
| discover_new_accounts | true なら新規候補のプロフィールも巡回して追跡に加えます |
| user_agent_mode | auto（既定）/ browser / crawler。下記「取得方法について」参照 |
| low_follower_threshold | 「少フォロワー」とみなすフォロワー数（既定 1000） |

## 定期実行

### Mac / Linux（cron）

~~~bash
crontab -e
# 毎日 9:30 に実行
30 9 * * * cd /path/to/threads-radar-cli && /usr/bin/python3 run.py >> radar.log 2>&1
# 2時間おきに伸びを追う場合
15 */2 * * * cd /path/to/threads-radar-cli && /usr/bin/python3 run.py >> radar.log 2>&1
~~~

### Windows（タスク スケジューラ）

1. 「タスク スケジューラ」→「基本タスクの作成」
2. トリガー: 毎日 9:30。2時間おきにする場合は、作成後にタスクのプロパティ →「トリガー」→「編集」で「繰り返し間隔: 2時間」を設定
3. 操作: プログラムの開始
   - プログラム: python
   - 引数の追加: run.py
   - 開始（オプション）: C:\path\to\threads-radar-cli

### GitHub Actions + GitHub Pages

1. このフォルダを GitHub リポジトリに push（.github/workflows/daily-radar.yml を含める）
> 補足: ワークフローは `github-workflow-template/daily-radar.yml` に置いてあります。Actions で自動実行したい場合は、このファイルを GitHub 上で `.github/workflows/daily-radar.yml` に移動してください（push に使ったトークンに workflow 権限がないため）。
2. リポジトリの Settings → Pages → Build and deployment → Source を **GitHub Actions** にする
3. Actions タブで「Daily Threads Radar」を有効化し、必要なら「Run workflow」で手動実行
4. 毎日 09:30 JST に収集・分析し、DBと出力をリポジトリにコミットしたうえで output/ を GitHub Pages に公開します

## 取得方法について

- 取得するのは threads.com の公開ページの HTML だけです。内部 GraphQL API や doc_id / lsd トークンは使いません。
- 2026-12 時点では、通常のブラウザ相当のリクエストだと HTML にプロフィール・投稿データが含まれない（JavaScript で後から描画される）ため、既定の auto モードでは、データが含まれていない場合に検索エンジン向けに描画された同じ公開ページの HTML を取得して読み取ります。
- プロフィールページで取れるのは直近の投稿（最大15件前後）、公開検索は1キーワードあたり十数件程度です。他人の投稿の閲覧数は公開されていないため、いいね・返信・リポストで評価しています。
- Threads の robots.txt には自動収集を制限する記載があります。個人での分析用途にとどめ、リクエスト間隔を空けて、取得しすぎないようにしてください。

### 現在の公開状態

- GitHub Pages は `main` ブランチの `/docs` から公開しています（`docs/index.html` は `output/index.html` のコピー）。Actions を使わずにダッシュボードを表示できます。
