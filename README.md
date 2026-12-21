# Threads Growth Radar

Threads の公開検索ページ・公開プロフィールページを定期巡回し、スナップショット履歴を SQLite に蓄積して **nk-dash 風の8タブ静的HTMLダッシュボード** と CSV を生成するツールです。

- 公開ダッシュボード（GitHub Pages）: https://sugarnoir.github.io/threads-radar/

## 主な機能（精度強化版）

- **Playwright 実ブラウザ巡回（`--engine auto` / `playwright`）**: ヘッドレス Chromium で公開ページを開き、複数ラウンドのスクロールを行いながら DOM＋埋め込み JSON をハイブリッド抽出します。タイムアウトやログイン画面に当たったページは自動で HTTP 公開HTMLモードへフォールバックします。
- **ゼロ依存フォールバック（`--engine http`）**: Python 3.10+ の標準ライブラリのみでも動作します。
- **監視キーワードの拡充＆ローテーション**: 通話・寝落ち・依存/病み垢・恋愛/出会い・裏垢・主要地域（東京/大阪/名古屋/福岡/札幌）の 32 語を `config.json` に収録し、毎回 `max_search_keywords_per_run` 語ずつ自動ローテーション巡回します。
- **同一運営・アフィ判定の厳格化**: 28文字未満の短文や汎用定型句（「寝落ち通話」「だれか話そ」「おはよ」「ひま」など）による誤一致を除外し、アフィ/短縮URL・同一リンク指紋、長文投稿の一致/酷似、プロフィール文テンプレート一致、複数回の5分以内同トピック同時投稿を組み合わせて判定します。
- **未成年・業者/スパム自動除外**: `JK`/`JC`/中学生/高校生/13〜17歳などの未成年明記や、闇バイト・現金配布・投資自動売買スパムを自動除外します（DM誘導は除外せずタグ付け）。
- **実測 vs 推定の明示**: スナップショットが2回以上ある投稿は「実測（差分÷経過時間）」、1回のみの投稿は「推定（いいね÷経過時間）」としてダッシュボード上に明確にバッジ表示します。
- **GitHub Pages 自動同期**: `docs/` ディレクトリが存在する場合、実行ごとに `output/index.html` を `docs/index.html` へ自動コピーし `docs/.nojekyll` を維持します。

## セットアップ & 使い方

```bash
# Playwright ブラウザ巡回を使う場合（推奨）
pip install -r requirements.txt
playwright install chromium

# 通常実行（auto: Playwright優先、未導入ならHTTPに自動フォールバック）
python3 run.py

# エンジンを明示して実行
python3 run.py --engine playwright --limit 15
python3 run.py --engine http --limit 15

# 収集せず既存DBから再分析・再出力のみ
python3 run.py --skip-collect

# アカウントの追加・除外・復元
python3 run.py --add @ユーザー名
python3 run.py --exclude @ユーザー名 --reason "理由"
python3 run.py --restore @ユーザー名
```

実行後、`output/index.html`（および `docs/index.html`）をブラウザで開けば閲覧できます。

## GitHub Actions で自動更新したい場合

トークン権限の都合で、ワークフローのテンプレートは `github-workflow-template/daily-radar.yml` に配置してあります。GitHub 上で自動更新を回す場合は:

1. `github-workflow-template/daily-radar.yml` を `.github/workflows/daily-radar.yml` に移動
2. リポジトリの **Settings → Pages → Build and deployment → Source** を **GitHub Actions** に変更（または `main` ブランチ `/docs` のまま運用し、Actions から `docs/index.html` をコミット）
3. Actions タブで「Daily Threads Radar」を有効化

## 取得方法について

- 取得するのは `threads.com` の公開検索ページ・公開プロフィールページのみです。非公開API・内部 GraphQL・`doc_id`/`lsd` トークンは一切使用しません。
- 他人の投稿の閲覧数は公開ページに存在しないため、いいね・返信・リポスト・引用で評価しています。
- Threads の `robots.txt` には自動収集制限の記載があります。個人分析用途にとどめ、リクエスト間隔（`scroll_delay_min_sec` / `request_delay_sec`）を空けて過度なアクセスを避けてください。
