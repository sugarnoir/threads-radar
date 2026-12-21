# -*- coding: utf-8 -*-
"""公開ページからの収集。

1. config.json の keywords で公開検索ページ (threads.com/search?q=...) を取得
2. 追跡中アカウント＋検索で見つかった新規候補の公開プロフィール (threads.com/@user) を取得
3. 未成年を明記したアカウントは自動除外、DM誘導パターンはタグ付け
4. スナップショットを SQLite に保存（取得失敗はログに残して続行）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import db
from common import (Fetcher, FetchError, classify_genre, detect_dm_solicitation, detect_funnels,
                    detect_underage, iso_now, norm_username, parse_profile_page, parse_search_page,
                    parse_ts, profile_url, search_url)


def sync_config_lists(conn, cfg: dict) -> None:
    """config の seed_accounts / excluded_accounts を DB に反映。"""
    for u in cfg.get("seed_accounts") or []:
        u = norm_username(u)
        if not u:
            continue
        if db.get_account(conn, u) is None:
            db.upsert_account(conn, u, source="seed", tracked=1, status="active")
    for item in cfg.get("excluded_accounts") or []:
        if isinstance(item, dict):
            u, reason = norm_username(item.get("username", "")), item.get("reason") or "config.json の除外リスト"
        else:
            u, reason = norm_username(str(item)), "config.json の除外リスト"
        if u and not db.is_excluded(conn, u):
            db.exclude(conn, u, reason, "config")
    conn.commit()


def _account_text(prof: dict) -> str:
    posts = prof.get("posts") or []
    return " ".join([prof.get("display_name") or "", prof.get("bio") or "", " ".join(prof.get("profile_tags") or []),
                     " ".join((p.get("text") or "") + " " + (p.get("topic") or "") for p in posts[:15])])


def _save_post(conn, run_id, p: dict, captured_at: str, source: str) -> None:
    p = dict(p)
    p["dm_solicitation"] = detect_dm_solicitation(p.get("text") or "")
    db.upsert_post(conn, p, captured_at)
    if any(p.get(k) is not None for k in ("likes", "replies", "reposts", "quotes")):
        db.add_post_snapshot(conn, p["code"], run_id, captured_at, p.get("likes"), p.get("replies"),
                             p.get("reposts"), p.get("quotes"), source)


def collect(cfg: dict, limit: int | None = None, log=print) -> dict:
    conn = db.connect(db.db_path_from_config(cfg))
    sync_config_lists(conn, cfg)
    started = iso_now()
    run_id = db.start_run(conn, "collect" if limit is None else f"collect(limit={limit})")
    fetcher = Fetcher(cfg, log=log)
    stats = {"run_id": run_id, "keywords_requested": 0, "keywords_ok": 0, "search_posts_found": 0,
             "profiles_requested": 0, "profiles_ok": 0, "profiles_failed": 0, "posts_saved": 0,
             "new_accounts": 0, "underage_excluded": 0, "failures": []}

    # ---------------- 1. キーワード検索
    keywords = list(cfg.get("keywords") or [])
    max_kw = int(cfg.get("max_search_keywords_per_run") or len(keywords))
    keywords = keywords[:max_kw]
    if limit is not None:
        keywords = keywords[:max(1, min(len(keywords), 3))]
    serp_types = cfg.get("search_serp_types") or ["default"]
    discovered: dict[str, dict] = {}
    for kw in keywords:
        stats["keywords_requested"] += 1
        got_any = False
        for serp in serp_types:
            url = search_url(kw, serp)
            try:
                h, fu = fetcher.get(url)
            except FetchError as e:
                db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", False, str(e))
                stats["failures"].append(f"検索「{kw}」: {e}")
                log(f"  [検索] {kw}: 取得失敗 ({e})")
                continue
            posts = parse_search_page(h, kw)
            if not posts:
                db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", False, "検索結果の投稿データなし")
                log(f"  [検索] {kw}: 結果0件（またはデータなし）")
                continue
            got_any = True
            captured = iso_now()
            stats["search_posts_found"] += len(posts)
            db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", True, f"{len(posts)}件")
            for p in posts:
                author = p.get("username")
                if not author:
                    continue
                under = detect_underage(p.get("text") or "")
                if db.is_excluded(conn, author):
                    continue
                if under and cfg.get("auto_exclude_underage", True):
                    # 未成年を明記した投稿の投稿者は保存せず除外名簿へ
                    db.exclude(conn, author, f"投稿文に{under}があるため自動除外", "underage")
                    db.upsert_candidate(conn, author, kw, "", p.get("url"), p.get("author_followers"),
                                        "underage", f"投稿文に{under}", captured)
                    stats["underage_excluded"] += 1
                    continue
                _save_post(conn, run_id, p, captured, "search")
                stats["posts_saved"] += 1
                if db.get_account(conn, author) is None:
                    d = discovered.setdefault(author, {"found_by": kw, "sample_text": p.get("text") or "",
                                                       "sample_url": p.get("url"), "followers": p.get("author_followers")})
                    db.upsert_candidate(conn, author, kw, (p.get("text") or "")[:200], p.get("url"),
                                        p.get("author_followers"), "new", None, captured)
                elif p.get("author_followers") is not None:
                    pass
            log(f"  [検索] {kw}: {len(posts)}件")
        if got_any:
            stats["keywords_ok"] += 1
        conn.commit()

    # ---------------- 2. プロフィール巡回
    cap = int(cfg.get("max_accounts_per_run") or 120)
    if limit is not None:
        cap = min(cap, limit)
    tracked = [r["username"] for r in conn.execute(
        "SELECT username FROM accounts WHERE tracked=1 AND status!='excluded' "
        "ORDER BY COALESCE(last_fetched_at,'') ASC, username ASC")]
    tracked = [u for u in tracked if not db.is_excluded(conn, u)]
    targets = tracked[:cap]
    if cfg.get("discover_new_accounts", True):
        room = max(0, cap - len(targets)) if limit is None else max(0, limit - len(targets))
        room = min(room, int(cfg.get("max_discovered_profiles_per_run") or 0)) if limit is None else room
        new_cands = [r["username"] for r in conn.execute(
            "SELECT username FROM candidates WHERE status='new' ORDER BY hits DESC, last_seen DESC")]
        new_cands = [u for u in new_cands if u not in targets and not db.is_excluded(conn, u)]
        targets += new_cands[:room]

    log(f"  [巡回] 対象プロフィール {len(targets)}件（追跡中 {len(tracked)}件）")
    for u in targets:
        stats["profiles_requested"] += 1
        url = profile_url(u)
        try:
            h, fu = fetcher.get(url)
        except FetchError as e:
            stats["profiles_failed"] += 1
            stats["failures"].append(f"@{u}: {e}")
            db.log_fetch(conn, run_id, "profile", u, False, str(e))
            conn.execute("UPDATE accounts SET last_error=?, fail_count=fail_count+1, last_fetched_at=? WHERE username=?",
                         (str(e), iso_now(), u))
            conn.commit()
            log(f"  [垢] @{u}: 取得失敗 ({e})")
            continue
        if "/login" in fu:
            msg = "プロフィールが見つからない（削除・凍結・ユーザー名変更の可能性）"
            stats["profiles_failed"] += 1
            stats["failures"].append(f"@{u}: {msg}")
            db.log_fetch(conn, run_id, "profile", u, False, msg)
            conn.execute("UPDATE accounts SET last_error=?, fail_count=fail_count+1, last_fetched_at=?, "
                         "status=CASE WHEN fail_count>=2 THEN 'unavailable' ELSE status END WHERE username=?",
                         (msg, iso_now(), u))
            conn.commit()
            log(f"  [垢] @{u}: {msg}")
            continue
        prof = parse_profile_page(h, u)
        captured = iso_now()
        if "error" in prof:
            stats["profiles_failed"] += 1
            stats["failures"].append(f"@{u}: {prof['error']}")
            db.log_fetch(conn, run_id, "profile", u, False, prof["error"])
            conn.execute("UPDATE accounts SET last_error=?, fail_count=fail_count+1, last_fetched_at=? WHERE username=?",
                         (prof["error"], captured, u))
            conn.commit()
            log(f"  [垢] @{u}: {prof['error']}")
            continue

        uname = prof["username"] or u
        text_all = _account_text(prof)
        under = detect_underage(prof.get("display_name") or "", prof.get("bio") or "",
                                " ".join(prof.get("profile_tags") or []),
                                " ".join((p.get("text") or "") for p in prof["posts"]))
        if under and cfg.get("auto_exclude_underage", True):
            db.exclude(conn, uname, f"{under}のため自動除外", "underage")
            db.upsert_candidate(conn, uname, "profile", "", url, prof.get("followers"), "underage", under, captured)
            # 既に保存済みの投稿があれば削除（未成年の投稿を保持しない）
            conn.execute("DELETE FROM post_snapshots WHERE code IN (SELECT code FROM posts WHERE username=?)", (uname,))
            conn.execute("DELETE FROM posts WHERE username=?", (uname,))
            stats["underage_excluded"] += 1
            db.log_fetch(conn, run_id, "profile", uname, True, f"未成年明記のため除外: {under}")
            conn.commit()
            log(f"  [垢] @{uname}: 未成年明記のため自動除外 ({under})")
            continue

        posts = prof["posts"]
        own_top = [p for p in posts if not p.get("is_reply")]
        existing = db.get_account(conn, uname)
        genre = None
        if not (existing and existing["genre_manual"]):
            genre = classify_genre(text_all, existing["genre"] if existing else None)
        funnels = detect_funnels(prof.get("bio") or "", prof.get("bio_links") or [],
                                 " ".join(p.get("text") or "" for p in posts), prof.get("profile_tags"))
        dm = detect_dm_solicitation(text_all)
        is_new = db.upsert_account(
            conn, uname, seen_at=captured,
            display_name=prof.get("display_name"), bio=prof.get("bio"), profile_tags=prof.get("profile_tags"),
            bio_links=prof.get("bio_links"), followers=prof.get("followers"),
            is_private=1 if prof.get("private") else 0, is_verified=1 if prof.get("verified") else 0,
            genre=genre, funnels=funnels, dm_solicitation=1 if dm else 0,
            status="private" if prof.get("private") else "active",
            source=(existing["source"] if existing else "search"), last_error="", fail_count=0,
            last_fetched_at=captured, tracked=1)
        if is_new:
            stats["new_accounts"] += 1
        conn.execute("UPDATE candidates SET status='promoted' WHERE username=?", (uname,))
        db.add_account_snapshot(conn, uname, run_id, captured, prof.get("followers"), len(own_top), "profile")
        for p in posts:
            p = dict(p)
            p["username"] = uname
            if detect_underage(p.get("text") or ""):
                continue
            _save_post(conn, run_id, p, captured, "profile")
            stats["posts_saved"] += 1
        stats["profiles_ok"] += 1
        db.log_fetch(conn, run_id, "profile", uname, True, f"投稿{len(posts)}件 / フォロワー{prof.get('followers')}")
        conn.commit()
        log(f"  [垢] @{uname}: フォロワー{prof.get('followers')} 投稿{len(posts)}件")

    stats["http"] = fetcher.stats
    db.finish_run(conn, run_id, "ok", keywords_requested=stats["keywords_requested"], keywords_ok=stats["keywords_ok"],
                  search_posts_found=stats["search_posts_found"], profiles_requested=stats["profiles_requested"],
                  profiles_ok=stats["profiles_ok"], profiles_failed=stats["profiles_failed"],
                  posts_saved=stats["posts_saved"], new_accounts=stats["new_accounts"],
                  underage_excluded=stats["underage_excluded"],
                  notes=json.dumps({"failures": stats["failures"][:50], "http": fetcher.stats}, ensure_ascii=False))
    conn.close()
    return stats


# ---------------------------------------------------------------- import
def _exclusion_usernames(entry) -> list[str]:
    if isinstance(entry, dict):
        s = entry.get("username") or ""
    else:
        s = str(entry)
    s = s.replace("(検索結果のみ)", "").replace("（検索結果のみ）", "")
    return [norm_username(x) for x in s.split(",") if norm_username(x)]


def import_json(cfg: dict, path: str | Path, log=print) -> dict:
    """既存スキャンJSON（threads-scan/latest_scan.json 形式）を取り込む。"""
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    conn = db.connect(db.db_path_from_config(cfg))
    sync_config_lists(conn, cfg)
    scan = data.get("scan") or {}
    captured_dt = parse_ts(scan.get("scanned_at")) if scan.get("scanned_at") else None
    captured = captured_dt.isoformat(timespec="seconds") if captured_dt else iso_now()
    run_id = db.start_run(conn, f"import:{path.name}", started_at=captured)
    res = {"accounts": 0, "posts": 0, "excluded": 0, "skipped_underage": 0}

    for e in scan.get("excluded") or []:
        reason = e.get("reason") if isinstance(e, dict) else "インポート時の除外"
        for u in _exclusion_usernames(e):
            db.exclude(conn, u, reason or "インポート時の除外", "underage" if "除外" in (reason or "") else "import")
            res["excluded"] += 1
    for u in scan.get("unavailable_profiles") or []:
        u = norm_username(u)
        if u and db.get_account(conn, u) is None:
            db.upsert_account(conn, u, source="import", status="unavailable", tracked=1,
                              last_error="前回スキャンで取得不可")

    excluded_now = {r["username"] for r in conn.execute("SELECT username FROM exclusions WHERE active=1")}
    for a in data.get("accounts") or []:
        u = norm_username(a.get("username", ""))
        if not u:
            continue
        text_all = " ".join([a.get("display_name") or "", a.get("bio") or "", " ".join(a.get("profile_tags") or [])])
        under = detect_underage(text_all)
        if u in excluded_now or (under and cfg.get("auto_exclude_underage", True)):
            if under and u not in excluded_now:
                db.exclude(conn, u, f"{under}のため自動除外", "underage")
            res["skipped_underage"] += 1
            continue
        links = a.get("bio_links") or []
        db.upsert_account(
            conn, u, seen_at=captured, display_name=a.get("display_name"), bio=a.get("bio"),
            profile_tags=a.get("profile_tags") or [], bio_links=links, followers=a.get("followers"),
            genre=a.get("genre"), genre_manual=1 if a.get("genre") else 0, note=a.get("note"),
            source="import", tracked=1, status="active")
        db.add_account_snapshot(conn, u, run_id, captured, a.get("followers"), a.get("posts_on_public_page"), "import")
        res["accounts"] += 1

    known = {r["username"] for r in conn.execute("SELECT username FROM accounts")}
    excluded_now = {r["username"] for r in conn.execute("SELECT username FROM exclusions WHERE active=1")}
    for p in data.get("posts") or []:
        u = norm_username(p.get("author", ""))
        code = p.get("code")
        if not code or not u:
            continue
        if u in excluded_now or detect_underage(p.get("text") or ""):
            res["skipped_underage"] += 1
            continue
        posted = parse_ts(p.get("date") or p.get("date_jst"))
        rec = {
            "code": code, "username": u, "url": p.get("url") or f"https://www.threads.com/@{u}/post/{code}",
            "posted_at": posted.isoformat(timespec="seconds") if posted else None,
            "text": p.get("text") or "", "topic": p.get("topic"),
            "hashtags": __import__("common").HASHTAG_RE.findall(p.get("text") or ""),
            "links": __import__("common").URL_RE.findall(p.get("text") or ""),
            "is_reply": bool(p.get("is_reply")), "media_type": p.get("media_type"),
            "dm_solicitation": detect_dm_solicitation(p.get("text") or ""),
        }
        db.upsert_post(conn, rec, captured)
        db.add_post_snapshot(conn, code, run_id, captured, p.get("likes"), p.get("replies"), p.get("reposts"),
                             p.get("quotes"), "import")
        if u not in known:
            db.upsert_account(conn, u, seen_at=captured, followers=p.get("author_followers"), source="import",
                              tracked=1, genre=p.get("genre"))
            db.add_account_snapshot(conn, u, run_id, captured, p.get("author_followers"), None, "import")
            known.add(u)
        res["posts"] += 1

    # 取り込み後に誘導手法・DMタグを再計算
    refresh_account_labels(conn)
    conn.commit()
    db.finish_run(conn, run_id, "ok", finished_at=captured, profiles_ok=res["accounts"], posts_saved=res["posts"],
                  underage_excluded=res["skipped_underage"], notes=json.dumps(res, ensure_ascii=False))
    conn.close()
    log(f"  インポート完了: アカウント{res['accounts']}件 / 投稿{res['posts']}件 / 除外登録{res['excluded']}件")
    return res


def refresh_account_labels(conn) -> None:
    """保存済みのプロフィール・投稿から誘導手法とDM誘導フラグを再計算。"""
    rows = conn.execute("SELECT * FROM accounts").fetchall()
    for a in rows:
        posts = conn.execute("SELECT text, topic FROM posts WHERE username=?", (a["username"],)).fetchall()
        ptxt = " ".join((p["text"] or "") + " " + (p["topic"] or "") for p in posts)
        tags = db.jload(a["profile_tags"])
        links = db.jload(a["bio_links"])
        funnels = detect_funnels(a["bio"] or "", links, ptxt, tags)
        dm = detect_dm_solicitation(" ".join([a["bio"] or "", ptxt]))
        genre = a["genre"]
        if not a["genre_manual"] or not genre:
            genre = classify_genre(" ".join([a["display_name"] or "", a["bio"] or "", " ".join(tags), ptxt]))
        conn.execute("UPDATE accounts SET funnels=?, dm_solicitation=?, genre=? WHERE username=?",
                     (db.jdump(funnels), 1 if dm else 0, genre, a["username"]))
    conn.commit()


if __name__ == "__main__":
    from common import load_config
    cfg = load_config()
    if len(sys.argv) > 2 and sys.argv[1] == "--import-json":
        import_json(cfg, sys.argv[2])
    else:
        print(json.dumps(collect(cfg), ensure_ascii=False, indent=2))
