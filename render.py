# -*- coding: utf-8 -*-
"""分析結果から CSV（UTF-8 BOM）と 1ファイル完結の静的HTMLダッシュボードを出力する。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from common import BASE_DIR


def _outdir(cfg) -> Path:
    out = Path(cfg.get("output_dir") or "output")
    out = out if out.is_absolute() else BASE_DIR / out
    out.mkdir(parents=True, exist_ok=True)
    return out


def _write_csv(path: Path, header: list[str], rows: list[list]):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def export_csv(cfg: dict, a: dict) -> dict:
    out = _outdir(cfg)
    _write_csv(out / "accounts.csv",
               ["username", "display_name", "profile_url", "genre", "followers", "region", "funnels", "dm_solicitation",
                "posts_observed", "total_likes", "max_likes", "median_likes", "max_likes_per_follower", "tagged_post_share",
                "top_topics", "growth_3d", "growth_7d", "followers_per_day", "automation_score", "automation_level",
                "automation_signals", "status", "last_post_at", "bio", "profile_tags", "bio_links", "note"],
               [[x["username"], x["display_name"], x["profile_url"], x["genre"], x["followers"], x["region"],
                 "・".join(x["funnels"]), "あり" if x["dm_solicitation"] else "", x["posts_observed"], x["total_likes"],
                 x["max_likes"], x["median_likes"], x["max_likes_per_follower"], x["tagged_post_share"],
                 "・".join(x["top_topics"]), x["growth_3d"], x["growth_7d"], x["followers_per_day"], x["automation_score"],
                 x["automation_level"], "・".join(x["automation_signals"]), x["status"], x["last_post_at"],
                 (x["bio"] or "").replace("\r", " "), "・".join(x["profile_tags"]), " ".join(x["bio_links"]), x["note"]]
                for x in a["accounts"]])
    _write_csv(out / "posts.csv",
               ["author", "author_followers", "genre", "url", "posted_at_jst", "topic", "hashtags", "likes", "replies",
                "reposts", "quotes", "engagement", "likes_per_follower", "velocity_per_hour", "velocity_mode",
                "snapshot_count", "is_reply", "dm_solicitation", "regions", "found_by", "factor_note", "text"],
               [[p["username"], p["followers"], p["genre"], p["url"], p["posted_at"], p["topic"], "・".join(p["hashtags"]),
                 p["likes"], p["replies"], p["reposts"], p["quotes"], p["engagement"], p["likes_per_follower"],
                 p["velocity_per_hour"], p["velocity_mode"], p["snapshot_count"], "返信" if p["is_reply"] else "",
                 "あり" if p["dm_solicitation"] else "", "・".join(p["regions"]), p["found_by"], p["factor_note"],
                 (p["text"] or "").replace("\r", "")]
                for p in a["posts"]])
    _write_csv(out / "tags.csv",
               ["tag", "score", "lifecycle", "monitored_keyword", "posts", "authors", "profile_tag_accounts", "total_likes",
                "median_likes", "low_follower_posts", "low_follower_push", "peer_ratio", "median_velocity", "posts_recent_3d",
                "posts_prev_3d", "trend_pct", "snapshot_engagement_delta", "crowding", "best_hours", "co_tags", "top_post_url"],
               [[t["tag"], t["score"], t["lifecycle"], "○" if t["monitored_keyword"] else "", t["posts"], t["authors"],
                 t["profile_tag_accounts"], t["total_likes"], t["median_likes"], t["low_follower_posts"], t["low_follower_push"],
                 t["peer_ratio"], t["median_velocity"], t["posts_recent_3d"], t["posts_prev_3d"], t["trend_pct"],
                 t["snapshot_engagement_delta"], t["crowding"], "・".join(t["best_hours"]), "・".join(t["co_tags"]),
                 t["top_post_url"]]
                for t in a["tags"]])
    return {n: (out / n).stat().st_size for n in ("accounts.csv", "posts.csv", "tags.csv")}


HTML = r"""<!DOCTYPE html>
<html lang="ja" data-theme="auto">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Threads Growth Radar｜地域別 女の子・ネカマアカウント分析</title>
<style>
:root{--bg:#f6f7fb;--panel:#fff;--text:#1d2233;--muted:#6b7280;--line:#e3e6ef;--accent:#6d5dfc;--accent2:#eef0ff;--chip:#f0f2f8;--good:#0f9d6e;--warn:#d97706;--bad:#dc2626;--shadow:0 1px 3px rgba(20,20,50,.08)}
html[data-theme=dark]{--bg:#0f1117;--panel:#171a23;--text:#e7e9f0;--muted:#9aa1b2;--line:#2a2f3d;--accent:#8b7dff;--accent2:#232544;--chip:#222634;--shadow:none}
@media (prefers-color-scheme: dark){html[data-theme=auto]{--bg:#0f1117;--panel:#171a23;--text:#e7e9f0;--muted:#9aa1b2;--line:#2a2f3d;--accent:#8b7dff;--accent2:#232544;--chip:#222634;--shadow:none}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","Noto Sans JP","Segoe UI",Meiryo,sans-serif;font-size:14px;line-height:1.55}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
header{position:sticky;top:0;z-index:10;background:var(--panel);border-bottom:1px solid var(--line);box-shadow:var(--shadow)}
.hwrap{max-width:1400px;margin:0 auto;padding:12px 16px 0}
.brand{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.brand h1{font-size:20px;margin:0}.brand .sub{color:var(--muted);font-size:12px}
.spacer{flex:1}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--chip);color:var(--text);border-radius:8px;padding:5px 10px}
button.on{background:var(--accent);border-color:var(--accent);color:#fff}
nav{display:flex;gap:4px;overflow-x:auto;margin-top:10px}
nav button{border:none;background:none;border-radius:8px 8px 0 0;padding:9px 14px;color:var(--muted);white-space:nowrap;border-bottom:3px solid transparent}
nav button.on{color:var(--accent);border-bottom-color:var(--accent);background:none;font-weight:700}
main{max-width:1400px;margin:0 auto;padding:16px}
section.tab{display:none}section.tab.on{display:block}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-bottom:16px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px;box-shadow:var(--shadow)}
.kpi .v{font-size:24px;font-weight:800}.kpi .l{color:var(--muted);font-size:12px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;box-shadow:var(--shadow);margin-bottom:14px}
.card h2,.card h3{margin:0 0 10px;font-size:15px}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
input[type=search],select{font:inherit;padding:6px 9px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--text)}
.tablewrap{overflow:auto;border:1px solid var(--line);border-radius:12px;background:var(--panel);max-height:78vh}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{position:sticky;top:0;background:var(--chip);cursor:pointer;white-space:nowrap;z-index:1}
th.sorted::after{content:" ▼";font-size:10px}th.sorted.asc::after{content:" ▲"}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr:hover td{background:var(--accent2)}
td:not(.txt),td .chip{white-space:nowrap}td.txt{min-width:220px}
.txt{max-width:420px;white-space:pre-wrap;word-break:break-word}
.muted{color:var(--muted)}.small{font-size:12px}
.chip{display:inline-block;background:var(--chip);border-radius:999px;padding:1px 8px;font-size:11px;margin:1px 2px 1px 0;white-space:nowrap}
.chip.lc-新興{background:#dbeafe;color:#1e40af}.chip.lc-上昇中{background:#dcfce7;color:#166534}.chip.lc-ピーク{background:#fef3c7;color:#92400e}.chip.lc-下降{background:#fee2e2;color:#991b1b}
.chip.vel-real{background:rgba(16,185,129,.16);color:#047857;border-color:rgba(16,185,129,.35);font-weight:600}
:root[data-theme=dark] .chip.vel-real{color:#6ee7b7}
.chip.vel-est{opacity:.8}
.chip.eng{background:rgba(59,130,246,.14);color:#1d4ed8;border-color:rgba(59,130,246,.32);font-weight:600}
:root[data-theme=dark] .chip.eng{color:#93c5fd}
.chip.dm{background:#fce7f3;color:#9d174d}.chip.au-高{background:#fee2e2;color:#991b1b}.chip.au-中{background:#fef3c7;color:#92400e}
.bar{height:7px;background:var(--chip);border-radius:4px;overflow:hidden;min-width:60px}.bar>i{display:block;height:100%;background:var(--accent)}
.plist{list-style:none;padding:0;margin:0}.plist li{padding:8px 0;border-bottom:1px dashed var(--line)}.plist li:last-child{border-bottom:none}
.rank{display:inline-block;width:22px;height:22px;border-radius:50%;background:var(--accent2);color:var(--accent);text-align:center;font-weight:700;font-size:12px;line-height:22px;margin-right:6px}
.note{background:var(--accent2);border-radius:10px;padding:10px 12px;margin-bottom:12px}
footer{max-width:1400px;margin:20px auto;padding:0 16px;color:var(--muted);font-size:12px}
code{background:var(--chip);padding:1px 5px;border-radius:5px}
h3.sec{margin:18px 0 8px;font-size:16px}
</style>
</head>
<body>
<header><div class="hwrap">
<div class="brand"><h1>Threads Growth Radar</h1><span class="chip" id="focusChip" style="margin-left:8px">地域別 女の子・ネカマアカウント分析</span><span class="sub" id="meta"></span><span class="spacer"></span>
<button id="themeBtn" title="表示テーマ切替">🌓 テーマ</button></div>
<nav id="tabs"></nav>
</div></header>
<main id="main"></main>
<footer>公開ページから取得したデータをもとに作成。閲覧数（インプレッション）は他人の投稿では公開されないため、いいね・返信・リポストで評価しています。未成年を明記したアカウントは自動除外しています。表示対象は「地域が特定でき、女の子・ネカマとして発信しているアカウント」の投稿のみです（男性・企業/店舗/イベント・地域不明などは対象外として除外）。</footer>
<script id="radar-data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('radar-data').textContent);
const TABS = [["summary","概要"],["tags","タグ"],["posts","投稿"],["accounts","垢"],["regions","地域別"],["links","つながり"],["cands","候補・除外"],["guide","解説"]];
const S = {tab:"summary", theme: localStorage.getItem('tr-theme')||'auto'};
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = n => n === null || n === undefined || n === "" ? '<span class="muted">-</span>' : (typeof n === "number" ? n.toLocaleString("ja-JP") : esc(n));
const uLink = u => '<a href="https://www.threads.com/@' + esc(u) + '" target="_blank" rel="noopener">@' + esc(u) + '</a>';
const pLink = (url, label) => '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(label || "投稿を開く") + '</a>';
const short = (s, n=90) => { s = String(s||"").replace(/\s+/g," "); return s.length > n ? s.slice(0,n) + "…" : s; };
const chips = arr => (arr||[]).map(x => '<span class="chip">' + esc(x) + '</span>').join("");

function applyTheme(){ document.documentElement.setAttribute('data-theme', S.theme); }
document.getElementById('themeBtn').onclick = () => { S.theme = S.theme === 'dark' ? 'light' : (S.theme === 'light' ? 'auto' : 'dark'); localStorage.setItem('tr-theme', S.theme); applyTheme(); document.getElementById('themeBtn').textContent = '🌓 ' + ({auto:'自動',light:'ライト',dark:'ダーク'}[S.theme]); };
applyTheme();

const TABLES = {};
function table(id, cols, rows, opts={}){
  TABLES[id] = {cols, rows, sort: opts.sort ?? null, dir: opts.dir ?? -1, q: "", filters: {}, opts};
  const filters = (opts.filters||[]).map(f => {
    const vals = [...new Set(rows.flatMap(r => { const v = f.get ? f.get(r) : r[f.key]; return Array.isArray(v) ? v : [v]; }).filter(v => v !== null && v !== undefined && v !== ""))].sort();
    return '<select data-filter="' + esc(f.key) + '" data-table="' + id + '"><option value="">' + esc(f.label) + ': すべて</option>' + vals.map(v => '<option value="' + esc(v) + '">' + esc(v) + '</option>').join("") + '</select>';
  }).join("");
  return '<div class="toolbar"><input type="search" placeholder="検索（ユーザー名・本文・タグなど）" data-search="' + id + '" style="min-width:240px">' + filters + '<span class="muted small" id="' + id + '-count"></span></div>' +
  '<div class="tablewrap"><table><thead><tr>' + cols.map((c,i) => '<th data-sort="' + id + ':' + i + '" class="' + (c.num?'num':'') + '">' + esc(c.label) + '</th>').join("") + '</tr></thead><tbody id="' + id + '-body"></tbody></table></div>';
}
function drawTable(id){
  const t = TABLES[id]; if(!t) return;
  let rows = t.rows.slice();
  if (t.q){ const q = t.q.toLowerCase(); rows = rows.filter(r => JSON.stringify(r).toLowerCase().includes(q)); }
  for (const [k,v] of Object.entries(t.filters)){ if(!v) continue; const f = (t.opts.filters||[]).find(x => x.key === k); rows = rows.filter(r => { const x = f && f.get ? f.get(r) : r[k]; return Array.isArray(x) ? x.map(String).includes(v) : String(x) === v; }); }
  if (t.sort !== null && t.sort !== undefined){ const c = t.cols[t.sort]; rows.sort((a,b) => { let x = c.val ? c.val(a) : a[c.key], y = c.val ? c.val(b) : b[c.key]; const xn = (x === null || x === undefined), yn = (y === null || y === undefined); if (xn && yn) return 0; if (xn) return 1; if (yn) return -1; if (typeof x === 'string' || typeof y === 'string') return String(x).localeCompare(String(y), 'ja') * t.dir; return (x - y) * t.dir; }); }
  const lim = t.opts.limit || 600;
  document.getElementById(id+'-body').innerHTML = rows.slice(0, lim).map(r => '<tr>' + t.cols.map(c => '<td class="' + (c.num?'num':'') + ' ' + (c.cls||'') + '">' + (c.render ? c.render(r) : fmt(c.val ? c.val(r) : r[c.key])) + '</td>').join("") + '</tr>').join("") || '<tr><td colspan="' + t.cols.length + '" class="muted">該当なし</td></tr>';
  document.getElementById(id+'-count').textContent = rows.length.toLocaleString() + '件' + (rows.length > lim ? '（上位' + lim + '件を表示）' : '');
  document.querySelectorAll('th[data-sort]').forEach(th => { const [tid, i] = th.dataset.sort.split(":"); if (tid !== id) return; th.classList.toggle('sorted', t.sort === +i); th.classList.toggle('asc', t.sort === +i && t.dir === 1); });
}
document.addEventListener('input', e => { const id = e.target.dataset.search; if (id){ TABLES[id].q = e.target.value; drawTable(id); } });
document.addEventListener('change', e => { const id = e.target.dataset.table; if (id){ TABLES[id].filters[e.target.dataset.filter] = e.target.value; drawTable(id); } });
document.addEventListener('click', e => {
  const th = e.target.closest('th[data-sort]'); if (th){ const [id, i] = th.dataset.sort.split(":"); const t = TABLES[id]; if (t.sort === +i) t.dir = -t.dir; else { t.sort = +i; t.dir = t.cols[+i].num ? -1 : 1; } drawTable(id); return; }
  const vb = e.target.closest('button[data-view]'); if (vb){ VIEWS[vb.dataset.viewgroup] = vb.dataset.view; render(); return; }
  const tb = e.target.closest('nav button[data-tab]'); if (tb){ S.tab = tb.dataset.tab; history.replaceState(null, '', S.tab === 'summary' ? location.pathname : '#' + S.tab); render(); }
});
const VIEWS = {posts: "hot", accounts: "all"};

function postCols(){
  return [
    {label:"投稿者", key:"username", render:r => uLink(r.username) + '<div class="muted small">' + esc(r.genre||"") + '</div>'},
    {label:"フォロワー", key:"followers", num:true},
    {label:"本文", key:"text", cls:"txt", render:r => pLink(r.url, short(r.text, 110) || "(本文なし)") + (r.topic ? '<div><span class="chip">' + esc(r.topic) + '</span></div>' : "") + (r.dm_solicitation ? '<span class="chip dm">DM誘導</span>' : '') + (r.is_reply ? '<span class="chip">返信</span>' : '')},
    {label:"投稿日時", key:"posted_at"},
    {label:"いいね", key:"likes", num:true},
    {label:"返信", key:"replies", num:true},
    {label:"RP", key:"reposts", num:true},
    {label:"いいね÷フォロワー", key:"likes_per_follower", num:true, render:r => r.likes_per_follower === null || r.likes_per_follower === undefined ? fmt(null) : r.likes_per_follower.toLocaleString() + "倍"},
    {label:"伸び/時", key:"velocity_per_hour", num:true, render:r => fmt(r.velocity_per_hour) + '<div><span class="chip ' + ((r.velocity_mode||"").startsWith("実測") ? 'vel-real">実測' : 'vel-est">推定') + '</span>' + (r.snapshot_count ? ' <span class="muted small">(' + r.snapshot_count + '回)</span>' : '') + '</div>'},
    {label:"伸びた要因（自動）", key:"factor_note", cls:"small"},
    {label:"地域", key:"regions", render:r => chips(r.regions)}];
}

function renderSummary(){
  const s = D.summary;
  const kpi = (l,v) => '<div class="kpi"><div class="v">' + fmt(v) + '</div><div class="l">' + esc(l) + '</div></div>';
  const postItem = (p, i, metric) => '<li><span class="rank">' + (i+1) + '</span>' + uLink(p.username) + ' <span class="muted small">フォロワー' + fmt(p.followers) + '</span> ・ ' + pLink(p.url, short(p.text, 60) || "投稿") + '<div class="small muted" style="margin-left:28px">' + metric(p) + ' ・ ' + esc(p.posted_at) + (p.topic ? " ・ トピック「" + esc(p.topic) + "」" : "") + '<br>' + esc(p.factor_note) + '</div></li>';
  const genre = Object.entries(s.genre_counts||{}).map(([k,v]) => '<tr><td>' + esc(k) + '</td><td class="num">' + v + '</td></tr>').join("");
  const fun = Object.entries(s.funnel_counts||{}).map(([k,v]) => '<tr><td>' + esc(k) + '</td><td class="num">' + v + '</td></tr>').join("");
  const runs = (D.runs||[]).slice(-8).reverse().map(r => '<tr><td>' + r.id + '</td><td>' + esc(r.mode) + '</td><td>' + esc((r.started_at||"").replace("T"," ").slice(0,16)) + '</td><td class="num">' + fmt(r.profiles_ok) + '</td><td class="num">' + fmt(r.profiles_failed) + '</td><td class="num">' + fmt(r.search_posts_found) + '</td><td class="num">' + fmt(r.posts_saved) + '</td><td class="num">' + fmt(r.underage_excluded) + '</td></tr>').join("");
  return '<div class="kpis">' +
    kpi("追跡アカウント", s.accounts) + kpi("収集した投稿", s.posts) + kpi("タグ・トピック", s.tags) +
    kpi("少フォロワー垢（≤" + s.low_follower_threshold + "）", s.low_follower_accounts) + kpi("少フォロワーバズ投稿", s.low_follower_viral_posts) +
    kpi("DM誘導のある垢", s.dm_solicitation_accounts) + kpi("除外（うち未成年）", s.excluded + " / " + s.underage_excluded) +
    kpi("新規候補", s.candidates_new) + kpi("実行回数 / エンジン", s.runs + " (" + (s.active_engine || "-") + ")") + kpi("総スナップショット", s.total_snapshots || s.post_snapshots) + kpi("伸び/時 実測 vs 推定", (s.measured_velocity_posts || 0) + " / " + (s.estimated_velocity_posts || 0)) +
  '</div>' +
  '<div class="note small">最終更新: ' + esc((s.generated_at||"").replace("T"," ").slice(0,19)) + ' JST ／ 収集エンジン: <span class="chip eng">' + esc(s.active_engine || "-") + '</span> ／ 総スナップショット ' + fmt(s.total_snapshots || s.post_snapshots) + '件（複数回観測 ' + fmt(s.posts_with_multiple_snapshots) + '投稿）<br>' + esc(D.meta.data_source) + '<br>' + esc(D.meta.views_note) + (s.posts_with_multiple_snapshots ? "" : " 伸び/時は現時点では「推定（いいね÷投稿からの経過時間）」です。2回以上収集するとスナップショット差分による実測値に切り替わります。") + '</div>' +
  '<div class="grid2">' +
    '<div class="card"><h2>🔥 反応が大きい投稿 TOP5</h2><ul class="plist">' + ((s.top5_hot||[]).map((p,i) => postItem(p, i, p => 'いいね ' + fmt(p.likes) + '・返信 ' + fmt(p.replies) + '・RP ' + fmt(p.reposts))).join("") || '<li class="muted">なし</li>') + '</ul></div>' +
    '<div class="card"><h2>🚀 少フォロワーで伸びた投稿 TOP5</h2><ul class="plist">' + ((s.top5_low_follower||[]).map((p,i) => postItem(p, i, p => 'いいね ' + fmt(p.likes) + '（' + fmt(p.likes_per_follower) + '倍）')).join("") || '<li class="muted">なし</li>') + '</ul></div>' +
    '<div class="card"><h2>🏷️ タグ・トピック TOP5</h2><ul class="plist">' + (s.top5_tags||[]).map((t,i) => '<li><span class="rank">' + (i+1) + '</span><b>' + esc(t.tag) + '</b> <span class="chip lc-' + esc(t.lifecycle) + '">' + esc(t.lifecycle) + '</span><div class="small muted" style="margin-left:28px">スコア ' + fmt(t.score) + ' ・ 投稿' + fmt(t.posts) + '件 ・ ' + fmt(t.authors) + '垢 ・ 少フォロワー押し上げ ' + fmt(t.low_follower_push) + '</div></li>').join("") + '</ul></div>' +
    '<div class="card"><h2>👤 反応合計が大きいアカウント TOP5</h2><ul class="plist">' + (s.top5_accounts||[]).map((a,i) => '<li><span class="rank">' + (i+1) + '</span>' + uLink(a.username) + ' <span class="muted small">' + esc(a.display_name) + ' ・ フォロワー' + fmt(a.followers) + '</span><div class="small muted" style="margin-left:28px">いいね合計 ' + fmt(a.total_likes) + ' ・ 最大 ' + fmt(a.max_likes) + ' ・ ' + esc(a.genre) + ' ・ ' + esc(a.funnel_label) + '</div></li>').join("") + '</ul></div>' +
    '<div class="card"><h2>ジャンル別アカウント数</h2><table>' + genre + '</table></div>' +
    '<div class="card"><h2>誘導手法（10分類）の検出数</h2><table>' + fun + '</table></div>' +
  '</div>' +
  '<div class="card"><h2>実行履歴（直近8回）</h2><div class="tablewrap" style="max-height:none"><table><thead><tr><th>ID</th><th>モード</th><th>開始</th><th class="num">取得成功</th><th class="num">失敗</th><th class="num">検索で発見</th><th class="num">投稿保存</th><th class="num">未成年除外</th></tr></thead><tbody>' + runs + '</tbody></table></div></div>';
}

function renderTags(){
  const cols = [
    {label:"タグ・トピック", key:"tag", render:t => '<b>' + esc(t.tag) + '</b>' + (t.monitored_keyword ? ' <span class="chip">監視KW</span>' : '')},
    {label:"スコア", key:"score", num:true, render:t => t.score === null ? fmt(null) : '<b>' + t.score + '</b><div class="bar"><i style="width:' + t.score + '%"></i></div>'},
    {label:"ライフサイクル", key:"lifecycle", render:t => '<span class="chip lc-' + esc(t.lifecycle) + '">' + esc(t.lifecycle) + '</span>'},
    {label:"投稿数", key:"posts", num:true},{label:"投稿者数", key:"authors", num:true},
    {label:"プロフタグ使用垢", key:"profile_tag_accounts", num:true},
    {label:"いいね中央値", key:"median_likes", num:true},
    {label:"少フォロワー押し上げ", key:"low_follower_push", num:true},
    {label:"伸び速度中央値/時", key:"median_velocity", num:true},
    {label:"直近3日", key:"posts_recent_3d", num:true},{label:"前3日", key:"posts_prev_3d", num:true},
    {label:"増減%", key:"trend_pct", num:true, render:t => (t.trend_pct > 0 ? "+" : "") + fmt(t.trend_pct)},
    {label:"競合（投稿/人）", key:"crowding", num:true},
    {label:"反応が多い時間帯", key:"best_hours", render:t => chips(t.best_hours)},
    {label:"一緒に使われるタグ", key:"co_tags", render:t => chips(t.co_tags)},
    {label:"最大投稿", key:"top_post_likes", num:true, render:t => t.top_post_url ? pLink(t.top_post_url, (t.top_post_likes ?? 0).toLocaleString() + "いいね") : fmt(null)},
  ];
  return '<div class="card"><h2>タグ・トピック分析</h2><p class="small muted">スコアは 0〜100。少フォロワー押し上げ（35%）・投稿量（25%）・伸び（20%）・競合の少なさ（20%）をパーセンタイル順位で加重合成しています。列見出しクリックで並び替え。</p>' +
  table("tags", cols, D.tags, {sort:1, filters:[{key:"lifecycle", label:"ライフサイクル"}]}) + '</div>';
}

function renderPosts(){
  const v = VIEWS.posts;
  const btns = [["hot","🔥 急上昇・反応順"],["low","🚀 少フォロワーバズ"],["rising","📈 実測で伸びた投稿"],["fast","⚡ 初速（直近7日）"],["all","すべて（新しい順）"]]
    .map(([k,l]) => '<button data-viewgroup="posts" data-view="' + k + '" class="' + (v===k?'on':'') + '">' + l + '</button>').join("");
  const rows = {hot:D.hot_posts, low:D.low_follower_posts, rising:D.rising_posts, fast:D.fast_posts, all:D.posts}[v] || D.posts;
  const sortIdx = {hot:null, low:7, rising:8, fast:8, all:3}[v];
  return '<div class="card"><h2>投稿ランキング</h2><div class="toolbar">' + btns + '</div>' +
  '<p class="small muted">「少フォロワーバズ」はフォロワー' + D.summary.low_follower_threshold + '人以下でいいね5以上の投稿を、いいね÷フォロワー倍率順に並べています。「実測で伸びた投稿」は2回以上のスナップショットがある投稿のみです。</p>' +
  table("posts-"+v, postCols(), rows, {sort: sortIdx, filters:[{key:"genre", label:"ジャンル"},{key:"topic", label:"トピック"},{key:"regions", label:"地域"}]}) + '</div>';
}

function accCols(){
  return [
    {label:"アカウント", key:"username", render:a => uLink(a.username) + '<div class="muted small">' + esc(a.display_name) + '</div>'},
    {label:"ジャンル", key:"genre"},
    {label:"フォロワー", key:"followers", num:true},
    {label:"3日成長", key:"growth_3d", num:true, render:a => a.growth_3d === null ? '<span class="muted small">履歴不足</span>' : (a.growth_3d > 0 ? "+" : "") + fmt(a.growth_3d)},
    {label:"7日成長", key:"growth_7d", num:true, render:a => a.growth_7d === null ? '<span class="muted small">履歴不足</span>' : (a.growth_7d > 0 ? "+" : "") + fmt(a.growth_7d)},
    {label:"投稿数", key:"posts_observed", num:true},
    {label:"いいね合計", key:"total_likes", num:true},{label:"最大いいね", key:"max_likes", num:true},
    {label:"最大倍率", key:"max_likes_per_follower", num:true},
    {label:"タグ付き率", key:"tagged_post_share", num:true, render:a => Math.round((a.tagged_post_share||0)*100) + "%"},
    {label:"主なトピック", key:"top_topics", render:a => chips(a.top_topics)},
    {label:"誘導手法", key:"funnels", get:a=>a.funnels, render:a => a.funnels.length ? chips(a.funnels) : '<span class="muted small">なし</span>'},
    {label:"自動化疑い", key:"automation_score", num:true, render:a => a.automation_score + ' <span class="chip au-' + a.automation_level + '">' + a.automation_level + '</span><div class="muted small">' + esc((a.automation_signals||[]).join("・")) + '</div>'},
    {label:"地域", key:"region"},
    {label:"最終投稿", key:"last_post_at"},
    {label:"プロフィール", key:"bio", cls:"txt small", render:a => esc(short(a.bio, 80)) + (a.bio_links.length ? '<div>' + a.bio_links.map(l => '<a href="' + esc(l) + '" target="_blank" rel="noopener">' + esc(short(l.replace(/^https?:\/\//, ""), 40)) + '</a>').join("<br>") + '</div>' : "") + (a.dm_solicitation ? '<span class="chip dm">DM誘導</span>' : "") + (a.status !== 'active' ? '<span class="chip">' + esc(a.status) + '</span>' : "")},
  ];
}
function renderAccounts(){
  const v = VIEWS.accounts;
  const btns = [["all","すべて"],["tag","🏷️ タグ/トピック主体で伸びている垢"],["low","🚀 少フォロワー急成長垢"],["auto","🤖 自動化疑い"]]
    .map(([k,l]) => '<button data-viewgroup="accounts" data-view="' + k + '" class="' + (v===k?'on':'') + '">' + l + '</button>').join("");
  const rows = {all:D.accounts, tag:D.tag_driven_accounts, low:D.low_follower_growth_accounts, auto:D.automation_top}[v];
  const sort = {all:6, tag:null, low:null, auto:12}[v];
  const desc = {all:"いいね合計の多い順。", tag:"観測投稿の半分以上でトピック/ハッシュタグを使い、タグ付き投稿のいいね中央値が高い順。", low:"フォロワー" + D.summary.low_follower_threshold + "人以下のアカウントを、3日成長 → 最大倍率の順。履歴が足りないうちは倍率で並びます。", auto:"7つのシグナル（固定分投稿・等間隔・定型文連投・同一トピック連投・短時間連投・低反応の量産・同時刻投稿）の合計0〜100。"}[v];
  return '<div class="card"><h2>アカウント分析</h2><div class="toolbar">' + btns + '</div><p class="small muted">' + desc + '</p>' +
  table("acc-"+v, accCols(), rows, {sort, filters:[{key:"genre", label:"ジャンル"},{key:"region", label:"地域"},{key:"funnels", label:"誘導手法", get:a=>a.funnels}]}) + '</div>';
}

function renderRegions(){
  const strict = !!(D.meta && D.meta.strict_focus);
  const bd = (D.summary.region_breakdown || []).map(r => '<span class="chip">' + esc(r.region) + ' ' + fmt(r.accounts) + '垢 / ' + fmt(r.posts) + '投稿</span>').join(" ");
  const cards = D.regions.map(r => '<div class="card"><h3>📍 ' + esc(r.region) + ' <span class="muted small">' + fmt(r.accounts) + '垢 ・ ' + fmt(r.posts !== undefined ? r.posts : r.posts_mentioning) + '投稿 ・ いいね中央値 ' + fmt(r.median_likes) + ' ・ 最大 ' + fmt(r.max_likes) + 'いいね</span></h3>' +
    ((r.places && r.places.length) ? '<div class="small">検出した地名: ' + chips(r.places) + '</div>' : '') +
    '<div class="small">人気タグ: ' + (r.top_topics && r.top_topics.length ? chips(r.top_topics) : '<span class="muted">なし</span>') + '</div>' +
    '<div class="small" style="margin-top:6px"><b>注目アカウント</b></div>' +
    '<ul class="plist small">' + (r.top_accounts.map(a => '<li>' + uLink(a.username) + ' <span class="muted">フォロワー' + fmt(a.followers) + ' ・ 最大' + fmt(a.max_likes) + 'いいね' + ((a.persona_signals && a.persona_signals.length) ? ' ・ ' + esc(a.persona_signals.join("・")) : '') + '</span></li>').join("") || '<li class="muted">なし</li>') + '</ul>' +
    ((r.hot_posts && r.hot_posts.length) ? '<div class="small" style="margin-top:6px"><b>伸びている投稿</b></div><ul class="plist small">' + r.hot_posts.map(p => '<li>' + pLink(p.url, short(p.text || "投稿", 60)) + ' <span class="muted">@' + esc(p.username) + ' ・ ' + fmt(p.likes) + 'いいね ・ ' + esc(p.posted_at || "") + '</span></li>').join("") + '</ul>' : '') +
    '</div>').join("");
  const cols = [{label:"アカウント", key:"username", render:a => uLink(a.username)},{label:"表示名", key:"display_name"},{label:"地域", key:"region"},
    {label:"地域の根拠", key:"region_source"},{label:"検出した地名", key:"region_places", render:a => chips(a.region_places || a.other_places)},
    {label:"女の子/ネカマ シグナル", key:"persona_signals", render:a => chips((a.persona_signals || []).slice(0,5))},
    {label:"フォロワー", key:"followers", num:true},{label:"投稿数", key:"posts_observed", num:true},{label:"最大いいね", key:"max_likes", num:true},{label:"主なトピック", key:"top_topics", render:a => chips(a.top_topics)},{label:"プロフィール", key:"bio", cls:"small txt", render:a => esc(short(a.bio, 80))}];
  return '<div class="card"><h2>' + (strict ? '地域別 女の子・ネカマアカウント分析' : '地域別分析') + '</h2><p class="small muted">' +
    (strict ? '地域（プロフィール・表示名・ハッシュタグ・投稿から判定）と、女の子/ネカマとしての発信シグナルの両方を満たすアカウントだけを集計しています。男性アカウント、企業・店舗・イベント・情報発信アカウント、未成年明記、業者・スパム、地域不明のアカウントは「候補・除外」タブの除外リストに理由付きで記録されます。' : '') +
    '</p><div>' + (bd || '<span class="muted">地域データなし</span>') + '</div></div>' +
    '<div class="grid2">' + (cards || '<div class="card muted">対象アカウントがありません</div>') + '</div><div class="card"><h2>地域別アカウント一覧</h2>' + table("region-acc", cols, D.accounts, {sort:6, filters:[{key:"region", label:"地域"},{key:"genre", label:"ジャンル"}]}) + '</div>';
}

function renderLinks(){
  const cols = [
    {label:"アカウントA", key:"account_a", render:p => uLink(p.account_a) + ' <span class="muted small">F' + fmt(p.followers_a) + '</span>'},
    {label:"アカウントB", key:"account_b", render:p => uLink(p.account_b) + ' <span class="muted small">F' + fmt(p.followers_b) + '</span>'},
    {label:"疑いスコア", key:"score", num:true, render:p => '<b>' + p.score + '</b> <span class="chip au-' + p.level + '">' + p.level + '</span>'},
    {label:"根拠", key:"reasons", render:p => chips(p.reasons)}];
  const cl = D.clusters.map((g,i) => '<li><span class="rank">' + (i+1) + '</span>' + g.map(uLink).join(" ・ ") + '</li>').join("");
  return '<div class="card"><h2>同一運営の疑いがあるペア</h2><p class="small muted">アフィ/短縮URL・同一リンク指紋、28文字以上の長文投稿の一致/酷似（定型短文除外）、プロフィール文テンプレート一致、5分以内の同トピック同時投稿（2回以上または他シグナル併用）から算出（スコア35以上で表示）。あくまで「疑い」であり断定ではありません。</p>' +
  table("pairs", cols, D.pairs, {sort:2}) + '</div>' +
  '<div class="card"><h2>つながりのグループ</h2><ul class="plist">' + (cl || '<li class="muted">グループは検出されていません</li>') + '</ul></div>';
}

function renderCands(){
  const ccols = [{label:"候補", key:"username", render:c => uLink(c.username)},{label:"状態", key:"status", render:c => '<span class="chip">' + esc({new:"未巡回", promoted:"追跡中", excluded:"除外", underage:"未成年除外"}[c.status] || c.status) + '</span>'},
    {label:"見つかった検索語", key:"found_by"},{label:"出現回数", key:"hits", num:true},{label:"フォロワー", key:"followers", num:true},
    {label:"サンプル投稿", key:"sample_text", cls:"txt small", render:c => c.sample_url ? pLink(c.sample_url, c.sample_text || "投稿") : esc(c.sample_text)},
    {label:"理由", key:"reason", cls:"small"},{label:"最終検出", key:"last_seen", render:c => esc((c.last_seen||"").replace("T"," ").slice(0,16))}];
  const ecols = [{label:"アカウント", key:"username", render:e => uLink(e.username)},{label:"種別", key:"kind", render:e => '<span class="chip">' + esc({manual:"手動", underage:"未成年", spam:"業者/スパム", config:"設定ファイル", import:"インポート", offtarget:"対象外"}[e.kind] || e.kind) + '</span>'},
    {label:"理由", key:"reason"},{label:"登録日時", key:"created_at", render:e => esc((e.created_at||"").replace("T"," ").slice(0,16))}];
  const ucols = [{label:"アカウント", key:"username", render:e => uLink(e.username)},{label:"状態", key:"status"},{label:"エラー", key:"last_error"}];
  return '<div class="card"><h2>新規候補（検索で見つかったアカウント）</h2><p class="small muted">追跡に追加するには <code>python3 run.py --add @ユーザー名</code>、除外するには <code>python3 run.py --exclude @ユーザー名</code> を実行してください。</p>' +
  table("cands", ccols, D.candidates, {sort:3, filters:[{key:"status", label:"状態"},{key:"found_by", label:"検索語"}]}) + '</div>' +
  '<div class="card"><h2>除外リスト</h2>' + table("excl", ecols, D.exclusions, {filters:[{key:"kind", label:"種別"}]}) + '</div>' +
  '<div class="card"><h2>取得できなかった・エラーのあったアカウント</h2>' + table("unav", ucols, D.unavailable, {}) + '</div>';
}

function renderGuide(){
  return '<div class="card"><h2>見方・指標の説明</h2>' +
  '<h3 class="sec">データについて</h3><ul>' +
  '<li>threads.com の公開検索ページ・公開プロフィールページを Playwright 実ブラウザ巡回（スクロール取得）または HTTP 公開HTML取得で収集しています（ログイン・非公開API不要）。</li>' +
  '<li>プロフィールページで取得できるのは直近の投稿（最大15件前後）です。公開検索は1キーワードあたり十数〜数十件程度です。</li>' +
  '<li>他人の投稿の閲覧数は公開されていないため、いいね・返信・リポスト・引用で評価しています。</li></ul>' +
  '<h3 class="sec">指標</h3><ul>' +
  '<li><b>いいね÷フォロワー</b>: フォロワー数に対してどれだけ反応を集めたか。1倍を超えるとフォロワー外にも届いている目安です。</li>' +
  '<li><b>伸び/時</b>: 2回以上観測した投稿は「前回→今回のいいね増加 ÷ 経過時間」の実測値。1回だけの投稿は「いいね ÷ 投稿からの経過時間」の推定値です。</li>' +
  '<li><b>3日・7日成長</b>: 3日（7日）前以前の最新スナップショットと最新フォロワー数の差。履歴が足りない場合は「履歴不足」と表示します。</li>' +
  '<li><b>タグスコア</b>: 少フォロワー押し上げ・投稿量・伸び・競合の少なさをパーセンタイル順位で加重合成した 0〜100。</li>' +
  '<li><b>ライフサイクル</b>: 新興（投稿が少ないが最近出現）/ 上昇中（直近3日が前3日より20%以上増）/ ピーク（一定量あり横ばい）/ 下降（20%以上減）。</li>' +
  '<li><b>自動化疑い</b>: 固定分投稿・等間隔投稿・定型文連投・同一トピック連投・短時間連投/高頻度・低反応の量産・同時刻同トピック投稿の7シグナル合計（0〜100）。</li>' +
  '<li><b>同一運営疑い</b>: アフィ/短縮URL・同一リンク、28文字以上の長文類似/一致（定型短文を除外）、プロフィール文テンプレート一致、複数回の同時刻同トピック投稿から算出（35点以上）。断定ではなく確認のきっかけとして使ってください。</li></ul>' +
  '<h3 class="sec">除外ルール</h3><ul>' +
  '<li>プロフィールや投稿に「未成年」「中学生」「高校生」「JK/JC/SJK/LJK/FJK」「女子校」などを明記したアカウントは自動で除外し、投稿も保存しません。</li>' +
  '<li>DM誘導（「DMして」「DMください」など）は除外せずタグ付けして表示します。</li>' +
  '<li>手動の除外・復元: <code>python3 run.py --exclude @user</code> / <code>python3 run.py --restore @user</code></li></ul>' +
  '<h3 class="sec">誘導手法（10分類）</h3><p>LINE誘導 / リンク集 / ASP・アフィ / DM誘導 / Instagram誘導 / Discord誘導 / note・有料コンテンツ / X誘導 / 外部予約・LP / 広告/PR</p>' +
  '</div>';
}

function render(){
  document.getElementById('tabs').innerHTML = TABS.map(([k,l]) => '<button data-tab="' + k + '" class="' + (S.tab===k?'on':'') + '">' + l + '</button>').join("");
  document.getElementById('meta').textContent = '更新 ' + String(D.summary.generated_at||"").replace("T"," ").slice(0,16) + ' JST ・ ' + D.summary.accounts + '垢 / ' + D.summary.posts + '投稿 ・ Snap ' + (D.summary.total_snapshots || D.summary.post_snapshots || 0) + ' ・ Engine: ' + (D.summary.active_engine || '-');
  const fn = {summary:renderSummary, tags:renderTags, posts:renderPosts, accounts:renderAccounts, regions:renderRegions, links:renderLinks, cands:renderCands, guide:renderGuide}[S.tab] || renderSummary;
  document.getElementById('main').innerHTML = '<section class="tab on">' + fn() + '</section>';
  Object.keys(TABLES).forEach(id => { if (document.getElementById(id+'-body')) drawTable(id); });
}
const h = location.hash.replace('#','');
if (TABS.some(t => t[0] === h)) S.tab = h;
render();
</script>
</body>
</html>
"""


def render_html(cfg: dict, a: dict) -> Path:
    out = _outdir(cfg)
    data = json.dumps(a, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = HTML.replace("__DATA__", data)
    p = out / "index.html"
    p.write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return p


def render(cfg: dict, a: dict, log=print) -> dict:
    sizes = export_csv(cfg, a)
    p = render_html(cfg, a)
    sizes["index.html"] = p.stat().st_size
    log("  出力: " + ", ".join(f"{k} ({v:,} bytes)" for k, v in sizes.items()))
    return sizes


if __name__ == "__main__":
    from common import load_config
    cfg = load_config()
    out = _outdir(cfg)
    render(cfg, json.loads((out / "analytics.json").read_text(encoding="utf-8")))
