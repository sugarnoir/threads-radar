# -*- coding: utf-8 -*-
"""共通ユーティリティ: 設定読み込み・公開HTML取得・プロフィール/検索ページの解析・分類ルール。

取得方法は「公開ページの通常のHTTP GET」のみです。
内部GraphQL API・doc_id・lsdトークンなどは一切使いません。
公開HTMLに埋め込まれた <script type="application/json"> のデータ
（プロフィール情報・投稿・いいね数など）を読み取ります。
"""
from __future__ import annotations

import datetime as dt
import gzip
import html as html_mod
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
JST = dt.timezone(dt.timedelta(hours=9))

DEFAULT_CONFIG = {
    "keywords": ["寝落ち通話", "通話相手募集中", "通話募集", "依存先募集", "メンヘラ", "話し相手募集",
                 "彼氏募集", "彼女募集", "裏アカ女子", "かまって"],
    "seed_accounts": [],
    "excluded_accounts": [],
    "request_delay_sec": 1.2,
    "max_accounts_per_run": 120,
    "max_search_keywords_per_run": 30,
    "search_serp_types": ["default"],
    "discover_new_accounts": True,
    "max_discovered_profiles_per_run": 20,
    "request_timeout_sec": 30,
    "retry_count": 2,
    "user_agent_mode": "auto",
    "custom_user_agent": "",
    "low_follower_threshold": 1000,
    "engine": "auto",
    "playwright_executable_path": "",
    "playwright_headless": True,
    "scroll_rounds": 3,
    "profile_scroll_rounds": 2,
    "scroll_delay_min_sec": 1.2,
    "scroll_delay_max_sec": 2.4,
    "keyword_rotation": True,
    "auto_exclude_underage": True,
    "auto_exclude_vendor_spam": True,
    "db_path": "data/threads_radar.db",
    "output_dir": "output",
}


def load_config(path: Path | str | None = None) -> dict:
    p = Path(path) if path else CONFIG_PATH
    cfg = dict(DEFAULT_CONFIG)
    if p.exists():
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def save_config(cfg: dict, path: Path | str | None = None) -> None:
    p = Path(path) if path else CONFIG_PATH
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")


def now_jst() -> dt.datetime:
    return dt.datetime.now(JST)


def iso_now() -> str:
    return now_jst().isoformat(timespec="seconds")


def parse_ts(s: str | None) -> dt.datetime | None:
    """ISO文字列 / 'YYYY-MM-DD HH:MM' (JST扱い) を aware datetime に。"""
    if not s:
        return None
    s = str(s).strip()
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                d = dt.datetime.strptime(s, fmt)
                break
            except ValueError:
                d = None
        if d is None:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=JST)
    return d.astimezone(JST)


def fmt_jst(d: dt.datetime | None) -> str:
    return d.astimezone(JST).strftime("%Y-%m-%d %H:%M") if d else ""


def norm_username(u: str) -> str:
    u = (u or "").strip()
    m = re.search(r"threads\.(?:com|net)/@([^/?#\s]+)", u)
    if m:
        u = m.group(1)
    u = u.lstrip("@").strip().strip("/")
    return u.lower()


# ---------------------------------------------------------------- HTTP
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# 検索エンジン向けにサーバー側で描画された公開HTMLを受け取るためのUA
CRAWLER_UAS = [
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
]


class FetchError(Exception):
    pass


def http_get(url: str, ua: str, timeout: int = 30) -> tuple[int, str, str]:
    """公開ページを GET して (status, final_url, html) を返す。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ja,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            enc = (r.headers.get("Content-Encoding") or "").lower()
            if enc == "gzip":
                body = gzip.decompress(body)
            elif enc == "deflate":
                try:
                    body = zlib.decompress(body)
                except zlib.error:
                    body = zlib.decompress(body, -zlib.MAX_WBITS)
            return r.status, r.geturl(), body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise FetchError(f"接続エラー: {e.reason}") from e
    except TimeoutError as e:
        raise FetchError("タイムアウト") from e


def has_embedded_data(h: str) -> bool:
    return ('"like_count"' in h) or ('"follower_count"' in h)


class Fetcher:
    """公開HTML取得。UAモード:
    - auto   : まず通常のブラウザUAで取得し、投稿データが埋め込まれていなければ
               検索エンジン向け描画の公開HTML（クローラーUA）で取り直す
    - browser: ブラウザUAのみ
    - crawler: クローラーUAのみ
    """

    def __init__(self, cfg: dict, log=print):
        self.delay = float(cfg.get("request_delay_sec", 1.2))
        self.timeout = int(cfg.get("request_timeout_sec", 30))
        self.retry = int(cfg.get("retry_count", 2))
        self.mode = cfg.get("user_agent_mode", "auto")
        self.custom = cfg.get("custom_user_agent") or ""
        self._last = 0.0
        self._crawler_ok = None  # auto モードで学習: True なら以降クローラーUAを先に試す
        self.log = log
        self.stats = {"requests": 0, "browser_shell": 0, "crawler_rendered": 0}

    def _wait(self):
        gap = time.monotonic() - self._last
        if self._last and gap < self.delay:
            time.sleep(self.delay - gap)
        self._last = time.monotonic()

    def _get(self, url: str, ua: str):
        err = None
        for attempt in range(self.retry + 1):
            self._wait()
            self.stats["requests"] += 1
            try:
                return http_get(url, ua, self.timeout)
            except FetchError as e:
                err = e
                if "HTTP 404" in str(e):
                    break
                time.sleep(min(10, 2 * (attempt + 1)))
        raise err

    def get(self, url: str) -> tuple[str, str]:
        """(html, final_url) を返す。データが取れない場合も html は返す。"""
        if self.custom:
            _, fu, h = self._get(url, self.custom)
            return h, fu
        if self.mode == "browser":
            _, fu, h = self._get(url, BROWSER_UA)
            return h, fu
        if self.mode == "crawler":
            return self._get_crawler(url)
        if self._crawler_ok:
            return self._get_crawler(url)
        st, fu, h = self._get(url, BROWSER_UA)
        if has_embedded_data(h) or "/login" in fu:
            return h, fu
        self.stats["browser_shell"] += 1
        h2, fu2 = self._get_crawler(url)
        if has_embedded_data(h2):
            self._crawler_ok = True
        return h2, fu2

    def _get_crawler(self, url: str) -> tuple[str, str]:
        last = None
        for ua in CRAWLER_UAS:
            try:
                _, fu, h = self._get(url, ua)
            except FetchError as e:
                last = e
                continue
            if has_embedded_data(h) or "/login" in fu:
                self.stats["crawler_rendered"] += 1
                return h, fu
            last = (h, fu)
        if isinstance(last, tuple):
            return last
        raise last or FetchError("取得失敗")


# ---------------------------------------------------------------- parsing
def _scripts(h: str):
    for m in re.finditer(r'<script type="application/json"[^>]*>(.*?)<\/script>', h, re.S):
        try:
            yield json.loads(m.group(1))
        except Exception:
            continue


def _walk(o, fn):
    if isinstance(o, dict):
        fn(o)
        for v in o.values():
            _walk(v, fn)
    elif isinstance(o, list):
        for v in o:
            _walk(v, fn)


def extract_embedded(h: str) -> tuple[dict | None, dict, dict]:
    """公開HTMLから (プロフィール, {code: 投稿}, {username: ユーザー断片}) を取り出す。"""
    prof = None
    posts: dict = {}
    users: dict = {}

    def f(d):
        nonlocal prof
        if "username" in d and ("biography" in d or "follower_count" in d) and prof is None:
            prof = d
        if "code" in d and "like_count" in d and "user" in d and isinstance(d.get("code"), str):
            posts[d["code"]] = d
        if "username" in d and "follower_count" in d and isinstance(d.get("username"), str):
            users.setdefault(d["username"].lower(), d)

    for s in _scripts(h):
        _walk(s, f)
    return prof, posts, users


def _profile_tags(prof: dict) -> list[str]:
    out = []
    for e in ((prof.get("profile_tags") or {}).get("edges") or []):
        n = (e or {}).get("node") or {}
        name = n.get("display_name") or n.get("name")
        if name:
            out.append(name)
    return out


def _bio_links(prof: dict) -> list[str]:
    out = []
    for l in prof.get("bio_links") or []:
        if isinstance(l, dict) and l.get("url"):
            out.append(l["url"])
        elif isinstance(l, str):
            out.append(l)
    return out


def og_description(h: str) -> str | None:
    m = re.search(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"', h)
    return html_mod.unescape(m.group(1)) if m else None


HASHTAG_RE = re.compile(r"[#＃]([^\s#＃、。,.!！?？「」『』()（）]+)")
URL_RE = re.compile(r"https?://[^\s\u3000\"'<>()（）\]】」』]+")


def post_from_raw(p: dict) -> dict:
    t = p.get("text_post_app_info") or {}
    th = t.get("tag_header") or {}
    text = ((p.get("caption") or {}).get("text") or "")
    user = p.get("user") or {}
    username = (user.get("username") or "").lower()
    taken = p.get("taken_at")
    posted = dt.datetime.fromtimestamp(taken, JST) if isinstance(taken, (int, float)) else None
    mt = p.get("media_type")
    media = {1: "photo", 2: "video", 8: "carousel"}.get(mt, "text" if mt in (19, None) else str(mt))
    if media == "text" and (p.get("image_versions2") or {}).get("candidates") and mt == 1:
        media = "photo"
    links = []
    lp = t.get("link_preview_attachment") or {}
    if isinstance(lp, dict) and lp.get("url"):
        links.append(lp["url"])
    links += URL_RE.findall(text)
    return {
        "code": p["code"],
        "username": username,
        "url": f"https://www.threads.com/@{username}/post/{p['code']}",
        "posted_at": posted.isoformat(timespec="seconds") if posted else None,
        "text": text,
        "topic": th.get("display_name") if isinstance(th, dict) else None,
        "hashtags": HASHTAG_RE.findall(text),
        "is_reply": bool(t.get("is_reply")),
        "likes": p.get("like_count"),
        "replies": t.get("direct_reply_count"),
        "reposts": t.get("repost_count"),
        "quotes": t.get("quote_count"),
        "media_type": media,
        "links": list(dict.fromkeys(links)),
        "author_followers": user.get("follower_count"),
    }


def parse_profile_page(h: str, username: str) -> dict:
    prof, posts, _ = extract_embedded(h)
    if not prof:
        return {"username": username, "error": "プロフィールデータなし（非公開・削除・凍結・表示制限の可能性）",
                "og": og_description(h)}
    uname = (prof.get("username") or username).lower()
    own = []
    for p in posts.values():
        pu = ((p.get("user") or {}).get("username") or "").lower()
        if pu and pu != uname:
            continue
        own.append(post_from_raw(p))
    own.sort(key=lambda x: x["posted_at"] or "", reverse=True)
    return {
        "username": uname,
        "display_name": prof.get("full_name") or "",
        "bio": prof.get("biography") or "",
        "followers": prof.get("follower_count"),
        "private": bool(prof.get("text_post_app_is_private")),
        "verified": bool(prof.get("is_verified")),
        "profile_tags": _profile_tags(prof),
        "bio_links": _bio_links(prof),
        "posts": own,
    }


def parse_search_page(h: str, keyword: str) -> list[dict]:
    _, posts, _ = extract_embedded(h)
    out = []
    for p in posts.values():
        q = post_from_raw(p)
        q["found_by"] = keyword
        out.append(q)
    out.sort(key=lambda x: x["posted_at"] or "", reverse=True)
    return out


def profile_url(u: str) -> str:
    return "https://www.threads.com/@" + u


def search_url(q: str, serp_type: str | None = "default") -> str:
    url = "https://www.threads.com/search?q=" + urllib.parse.quote(q)
    if serp_type:
        url += "&serp_type=" + urllib.parse.quote(serp_type)
    return url


# ---------------------------------------------------------------- classification
UNDERAGE_PATTERNS = [
    (r"未成年", "未成年"),
    (r"義務教育(?:中|未修了)", "義務教育中"),
    (r"中学生", "中学生"),
    (r"高校生", "高校生"),
    (r"(?<![0-9A-Za-z一-龥])中[1-3一二三](?![0-9]|位|番|回|年|月|日|人|つ|個|名|割|時間|円|匹|本|枚|杯|階|等|着|旬|盤|部|止|心|継|央|華|国|身|途)", "中学生(学年明記)"),
    (r"(?<![最妙中高0-9A-Za-z一-龥])高[1-3一二三](?![0-9]|位|番|回|年|月|日|人|つ|個|名|割|時間|円|匹|本|枚|杯|階|等|着|速|度|圧|温|級|額|値|め|さ|い|く|め|低)", "高校生(学年明記)"),
    (r"(?<![A-Za-z0-9_])(?:S|L|F)?JK[1-3]?(?![A-Za-z0-9_])", "JK"),
    (r"(?<![A-Za-z0-9_])(?:S|L|F)?JC[1-3]?(?![A-Za-z0-9_])", "JC"),
    (r"(?<![A-Za-z0-9_])DK[1-3]?(?![A-Za-z0-9_])", "DK(男子高校生)"),
    (r"女子校|男子校", "在学(女子校/男子校)明記"),
    (r"(?<![0-9])1[3-7]s*(?:歳|才|yo|y/o)(?![0-9])", "13〜17歳の年齢明記"),
    (r"(?:年齢|年|歳|才)[:：\s]{0,2}1[3-7](?![0-9])", "13〜17歳の年齢明記"),
    (r"(?<![0-9])(?:09|10|11|12|13)(?:line|世代|生まれ|年産)(?![0-9])", "未成年世代明記"),
    (r"10代後半", "10代後半（17歳の可能性）"),
]
_UNDERAGE_NEG = re.compile(
    r"(?:未成年|18歳未満|高校生|中学生|JK|JC|学生)(?:の方|者)?(?:は|も)?(?:お断り|禁止|NG|ng|不可|ダメ|だめ|ご遠慮|無理|NGです)"
    r"|18歳以上|20歳以上|成人済み|社会人|大学生|専門学生",
    re.I,
)


def detect_underage(*texts: str) -> str | None:
    joined = " ".join(t for t in texts if t)
    if not joined:
        return None
    cleaned = _UNDERAGE_NEG.sub(" ", joined)
    for pat, label in UNDERAGE_PATTERNS:
        m = re.search(pat, cleaned, re.I)
        if m:
            return f"{label}（「{m.group(0)}」）"
    return None


VENDOR_SPAM_PATTERNS = [
    (r"闇バイト|裏バイト|高額バイト.*即日", "闇バイト・高額バイト誘導"),
    (r"現金配布|PayPay配布|paypay配布|給付金配布|当選しました.*DM", "現金・PayPay配布スパム"),
    (r"バイナリーオプション|FX自動売買|自動売買ツール|仮想通貨.*シグナル|日給\s*[0-9０-９]+万", "投資・自動売買スパム"),
    (r"副業紹介|稼げる副業|スマホだけで月収\s*[0-9０-９]+万|即日振込.*副業", "副業勧誘業者"),
    (r"無料登録で[0-9０-９]+円|紹介コード.*特典.*DM", "アフィ登録勧誘スパム"),
]


def detect_vendor_spam(*texts: str) -> str | None:
    joined = " ".join(t for t in texts if t)
    if not joined:
        return None
    for pat, label in VENDOR_SPAM_PATTERNS:
        m = re.search(pat, joined, re.I)
        if m:
            return f"{label}（「{m.group(0)[:24]}」）"
    return None


def detect_dm_solicitation(text: str) -> bool:
    if not text:
        return False
    return bool(
        re.search(
            r"(?:DM|dm|ＤＭ|ディーエム|でぃーえむ)[^。\n]{0,8}(?:して|ください|下さい|きて|来て|こい|ちょうだい|待っ|まっ|募集|歓迎|大歓迎|OK|ok|🉑|くれ|くださ|まで|よろしく|どうぞ|送って|飛ばして)",
            text,
        )
        or re.search(r"(?:DM|dm|ＤＭ)(?:は|も)?(?:開放|解放|解放中|開放中|開けてます)", text)
        or re.search(r"(?:気軽に|ぜひ|よかったら|興味ある方|気になる方)[^。\n]{0,6}(?:DM|dm|ＤＭ)", text)
    )


FUNNEL_ORDER = ["LINE誘導", "リンク集", "ASP・アフィ", "DM誘導", "Instagram誘導", "Discord誘導",
                "note・有料コンテンツ", "X誘導", "外部予約・LP", "広告/PR"]

_LINKHUB = re.compile(r"lit\.link|linktr\.ee|profcard|potofu|bento\.me|instabio|bio\.site|linkfly|taplink|lnk-to\.com|linkin\.bio|beacons\.ai|profu\.link|litlink|linkinsite|1link\.jp|piku\.page|mssg\.me", re.I)
_ASP = re.compile(r"a8\.net|moshimo|amzn\.to|amazon\.co\.jp|rakuten|valuecommerce|accesstrade|felmat|afb|afp_|/af/|aff=|affiliate|dmm\.co|fanza|myfans|candfans|onlyfans|fantia|fanbox|patreon|voifull|al\.dmm|tcs-asp|afi-b", re.I)
_RESERVE = re.compile(r"kokuchpro|peatix|petaloid|primematching|timeticket|coconala|reserva|airrsv|coubic|mosh\.jp|stores\.jp|passmarket|eplus|livepocket|connpass|تون|marshmallow-qa|port-app|some-one\.jp|peraichi|jimdofree|wixsite|studio\.site", re.I)


def detect_funnels(bio: str, links: list[str], posts_text: str, profile_tags: list[str] | None = None) -> list[str]:
    links = [l for l in (links or []) if l]
    joined_links = " ".join(links).lower()
    text_links = " ".join(URL_RE.findall((bio or "") + " " + (posts_text or ""))).lower()
    all_links = joined_links + " " + text_links
    text = " ".join([bio or "", posts_text or "", " ".join(profile_tags or [])])
    found = []
    if re.search(r"line\.me|lin\.ee|line\.naver", all_links) or re.search(r"(?:LINE|Line|line|ライン|らいん)\s*(?:の)?\s*(?:グループ|グル|追加|交換|誘導|ID|id|はこちら|から|で|来て|きて|教えて|聞|やって|して|あ|お|もし|良ければ|よければ|でもOK|でも可|もOK|OK|ok|まで|へ|に)", text) or re.search(r"LINEグループ|ライングループ|lineグル|LINEグル|雑談line", text):
        found.append("LINE誘導")
    if _LINKHUB.search(all_links) or re.search(r"リンク集|リンクまとめ|lit\.link", text, re.I):
        found.append("リンク集")
    if _ASP.search(all_links) or re.search(r"アフィリ|PR案件|ファンクラブ", text):
        found.append("ASP・アフィ")
    if detect_dm_solicitation(text) or re.search(r"(?:DM|dm|ＤＭ)(?:で|から|にて)", text):
        found.append("DM誘導")
    if re.search(r"instagram\.com|instagr\.am", all_links) or re.search(r"インスタ|Instagram|instagram|ｲﾝｽﾀ", text):
        found.append("Instagram誘導")
    if re.search(r"discord\.gg|discord\.com|discordapp", all_links) or re.search(r"Discord|discord|ディスコード|ディスコ", text):
        found.append("Discord誘導")
    if re.search(r"note\.com|brain-market|tips\.jp|booth\.pm", all_links) or re.search(r"有料note|note(?:に|で|へ)(?:まとめ|書|載せ)", text):
        found.append("note・有料コンテンツ")
    if re.search(r"(?:x|twitter)\.com/", all_links) or re.search(r"(?:X|Twitter|ツイッター)(?:は|へ|に|で|の)?\s*(?:こちら|から|見|来て|きて|フォロー|へどうぞ|に載せ|に書)", text):
        found.append("X誘導")
    ext = [u for u in (links + URL_RE.findall((bio or "") + " " + (posts_text or "")))
           if not re.search(r"threads\.(?:com|net)|instagram\.com|x\.com|twitter\.com|line\.me|lin\.ee|discord|note\.com", u, re.I)
           and not _LINKHUB.search(u)]
    if _RESERVE.search(all_links) or ext or re.search(r"予約(?:は|こちら|フォーム)|申込(?:は|み)|参加(?:希望|申込)|エントリー", text):
        found.append("外部予約・LP")
    if re.search(r"(?<![A-Za-z])(?:PR|ad|AD|Ad)(?![A-Za-z])|【PR】|プロモーション|広告|案件", text) or re.search(r"utm_medium=(?:paid|cpc)|gclid", all_links):
        found.append("広告/PR")
    return [f for f in FUNNEL_ORDER if f in found]


GENRES = ["通話・寝落ち", "依存・メンタル・病み垢", "恋愛・出会い・雑談", "裏垢・女性キャラ/ネカマ関連", "地域", "恋愛・裏垢の情報発信/誘導"]
_GENRE_RULES = [
    ("裏垢・女性キャラ/ネカマ関連", r"裏垢|裏アカ|ネカマ|うらあか"),
    ("恋愛・裏垢の情報発信/誘導", r"恋愛テク|攻略|ノウハウ|戦略|占い|恋愛心理|男性心理|モテ"),
    ("通話・寝落ち", r"通話|電話|寝落ち|つわぼ|でんわ|℡|ボイス"),
    ("依存・メンタル・病み垢", r"依存|病み|病んで|メンヘラ|かまって|構って|寂し|さみし|不眠|眠れな|生きづら|希死|消えたい"),
    ("地域", r"飲み会|カフェ会|交流会|街コン|合コン|オフ会|ミートアップ"),
    ("恋愛・出会い・雑談", r"彼氏|彼女|恋|出会|話し相手|話相手|雑談|募集|繋がり|つながり|友達|相手|話そ|話したい|構って"),
]

REGIONS = {
    "東京": ["東京", "都内", "渋谷", "新宿", "池袋", "品川", "上野", "秋葉原", "吉祥寺", "立川", "八王子", "町田", "六本木", "中野"],
    "大阪": ["大阪", "梅田", "難波", "なんば", "心斎橋", "天王寺", "京橋"],
    "名古屋": ["名古屋", "栄", "金山", "愛知"],
    "福岡": ["福岡", "博多", "天神", "小倉", "北九州", "久留米"],
    "札幌": ["札幌", "北海道", "すすきの"],
}
OTHER_PLACES = ["神奈川", "横浜", "川崎", "埼玉", "千葉", "京都", "神戸", "兵庫", "仙台", "宮城", "広島", "沖縄", "静岡", "新潟",
                "岡山", "熊本", "鹿児島", "金沢", "石川", "長崎", "群馬", "栃木", "茨城", "長野", "岐阜", "三重", "奈良", "滋賀",
                "東北", "九州", "関西", "関東", "東海", "信州", "湘南", "大宮"]


def detect_regions(*texts: str) -> list[str]:
    joined = " ".join(t for t in texts if t)
    hits = []
    for region, kws in REGIONS.items():
        if any(k in joined for k in kws):
            hits.append(region)
    return hits


def detect_other_places(*texts: str) -> list[str]:
    joined = " ".join(t for t in texts if t)
    return [k for k in OTHER_PLACES if k in joined]


def classify_genre(text: str, fallback: str | None = None) -> str:
    t = text or ""
    for genre, pat in _GENRE_RULES:
        if re.search(pat, t):
            # 裏垢でも通話が主なら? 優先順位は上から
            return genre
    if fallback:
        return fallback
    return "その他"


# ---------------------------------------------------------------- similarity
GENERIC_STOP_PHRASES = {
    "寝落ち通話", "寝落ち通話募集", "通話募集", "通話相手募集", "通話相手募集中",
    "深夜通話", "話し相手募集", "話し相手募集中", "依存先募集", "依存先探してます",
    "だれか話そ", "誰か話そ", "だれか話そう", "誰か話そう", "だれか通話", "誰か通話",
    "おはよ", "おはよう", "おはようございます", "おやすみ", "おやすみなさい",
    "ひま", "暇", "ひますぎ", "暇すぎ", "かまって", "構って", "寂しい", "さみしい",
    "眠れない", "ねむれない", "電話したい", "通話したい", "誰かいませんか", "だれかいませんか",
    "いいねで気になった人お迎え", "いいねで気になった人お迎えいきます",
}

AFFILIATE_SHORTENER_HOSTS = (
    "bit.ly", "tinyurl.com", "t.co", "amzn.to", "lin.ee", "lit.link", "linktr.ee",
    "profcard.info", "potofu.me", "bento.me", "instabio.cc", "bio.site", "lnk-to.com",
    "beacons.ai", "1link.jp", "a8.net", "moshimo.com", "dmm.co.jp", "al.dmm.co.jp",
    "myfans.jp", "candfans.jp", "fantia.jp", "onlyfans.com", "note.com",
)


def normalize_text_for_sim(s: str) -> str:
    s = s or ""
    s = URL_RE.sub("", s)
    s = re.sub(r"[#＃][^\s#＃　]+", "", s)
    s = re.sub(r"@[A-Za-z0-9_.]+", "", s)
    s = re.sub(r"[\s　!！?？。、,.・…~〜ー―‐\-_()（）「」『』【】\[\]♪♫♡♥❤️💕✨🥺🙏😭笑wW]+", "", s)
    return s.lower()


def is_generic_phrase(norm_text: str) -> bool:
    if not norm_text:
        return True
    if norm_text in GENERIC_STOP_PHRASES:
        return True
    # 汎用定型句の繰り返しだけの場合も除外
    rem = norm_text
    for phrase in sorted(GENERIC_STOP_PHRASES, key=len, reverse=True):
        rem = rem.replace(phrase, "")
    return len(rem) < 12


def is_affiliate_or_shortener_fp(fp: str) -> bool:
    host = (fp or "").split("/", 1)[0].lower()
    return any(host == h or host.endswith("." + h) for h in AFFILIATE_SHORTENER_HOSTS)


def trigrams(s: str) -> set:
    if len(s) < 3:
        return {s} if s else set()
    return {s[i:i + 3] for i in range(len(s) - 2)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def median(arr):
    a = sorted(x for x in arr if x is not None)
    if not a:
        return 0
    m = len(a) // 2
    return a[m] if len(a) % 2 else (a[m - 1] + a[m]) / 2


def percentile_ranks(values):
    n = len(values)
    if n <= 1:
        return [50.0 for _ in values]
    s = sorted(values)
    out = []
    for v in values:
        below = sum(1 for x in s if x < v)
        equal = sum(1 for x in s if x == v)
        out.append((below + 0.5 * equal) / n * 100)
    return out


def url_fingerprint(raw: str) -> str | None:
    try:
        u = urllib.parse.urlparse(raw if "://" in raw else "https://" + raw)
    except Exception:
        return None
    host = (u.hostname or "").lower()
    if not host or re.search(r"threads\.(?:com|net)$", host):
        return None
    path = (u.path or "").rstrip("/")
    # Instagram/X のプロフィールリンクはパスまで含めて同一判定
    return (host + path).lower()

from collections import Counter
# ---------------------------------------------------------------- 地域 × 女の子/ネカマ ペルソナ判定
# 対象: 「地域ごとの女の子・ネカマアカウント」の投稿のみ。
#   1) 未成年明記 → 除外（既存の自動除外を維持）
#   2) 男性アカウント → 対象外（男性アカウント）
#   3) 企業・店舗・イベント・情報発信/業者 → 対象外（企業・店舗・イベント）
#   4) 女の子/ネカマとしての発信シグナルなし → 対象外（女の子/ネカマ文脈なし）
#   5) 地域が特定できない → 対象外（地域不明）

PREFECTURE_PLACES = {
    "北海道": ["北海道", "札幌", "すすきの", "函館", "旭川"],
    "青森": ["青森", "八戸", "弘前"],
    "岩手": ["岩手", "盛岡"],
    "宮城": ["宮城", "仙台", "国分町"],
    "秋田": ["秋田"],
    "山形": ["山形"],
    "福島": ["福島", "郡山", "いわき"],
    "茨城": ["茨城", "水戸", "つくば"],
    "栃木": ["栃木", "宇都宮"],
    "群馬": ["群馬", "前橋", "高崎"],
    "埼玉": ["埼玉", "大宮", "川越", "所沢", "越谷"],
    "千葉": ["千葉", "船橋", "柏", "松戸", "舞浜"],
    "東京": ["東京", "都内", "新宿", "渋谷", "池袋", "歌舞伎町", "港区", "品川", "上野", "秋葉原", "吉祥寺",
             "立川", "八王子", "町田", "六本木", "中野", "恵比寿", "目黒", "五反田", "錦糸町", "北千住", "高円寺",
             "下北沢", "赤羽", "蒲田", "銀座", "浅草", "tokyo", "Tokyo", "TOKYO"],
    "神奈川": ["神奈川", "横浜", "川崎", "相模原", "湘南", "藤沢", "野毛", "関内", "桜木町", "横須賀", "厚木", "sagamihara", "Sagamihara", "yokohama", "横浜市"],
    "新潟": ["新潟"],
    "富山": ["富山"],
    "石川": ["石川県", "金沢"],
    "福井": ["福井"],
    "山梨": ["山梨", "甲府"],
    "長野": ["長野", "松本", "信州"],
    "岐阜": ["岐阜"],
    "静岡": ["静岡", "浜松", "沼津"],
    "愛知": ["愛知", "名古屋", "栄", "金山", "nagoya"],
    "三重": ["三重", "四日市"],
    "滋賀": ["滋賀", "大津"],
    "京都": ["京都", "河原町", "祇園", "kyoto"],
    "大阪": ["大阪", "梅田", "難波", "なんば", "心斎橋", "天王寺", "京橋", "北新地", "日本橋", "osaka", "Osaka"],
    "兵庫": ["兵庫", "神戸", "三宮", "姫路", "尼崎", "西宮", "加古川"],
    "奈良": ["奈良"],
    "和歌山": ["和歌山"],
    "鳥取": ["鳥取"],
    "島根": ["島根", "松江"],
    "岡山": ["岡山", "倉敷"],
    "広島": ["広島", "福山"],
    "山口": ["山口県", "下関"],
    "徳島": ["徳島"],
    "香川": ["香川", "高松"],
    "愛媛": ["愛媛", "松山"],
    "高知": ["高知"],
    "福岡": ["福岡", "博多", "天神", "小倉", "北九州", "久留米", "中洲", "fukuoka"],
    "佐賀": ["佐賀"],
    "長崎": ["長崎", "佐世保"],
    "熊本": ["熊本"],
    "大分": ["大分", "別府"],
    "宮崎": ["宮崎"],
    "鹿児島": ["鹿児島", "天文館"],
    "沖縄": ["沖縄", "那覇", "国際通り"],
}
REGION_AREAS = {
    "東北": ["東北"], "関東": ["関東"], "関西": ["関西"], "東海": ["東海地方", "tokai", "東海在住", "東海住み"],
    "九州": ["九州"], "北陸": ["北陸"], "四国": ["四国"], "地方": [],
}
# 地名の直後にこれが続く場合は「旅行・遠征・出身」なので居住地とみなさない
_PLACE_TRAVEL_AFTER = re.compile(r"^(?:旅行|遠征|出張|観光|ライブ|参戦|旅行中|遠征中|に行|へ行|行った|行ってき|行きたい|に遊びに|まで行|出身)")
_PLACE_TRAVEL_BEFORE = re.compile(r"(?:\bin\s?|ＩＮ\s?|【)$", re.I)

# 男性アカウント
MALE_PATTERNS = [
    r"裏垢男子|裏アカ男子|うらあか男子|ウラアカ男子",
    r"🚹|♂|\u200d\u2642",
    r"男です|男性です|男だよ|男だぞ|男だけど|男なんで|男ですが|男ですよ|リアルで?🚹|リアルは男|中身は男|おじさんです|おっさんです",
    r"(?<![0-9０-９])[0-9０-９]{2}\s*(?:歳|才)\s*(?:の)?\s*(?:男|男性)",
    r"(?<![女病])男子です|(?<![女病])男子だよ|(?<![女])男子(?:ですが|なんで)",
    r"彼女(?:を)?(?:募集|募|ほしい|欲しい|ほしぃ|ほしー|募集中|探して|探し|が欲しい|がほしい|作)",
    r"イケメンです|イケメンだよ|既婚男性|パパ活男子|独身男性|童貞|イケオジ|アラサー男子|アラフォー男子",
    r"(?<![一-龥ぁ-んァ-ン])俺(?![一-龥])|オレ|おれ(?:は|が|の|も)|僕(?:は|が|の|も)|ぼく(?:は|が|の)|ボク",
    r"パパです|パパ垢|パパ活男子|父親です|(?<!丈)夫です|旦那です",
    r"おじさんです|おじさんだよ|おっさんです|ジジイ|アラフォー男|アラサー男(?!子)|おじ把握|アラフィフ男",
    r"(?:男|男性)(?:の方)?(?:でも|も)?(?:イルミ|だぞ|だけど|です|っす)",
    r"\[(?:M|男)\]|【(?:M|男)】|\((?:M|男)\)|（(?:M|男)）",
]
# 「女性を募集」「女の子と〜」など男性側の募集
MALE_SEEKING_PATTERNS = [
    r"(?:女性|女の子|女子|女)(?:の方)?(?:と|を)?\s*(?:\d+名|一名|1名)?\s*(?:募集|通話したい|話したい|繋がりたい|つながりたい|会いたい|遊びたい)",
    r"(?:女性|女の子|女子)(?:の方)?(?:限定|のみ)(?![ぁ-んァ-ン一-龥])",
]

# 企業・店舗・イベント・運営・情報発信
BUSINESS_PATTERNS = [
    r"公式|オフィシャル|official",
    r"販売中|minne|ミンネ|オーダー受付|オーダー受け付け|ハンドメイド販売|BASEにて|メルカリ出品",
    r"店舗|営業時間|定休日|ご来店|来店|当店|お店の|系列店|スタッフ募集|求人|採用|バイト募集|アルバイト募集|キャスト募集|女の子募集",
    r"株式会社|有限会社|合同会社|\bInc\b|co\.,?\s?ltd",
    r"イベント主催|主催|運営アカウント|運営して|グループチャットの運営|交流会を開催|飲み会を|毎週開催|開催しています|開催してます|開催中です",
    r"カフェ会|飲み会主催|街コン|婚活パーティー|交流パーティー|異業種交流",
    r"ご予約|予約はこちら|予約は↓|お申込みはこちら|詳細確認|詳細はプロフィール|お問い合わせ",
    r"発信中|発信して|情報を発信|恋愛テク|恋愛術|攻略法|ノウハウ|男性心理|占い師|鑑定|コンサル|講座|スクール",
    r"(?<![A-Za-z])(?:ad|PR)(?![A-Za-z])|【PR】|プロモーション",
    r"サーバーです|Discordサーバー|メンタルサーバー",
    r"愚痴聞き屋|話し相手サービス|傾聴サービス",
    r"コミュニティ|登山部|女子部|女子サッカー|グルメンバー|LINEグル|雑談グル",
    r"仕事(?:に)?つなが|フォロワー[0-9,]+人超え|SNS運用|副業|集客|デイトレ|株式投資|自己研鑽",
]

# 女の子 / ネカマ ペルソナ
PERSONA_STRONG = [
    (r"裏垢女子|裏アカ女子|うらあか女子|ウラアカ女子|裏垢女|裏アカ女", "裏垢女子"),
    (r"ネカマ", "ネカマ"),
    (r"女の子|おんなのこ", "女の子"),
    (r"女子大生|(?<![A-Za-z])JD(?![A-Za-z0-9])|(?<![A-Za-z])OL(?![A-Za-z])|ギャル女子|メンヘラ女子|アラサー女子|アラフォー女子|低身長女子|バイク女子|腐女子|猫女子",
     "女子属性"),
    (r"(?<![男])女子(?![高校生校バ])", "女子"),
    (r"♀|🚺|\[(?:F|女)\]|【(?:F|女)】|\((?:F|女)\)|（(?:F|女)）", "女性記号"),
    (r"(?<![子男])(?:女|女性)です|(?<![子男])女だよ|(?<![子男])女だけど|女のわたし|女の私", "女性明記"),
    (r"[0-9０-９]{2}\s*(?:歳|才)\s*(?:の)?\s*(?:女性|女)", "年齢+女性"),
    (r"彼氏(?:を)?(?:募集|ほしい|欲しい|ほしぃ|募集中|探して|探し|が欲しい|がほしい|作|つく|い(?:ます|る|た))", "彼氏募集/彼氏あり"),
    (r"パパ活女子|援助してくれる|スポンサー(?:募集|さん募集)", "パパ活/援助系"),
    (r"わたし|あたし|あたち", "女性一人称"),
    (r"主婦|シンママ|シングルマザー|ママです|子持ちの?ママ", "女性の立場"),
]
# 女性を表す絵文字（ZWJ + ♀）。単独では弱いので補助扱い
FEMALE_EMOJI_RE = re.compile("\u200d\u2640")
# 女性ペルソナらしい投稿スタイル（補助）
PERSONA_STYLE = [
    (r"🥺|🎀|💗|🩷|🐰|🍒|🫶|🍼|🧸|❤|💕|💋", "女性的な絵文字"),
    (r"甘えたい|甘えん坊|構って|かまって|寂しがり|さみしがり", "甘え・構って系"),
    (r"依存先募集|依存先探|共依存(?:相手)?募集|メンヘラ|病み垢", "依存・メンヘラ・病み垢"),
    (r"元カレ|元彼|旦那|イケメン(?:と|が|な人)|イケボ", "恋愛相手（男性）への言及"),
    (r"(?<![私自])私(?![立物事])", "私"),
    (r"さみしい|寂しい|一人暮らしさみしい|誰か会お|だれか会お|会える人|待ち合わせ|遊ぼ|飲みいこ|飲み行こ", "会いたい・寂しい呼びかけ"),
    (r"へそ出し|ミニスカ|ニーハイ|地雷系|量産型|雰囲気|自撮り|パジャマ|部屋着", "ビジュアル・雰囲気系"),
    (r"ナンパされた|声かけられた|ホテル行く|ホテル行っ|1回戦|ワンナイト|セフレ|えっち|エッチ|ムラムラ", "夜・出会い系文脈"),
]


def _first_match(patterns, text):
    for p in patterns:
        if isinstance(p, tuple):
            p = p[0]
        m = re.search(p, text)
        if m:
            return m.group(0)
    return None


def detect_male(*texts: str) -> str | None:
    joined = " ".join(t for t in texts if t)
    # 「彼女募集」等は明確
    hit = _first_match(MALE_PATTERNS, joined)
    if hit:
        return hit
    return _first_match(MALE_SEEKING_PATTERNS, joined)


def detect_business(*texts: str) -> str | None:
    joined = " ".join(t for t in texts if t)
    return _first_match(BUSINESS_PATTERNS, joined)


def persona_signals(text: str) -> tuple[list[str], list[str]]:
    strong, style = [], []
    for pat, label in PERSONA_STRONG:
        if re.search(pat, text):
            strong.append(label)
    for pat, label in PERSONA_STYLE:
        if re.search(pat, text):
            style.append(label)
    return strong, style


_SELF_AFTER = re.compile(r"^(?:です|だよ|在住|住み|住まい|民|在住です|の人|出身ではない|在住中|に住んで|住んで|在住。|周辺|近辺|あたり|らへん|方面)")
_SELF_BEFORE = re.compile(r"(?:住み|在住|住まい)[:：\s]*$")
_LOCAL_CTX = re.compile(r"(?:で|の)(?:誰か|だれか|行ける|会える|遊べる|遊ぼ|飲も|飲める|話せる|通话|通話|飲み|ご飯|ランチ|カフェ|人|方)")


def _place_hits(text: str, require_self: bool = False) -> list[tuple[int, str, str]]:
    hits = []
    if not text:
        return hits
    table = list(PREFECTURE_PLACES.items()) + [(k, v) for k, v in REGION_AREAS.items() if v]
    for pref, places in table:
        for pl in places:
            start = 0
            while True:
                i = text.find(pl, start)
                if i < 0:
                    break
                start = i + len(pl)
                after = text[start:start + 6]
                before = text[max(0, i - 3):i]
                if _PLACE_TRAVEL_AFTER.search(after) or _PLACE_TRAVEL_BEFORE.search(before):
                    continue
                # 「日本橋」は大阪/東京両方あるが、単独では判定しない
                if pl == "日本橋":
                    continue
                # 「大阪城」「東京駅」「名古屋弁」など地名を含む固有名詞は居住地ではない
                if text[start:start + 1] in ("城", "駅", "弁", "湾", "港", "タワー", "ドーム", "マラソン", "スカイ"):
                    continue
                if require_self:
                    around_after = text[start:start + 8]
                    if not (_SELF_AFTER.search(around_after) or _SELF_BEFORE.search(before) or _LOCAL_CTX.search(around_after)
                            or re.search(r"(?:近く|付近)$", around_after)):
                        continue
                hits.append((i, pref, pl))
    return hits


def detect_account_region(profile_text: str, post_texts: list[str], found_by: list[str] | None = None) -> tuple[str | None, list[str], str]:
    """アカウントの地域を判定。(主地域, 検出した地名, 根拠) を返す。"""
    ph = _place_hits(profile_text or "")
    if ph:
        order = []
        for _, pref, pl in sorted(ph):
            if pref not in order:
                order.append(pref)
        places = []
        for _, _, pl in sorted(ph):
            if pl not in places:
                places.append(pl)
        return order[0], places, "プロフィール"
    cnt = Counter()
    place_cnt = Counter()
    for t in post_texts or []:
        seen = set()
        for _, pref, pl in _place_hits(t or "", require_self=True):
            place_cnt[pl] += 1
            if pref not in seen:
                cnt[pref] += 1
                seen.add(pref)
    if cnt:
        pref = cnt.most_common(1)[0][0]
        return pref, [p for p, _ in place_cnt.most_common(5)], "投稿・ハッシュタグ"
    return None, [], ""


def classify_target_account(display_name: str, bio: str, profile_tags: list[str] | None, posts: list[dict] | None,
                            found_by: list[str] | None = None) -> dict:
    """地域 × 女の子/ネカマ ペルソナの対象判定。
    posts: [{"text":..., "topic":..., "hashtags":[...]}]
    戻り値: {"target": bool, "reason": str, "region": str|None, "places": [...], "region_source": str,
             "persona_signals": [...], "underage": str|None}
    """
    profile_tags = profile_tags or []
    posts = posts or []
    post_texts = []
    for p in posts:
        parts = [p.get("text") or "", p.get("topic") or ""]
        hs = p.get("hashtags") or []
        if isinstance(hs, str):
            hs = [hs]
        parts += ["#" + h for h in hs]
        post_texts.append(" ".join(x for x in parts if x))
    profile_text = " ".join([display_name or "", bio or "", " ".join(profile_tags)])
    all_text = profile_text + " " + " ".join(post_texts)

    under = detect_underage(profile_text, " ".join(post_texts))
    region, places, rsrc = detect_account_region(profile_text, post_texts, found_by)
    strong, style = persona_signals(all_text)
    medium = style
    fem_emoji = len(FEMALE_EMOJI_RE.findall(all_text))
    res = {"target": False, "reason": "", "region": region, "places": places, "region_source": rsrc,
           "persona_signals": strong + (["女性絵文字"] if fem_emoji else []) + style, "underage": under}
    if under:
        res["reason"] = f"未成年明記（{under}）"
        return res
    male = detect_male(profile_text) or detect_male(" ".join(post_texts))
    # 強い女性ペルソナ表記（裏垢女子など）が名前/bioにある場合でも、男性明記があれば男性優先
    if male:
        res["reason"] = f"対象外（男性アカウント：「{male[:16]}」）"
        return res
    biz = detect_business(profile_text)
    if biz:
        res["reason"] = f"対象外（企業・店舗・イベント：「{biz[:16]}」）"
        return res
    spam = detect_vendor_spam(profile_text, " ".join(post_texts[:5]))
    if spam:
        res["reason"] = f"対象外（業者・スパム：{spam}）"
        return res
    persona_ok = bool(strong) or (fem_emoji >= 1 and len(style) >= 1) or (len(style) >= 2)
    if not persona_ok:
        res["reason"] = "対象外（女の子/ネカマ文脈なし）"
        return res
    if not region:
        res["reason"] = "対象外（地域不明）"
        return res
    res["target"] = True
    res["reason"] = "対象（" + region + "・" + "・".join((strong or (["女性絵文字"] if fem_emoji else []) + style)[:3]) + "）"
    return res



def classify_search_post(text: str, keyword: str | None = None) -> dict:
    """検索結果の投稿（プロフィール未取得）について、候補として残す価値があるかを判定。
    男性・業者の投稿者は候補にしない。女の子/ネカマ文脈が投稿か検索語にあれば候補。"""
    t = text or ""
    if detect_underage(t):
        return {"ok": False, "reason": "未成年明記"}
    male = detect_male(t)
    if male:
        return {"ok": False, "reason": f"対象外（男性アカウント：「{male[:16]}」）"}
    if detect_vendor_spam(t):
        return {"ok": False, "reason": "対象外（業者・スパム）"}
    strong, style = persona_signals(t)
    kw_strong, kw_style = persona_signals(keyword or "")
    fem = bool(FEMALE_EMOJI_RE.search(t))
    if strong or kw_strong or len(style) >= 2 or (fem and style):
        return {"ok": True, "reason": ""}
    # 「大阪住み」「名古屋住み」などの地域単一ワード検索や、@mai_nyan0 型（地域＋会お/さみしい/募集）をプロフィール判定に回す
    if keyword and re.search(r"住み|在住|寂しい|さみしい|かまって|甘えたい|通話|会える|ナンパ|依存|話し相手", keyword):
        if not detect_business(t) and (style or kw_style or re.search(r"住み|在住|会お|会える|暇|ひま|通話|話そ|飲も|募集|寂しい|さみしい|仲良く|繋がり|つながり|友達|オフ会", t)):
            return {"ok": True, "reason": ""}
    return {"ok": False, "reason": "対象外（女の子/ネカマ文脈なし）"}
