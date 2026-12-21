# -*- coding: utf-8 -*-
"""SQLite 保存層。

スナップショット（取得時点のフォロワー数・いいね数など）を毎回追記するので、
複数回実行すると「伸び速度 /時」「3日・7日成長」を実測できます。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from common import BASE_DIR, iso_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    mode TEXT,
    status TEXT,
    keywords_requested INTEGER DEFAULT 0,
    keywords_ok INTEGER DEFAULT 0,
    search_posts_found INTEGER DEFAULT 0,
    profiles_requested INTEGER DEFAULT 0,
    profiles_ok INTEGER DEFAULT 0,
    profiles_failed INTEGER DEFAULT 0,
    posts_saved INTEGER DEFAULT 0,
    new_accounts INTEGER DEFAULT 0,
    underage_excluded INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY,
    display_name TEXT,
    bio TEXT,
    profile_tags TEXT,       -- JSON array
    bio_links TEXT,          -- JSON array
    followers INTEGER,
    is_private INTEGER DEFAULT 0,
    is_verified INTEGER DEFAULT 0,
    genre TEXT,
    genre_manual INTEGER DEFAULT 0,
    funnels TEXT,            -- JSON array
    dm_solicitation INTEGER DEFAULT 0,
    underage_flag TEXT,
    note TEXT,
    source TEXT,             -- seed / import / search / manual
    tracked INTEGER DEFAULT 1,
    status TEXT DEFAULT 'active',  -- active / excluded / unavailable / private
    last_error TEXT,
    fail_count INTEGER DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    last_fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    run_id INTEGER,
    captured_at TEXT NOT NULL,
    followers INTEGER,
    posts_on_page INTEGER,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_acc_snap ON account_snapshots(username, captured_at);

CREATE TABLE IF NOT EXISTS posts (
    code TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    url TEXT,
    posted_at TEXT,
    text TEXT,
    topic TEXT,
    hashtags TEXT,           -- JSON array
    links TEXT,              -- JSON array
    is_reply INTEGER DEFAULT 0,
    media_type TEXT,
    found_by TEXT,           -- 検索キーワード（検索で見つかった場合）
    dm_solicitation INTEGER DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_user ON posts(username);

CREATE TABLE IF NOT EXISTS post_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    run_id INTEGER,
    captured_at TEXT NOT NULL,
    likes INTEGER,
    replies INTEGER,
    reposts INTEGER,
    quotes INTEGER,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_post_snap ON post_snapshots(code, captured_at);

CREATE TABLE IF NOT EXISTS exclusions (
    username TEXT PRIMARY KEY,
    reason TEXT,
    kind TEXT,               -- manual / underage / config / import
    created_at TEXT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS candidates (
    username TEXT PRIMARY KEY,
    found_by TEXT,
    sample_text TEXT,
    sample_url TEXT,
    followers INTEGER,
    status TEXT DEFAULT 'new',   -- new / promoted / excluded / underage
    reason TEXT,
    hits INTEGER DEFAULT 1,
    first_seen TEXT,
    last_seen TEXT
);

CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    kind TEXT,               -- search / profile
    target TEXT,
    ok INTEGER,
    message TEXT,
    fetched_at TEXT
);
"""


def db_path_from_config(cfg: dict) -> Path:
    p = Path(cfg.get("db_path") or "data/threads_radar.db")
    return p if p.is_absolute() else BASE_DIR / p


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def jdump(v) -> str:
    return json.dumps(v if v is not None else [], ensure_ascii=False)


def jload(s, default=None):
    if s is None or s == "":
        return [] if default is None else default
    try:
        return json.loads(s)
    except Exception:
        return [] if default is None else default


def start_run(conn, mode: str, started_at: str | None = None) -> int:
    cur = conn.execute("INSERT INTO runs(started_at, mode, status) VALUES (?,?,?)",
                       (started_at or iso_now(), mode, "running"))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id: int, status: str = "ok", finished_at: str | None = None, **fields) -> None:
    fields = {k: v for k, v in fields.items() if v is not None}
    cols = ", ".join(f"{k}=?" for k in fields)
    sql = "UPDATE runs SET finished_at=?, status=?" + (", " + cols if cols else "") + " WHERE id=?"
    conn.execute(sql, [finished_at or iso_now(), status, *fields.values(), run_id])
    conn.commit()


def log_fetch(conn, run_id, kind, target, ok, message=""):
    conn.execute("INSERT INTO fetch_log(run_id, kind, target, ok, message, fetched_at) VALUES (?,?,?,?,?,?)",
                 (run_id, kind, target, 1 if ok else 0, message, iso_now()))


def get_account(conn, username: str):
    return conn.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()


def upsert_account(conn, username: str, *, seen_at: str | None = None, **fields) -> bool:
    """アカウントを追加/更新。新規なら True。"""
    seen_at = seen_at or iso_now()
    row = get_account(conn, username)
    fields = {k: (jdump(v) if k in ("profile_tags", "bio_links", "funnels") and not isinstance(v, str) else v)
              for k, v in fields.items() if v is not None}
    if row is None:
        cols = ["username", "first_seen", "last_seen", *fields.keys()]
        vals = [username, seen_at, seen_at, *fields.values()]
        conn.execute(f"INSERT INTO accounts({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
        return True
    fields["last_seen"] = seen_at
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE accounts SET {sets} WHERE username=?", [*fields.values(), username])
    return False


def add_account_snapshot(conn, username, run_id, captured_at, followers, posts_on_page=None, source="live"):
    conn.execute(
        "INSERT INTO account_snapshots(username, run_id, captured_at, followers, posts_on_page, source) VALUES (?,?,?,?,?,?)",
        (username, run_id, captured_at, followers, posts_on_page, source))


def upsert_post(conn, p: dict, seen_at: str | None = None) -> bool:
    seen_at = seen_at or iso_now()
    row = conn.execute("SELECT code, found_by FROM posts WHERE code=?", (p["code"],)).fetchone()
    vals = dict(
        username=p.get("username"), url=p.get("url"), posted_at=p.get("posted_at"), text=p.get("text"),
        topic=p.get("topic"), hashtags=jdump(p.get("hashtags")), links=jdump(p.get("links")),
        is_reply=1 if p.get("is_reply") else 0, media_type=p.get("media_type"),
        dm_solicitation=1 if p.get("dm_solicitation") else 0,
    )
    if row is None:
        cols = ["code", *vals.keys(), "found_by", "first_seen", "last_seen"]
        conn.execute(f"INSERT INTO posts({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [p["code"], *vals.values(), p.get("found_by"), seen_at, seen_at])
        return True
    if p.get("found_by") and not row["found_by"]:
        vals["found_by"] = p["found_by"]
    # 取得できなかった項目は既存値を保持
    vals = {k: v for k, v in vals.items() if v is not None and not (k in ("text", "topic") and v == "" and False)}
    vals["last_seen"] = seen_at
    sets = ", ".join(f"{k}=?" for k in vals)
    conn.execute(f"UPDATE posts SET {sets} WHERE code=?", [*vals.values(), p["code"]])
    return False


def add_post_snapshot(conn, code, run_id, captured_at, likes, replies, reposts, quotes, source="live"):
    conn.execute(
        "INSERT INTO post_snapshots(code, run_id, captured_at, likes, replies, reposts, quotes, source) VALUES (?,?,?,?,?,?,?,?)",
        (code, run_id, captured_at, likes, replies, reposts, quotes, source))


def is_excluded(conn, username: str) -> bool:
    r = conn.execute("SELECT 1 FROM exclusions WHERE username=? AND active=1", (username,)).fetchone()
    return r is not None


def exclude(conn, username: str, reason: str, kind: str = "manual"):
    conn.execute(
        "INSERT INTO exclusions(username, reason, kind, created_at, active) VALUES (?,?,?,?,1) "
        "ON CONFLICT(username) DO UPDATE SET reason=excluded.reason, kind=excluded.kind, active=1, created_at=excluded.created_at",
        (username, reason, kind, iso_now()))
    conn.execute("UPDATE accounts SET status='excluded', tracked=0 WHERE username=?", (username,))
    conn.execute("UPDATE candidates SET status='excluded', reason=? WHERE username=?", (reason, username))


def restore(conn, username: str) -> bool:
    r = conn.execute("SELECT 1 FROM exclusions WHERE username=?", (username,)).fetchone()
    conn.execute("UPDATE exclusions SET active=0 WHERE username=?", (username,))
    conn.execute("UPDATE accounts SET status='active', tracked=1 WHERE username=?", (username,))
    conn.execute("UPDATE candidates SET status='new' WHERE username=? AND status IN ('excluded','underage')", (username,))
    return r is not None


def upsert_candidate(conn, username: str, found_by: str, sample_text: str, sample_url: str,
                     followers=None, status="new", reason=None, seen_at: str | None = None):
    seen_at = seen_at or iso_now()
    row = conn.execute("SELECT username FROM candidates WHERE username=?", (username,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO candidates(username, found_by, sample_text, sample_url, followers, status, reason, hits, first_seen, last_seen) "
            "VALUES (?,?,?,?,?,?,?,1,?,?)",
            (username, found_by, sample_text, sample_url, followers, status, reason, seen_at, seen_at))
    else:
        conn.execute(
            "UPDATE candidates SET last_seen=?, hits=hits+1, followers=COALESCE(?, followers), "
            "status=CASE WHEN status='promoted' THEN status ELSE ? END, reason=COALESCE(?, reason) WHERE username=?",
            (seen_at, followers, status, reason, username))
