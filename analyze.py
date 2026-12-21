# -*- coding: utf-8 -*-
"""SQLite のスナップショット履歴から nk-dash 風の分析JSONを作る。"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import db
from common import (BASE_DIR, FUNNEL_ORDER, classify_genre, detect_other_places, detect_regions, fmt_jst,
                    iso_now, jaccard, median, normalize_text_for_sim, now_jst, parse_ts, percentile_ranks,
                    is_affiliate_or_shortener_fp, is_generic_phrase, trigrams, url_fingerprint,
                    classify_target_account)


def _r(x, n=2):
    if x is None:
        return None
    return round(float(x), n)


def _hours_between(a, b):
    return (b - a).total_seconds() / 3600.0


def load_state(conn):
    excluded = {r["username"]: dict(r) for r in conn.execute("SELECT * FROM exclusions WHERE active=1")}
    accounts = {}
    for r in conn.execute("SELECT * FROM accounts"):
        a = dict(r)
        if a["username"] in excluded or a["status"] == "excluded":
            continue
        a["profile_tags"] = db.jload(a["profile_tags"])
        a["bio_links"] = db.jload(a["bio_links"])
        a["funnels"] = db.jload(a["funnels"])
        accounts[a["username"]] = a
    posts = {}
    for r in conn.execute("SELECT * FROM posts"):
        p = dict(r)
        if p["username"] in excluded:
            continue
        p["hashtags"] = db.jload(p["hashtags"])
        p["links"] = db.jload(p["links"])
        posts[p["code"]] = p
    acc_snaps = defaultdict(list)
    for r in conn.execute("SELECT username, captured_at, followers, source FROM account_snapshots ORDER BY captured_at, id"):
        if r["username"] in accounts and r["followers"] is not None:
            acc_snaps[r["username"]].append((parse_ts(r["captured_at"]), r["followers"]))
    post_snaps = defaultdict(list)
    for r in conn.execute("SELECT code, captured_at, likes, replies, reposts, quotes FROM post_snapshots ORDER BY captured_at, id"):
        if r["code"] in posts:
            post_snaps[r["code"]].append({"t": parse_ts(r["captured_at"]), "likes": r["likes"], "replies": r["replies"],
                                          "reposts": r["reposts"], "quotes": r["quotes"]})
    return accounts, posts, acc_snaps, post_snaps, excluded


def _dedupe_snaps(snaps):
    """同じ時刻の重複スナップショットをまとめる。"""
    out = []
    for s in snaps:
        if out and out[-1]["t"] == s["t"]:
            out[-1] = s
        else:
            out.append(s)
    return out


def _growth(snaps, days, now):
    """days日前以前の最新スナップショットと最新値の差。"""
    pts = []
    for t, f in snaps:
        if pts and pts[-1][0] == t:
            pts[-1] = (t, f)
        else:
            pts.append((t, f))
    if len(pts) < 2:
        return None
    latest_t, latest_f = pts[-1]
    target = latest_t - timedelta(days=days)
    base = None
    for t, f in pts[:-1]:
        if t <= target:
            base = (t, f)
    if base is None:
        return None
    return latest_f - base[1]


def _eng(s):
    return (s.get("likes") or 0) + (s.get("replies") or 0) + (s.get("reposts") or 0) + (s.get("quotes") or 0)


def analyze(cfg: dict, log=print) -> dict:
    conn = db.connect(db.db_path_from_config(cfg))
    accounts, posts, acc_snaps, post_snaps, excluded = load_state(conn)
    low_thr = int(cfg.get("low_follower_threshold") or 1000)
    now = now_jst()
    strict_focus = bool(cfg.get("require_regional_female_persona", False))

    # ---------------- posts
    post_rows = []
    posts_by_acc = defaultdict(list)
    for code, p in posts.items():
        snaps = _dedupe_snaps(post_snaps.get(code, []))
        last = snaps[-1] if snaps else {"likes": None, "replies": None, "reposts": None, "quotes": None, "t": None}
        acc = accounts.get(p["username"])
        followers = None
        if acc and acc.get("followers") is not None:
            followers = acc["followers"]
        likes = last.get("likes") or 0
        replies = last.get("replies") or 0
        reposts = last.get("reposts") or 0
        quotes = last.get("quotes") or 0
        ratio = _r(likes / followers, 2) if followers else (None if followers is None else None)
        if followers == 0:
            ratio = float(likes) if likes else 0.0
        posted = parse_ts(p["posted_at"])
        age_h = _hours_between(posted, last["t"]) if posted and last.get("t") else None
        if age_h is not None and age_h < 0.25:
            age_h = 0.25
        # velocity from snapshots
        vel = None
        vel_mode = "推定（初速平均）"
        if len(snaps) >= 2:
            a, b = snaps[-2], snaps[-1]
            dh = _hours_between(a["t"], b["t"])
            if dh >= 0.05:
                vel = _r(((b.get("likes") or 0) - (a.get("likes") or 0)) / dh, 2)
                vel_mode = "実測（スナップショット差分）"
        if vel is None and age_h:
            vel = _r(likes / age_h, 2)
        eng_vel = None
        if len(snaps) >= 2:
            a, b = snaps[-2], snaps[-1]
            dh = _hours_between(a["t"], b["t"])
            if dh >= 0.05:
                eng_vel = _r((_eng(b) - _eng(a)) / dh, 2)
        hour = posted.hour if posted else None
        text = p["text"] or ""
        tags = []
        if p.get("topic"):
            tags.append(p["topic"])
        for h in p["hashtags"]:
            if h not in tags:
                tags.append(h)
        row = {
            "code": code,
            "username": p["username"],
            "display_name": (acc or {}).get("display_name") or "",
            "url": p["url"] or f"https://www.threads.com/@{p['username']}/post/{code}",
            "profile_url": f"https://www.threads.com/@{p['username']}",
            "posted_at": fmt_jst(posted),
            "hour_jst": hour,
            "age_hours": _r(age_h, 1),
            "text": text,
            "topic": p.get("topic"),
            "hashtags": p["hashtags"],
            "tags": tags,
            "is_reply": bool(p["is_reply"]),
            "media_type": p.get("media_type"),
            "found_by": p.get("found_by"),
            "followers": followers,
            "likes": likes,
            "replies": replies,
            "reposts": reposts,
            "quotes": quotes,
            "engagement": likes + replies + reposts + quotes,
            "likes_per_follower": ratio,
            "velocity_per_hour": vel,
            "engagement_velocity_per_hour": eng_vel,
            "velocity_mode": vel_mode,
            "snapshot_count": len(snaps),
            "genre": (acc or {}).get("genre") or classify_genre(text + " " + (p.get("topic") or "")),
            "dm_solicitation": bool(p.get("dm_solicitation")),
            "tracked_account": bool(acc and acc.get("tracked")),
            "series": [[fmt_jst(s["t"]), s.get("likes") or 0] for s in snaps][-12:],
        }
        row["regions"] = detect_regions(text, p.get("topic") or "")
        post_rows.append(row)
        posts_by_acc[p["username"]].append(row)

    top_level = [p for p in post_rows if not p["is_reply"]] or post_rows

    # factor notes
    vel_sorted = sorted([p["velocity_per_hour"] or 0 for p in top_level])
    vel_p75 = vel_sorted[int(len(vel_sorted) * 0.75)] if vel_sorted else 0
    ratios = [p["likes_per_follower"] for p in top_level if p["likes_per_follower"] is not None]
    ratio_med = max(median(ratios), 0.05)
    for p in post_rows:
        f = []
        L = len((p["text"] or "").strip())
        if p["followers"] is not None and p["followers"] <= low_thr and (p["likes_per_follower"] or 0) >= max(1.0, ratio_med * 3) and p["likes"] >= 10:
            f.append(f"少フォロワー高倍率（いいね÷フォロワー {p['likes_per_follower']}倍）")
        if p["velocity_mode"].startswith("実測") and (p["velocity_per_hour"] or 0) > 0 and (p["velocity_per_hour"] or 0) >= max(vel_p75, 1):
            f.append("スナップショット間で急伸")
        elif (p["velocity_per_hour"] or 0) >= max(vel_p75, 1) and p["likes"] >= 5:
            f.append("伸び速度上位")
        if p["topic"]:
            f.append(f"トピック「{p['topic']}」")
        if L and L <= 25:
            f.append("短い一言投稿")
        if p["hour_jst"] is not None and (p["hour_jst"] >= 23 or p["hour_jst"] <= 4):
            f.append("深夜帯投稿")
        elif p["hour_jst"] is not None and 19 <= p["hour_jst"] <= 22:
            f.append("夜のゴールデン帯")
        if p["regions"]:
            f.append("地域名で呼びかけ（" + "・".join(p["regions"]) + "）")
        if p["replies"] >= max(5, p["likes"] * 0.5):
            f.append("返信が集まりやすい")
        if p["reposts"] >= 3:
            f.append("リポスト拡散あり")
        if p["dm_solicitation"]:
            f.append("DM誘導あり")
        if not f:
            f.append("反応は平均的")
        p["factors"] = f[:4]
        p["factor_note"] = "・".join(p["factors"])

    # ---------------- accounts
    # simultaneous posting: same 5-min bucket and same topic by different accounts
    buckets = defaultdict(set)
    for p in top_level:
        if not p["topic"] or not p["posted_at"]:
            continue
        t = parse_ts(p["posted_at"])
        key = (int(t.timestamp() // 300), p["topic"])
        buckets[key].add(p["username"])
    simul_users = set()
    simul_pairs = []
    for key, us in buckets.items():
        if 2 <= len(us):
            simul_users |= us
            arr = sorted(us)
            for i in range(len(arr)):
                for j in range(i + 1, len(arr)):
                    simul_pairs.append((arr[i], arr[j]))

    acc_rows = []
    for u, a in accounts.items():
        ap = sorted(posts_by_acc.get(u, []), key=lambda x: x["posted_at"] or "")
        own = [p for p in ap if not p["is_reply"]] or ap
        snaps = acc_snaps.get(u, [])
        followers = a.get("followers")
        likes = [p["likes"] for p in own]
        ratios_a = [p["likes_per_follower"] for p in own if p["likes_per_follower"] is not None]
        tagged = [p for p in own if p["tags"]]
        g3 = _growth(snaps, 3, now)
        g7 = _growth(snaps, 7, now)
        # follower velocity per day across observed span
        fvel = None
        if len(snaps) >= 2:
            dh = _hours_between(snaps[0][0], snaps[-1][0])
            if dh >= 1:
                fvel = _r((snaps[-1][1] - snaps[0][1]) / (dh / 24), 2)
        last_post = max((p["posted_at"] for p in ap if p["posted_at"]), default="")
        text_all = " ".join([a.get("display_name") or "", a.get("bio") or "", " ".join(a["profile_tags"])]
                            + [p["text"] + " " + (p["topic"] or "") for p in ap])
        regions = detect_regions(a.get("bio") or "", " ".join(a["profile_tags"]), a.get("display_name") or "")
        post_regions = Counter(r for p in ap for r in p["regions"])
        if not regions and post_regions:
            regions = [r for r, c in post_regions.most_common() if c >= 2][:2]
        other_places = detect_other_places(text_all) if not regions else []
        region = regions[0] if regions else ("その他" if other_places else "不明")
        best = max(own, key=lambda p: (p["likes"], p["engagement"]), default=None)
        row = {
            "username": u,
            "display_name": a.get("display_name") or "",
            "profile_url": f"https://www.threads.com/@{u}",
            "bio": a.get("bio") or "",
            "profile_tags": a["profile_tags"],
            "bio_links": a["bio_links"],
            "followers": followers,
            "genre": a.get("genre") or "その他",
            "funnels": a["funnels"],
            "funnel_label": "・".join(a["funnels"]) if a["funnels"] else "なし（記載なし）",
            "dm_solicitation": bool(a.get("dm_solicitation")),
            "status": a.get("status") or "active",
            "source": a.get("source"),
            "tracked": bool(a.get("tracked")),
            "note": a.get("note") or "",
            "last_error": a.get("last_error") or "",
            "posts_observed": len(own),
            "total_likes": sum(likes),
            "max_likes": max(likes) if likes else 0,
            "median_likes": _r(median(likes), 1),
            "avg_likes": _r(sum(likes) / len(likes), 1) if likes else 0,
            "total_replies": sum(p["replies"] for p in own),
            "max_likes_per_follower": _r(max(ratios_a), 2) if ratios_a else None,
            "median_likes_per_follower": _r(median(ratios_a), 2) if ratios_a else None,
            "tagged_post_share": _r(len(tagged) / len(own), 2) if own else 0,
            "tagged_median_likes": _r(median([p["likes"] for p in tagged]), 1) if tagged else 0,
            "top_topics": [t for t, _ in Counter(t for p in own for t in p["tags"]).most_common(3)],
            "growth_3d": g3,
            "growth_7d": g7,
            "followers_per_day": fvel,
            "snapshot_count": len(snaps),
            "follower_series": [[fmt_jst(t), f] for t, f in snaps][-14:],
            "last_post_at": last_post,
            "region": region,
            "regions": regions,
            "other_places": other_places,
            "best_post_url": best["url"] if best else None,
            "best_post_text": (best["text"] or "")[:80] if best else "",
            "low_follower": followers is not None and followers <= low_thr,
        }
        if strict_focus:
            cls = classify_target_account(
                a.get("display_name"), a.get("bio"),
                list(a["profile_tags"]) + [h for p in ap for h in (p.get("hashtags") or [])],
                [{"text": p["text"], "topic": p["topic"], "hashtags": p.get("hashtags")} for p in ap])
            row["persona_signals"] = cls["persona_signals"]
            row["target_reason"] = cls["reason"]
            row["region_source"] = cls["region_source"]
            row["region_places"] = cls["places"]
            row["is_target"] = bool(cls["target"])
            if cls["region"]:
                row["region"] = cls["region"]
                row["regions"] = [cls["region"]]
        acc_rows.append(row)

    focus_stats = {}
    if strict_focus:
        before_acc = len(acc_rows)
        dropped = [r for r in acc_rows if not r.get("is_target")]
        acc_rows = [r for r in acc_rows if r.get("is_target")]
        keep_users = {r["username"] for r in acc_rows}
        before_posts = len(post_rows)
        post_rows = [p for p in post_rows if p["username"] in keep_users]
        posts_by_acc = defaultdict(list, {u: v for u, v in posts_by_acc.items() if u in keep_users})
        top_level = [p for p in post_rows if not p["is_reply"]] or post_rows
        focus_stats = {"accounts_before_focus": before_acc, "accounts_dropped_by_focus": len(dropped),
                       "posts_before_focus": before_posts}

    # automation suspicion (7 signals)
    for row in acc_rows:
        ap = sorted([p for p in posts_by_acc.get(row["username"], []) if p["posted_at"]], key=lambda x: x["posted_at"])
        own = [p for p in ap if not p["is_reply"]] or ap
        bd = []
        times = [parse_ts(p["posted_at"]) for p in own]
        # 1 fixed minute
        s, d = 0, "投稿2件未満"
        if len(times) >= 3:
            mins = [t.minute for t in times]
            best_cnt = max(sum(1 for m in mins if min(abs(m - c), 60 - abs(m - c)) <= 2) for c in mins)
            if best_cnt >= 3 and best_cnt / len(mins) >= 0.7:
                s, d = 15, f"{best_cnt}/{len(mins)}件が同じ分（±2分）に投稿"
            else:
                d = "分のばらつきあり"
        bd.append({"label": "固定分投稿", "score": s, "max": 15, "detail": d})
        # 2 constant interval
        s, d = 0, "投稿3件未満"
        if len(times) >= 4:
            gaps = [_hours_between(times[i - 1], times[i]) * 60 for i in range(1, len(times))]
            avg = sum(gaps) / len(gaps)
            dev = (sum((g - avg) ** 2 for g in gaps) / len(gaps)) ** 0.5
            cv = dev / avg if avg else 9
            if avg >= 5 and cv <= 0.2:
                s, d = 15, f"平均{round(avg)}分間隔でほぼ一定（変動係数{round(cv, 2)}）"
            else:
                d = f"不規則な間隔（変動係数{round(cv, 2)}）"
        bd.append({"label": "等間隔投稿", "score": s, "max": 15, "detail": d})
        # 3 template text
        s, d = 0, "投稿2件未満"
        if len(own) >= 2:
            tris = [trigrams(normalize_text_for_sim(p["text"])) for p in own]
            sims = []
            for i in range(len(tris)):
                for j in range(i + 1, len(tris)):
                    sims.append(jaccard(tris[i], tris[j]))
            hi = sum(1 for x in sims if x >= 0.6)
            mx = max(sims) if sims else 0
            if hi >= 1 and hi / max(len(sims), 1) >= 0.3:
                s, d = 22, f"似た文面の組み合わせ {hi}/{len(sims)}（最大類似度{round(mx * 100)}%）"
            elif hi >= 1:
                s, d = 12, f"一部に似た文面（最大類似度{round(mx * 100)}%）"
            else:
                d = f"最大類似度{round(mx * 100)}%"
        bd.append({"label": "定型文連投", "score": s, "max": 22, "detail": d})
        # 4 same topic set
        s, d = 0, "トピック付き2件未満"
        tsets = [tuple(sorted(p["tags"])) for p in own if p["tags"]]
        if len(tsets) >= 3:
            c = Counter(tsets).most_common(1)[0]
            if c[1] / len(tsets) >= 0.8:
                s, d = 13, f"{c[1]}/{len(tsets)}件が同一トピック「{'・'.join(c[0])}」"
            else:
                d = f"{len(set(tsets))}種類のトピック構成"
        bd.append({"label": "同一トピック連投", "score": s, "max": 13, "detail": d})
        # 5 burst: many posts within short span
        s, d = 0, "投稿3件未満"
        if len(times) >= 3:
            burst = 0
            for i in range(len(times)):
                cnt = sum(1 for t in times[i:] if _hours_between(times[i], t) <= 1)
                burst = max(burst, cnt)
            span_days = _hours_between(times[0], times[-1]) / 24
            per_day = len(times) / max(span_days, 1)
            if burst >= 4:
                s, d = 13, f"1時間以内に{burst}件の連投"
            elif per_day >= 8 and span_days >= 1:
                s, d = 8, f"1日平均{round(per_day, 1)}件の高頻度"
            else:
                d = f"最大連投{burst}件/時"
        bd.append({"label": "短時間連投・高頻度", "score": s, "max": 13, "detail": d})
        # 6 low engagement template
        s, d = 0, "判定対象外"
        if len(own) >= 4:
            tmpl = bd[2]["score"] > 0
            if tmpl and row["median_likes"] <= 2:
                s, d = 12, f"定型文を繰り返すが反応は中央値{row['median_likes']}いいね"
            elif row["median_likes"] <= 1 and len(own) >= 8:
                s, d = 6, f"{len(own)}件投稿して反応中央値{row['median_likes']}いいね"
            else:
                d = f"反応中央値{row['median_likes']}いいね"
        bd.append({"label": "低反応の量産", "score": s, "max": 12, "detail": d})
        # 7 simultaneous
        s, d = 0, "同時刻一致なし"
        if row["username"] in simul_users:
            s, d = 10, "5分以内に同じトピックで投稿した他アカウントあり"
        bd.append({"label": "同時刻・同トピック投稿", "score": s, "max": 10, "detail": d})
        row["automation_breakdown"] = bd
        row["automation_score"] = min(100, sum(x["score"] for x in bd))
        row["automation_signals"] = [x["label"] for x in bd if x["score"] > 0]
        sc = row["automation_score"]
        row["automation_level"] = "高" if sc >= 50 else ("中" if sc >= 25 else "低")

    acc_map = {a["username"]: a for a in acc_rows}

    # ---------------- tags / topics
    tag_posts = defaultdict(list)
    for p in top_level:
        for t in p["tags"]:
            tag_posts[t].append(p)
    for a in acc_rows:
        for t in a["profile_tags"]:
            tag_posts.setdefault(t, [])
    # monitored keywords always listed
    for kw in cfg.get("keywords") or []:
        tag_posts.setdefault(kw, [])
    kw_set = set(cfg.get("keywords") or [])

    snap_times = sorted({s["t"] for snaps in post_snaps.values() for s in snaps})
    latest_snap = snap_times[-1] if snap_times else now
    tag_rows = []
    for tag, tp in tag_posts.items():
        authors = {p["username"] for p in tp}
        low = [p for p in tp if p["followers"] is not None and p["followers"] <= low_thr]
        low_push = median([p["likes_per_follower"] for p in low if p["likes_per_follower"] is not None]) if low else 0
        peer = median([p["likes_per_follower"] for p in tp if p["likes_per_follower"] is not None]) if tp else 0
        vel = median([p["velocity_per_hour"] for p in tp if p["velocity_per_hour"] is not None]) if tp else 0
        recent7 = [p for p in tp if p["posted_at"] and parse_ts(p["posted_at"]) >= latest_snap - timedelta(days=7)]
        prev7 = [p for p in tp if p["posted_at"] and latest_snap - timedelta(days=14) <= parse_ts(p["posted_at"]) < latest_snap - timedelta(days=7)]
        recent3 = [p for p in tp if p["posted_at"] and parse_ts(p["posted_at"]) >= latest_snap - timedelta(days=3)]
        prev3 = [p for p in tp if p["posted_at"] and latest_snap - timedelta(days=6) <= parse_ts(p["posted_at"]) < latest_snap - timedelta(days=3)]
        # engagement growth from snapshots for posts with this tag
        eng_growth = None
        deltas = []
        for p in tp:
            snaps = _dedupe_snaps(post_snaps.get(p["code"], []))
            if len(snaps) >= 2:
                deltas.append(_eng(snaps[-1]) - _eng(snaps[-2]))
        if deltas:
            eng_growth = sum(deltas)
        if recent3 or prev3:
            trend = round((len(recent3) - len(prev3)) / len(prev3) * 100) if prev3 else (100 if recent3 else 0)
            trend_basis = "直近3日 vs その前3日の投稿数"
        else:
            trend = 0
            trend_basis = "期間内の投稿なし"
        crowding = (len(tp) / len(authors)) if authors else 0
        profile_users = sum(1 for a in acc_rows if tag in a["profile_tags"])
        volume = len(tp)
        if volume == 0:
            lifecycle = "未観測"
        elif volume <= 3 and len(recent7) >= 1:
            lifecycle = "新興"
        elif trend >= 20:
            lifecycle = "上昇中"
        elif trend <= -20:
            lifecycle = "下降"
        elif volume >= 10 and abs(trend) < 20:
            lifecycle = "ピーク"
        else:
            lifecycle = "上昇中" if trend > 0 else "ピーク"
        hours = Counter()
        for p in tp:
            if p["hour_jst"] is not None:
                hours[p["hour_jst"] // 3 * 3] += p["likes"] + 1
        best_hours = [f"{h}-{(h + 3) % 24}時" for h, _ in hours.most_common(2)]
        co = Counter(t for p in tp for t in p["tags"] if t != tag)
        top = max(tp, key=lambda p: p["likes"], default=None)
        tag_rows.append({
            "tag": tag,
            "monitored_keyword": tag in kw_set,
            "posts": volume,
            "authors": len(authors),
            "profile_tag_accounts": profile_users,
            "total_likes": sum(p["likes"] for p in tp),
            "median_likes": _r(median([p["likes"] for p in tp]), 1) if tp else 0,
            "low_follower_posts": len(low),
            "low_follower_push": _r(low_push, 2),
            "peer_ratio": _r(peer, 2),
            "median_velocity": _r(vel, 2),
            "posts_recent_7d": len(recent7),
            "posts_prev_7d": len(prev7),
            "posts_recent_3d": len(recent3),
            "posts_prev_3d": len(prev3),
            "trend_pct": trend,
            "trend_basis": trend_basis,
            "snapshot_engagement_delta": eng_growth,
            "crowding": _r(crowding, 2),
            "lifecycle": lifecycle,
            "best_hours": best_hours,
            "co_tags": [t for t, _ in co.most_common(3)],
            "top_post_url": top["url"] if top else None,
            "top_post_likes": top["likes"] if top else 0,
        })
    scored = [t for t in tag_rows if t["posts"] > 0]
    if scored:
        p_low = percentile_ranks([t["low_follower_push"] or 0 for t in scored])
        p_vol = percentile_ranks([t["posts"] for t in scored])
        p_grow = percentile_ranks([(t["trend_pct"] or 0) + (t["snapshot_engagement_delta"] or 0) for t in scored])
        p_crowd = percentile_ranks([t["crowding"] or 0 for t in scored])
        raw = [p_low[i] * 0.35 + p_vol[i] * 0.25 + p_grow[i] * 0.20 + (100 - p_crowd[i]) * 0.20 for i in range(len(scored))]
        lo, hi = min(raw), max(raw)
        for i, t in enumerate(scored):
            t["score"] = round((raw[i] - lo) / (hi - lo) * 100, 1) if hi > lo else 50.0
            t["score_parts"] = {"少フォロワー押し上げ": round(p_low[i], 1), "投稿量": round(p_vol[i], 1),
                                "伸び": round(p_grow[i], 1), "競合の少なさ": round(100 - p_crowd[i], 1)}
    for t in tag_rows:
        t.setdefault("score", None)
        t.setdefault("score_parts", {})
    tag_rows.sort(key=lambda t: (-(t["score"] or -1), -t["posts"], t["tag"]))

    # ---------------- rankings
    hot_posts = sorted(top_level, key=lambda p: (-p["engagement"], -p["likes"]))[:50]
    low_viral = sorted([p for p in top_level if p["followers"] is not None and p["followers"] <= low_thr and p["likes"] >= 5],
                       key=lambda p: (-(p["likes_per_follower"] or 0), -p["likes"]))[:50]
    rising = sorted([p for p in top_level if p["velocity_mode"].startswith("実測")],
                    key=lambda p: -(p["velocity_per_hour"] or 0))[:50]
    fastest_est = sorted([p for p in top_level if p["age_hours"] is not None and p["age_hours"] <= 24 * 7],
                         key=lambda p: -(p["velocity_per_hour"] or 0))[:50]

    accounts_by_likes = sorted(acc_rows, key=lambda a: (-a["total_likes"], -a["max_likes"]))
    tag_driven = sorted([a for a in acc_rows if a["posts_observed"] >= 2 and a["tagged_post_share"] >= 0.5],
                        key=lambda a: (-(a["tagged_median_likes"] or 0), -(a["max_likes_per_follower"] or 0)))[:40]
    low_growth = [a for a in acc_rows if a["low_follower"] and a["posts_observed"] >= 1]
    low_growth.sort(key=lambda a: (-(a["growth_3d"] if a["growth_3d"] is not None else -10**9),
                                   -(a["max_likes_per_follower"] or 0), -a["max_likes"]))
    low_growth = low_growth[:40]
    automation_top = sorted([a for a in acc_rows if a["automation_score"] > 0],
                            key=lambda a: (-a["automation_score"], -a["posts_observed"]))[:40]

    # ---------------- regions
    region_rows = []
    if strict_focus:
        region_names = []
        for a in acc_rows:
            if a["region"] not in region_names:
                region_names.append(a["region"])
        for region in region_names:
            accs = [a for a in acc_rows if a["region"] == region]
            ps = [p for p in post_rows if p["username"] in {a["username"] for a in accs}]
            tl = [p for p in ps if not p["is_reply"]] or ps
            topics = Counter(t for p in tl for t in p["tags"])
            top_acc = sorted(accs, key=lambda a: -a["max_likes"])[:5]
            hot = sorted(tl, key=lambda p: (-(p["likes"] or 0), -(p["engagement"] or 0)))[:5]
            places = Counter(pl for a in accs for pl in a.get("region_places") or [])
            region_rows.append({
                "region": region,
                "accounts": len(accs),
                "posts": len(ps),
                "posts_mentioning": len(ps),
                "total_likes": sum(p["likes"] or 0 for p in tl),
                "median_likes": _r(median([p["likes"] for p in tl]), 1) if tl else 0,
                "max_likes": max([p["likes"] for p in tl] or [0]),
                "low_follower_accounts": sum(1 for a in accs if a["low_follower"]),
                "top_topics": [t for t, _ in topics.most_common(6)],
                "places": [t for t, _ in places.most_common(6)],
                "top_accounts": [{"username": a["username"], "followers": a["followers"], "max_likes": a["max_likes"],
                                  "genre": a["genre"], "persona_signals": a.get("persona_signals", [])[:3]} for a in top_acc],
                "hot_posts": [{"username": p["username"], "url": p["url"], "likes": p["likes"], "replies": p["replies"],
                               "posted_at": p["posted_at"], "text": (p["text"] or "").replace("\n", " ")[:90]} for p in hot],
                "funnels": dict(Counter(f for a in accs for f in a["funnels"]).most_common()),
            })
        region_rows.sort(key=lambda r: (-r["accounts"], -r["posts"], r["region"]))
    else:
        for region in ["東京", "大阪", "名古屋", "福岡", "札幌", "その他", "不明"]:
            accs = [a for a in acc_rows if a["region"] == region]
            ps = [p for p in top_level if region in p["regions"]] if region not in ("その他", "不明") else []
            if region == "その他":
                ps = [p for p in top_level if not p["regions"] and detect_other_places(p["text"], p["topic"] or "")]
            if not accs and not ps:
                continue
            topics = Counter(t for p in ps for t in p["tags"])
            top_acc = sorted(accs, key=lambda a: -a["max_likes"])[:5]
            places = Counter(pl for a in accs for pl in a["other_places"]) if region == "その他" else Counter()
            region_rows.append({
                "region": region,
                "accounts": len(accs),
                "posts_mentioning": len(ps),
                "median_likes": _r(median([p["likes"] for p in ps]), 1) if ps else 0,
                "max_likes": max([p["likes"] for p in ps] or [0]),
                "low_follower_accounts": sum(1 for a in accs if a["low_follower"]),
                "top_topics": [t for t, _ in topics.most_common(4)],
                "places": [t for t, _ in places.most_common(6)],
                "top_accounts": [{"username": a["username"], "followers": a["followers"], "max_likes": a["max_likes"],
                                  "genre": a["genre"]} for a in top_acc],
                "funnels": dict(Counter(f for a in accs for f in a["funnels"]).most_common()),
            })

    # ---------------- same-operator suspicion (厳格化: 短文・定型文の誤一致を排除)
    pair_scores = {}

    def add_pair(a, b, pts, reason):
        if not a or not b or a == b or pts <= 0:
            return
        k = tuple(sorted([a, b]))
        d = pair_scores.setdefault(k, {"account_a": k[0], "account_b": k[1], "score": 0, "reasons": []})
        d["score"] = min(100, d["score"] + pts)
        if reason not in d["reasons"]:
            d["reasons"].append(reason)

    fp_owners = defaultdict(set)
    for a in acc_rows:
        fps = set()
        for l in a["bio_links"] + [x for p in posts_by_acc.get(a["username"], []) for x in posts[p["code"]]["links"]]:
            fp = url_fingerprint(l)
            if fp:
                fps.add(fp)
        a["link_fingerprints"] = sorted(fps)
        for fp in fps:
            fp_owners[fp].add(a["username"])
    generic_roots = {"instagram.com", "x.com", "twitter.com", "note.com", "lit.link", "linktr.ee", "youtube.com", "tiktok.com", "line.me"}
    for fp, owners in fp_owners.items():
        arr = sorted(owners)
        if len(arr) < 2 or len(arr) > 10 or fp in generic_roots:
            continue
        is_aff = is_affiliate_or_shortener_fp(fp)
        pts = 50 if is_aff else 45
        label = f"アフィ・短縮/誘導リンク一致（{fp[:42]}）" if is_aff else f"同一リンク共有（{fp[:42]}）"
        for i in range(len(arr)):
            for j in range(i + 1, len(arr)):
                add_pair(arr[i], arr[j], pts, label)

    sigs = []
    for a in acc_rows:
        ap = posts_by_acc.get(a["username"], [])
        norm = normalize_text_for_sim(" ".join(p["text"] for p in ap))
        bio_norm = normalize_text_for_sim(a["bio"])
        sigs.append((
            a["username"],
            trigrams(norm) if (len(norm) >= 40 and not is_generic_phrase(norm)) else None,
            bio_norm if (len(bio_norm) >= 18 and not is_generic_phrase(bio_norm)) else "",
        ))
    for i in range(len(sigs)):
        for j in range(i + 1, len(sigs)):
            if sigs[i][1] and sigs[j][1]:
                sim = jaccard(sigs[i][1], sigs[j][1])
                if sim >= 0.55:
                    add_pair(sigs[i][0], sigs[j][0], round(sim * 45), f"投稿文全体の類似（{round(sim * 100)}%）")
            bi, bj = sigs[i][2], sigs[j][2]
            if bi and bj:
                bs = jaccard(trigrams(bi), trigrams(bj))
                if bs >= 0.70:
                    add_pair(sigs[i][0], sigs[j][0], 35, f"プロフィール文テンプレート一致（{round(bs * 100)}%）")

    simul_counts = Counter(tuple(sorted([a, b])) for a, b in simul_pairs if a in acc_map and b in acc_map and a != b)
    for (a, b), cnt in simul_counts.items():
        if cnt >= 2:
            add_pair(a, b, 35, f"5分以内の同トピック同時投稿×{cnt}回")
        else:
            add_pair(a, b, 15, "5分以内の同トピック同時投稿（補助）")

    # Signal E: 個別投稿どうしの長文類似（28文字以上・定型句除外）
    indiv = []
    for p in top_level:
        if p["username"] not in acc_map:
            continue
        n = normalize_text_for_sim(p["text"])
        if len(n) >= 28 and not is_generic_phrase(n):
            indiv.append((p["username"], n, trigrams(n)))
    best_sim = {}
    for i in range(len(indiv)):
        for j in range(i + 1, len(indiv)):
            if indiv[i][0] == indiv[j][0]:
                continue
            sim = jaccard(indiv[i][2], indiv[j][2])
            if sim >= 0.72:
                k = tuple(sorted([indiv[i][0], indiv[j][0]]))
                if sim > best_sim.get(k, (0,))[0]:
                    best_sim[k] = (sim, indiv[i][1][:26])
    for (a_, b_), (sim, sample) in best_sim.items():
        add_pair(a_, b_, round(sim * 45), f"長文投稿が酷似（{round(sim * 100)}%「{sample}」）")

    # 同一長文の投稿（28文字以上・定型句除外）
    text_owners = defaultdict(set)
    for p in top_level:
        n = normalize_text_for_sim(p["text"])
        if len(n) >= 28 and not is_generic_phrase(n):
            text_owners[n].add(p["username"])
    for n, owners in text_owners.items():
        arr = sorted(o for o in owners if o in acc_map)
        if 2 <= len(arr) <= 8:
            for i in range(len(arr)):
                for j in range(i + 1, len(arr)):
                    add_pair(arr[i], arr[j], 45, f"同一長文の投稿（{len(n)}文字）")

    pairs = sorted([p for p in pair_scores.values() if p["score"] >= 35], key=lambda p: -p["score"])[:60]
    for p in pairs:
        p["level"] = "高" if p["score"] >= 65 else "中"
        for side in ("a", "b"):
            acc = acc_map.get(p[f"account_{side}"])
            p[f"followers_{side}"] = acc["followers"] if acc else None

    # clusters (union-find)
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for p in pairs:
        ra, rb = find(p["account_a"]), find(p["account_b"])
        if ra != rb:
            parent[ra] = rb
    groups = defaultdict(list)
    for x in list(parent):
        groups[find(x)].append(x)
    clusters = sorted([sorted(v) for v in groups.values() if len(v) >= 2], key=lambda g: -len(g))

    # ---------------- candidates & exclusions
    cand_rows = []
    for r in conn.execute("SELECT * FROM candidates ORDER BY hits DESC, last_seen DESC"):
        c = dict(r)
        if c["status"] == "promoted" and c["username"] in acc_map:
            continue
        if c["username"] in acc_map and c["status"] == "new":
            continue
        cand_rows.append({
            "username": c["username"], "profile_url": f"https://www.threads.com/@{c['username']}",
            "found_by": c["found_by"], "sample_text": (c["sample_text"] or "")[:120], "sample_url": c["sample_url"],
            "followers": c["followers"], "status": c["status"], "reason": c["reason"] or "", "hits": c["hits"],
            "first_seen": c["first_seen"], "last_seen": c["last_seen"],
        })
    excl_rows = []
    for u, e in sorted(excluded.items()):
        excl_rows.append({"username": u, "reason": e.get("reason") or "", "kind": e.get("kind") or "",
                          "created_at": e.get("created_at") or ""})
    unavailable = [{"username": a["username"], "status": a["status"], "last_error": a["last_error"]}
                   for a in acc_rows if a["status"] in ("unavailable",) or a["last_error"]]

    # ---------------- runs & summary
    raw_runs = [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY id")]
    runs = []
    last_engine = cfg.get("engine") or "auto"
    for r in raw_runs:
        notes_raw = r.pop("notes", None)
        eng = None
        if notes_raw:
            try:
                nd = json.loads(notes_raw)
                if isinstance(nd, dict) and nd.get("engine"):
                    eng = nd["engine"]
            except Exception:
                pass
        if not eng:
            m = re.search(r"collect\[([^\]]+)\]", r.get("mode") or "")
            if m:
                eng = m.group(1)
            elif (r.get("mode") or "").startswith("collect"):
                eng = "http"
        r["engine"] = eng or "-"
        if eng:
            last_engine = eng
        runs.append(r)
    live_runs = [r for r in runs if (r["mode"] or "").startswith("collect")]
    snap_count_accounts = sum(len(v) for v in acc_snaps.values())
    snap_count_posts = sum(len(v) for v in post_snaps.values())
    multi_snap_posts = sum(1 for v in post_snaps.values() if len(_dedupe_snaps(v)) >= 2)
    measured_vel_posts = sum(1 for p in post_rows if (p.get("velocity_mode") or "").startswith("実測"))
    estimated_vel_posts = len(post_rows) - measured_vel_posts

    funnel_counts = Counter(f for a in acc_rows for f in a["funnels"])
    genre_counts = Counter(a["genre"] for a in acc_rows)
    topic_posts = sum(1 for p in top_level if p["topic"])

    def card(p):
        return {k: p[k] for k in ("username", "url", "text", "likes", "replies", "reposts", "followers",
                                  "likes_per_follower", "velocity_per_hour", "velocity_mode", "topic", "posted_at",
                                  "factor_note", "genre")}

    summary = {
        "generated_at": iso_now(),
        "accounts": len(acc_rows),
        "tracked_accounts": sum(1 for a in acc_rows if a["tracked"]),
        "posts": len(post_rows),
        "top_level_posts": len(top_level),
        "tags": sum(1 for t in tag_rows if t["posts"] > 0),
        "low_follower_accounts": sum(1 for a in acc_rows if a["low_follower"]),
        "low_follower_viral_posts": len([p for p in top_level if p["followers"] is not None and p["followers"] <= low_thr
                                         and (p["likes_per_follower"] or 0) >= 1 and p["likes"] >= 10]),
        "dm_solicitation_accounts": sum(1 for a in acc_rows if a["dm_solicitation"]),
        "dm_solicitation_posts": sum(1 for p in post_rows if p["dm_solicitation"]),
        "excluded": len(excl_rows),
        "underage_excluded": sum(1 for e in excl_rows if e["kind"] == "underage"),
        "candidates_new": sum(1 for c in cand_rows if c["status"] == "new"),
        "runs": len(runs),
        "live_runs": len(live_runs),
        "account_snapshots": snap_count_accounts,
        "post_snapshots": snap_count_posts,
        "total_snapshots": snap_count_accounts + snap_count_posts,
        "posts_with_multiple_snapshots": multi_snap_posts,
        "measured_velocity_posts": measured_vel_posts,
        "estimated_velocity_posts": estimated_vel_posts,
        "active_engine": last_engine,
        "vendor_excluded": sum(1 for e in excl_rows if e["kind"] == "spam"),
        "offtarget_excluded": sum(1 for e in excl_rows if e["kind"] == "offtarget"),
        "strict_focus": strict_focus,
        "region_breakdown": [{"region": r["region"], "accounts": r["accounts"], "posts": r.get("posts", r.get("posts_mentioning", 0))} for r in region_rows],
        "topic_tagged_posts": topic_posts,
        "last_run": runs[-1] if runs else None,
        "last_live_run": live_runs[-1] if live_runs else None,
        "genre_counts": dict(genre_counts.most_common()),
        "funnel_counts": {f: funnel_counts.get(f, 0) for f in FUNNEL_ORDER},
        "low_follower_threshold": low_thr,
        "top5_hot": [card(p) for p in hot_posts[:5]],
        "top5_low_follower": [card(p) for p in low_viral[:5]],
        "top5_tags": [{k: t[k] for k in ("tag", "score", "posts", "authors", "lifecycle", "low_follower_push")} for t in tag_rows[:5]],
        "top5_accounts": [{k: a[k] for k in ("username", "display_name", "followers", "total_likes", "max_likes", "genre", "funnel_label")}
                          for a in accounts_by_likes[:5]],
    }

    result = {
        "meta": {
            "title": "Threads Growth Radar",
            "generated_at": iso_now(),
            "data_source": "公開ページ（threads.com 検索・プロフィール）の Playwright 実ブラウザ巡回 / HTTP 公開HTML取得 ＋ スナップショット蓄積",
            "views_note": "他人の投稿の閲覧数は公開ページに表示されないため、いいね・返信・リポスト・引用で評価しています。",
            "focus": "地域別 女の子・ネカマアカウント分析" if strict_focus else "",
            "strict_focus": strict_focus,
        },
        "summary": summary,
        "tags": tag_rows,
        "posts": sorted(post_rows, key=lambda p: p["posted_at"] or "", reverse=True),
        "hot_posts": hot_posts,
        "low_follower_posts": low_viral,
        "rising_posts": rising,
        "fast_posts": fastest_est,
        "accounts": accounts_by_likes,
        "tag_driven_accounts": tag_driven,
        "low_follower_growth_accounts": low_growth,
        "automation_top": automation_top,
        "regions": region_rows,
        "focus_stats": focus_stats,
        "pairs": pairs,
        "clusters": clusters,
        "candidates": cand_rows,
        "exclusions": excl_rows,
        "unavailable": unavailable,
        "runs": runs,
    }
    conn.close()
    out_dir = Path(cfg.get("output_dir") or "output")
    out_dir = out_dir if out_dir.is_absolute() else BASE_DIR / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "analytics.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    log(f"  分析: アカウント{len(acc_rows)}件 / 投稿{len(post_rows)}件 / タグ{summary['tags']}件 / 同一運営疑いペア{len(pairs)}件")
    return result


if __name__ == "__main__":
    from common import load_config
    analyze(load_config())
