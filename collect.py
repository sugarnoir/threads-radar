# -*- coding: utf-8 -*-
"""公開ページからの収集（Playwright 実ブラウザ巡回 ＋ HTTP フォールバック）。

1. config.json の keywords で公開検索ページ (threads.com/search?q=...) を取得
2. 追跡中アカウント＋検索で見つかった新規候補の公開プロフィール (threads.com/@user) を取得
3. 未成年を明記したアカウント・明らかな業者/スパムアカウントは自動除外、DM誘導パターンはタグ付け
4. スナップショットを SQLite に保存（取得失敗はログに残して続行）
※ 非公開API / 内部GraphQL / doc_id / lsd トークンは一切使用しません。
"""
from __future__ import annotations

import json
import random
import re
import shutil
import sys
import time
from pathlib import Path

import db
from common import (
    classify_search_post,
    _place_hits,
    classify_target_account,
    BROWSER_UA,
    HASHTAG_RE,
    URL_RE,
    FetchError,
    Fetcher,
    classify_genre,
    detect_dm_solicitation,
    detect_funnels,
    detect_underage,
    detect_vendor_spam,
    iso_now,
    norm_username,
    parse_profile_page,
    parse_search_page,
    parse_ts,
    profile_url,
    search_url,
)


def _find_chromium_executable(cfg: dict) -> str | None:
    custom = (cfg.get("playwright_executable_path") or "").strip()
    if custom and Path(custom).exists():
        return custom
    for candidate in (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if Path(candidate).exists():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def _parse_metric_number(raw: str | None) -> int | None:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace(" ", "")
    if not s:
        return None
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)([万億kKmM]?)$", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    mult = {"": 1, "k": 1_000, "m": 1_000_000, "万": 10_000, "億": 100_000_000}.get(unit, 1)
    return int(round(val * mult))


_DOM_HARVEST_JS = r"""() => {
  const results = [];
  const seen = new Set();
  const postLinks = Array.from(document.querySelectorAll('a[href*="/post/"]'));
  for (const a of postLinks) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\/@([^/?#]+)\/post\/([A-Za-z0-9_-]+)/);
    if (!m) continue;
    const username = m[1].toLowerCase();
    const code = m[2];
    if (seen.has(code)) continue;
    seen.add(code);

    let card = a;
    for (let i = 0; i < 10 && card && card.parentElement; i++) {
      card = card.parentElement;
      if (card.querySelectorAll('svg').length >= 4 && card.querySelector('time')) break;
    }
    if (!card) continue;

    const timeEl = card.querySelector('time');
    const posted_at = timeEl ? timeEl.getAttribute('datetime') : null;

    let likes = null, replies = null, reposts = null;
    for (const svg of card.querySelectorAll('svg')) {
      const titleEl = svg.querySelector('title');
      const label = ((svg.getAttribute('aria-label') || '') + ' ' + (titleEl ? titleEl.textContent : '')).trim();
      if (!label) continue;
      const btn = svg.closest('[role="button"], button') || svg.parentElement;
      const txt = btn ? (btn.innerText || '').trim().split(/\s+/)[0] : '';
      if (/いいね|Like/i.test(label) && likes === null) likes = txt || '0';
      else if (/コメント|返信|Comment|Reply/i.test(label) && replies === null) replies = txt || '0';
      else if (/再投稿|リポスト|Repost/i.test(label) && reposts === null) reposts = txt || '0';
    }

    const lines = (card.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const bodyLines = [];
    for (let idx = 0; idx < lines.length; idx++) {
      const ln = lines[idx];
      if (idx === 0 && ln.toLowerCase() === username) continue;
      if (idx <= 2 && /^(\d+(?:秒|分|時間|日|週間|か月|年)|20\d{2}\/\d{1,2}\/\d{1,2})$/.test(ln)) continue;
      if (/^([0-9,.]+[万億kKmM]?)$/.test(ln) && idx >= lines.length - 4) continue;
      if (/^(翻訳する|Translate|もっと見る|返信|再投稿|シェアする)$/.test(ln)) continue;
      bodyLines.push(ln);
    }

    const links = Array.from(card.querySelectorAll('a[href^="http"]'))
      .map(el => el.getAttribute('href'))
      .filter(u => u && !/threads\.(?:com|net)\//.test(u));

    results.push({
      code,
      username,
      url: 'https://www.threads.com/@' + username + '/post/' + code,
      posted_at,
      text: bodyLines.join('\n').trim(),
      likes,
      replies,
      reposts,
      links: [...new Set(links)],
    });
  }
  return results;
}"""


def _normalize_dom_post(raw: dict, found_by: str | None = None) -> dict:
    posted_dt = parse_ts(raw.get("posted_at"))
    text = raw.get("text") or ""
    links = list(raw.get("links") or []) + URL_RE.findall(text)
    out = {
        "code": raw["code"],
        "username": (raw.get("username") or "").lower(),
        "url": raw.get("url") or f"https://www.threads.com/@{raw.get('username', '')}/post/{raw['code']}",
        "posted_at": posted_dt.isoformat(timespec="seconds") if posted_dt else None,
        "text": text,
        "topic": None,
        "hashtags": HASHTAG_RE.findall(text),
        "is_reply": False,
        "likes": _parse_metric_number(raw.get("likes")),
        "replies": _parse_metric_number(raw.get("replies")),
        "reposts": _parse_metric_number(raw.get("reposts")),
        "quotes": None,
        "media_type": "text",
        "links": list(dict.fromkeys(links)),
        "author_followers": None,
    }
    if found_by:
        out["found_by"] = found_by
    return out


def _merge_posts(embedded_posts: list[dict], dom_posts: list[dict], owner_username: str | None = None) -> list[dict]:
    """埋め込みJSONの投稿を優先しつつ、スクロールでDOMにのみ現れた投稿を補完統合する。"""
    merged: dict[str, dict] = {}
    for p in embedded_posts:
        if p.get("code"):
            merged[p["code"]] = dict(p)
    for d in dom_posts:
        code = d.get("code")
        if not code:
            continue
        if owner_username and d.get("username") and d["username"].lower() != owner_username.lower():
            continue
        if code not in merged:
            merged[code] = dict(d)
        else:
            cur = merged[code]
            if not cur.get("text") and d.get("text"):
                cur["text"] = d["text"]
            for k in ("likes", "replies", "reposts"):
                if cur.get(k) is None and d.get(k) is not None:
                    cur[k] = d[k]
    out = list(merged.values())
    out.sort(key=lambda x: x.get("posted_at") or "", reverse=True)
    return out


class PlaywrightFetcher:
    """ヘッドレス Chromium（Playwright）による公開ページ巡回。"""

    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self.timeout_ms = int(cfg.get("request_timeout_sec", 30)) * 1000
        self.scroll_rounds = max(0, int(cfg.get("scroll_rounds", 4)))
        self.profile_scroll_rounds = max(0, int(cfg.get("profile_scroll_rounds", 8)))
        self.posts_per_account_target = max(1, int(cfg.get("posts_per_account_target", 20)))
        self.delay_min = float(cfg.get("scroll_delay_min_sec", 1.2))
        self.delay_max = max(self.delay_min, float(cfg.get("scroll_delay_max_sec", 2.4)))
        self.headless = bool(cfg.get("playwright_headless", True))
        self.executable_path = _find_chromium_executable(cfg)
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self.stats = {
            "pages": 0,
            "ok": 0,
            "fallback_http": 0,
            "failed": 0,
            "dom_extra_posts": 0,
            "executable": self.executable_path or "playwright-bundled",
        }

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        launch_kwargs = {
            "headless": self.headless,
            "args": [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        }
        if self.executable_path:
            launch_kwargs["executable_path"] = self.executable_path
        self._browser = self._pw.chromium.launch(**launch_kwargs)
        self._context = self._browser.new_context(
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            viewport={"width": 1280, "height": 900},
            user_agent=BROWSER_UA,
        )
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.timeout_ms)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    def _polite_sleep(self) -> None:
        time.sleep(random.uniform(self.delay_min, self.delay_max))

    def _dismiss_public_modals(self) -> None:
        try:
            if self._page.locator('[role="dialog"]').count() > 0:
                self._page.keyboard.press("Escape")
                for sel in ('[role="dialog"] [aria-label="閉じる"]', '[role="dialog"] [aria-label="Close"]'):
                    loc = self._page.locator(sel)
                    if loc.count() > 0:
                        loc.first.click(timeout=1500)
                        break
        except Exception:
            pass

    def _load_and_scroll(self, url: str, rounds: int, found_by: str | None = None,
                         owner_username: str | None = None, target_posts: int | None = None) -> tuple[str, str, list[dict]]:
        self.stats["pages"] += 1
        self._polite_sleep()
        self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        self._page.wait_for_timeout(2200)
        final_url = self._page.url
        if "/login" in final_url:
            return self._page.content(), final_url, []

        self._dismiss_public_modals()
        dom_by_code: dict[str, dict] = {}
        html_initial = self._page.content()

        def harvest() -> int:
            added = 0
            try:
                items = self._page.evaluate(_DOM_HARVEST_JS) or []
                for it in items:
                    c = it.get("code")
                    if not c:
                        continue
                    if owner_username and (it.get("username") or "").lower() != owner_username.lower():
                        continue
                    if c not in dom_by_code:
                        dom_by_code[c] = _normalize_dom_post(it, found_by=found_by)
                        added += 1
            except Exception:
                pass
            return added

        harvest()
        zero_streak = 0
        for _ in range(rounds):
            if target_posts and len(dom_by_code) >= target_posts:
                break
            self._dismiss_public_modals()
            try:
                self._page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            except Exception:
                break
            self._polite_sleep()
            added = harvest()
            if added == 0:
                zero_streak += 1
                if zero_streak >= 2:
                    break
            else:
                zero_streak = 0

        html_final = self._page.content()
        combined_html = html_initial if ('"like_count"' in html_initial or '"follower_count"' in html_initial) else html_final
        return combined_html, self._page.url, list(dom_by_code.values())

    def fetch_search(self, url: str, keyword: str) -> tuple[list[dict], str]:
        html, final_url, dom_posts = self._load_and_scroll(url, self.scroll_rounds, found_by=keyword)
        if "/login" in final_url:
            raise FetchError("ログイン画面にリダイレクト")
        embedded = parse_search_page(html, keyword)
        merged = _merge_posts(embedded, dom_posts)
        extra = max(0, len(merged) - len(embedded))
        self.stats["dom_extra_posts"] += extra
        if not merged:
            raise FetchError("検索結果の投稿データなし")
        self.stats["ok"] += 1
        return merged, final_url

    def fetch_profile(self, url: str, username: str) -> tuple[dict, str]:
        html, final_url, dom_posts = self._load_and_scroll(
            url, self.profile_scroll_rounds, owner_username=username, target_posts=self.posts_per_account_target
        )
        if "/login" in final_url:
            return {"username": username, "login_redirect": True}, final_url
        prof = parse_profile_page(html, username)
        if "error" in prof:
            raise FetchError(prof["error"])
        before = len(prof.get("posts") or [])
        prof["posts"] = _merge_posts(prof.get("posts") or [], dom_posts, owner_username=prof.get("username") or username)
        extra = max(0, len(prof["posts"]) - before)
        self.stats["dom_extra_posts"] += extra
        self.stats["ok"] += 1
        return prof, final_url


def _persona_fallback_terms(kw: str) -> list[str]:
    """複合キーワードから地域語を除いたペルソナ語（検索でヒットしやすい語）を返す。"""
    parts = [p for p in re.split(r"[\s　]+", kw) if p]
    persona = [p for p in parts if not _place_hits(p)]
    out = []
    for p in persona:
        if p in ("女子",):
            continue
        out.append(p)
    joined = "".join(persona)
    if joined and joined not in out and len(persona) > 1:
        out.append(joined)
    pref = [p for p in out if re.search(r"裏垢女子|裏アカ女子|彼氏募集|メンヘラ女子", p)]
    # 性別が分からない語（寝落ち通話・通話募集・寂しい等）は女の子ペルソナ語に置き換える
    res = pref if pref else ["裏垢女子", "彼氏募集"]
    return res[:2]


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
    return " ".join([
        prof.get("display_name") or "",
        prof.get("bio") or "",
        " ".join(prof.get("profile_tags") or []),
        " ".join((p.get("text") or "") + " " + (p.get("topic") or "") for p in posts[:15]),
    ])


def _save_post(conn, run_id, p: dict, captured_at: str, source: str) -> None:
    p = dict(p)
    p["dm_solicitation"] = detect_dm_solicitation(p.get("text") or "")
    db.upsert_post(conn, p, captured_at)
    if any(p.get(k) is not None for k in ("likes", "replies", "reposts", "quotes")):
        db.add_post_snapshot(
            conn, p["code"], run_id, captured_at,
            p.get("likes"), p.get("replies"), p.get("reposts"), p.get("quotes"), source,
        )


def _select_keywords(conn, cfg: dict, limit: int | None) -> list[str]:
    keywords = list(cfg.get("keywords") or [])
    if not keywords:
        return []
    max_kw = int(cfg.get("max_search_keywords_per_run") or len(keywords))
    if limit is not None and not cfg.get("_keywords_override"):
        max_kw = max(1, min(len(keywords), max_kw, 4 if limit >= 10 else 3))
    else:
        max_kw = min(len(keywords), max_kw)
    if cfg.get("keyword_rotation", True) and len(keywords) > max_kw:
        prev_runs = conn.execute("SELECT COUNT(*) FROM runs WHERE mode LIKE 'collect%'").fetchone()[0]
        offset = (prev_runs * max_kw) % len(keywords)
        rotated = keywords[offset:] + keywords[:offset]
        return rotated[:max_kw]
    return keywords[:max_kw]


def resolve_engine(cfg: dict, engine_override: str | None = None) -> str:
    req = (engine_override or cfg.get("engine") or "auto").strip().lower()
    if req not in ("auto", "playwright", "http"):
        req = "auto"
    if req == "http":
        return "http"
    if playwright_available():
        return "playwright"
    if req == "playwright":
        raise RuntimeError("Playwright がインストールされていません。pip install playwright または --engine http を使ってください。")
    return "http"


def collect(cfg: dict, limit: int | None = None, engine: str | None = None, log=print) -> dict:
    conn = db.connect(db.db_path_from_config(cfg))
    sync_config_lists(conn, cfg)
    active_engine = resolve_engine(cfg, engine)
    mode_label = f"collect[{active_engine}]" if limit is None else f"collect[{active_engine}](limit={limit})"
    run_id = db.start_run(conn, mode_label)
    http_fetcher = Fetcher(cfg, log=log)
    stats = {
        "run_id": run_id,
        "engine": active_engine,
        "keywords_requested": 0,
        "keywords_ok": 0,
        "search_posts_found": 0,
        "profiles_requested": 0,
        "profiles_ok": 0,
        "profiles_failed": 0,
        "posts_saved": 0,
        "new_accounts": 0,
        "underage_excluded": 0,
        "vendor_excluded": 0,
        "failures": [],
        "playwright": None,
    }

    pw_ctx = PlaywrightFetcher(cfg, log=log) if active_engine == "playwright" else None
    pw_fetcher = None
    if pw_ctx is not None:
        try:
            pw_fetcher = pw_ctx.__enter__()
            log(f"  [エンジン] Playwright ヘッドレス Chromium ({pw_fetcher.stats['executable']}) / 検索スクロール{pw_fetcher.scroll_rounds}回・プロフィール{pw_fetcher.profile_scroll_rounds}回")
        except Exception as e:
            log(f"  [エンジン] Playwright 起動失敗のため HTTP にフォールバック: {e}")
            active_engine = "http"
            stats["engine"] = "http"
            pw_fetcher = None
    else:
        log("  [エンジン] HTTP 公開HTMLモード")

    try:
        # ---------------- 1. キーワード検索
        keywords = _select_keywords(conn, cfg, limit)
        serp_types = cfg.get("search_serp_types") or ["default"]
        discovered: dict[str, dict] = {}
        for kw in keywords:
            stats["keywords_requested"] += 1
            got_any = False
            for serp in serp_types:
                url = search_url(kw, serp)
                posts = None
                via = active_engine
                prefer_http = (engine or cfg.get("engine") or "auto").strip().lower() != "playwright"
                if prefer_http:
                    try:
                        h, _ = http_fetcher.get(url)
                        posts = parse_search_page(h, kw)
                        via = "http"
                    except FetchError:
                        posts = None
                if (not posts) and pw_fetcher is not None:
                    try:
                        pw_posts, _ = pw_fetcher.fetch_search(url, kw)
                        posts = _merge_posts(posts or [], pw_posts or [])
                        via = "playwright" if not prefer_http else "http+playwright"
                    except Exception as e:
                        pw_fetcher.stats["fallback_http"] += 1
                        if posts is None:
                            log(f"  [検索] {kw}: Playwright 失敗({e}) → HTTP フォールバック")
                            via = "http-fallback"
                if posts is None and not prefer_http:
                    try:
                        h, _ = http_fetcher.get(url)
                        posts = parse_search_page(h, kw)
                    except FetchError as e:
                        db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", False, str(e))
                        stats["failures"].append(f"検索「{kw}」: {e}")
                        log(f"  [検索] {kw}: 取得失敗 ({e})")
                        continue
                if not posts and cfg.get("require_regional_female_persona", False) and re.search(r"[\s　]", kw):
                    # 地域×ペルソナの複合キーワードで結果が返らない場合、ペルソナ側の語だけで再検索し、地域はプロフィール/投稿から判定する
                    for sub in _persona_fallback_terms(kw):
                        try:
                            if pw_fetcher is not None:
                                posts, _ = pw_fetcher.fetch_search(search_url(sub, serp), kw)
                            else:
                                h, _ = http_fetcher.get(search_url(sub, serp))
                                posts = parse_search_page(h, kw)
                        except Exception:
                            posts = None
                        if posts:
                            via = f"{via}+fallback:{sub}"
                            log(f"  [検索] {kw}: 複合語で0件のため「{sub}」で再検索 → {len(posts)}件")
                            break
                if not posts:
                    db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", False, "検索結果の投稿データなし")
                    log(f"  [検索] {kw}: 結果0件（またはデータなし）")
                    continue
                got_any = True
                captured = iso_now()
                stats["search_posts_found"] += len(posts)
                db.log_fetch(conn, run_id, "search", f"{kw} [{serp}]", True, f"{len(posts)}件 ({via})")
                for p in posts:
                    author = p.get("username")
                    if not author or db.is_excluded(conn, author):
                        continue
                    under = detect_underage(p.get("text") or "")
                    if under and cfg.get("auto_exclude_underage", True):
                        db.exclude(conn, author, f"投稿文に{under}があるため自動除外", "underage")
                        db.upsert_candidate(conn, author, kw, "", p.get("url"), p.get("author_followers"),
                                            "underage", f"投稿文に{under}", captured)
                        stats["underage_excluded"] += 1
                        continue
                    spam = detect_vendor_spam(p.get("text") or "")
                    if spam and cfg.get("auto_exclude_vendor_spam", True):
                        db.exclude(conn, author, f"投稿文に{spam}があるため自動除外", "spam")
                        db.upsert_candidate(conn, author, kw, "", p.get("url"), p.get("author_followers"),
                                            "excluded", f"投稿文に{spam}", captured)
                        stats["vendor_excluded"] += 1
                        continue
                    if cfg.get("require_regional_female_persona", False) and db.get_account(conn, author) is None:
                        chk = classify_search_post(p.get("text") or "", kw)
                        if not chk["ok"]:
                            stats["offtarget_search_skipped"] = stats.get("offtarget_search_skipped", 0) + 1
                            continue
                    _save_post(conn, run_id, p, captured, f"search:{via}")
                    stats["posts_saved"] += 1
                    if db.get_account(conn, author) is None:
                        discovered.setdefault(author, {"found_by": kw, "sample_text": p.get("text") or "",
                                                       "sample_url": p.get("url"), "followers": p.get("author_followers")})
                        db.upsert_candidate(conn, author, kw, (p.get("text") or "")[:200], p.get("url"),
                                            p.get("author_followers"), "new", None, captured)
                log(f"  [検索] {kw}: {len(posts)}件 ({via})")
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
        if cfg.get("require_regional_female_persona", False) and cfg.get("discover_new_accounts", True):
            # 既存アクティブ（＋新規シード）を確実に上限まで更新しつつ、残枠を新規候補（地域×女の子/ネカマ検索で発見）に充てる
            fresh = [r["username"] for r in conn.execute(
                "SELECT username FROM candidates WHERE status='new' ORDER BY last_seen DESC, hits DESC")]
            fresh = [u for u in fresh if u not in tracked and not db.is_excluded(conn, u)]
            targets = tracked[:cap] + fresh[:max(0, cap - len(tracked[:cap]))]
        elif cfg.get("discover_new_accounts", True):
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
            prof = None
            fu = url
            via = active_engine
            prefer_http_prof = (engine or cfg.get("engine") or "auto").strip().lower() != "playwright"
            if prefer_http_prof:
                try:
                    h, fu = http_fetcher.get(url)
                    if "/login" not in fu:
                        hp = parse_profile_page(h, u)
                        if "error" not in hp:
                            prof = hp
                            via = "http"
                except FetchError:
                    prof = None
            need_pw = pw_fetcher is not None and (
                not prefer_http_prof
                or prof is None
                or (not prof.get("private") and len(prof.get("posts") or []) < 6)
            )
            if need_pw:
                try:
                    pw_prof, pw_fu = pw_fetcher.fetch_profile(url, u)
                    if not pw_prof.get("login_redirect") and "error" not in pw_prof:
                        if prof is None:
                            prof, fu, via = pw_prof, pw_fu, "playwright"
                        else:
                            prof["posts"] = _merge_posts(prof.get("posts") or [], pw_prof.get("posts") or [], owner_username=prof.get("username") or u)
                            via = "http+playwright"
                except Exception as e:
                    pw_fetcher.stats["fallback_http"] += 1
                    if prof is None:
                        log(f"  [垢] @{u}: Playwright 失敗({e}) → HTTP フォールバック")
                        via = "http-fallback"

            if prof is None:
                try:
                    h, fu = http_fetcher.get(url)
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
            under = detect_underage(
                prof.get("display_name") or "",
                prof.get("bio") or "",
                " ".join(prof.get("profile_tags") or []),
                " ".join((p.get("text") or "") for p in prof["posts"]),
            )
            if under and cfg.get("auto_exclude_underage", True):
                db.exclude(conn, uname, f"{under}のため自動除外", "underage")
                db.upsert_candidate(conn, uname, "profile", "", url, prof.get("followers"), "underage", under, captured)
                conn.execute("DELETE FROM post_snapshots WHERE code IN (SELECT code FROM posts WHERE username=?)", (uname,))
                conn.execute("DELETE FROM posts WHERE username=?", (uname,))
                stats["underage_excluded"] += 1
                db.log_fetch(conn, run_id, "profile", uname, True, f"未成年明記のため除外: {under}")
                conn.commit()
                log(f"  [垢] @{uname}: 未成年明記のため自動除外 ({under})")
                continue

            spam = detect_vendor_spam(
                prof.get("display_name") or "",
                prof.get("bio") or "",
                " ".join((p.get("text") or "") for p in prof["posts"][:5]),
            )
            if spam and cfg.get("auto_exclude_vendor_spam", True):
                db.exclude(conn, uname, f"{spam}のため自動除外", "spam")
                db.upsert_candidate(conn, uname, "profile", "", url, prof.get("followers"), "excluded", spam, captured)
                stats["vendor_excluded"] += 1
                db.log_fetch(conn, run_id, "profile", uname, True, f"業者/スパム自動除外: {spam}")
                conn.commit()
                log(f"  [垢] @{uname}: 業者/スパム自動除外 ({spam})")
                continue

            posts = prof["posts"]
            own_top = [p for p in posts if not p.get("is_reply")]
            existing = db.get_account(conn, uname)
            genre = None
            if not (existing and existing["genre_manual"]):
                genre = classify_genre(text_all, existing["genre"] if existing else None)
            funnels = detect_funnels(
                prof.get("bio") or "", prof.get("bio_links") or [],
                " ".join(p.get("text") or "" for p in posts), prof.get("profile_tags"),
            )
            dm = detect_dm_solicitation(text_all)
            is_new = db.upsert_account(
                conn, uname, seen_at=captured,
                display_name=prof.get("display_name"), bio=prof.get("bio"), profile_tags=prof.get("profile_tags"),
                bio_links=prof.get("bio_links"), followers=prof.get("followers"),
                is_private=1 if prof.get("private") else 0, is_verified=1 if prof.get("verified") else 0,
                genre=genre, funnels=funnels, dm_solicitation=1 if dm else 0,
                status="private" if prof.get("private") else "active",
                source=(existing["source"] if existing else "search"), last_error="", fail_count=0,
                last_fetched_at=captured, tracked=1,
            )
            if is_new:
                stats["new_accounts"] += 1
            conn.execute("UPDATE candidates SET status='promoted' WHERE username=?", (uname,))
            db.add_account_snapshot(conn, uname, run_id, captured, prof.get("followers"), len(own_top), f"profile:{via}")
            for p in posts:
                p = dict(p)
                p["username"] = uname
                if detect_underage(p.get("text") or ""):
                    continue
                _save_post(conn, run_id, p, captured, f"profile:{via}")
                stats["posts_saved"] += 1
            stats["profiles_ok"] += 1
            db.log_fetch(conn, run_id, "profile", uname, True, f"投稿{len(posts)}件 / フォロワー{prof.get('followers')} ({via})")
            conn.commit()
            log(f"  [垢] @{uname}: フォロワー{prof.get('followers')} 投稿{len(posts)}件 ({via})")
    finally:
        if pw_ctx is not None:
            pw_ctx.__exit__(None, None, None)

    stats["http"] = http_fetcher.stats
    if pw_fetcher is not None:
        stats["playwright"] = pw_fetcher.stats
    db.finish_run(
        conn, run_id, "ok",
        keywords_requested=stats["keywords_requested"], keywords_ok=stats["keywords_ok"],
        search_posts_found=stats["search_posts_found"], profiles_requested=stats["profiles_requested"],
        profiles_ok=stats["profiles_ok"], profiles_failed=stats["profiles_failed"],
        posts_saved=stats["posts_saved"], new_accounts=stats["new_accounts"],
        underage_excluded=stats["underage_excluded"],
        notes=json.dumps({
            "engine": stats["engine"],
            "playwright": stats["playwright"],
            "http": http_fetcher.stats,
            "vendor_excluded": stats["vendor_excluded"],
            "failures": stats["failures"][:50],
        }, ensure_ascii=False),
    )
    conn.close()
    return stats


# ---------------------------------------------------------------- import
def _exclusion_usernames(entry) -> list[str]:
    if isinstance(entry, dict):
        u = norm_username(entry.get("username", ""))
        return [u] if u else []
    return [norm_username(m) for m in re.findall(r"@([A-Za-z0-9_.]+)", str(entry))]


def import_json(cfg: dict, path: str | Path, log=print) -> dict:
    """以前の調査JSON（latest_scan.json 形式）を初期データとして SQLite に取り込む。"""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    captured = data.get("updated_at") or data.get("captured_at") or iso_now()
    dt = parse_ts(captured)
    captured = dt.isoformat(timespec="seconds") if dt else iso_now()

    conn = db.connect(db.db_path_from_config(cfg))
    sync_config_lists(conn, cfg)
    run_id = db.start_run(conn, f"import:{p.name}", started_at=captured)
    res = {"accounts": 0, "posts": 0, "excluded": 0, "skipped_underage": 0}

    for item in data.get("excluded_accounts") or []:
        reason = item.get("reason") if isinstance(item, dict) else str(item)
        for u in _exclusion_usernames(item):
            if u:
                db.exclude(conn, u, reason, "underage" if "高校" in reason or "中" in reason or "JK" in reason or "女子校" in reason else "import")
                res["excluded"] += 1

    known = set()
    for a in data.get("accounts") or []:
        u = norm_username(a.get("username") or a.get("profile_url") or "")
        if not u or db.is_excluded(conn, u):
            continue
        under = detect_underage(a.get("display_name") or "", a.get("bio") or "", " ".join(a.get("profile_tags") or []))
        if under and cfg.get("auto_exclude_underage", True):
            db.exclude(conn, u, f"{under}のため自動除外", "underage")
            res["skipped_underage"] += 1
            continue
        genre = a.get("genre") or classify_genre(" ".join([a.get("display_name") or "", a.get("bio") or ""]))
        links = a.get("bio_links") or []
        tags = a.get("profile_tags") or []
        funnels = detect_funnels(a.get("bio") or "", links, "", tags)
        db.upsert_account(
            conn, u, seen_at=captured,
            display_name=a.get("display_name") or "", bio=a.get("bio") or "", profile_tags=tags, bio_links=links,
            followers=a.get("followers"), is_private=1 if a.get("private") else 0,
            is_verified=1 if a.get("verified") else 0, genre=genre, funnels=funnels,
            dm_solicitation=1 if detect_dm_solicitation(a.get("bio") or "") else 0,
            note=a.get("note") or "", source="import", tracked=1, status="active",
        )
        db.add_account_snapshot(conn, u, run_id, captured, a.get("followers"), a.get("posts_observed"), "import")
        known.add(u)
        res["accounts"] += 1

    for post in data.get("posts") or []:
        u = norm_username(post.get("author") or post.get("username") or "")
        code = post.get("code")
        if not code:
            m = re.search(r"/post/([A-Za-z0-9_-]+)", post.get("url") or "")
            code = m.group(1) if m else None
        if not u or not code or db.is_excluded(conn, u):
            continue
        if detect_underage(post.get("text") or ""):
            continue
        posted = parse_ts(post.get("posted_at"))
        pobj = {
            "code": code,
            "username": u,
            "url": post.get("url") or f"https://www.threads.com/@{u}/post/{code}",
            "posted_at": posted.isoformat(timespec="seconds") if posted else None,
            "text": post.get("text") or "",
            "topic": post.get("topic"),
            "hashtags": post.get("hashtags") or [],
            "links": post.get("links") or [],
            "is_reply": bool(post.get("is_reply")),
            "media_type": post.get("media_type"),
            "found_by": post.get("found_by"),
            "likes": post.get("likes"),
            "replies": post.get("replies"),
            "reposts": post.get("reposts"),
            "quotes": post.get("quotes"),
        }
        _save_post(conn, run_id, pobj, captured, "import")
        if u not in known and db.get_account(conn, u) is None:
            db.upsert_account(conn, u, seen_at=captured, followers=post.get("author_followers"),
                              genre=post.get("genre") or classify_genre(pobj["text"]), source="import", tracked=1)
            db.add_account_snapshot(conn, u, run_id, captured, post.get("author_followers"), None, "import")
            known.add(u)
        res["posts"] += 1

    refresh_account_labels(conn)
    conn.commit()
    db.finish_run(conn, run_id, "ok", finished_at=captured, profiles_ok=res["accounts"], posts_saved=res["posts"],
                  underage_excluded=res["skipped_underage"], notes=json.dumps(res, ensure_ascii=False))
    conn.close()
    log(f"  インポート完了: アカウント{res['accounts']}件 / 投稿{res['posts']}件 / 除外登録{res['excluded']}件")
    return res


def apply_target_filter(conn, cfg: dict, log=print) -> dict:
    """地域 × 女の子/ネカマ ペルソナの厳格フィルタ。
    対象外アカウントは exclusions(kind='offtarget') に理由付きで登録し、ダッシュボードから外す。
    以前 offtarget で除外されたアカウントが再判定で対象になった場合は自動で復帰する。
    未成年・業者・手動・設定ファイルによる除外は変更しない。"""
    res = {"checked": 0, "kept": 0, "excluded": 0, "restored": 0, "reasons": {}, "kept_accounts": []}
    if not cfg.get("require_regional_female_persona", False):
        return res
    excl = {r["username"]: dict(r) for r in conn.execute("SELECT * FROM exclusions WHERE active=1")}
    for a in conn.execute("SELECT * FROM accounts").fetchall():
        u = a["username"]
        e = excl.get(u)
        if e and e.get("kind") != "offtarget":
            continue
        posts = [{"text": p["text"], "topic": p["topic"], "hashtags": db.jload(p["hashtags"]) or []}
                 for p in conn.execute("SELECT text, topic, hashtags FROM posts WHERE username=?", (u,))]
        r = classify_target_account(a["display_name"], a["bio"], db.jload(a["profile_tags"]) or [], posts)
        res["checked"] += 1
        if r["underage"] and cfg.get("auto_exclude_underage", True):
            db.exclude(conn, u, f"{r['underage']}のため自動除外", "underage")
            res["excluded"] += 1
            continue
        if r["target"]:
            if e and e.get("kind") == "offtarget":
                conn.execute("UPDATE exclusions SET active=0 WHERE username=?", (u,))
                conn.execute("UPDATE accounts SET status='active', tracked=1 WHERE username=?", (u,))
                conn.execute("UPDATE candidates SET status='promoted' WHERE username=? AND status='excluded'", (u,))
                res["restored"] += 1
            res["kept"] += 1
            res["kept_accounts"].append((u, r["region"], r["reason"]))
        else:
            reason = r["reason"]
            if a["status"] == "unavailable" and not (a["bio"] or posts):
                reason = "対象外（プロフィール取得不可）"
            if not e or e.get("reason") != reason:
                db.exclude(conn, u, reason, "offtarget")
            if not e:
                res["excluded"] += 1
            key = reason.split(":")[0].split("（")[0] + ("（" + reason.split("（")[1].split("：")[0].rstrip("）") + "）" if "（" in reason else "")
            res["reasons"][key] = res["reasons"].get(key, 0) + 1
            conn.execute("UPDATE candidates SET status='excluded', reason=? WHERE username=?", (reason, u))
    # 検索結果だけで見つかった投稿者（アカウント未登録）のうち対象外のものは候補から外す
    for c in conn.execute("SELECT username, sample_text, found_by FROM candidates WHERE status='new'").fetchall():
        if c["username"] in excl or db.get_account(conn, c["username"]) is not None:
            continue
        chk = classify_search_post(c["sample_text"] or "", c["found_by"])
        if not chk["ok"]:
            conn.execute("UPDATE candidates SET status='excluded', reason=? WHERE username=?", (chk["reason"], c["username"]))
    conn.commit()
    log(f"  対象フィルタ（地域×女の子/ネカマ）: 判定{res['checked']}件 / 対象{res['kept']}件 / 新規除外{res['excluded']}件 / 復帰{res['restored']}件")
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
