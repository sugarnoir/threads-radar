#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Threads Growth Radar CLI

使い方:
  python3 run.py                      収集 → 分析 → CSV/HTML出力
  python3 run.py --skip-collect       SQLite のデータから分析・出力だけやり直す
  python3 run.py --limit 15           少ない件数でお試し実行
  python3 run.py --add @username      追跡アカウントを追加
  python3 run.py --exclude @username  除外リストに追加
  python3 run.py --restore @username  除外を解除
  python3 run.py --import-json latest_scan.json   既存スキャンデータを取り込み
  python3 run.py --list               追跡中・除外中のアカウント一覧
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
import traceback
from pathlib import Path

import db
from analyze import analyze
from collect import apply_target_filter, collect, import_json, refresh_account_labels, sync_config_lists
from common import load_config, norm_username, save_config
from render import render


def _update_config_list(cfg, key, username, add=True, reason=None):
    lst = cfg.setdefault(key, [])
    names = [norm_username(x.get("username", "") if isinstance(x, dict) else str(x)) for x in lst]
    if add and username not in names:
        lst.append({"username": username, "reason": reason} if key == "excluded_accounts" and reason else username)
    if not add and username in names:
        cfg[key] = [x for x, n in zip(lst, names) if n != username]


def cmd_add(cfg, conn, username):
    u = norm_username(username)
    if not u:
        print("ユーザー名が空です"); return 1
    if db.is_excluded(conn, u):
        db.restore(conn, u)
        _update_config_list(cfg, "excluded_accounts", u, add=False)
    db.upsert_account(conn, u, source="manual", tracked=1, status="active")
    conn.execute("UPDATE candidates SET status='promoted' WHERE username=?", (u,))
    conn.commit()
    _update_config_list(cfg, "seed_accounts", u, add=True)
    save_config(cfg)
    print(f"@{u} を追跡リストに追加しました。次回の収集から対象になります。")
    return 0


def cmd_exclude(cfg, conn, username, reason):
    u = norm_username(username)
    if not u:
        print("ユーザー名が空です"); return 1
    db.exclude(conn, u, reason or "手動で除外", "manual")
    conn.commit()
    _update_config_list(cfg, "excluded_accounts", u, add=True, reason=reason or "手動で除外")
    save_config(cfg)
    print(f"@{u} を除外しました。分析・ダッシュボードには表示されません。")
    return 0


def cmd_restore(cfg, conn, username):
    u = norm_username(username)
    existed = db.restore(conn, u)
    if db.get_account(conn, u) is None:
        db.upsert_account(conn, u, source="manual", tracked=1, status="active")
    conn.commit()
    _update_config_list(cfg, "excluded_accounts", u, add=False)
    save_config(cfg)
    print(f"@{u} の除外を解除しました。" if existed else f"@{u} は除外リストにありませんでしたが、追跡対象にしました。")
    return 0


def cmd_list(conn):
    rows = conn.execute("SELECT username, status, tracked, followers, genre FROM accounts ORDER BY username").fetchall()
    print(f"登録アカウント {len(rows)}件")
    for r in rows:
        print(f"  @{r['username']:<28} {r['status']:<12} F={r['followers']}  {r['genre'] or ''}")
    ex = conn.execute("SELECT username, kind, reason FROM exclusions WHERE active=1 ORDER BY username").fetchall()
    print(f"除外 {len(ex)}件")
    for r in ex:
        print(f"  @{r['username']:<28} [{r['kind']}] {r['reason']}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Threads Growth Radar: 公開ページ収集 → SQLite → 分析 → CSV/HTML")
    ap.add_argument("--config", default=None, help="config.json のパス")
    ap.add_argument("--skip-collect", action="store_true", help="収集せず SQLite から分析・出力のみ")
    ap.add_argument("--limit", type=int, default=None, help="巡回するプロフィール数の上限（お試し用）")
    ap.add_argument("--engine", choices=["auto", "playwright", "http"], default=None, help="収集エンジン (auto / playwright / http)")
    ap.add_argument("--add", metavar="@USERNAME", help="追跡アカウントを追加")
    ap.add_argument("--exclude", metavar="@USERNAME", help="除外リストに追加")
    ap.add_argument("--reason", default=None, help="--exclude の理由")
    ap.add_argument("--restore", metavar="@USERNAME", help="除外を解除")
    ap.add_argument("--import-json", metavar="PATH", help="既存スキャンJSONを取り込む")
    ap.add_argument("--list", action="store_true", help="登録・除外アカウントを表示")
    ap.add_argument("--keywords", default=None, help="今回だけ検索するキーワード（カンマ区切り）")
    ap.add_argument("--no-render-after-edit", action="store_true", help="追加/除外/復元後に再分析しない")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    conn = db.connect(db.db_path_from_config(cfg))
    sync_config_lists(conn, cfg)

    edit = False
    rc = 0
    if args.add:
        rc = cmd_add(cfg, conn, args.add); edit = True
    if args.exclude:
        rc = cmd_exclude(cfg, conn, args.exclude, args.reason); edit = True
    if args.restore:
        rc = cmd_restore(cfg, conn, args.restore); edit = True
    if args.list:
        return cmd_list(conn)
    conn.close()

    t0 = time.time()
    if args.import_json:
        print(f"[1/3] インポート: {args.import_json}")
        import_json(cfg, args.import_json)
        edit = True

    if edit and not args.import_json and (args.no_render_after_edit or not (args.skip_collect is False and False)):
        if args.no_render_after_edit:
            return rc

    if args.keywords:
        cfg["keywords"] = [k.strip() for k in args.keywords.split(",") if k.strip()]
        cfg["_keywords_override"] = True
        cfg["keyword_rotation"] = False

    if cfg.get("require_regional_female_persona", False):
        conn = db.connect(db.db_path_from_config(cfg))
        print("[対象フィルタ] 収集前チェック")
        apply_target_filter(conn, cfg)
        conn.close()

    if not args.skip_collect and not args.import_json and not edit:
        print("[1/3] 収集（公開ページ）")
        try:
            st = collect(cfg, limit=args.limit, engine=args.engine)
            print(f"  収集結果: 検索 {st['keywords_ok']}/{st['keywords_requested']}語 成功, 検索で発見 {st['search_posts_found']}件, "
                  f"プロフィール {st['profiles_ok']}/{st['profiles_requested']}件 成功 (失敗 {st['profiles_failed']}), "
                  f"新規 {st['new_accounts']}件, 未成年除外 {st['underage_excluded']}件, 業者除外 {st.get('vendor_excluded', 0)}件, "f"エンジン={st.get('engine')}, " + (f"PW成功 {st['playwright']['ok']} / HTTPフォールバック {st['playwright']['fallback_http']} / DOM補完+{st['playwright']['dom_extra_posts']}件, " if st.get("playwright") else "") + f"HTTPリクエスト {st['http']['requests']}回")
            if st["failures"]:
                print("  取得できなかったもの:")
                for f in st["failures"][:20]:
                    print("   - " + f)
        except Exception as e:  # 収集が失敗しても既存データで出力は続ける
            print(f"  収集中にエラー: {e}")
            traceback.print_exc()
    elif args.limit is not None and not edit:
        pass

    print("[2/3] 分析")
    conn = db.connect(db.db_path_from_config(cfg))
    refresh_account_labels(conn)
    if cfg.get("require_regional_female_persona", False):
        fr = apply_target_filter(conn, cfg)
        if fr.get("reasons"):
            print("  対象外の内訳: " + ", ".join(f"{k} {v}件" for k, v in sorted(fr["reasons"].items(), key=lambda x: -x[1])))
    conn.close()
    a = analyze(cfg)
    print("[3/3] CSV / HTML 出力")
    render(cfg, a)
    docs_dir = Path(cfg.get("docs_dir") or (Path(__file__).resolve().parent / "docs"))
    out_dir = Path(cfg.get("output_dir") or "output")
    out_dir = out_dir if out_dir.is_absolute() else Path(__file__).resolve().parent / out_dir
    if docs_dir.exists() and (out_dir / "index.html").exists():
        shutil.copy2(out_dir / "index.html", docs_dir / "index.html")
        (docs_dir / ".nojekyll").write_text("", encoding="utf-8")
        print(f"  GitHub Pages 同期: {docs_dir / 'index.html'}")
    print(f"完了 ({time.time() - t0:.1f}秒)。output/index.html をブラウザで開いてください。")
    return rc


if __name__ == "__main__":
    sys.exit(main())
