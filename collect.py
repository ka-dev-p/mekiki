#!/usr/bin/env python3
"""目利き(Mekiki) collector — v1

HN(Algolia) と Reddit から候補を収集し、seen.json で重複排除して
「新規候補だけ」を JSON 出力する。スコアリングは Claude Code 側で行う。

特徴:
- 標準ライブラリのみ（pip install 不要）。Mac の python3 でそのまま動く。
- --dry-run でネットワークなしの動作確認ができる。
- --backfill で初回だけ過去を深く遡る。

使い方:
  python3 collect.py                 # 通常の日次収集
  python3 collect.py --backfill      # 初回: 過去を深めに遡る
  python3 collect.py --dry-run       # モックで動作確認（ネット不要）
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except ImportError:
    pass

# ====== 設定（ここだけ触ればOK）======
CONFIG = {
    "hn_min_points": 50,           # この点数を超えた Show HN を対象
    "hn_lookback_days": 2,         # 通常時の遡り日数
    "subreddits": ["SideProject", "microsaas", "SaaS", "Entrepreneur"],
    "reddit_top_period": "week",   # hour/day/week/month/year/all
    "reddit_limit": 40,
    "user_agent": "mekiki/1.0 (personal opportunity scanner)",
    "max_candidates_out": 200,     # スコアリングに渡す上限（ノルマではなく安全弁）
    "seen_retention_days": 90,     # seen.json のローテーション
    # App Store（無料・トークン不要）: 売上上位を国比較して地理アービトラージを抽出
    "appstore_primary": "us",      # 「稼いでる」基準の国
    "appstore_exclude": "jp",      # ここに居ない=日本に穴がある
    "appstore_limit": 100,
    # Product Hunt（要トークン）: 環境変数 PH_TOKEN を設定したときだけ動く
    "producthunt_first": 30,
}

DATA_DIR = os.path.expanduser("~/mekiki")
SEEN_PATH = os.path.join(DATA_DIR, "seen.json")
OUT_DIR = os.path.join(DATA_DIR, "out")


# ====== HTTP ======
def http_get_json(url, headers=None, retries=2):
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise last_err


# ====== 収集: Hacker News (Algolia) ======
def collect_hn(cfg):
    since = int(time.time()) - cfg["hn_lookback_days"] * 86400
    url = ("https://hn.algolia.com/api/v1/search_by_date?tags=show_hn"
           f"&numericFilters=points%3E{cfg['hn_min_points']}"
           f"&hitsPerPage=50")
    data = http_get_json(url, headers={"User-Agent": cfg["user_agent"]})
    out = []
    for h in data.get("hits", []):
        oid = str(h.get("objectID"))
        out.append({
            "source": "hn",
            "id": oid,
            "title": h.get("title") or "",
            "url": h.get("url") or f"https://news.ycombinator.com/item?id={oid}",
            "permalink": f"https://news.ycombinator.com/item?id={oid}",
            "points": h.get("points"),
            "num_comments": h.get("num_comments"),
            "created_at": h.get("created_at"),
            "text": (h.get("story_text") or "")[:1500],
        })
    return out


# ====== 収集: Reddit (RSS — JSON API は未認証ブロック) ======
def _parse_reddit_rss(xml_text, sub):
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_text)  # noqa: S314 — input is from reddit.com RSS only
    out = []
    for entry in root.findall("atom:entry", ns):
        link = entry.find("atom:link", ns)
        href = link.get("href", "") if link is not None else ""
        post_id = href.rstrip("/").rsplit("/", 1)[-1] if href else ""
        title = (entry.findtext("atom:title", "", ns) or "").strip()
        content = (entry.findtext("atom:content", "", ns) or "").strip()
        content_text = re.sub(r"<[^>]+>", " ", content)[:1500]
        updated = entry.findtext("atom:updated", "", ns) or ""
        out.append({
            "source": "reddit",
            "id": post_id,
            "subreddit": sub,
            "title": title,
            "text": content_text,
            "url": href,
            "permalink": href,
            "ups": None,
            "num_comments": None,
            "created_at": updated,
        })
    return out


def collect_reddit(cfg):
    out = []
    for sub in cfg["subreddits"]:
        url = f"https://www.reddit.com/r/{sub}/top.rss?" + urllib.parse.urlencode({
            "t": cfg["reddit_top_period"],
            "limit": cfg["reddit_limit"],
        })
        try:
            req = urllib.request.Request(url, headers={"User-Agent": cfg["user_agent"]})
            with urllib.request.urlopen(req, timeout=20) as r:
                xml_text = r.read().decode("utf-8")
            out += _parse_reddit_rss(xml_text, sub)
        except Exception as e:
            print(f"[warn] reddit r/{sub}: {e}", file=sys.stderr)
            continue
        time.sleep(1)
    return out


# ====== 収集: App Store（旧itunes RSS・無料）======
def _grossing_ids(country, limit, ua):
    url = f"https://itunes.apple.com/{country}/rss/topgrossingapplications/limit={limit}/json"
    data = http_get_json(url, headers={"User-Agent": ua})
    entries = data.get("feed", {}).get("entry", [])
    if isinstance(entries, dict):
        entries = [entries]
    out = {}
    for e in entries:
        try:
            app_id = e["id"]["attributes"]["im:id"]
        except (KeyError, TypeError):
            continue
        out[app_id] = {
            "name": e.get("im:name", {}).get("label", ""),
            "url": e.get("id", {}).get("label", ""),
            "category": e.get("category", {}).get("attributes", {}).get("label", ""),
        }
    return out


def collect_appstore(cfg):
    ua = cfg["user_agent"]
    primary = _grossing_ids(cfg["appstore_primary"], cfg["appstore_limit"], ua)
    exclude = _grossing_ids(cfg["appstore_exclude"], cfg["appstore_limit"], ua)
    out = []
    for app_id, info in primary.items():
        if app_id in exclude:
            continue  # 日本でも稼いでる → アービトラージにならない
        out.append({
            "source": "appstore",
            "id": app_id,
            "title": info["name"],
            "text": f"{cfg['appstore_primary'].upper()} 売上上位（{info['category']}）だが {cfg['appstore_exclude'].upper()} の売上上位に不在",
            "url": info["url"],
            "permalink": info["url"],
            "category": info["category"],
            "signal": "grossing_gap",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    return out


# ====== 収集: Product Hunt（要 PH_TOKEN）======
def collect_producthunt(cfg):
    token = os.environ.get("PH_TOKEN")
    if not token:
        print("[info] PH_TOKEN 未設定のため Product Hunt はスキップ", file=sys.stderr)
        return []
    query = ("query{posts(order:VOTES,first:%d){edges{node{"
             "id name tagline url votesCount topics{edges{node{name}}}}}}}"
             % cfg["producthunt_first"])
    body = json.dumps({"query": query}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.producthunt.com/v2/api/graphql",
        data=body, method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json",
                 "User-Agent": cfg["user_agent"]},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"[warn] Product Hunt failed: {e}", file=sys.stderr)
        return []
    out = []
    for edge in data.get("data", {}).get("posts", {}).get("edges", []):
        n = edge.get("node", {})
        topics = [t.get("node", {}).get("name", "") for t in n.get("topics", {}).get("edges", [])]
        out.append({
            "source": "producthunt",
            "id": n.get("id"),
            "title": n.get("name", ""),
            "text": (n.get("tagline") or "") + " | topics: " + ", ".join(topics),
            "url": n.get("url", ""),
            "permalink": n.get("url", ""),
            "votes": n.get("votesCount"),
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    return out


# ====== 重複排除（seen.json）======
def ckey(c):
    return f"{c['source']}:{c['id']}"


def load_seen():
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_seen(seen):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False, indent=2)


def rotate_seen(seen, retention_days):
    cutoff = datetime.now() - timedelta(days=retention_days)
    kept = {}
    for k, v in seen.items():
        try:
            if datetime.strptime(v, "%Y-%m-%d") >= cutoff:
                kept[k] = v
        except (ValueError, TypeError):
            kept[k] = v  # 日付が壊れてても残す
    return kept


def filter_new(cands, seen):
    out, batch_seen = [], set()
    for c in cands:
        k = ckey(c)
        if k in seen or k in batch_seen:
            continue
        batch_seen.add(k)
        out.append(c)
    return out


# ====== モック（--dry-run 用）======
MOCK = [
    {"source": "hn", "id": "demo1", "title": "Show HN: I built a CLI that does X, $6k MRR",
     "url": "https://example.com", "permalink": "https://news.ycombinator.com/item?id=demo1",
     "points": 320, "num_comments": 88, "created_at": "2026-06-16T09:00:00Z",
     "text": "Solo dev, launched 4 months ago, now $6k MRR. No Japanese equivalent."},
    {"source": "reddit", "id": "demo2", "subreddit": "microsaas",
     "title": "Is there an app that reminds me to water plants by species?",
     "text": "I keep killing my plants. Would pay for something simple.",
     "url": "https://reddit.com/demo2", "permalink": "https://reddit.com/r/microsaas/demo2",
     "ups": 540, "num_comments": 130, "created_at": "2026-06-15T12:00:00Z"},
    {"source": "appstore", "id": "111222", "title": "SomeUSGrossingApp",
     "text": "US 売上上位（Health & Fitness）だが JP の売上上位に不在",
     "url": "https://apps.apple.com/us/app/id111222", "permalink": "https://apps.apple.com/us/app/id111222",
     "category": "Health & Fitness", "signal": "grossing_gap", "created_at": "2026-06-16T00:00:00Z"},
    {"source": "producthunt", "id": "ph_demo", "title": "DemoPHProduct",
     "text": "AI receipt scanner for freelancers | topics: Fintech, Productivity",
     "url": "https://www.producthunt.com/posts/demo", "permalink": "https://www.producthunt.com/posts/demo",
     "votes": 410, "created_at": "2026-06-16T00:00:00Z"},
]


# ====== メイン ======
def main():
    ap = argparse.ArgumentParser(description="Mekiki collector v1")
    ap.add_argument("--dry-run", action="store_true", help="ネット無し・モックで動作確認")
    ap.add_argument("--backfill", action="store_true", help="初回: 過去を深めに遡る")
    ap.add_argument("--no-update-seen", action="store_true", help="seen.json を更新しない")
    args = ap.parse_args()

    cfg = dict(CONFIG)
    if args.backfill:
        cfg["hn_lookback_days"] = 60
        cfg["reddit_top_period"] = "month"
        cfg["reddit_limit"] = 80

    os.makedirs(OUT_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")

    if args.dry_run:
        raw = list(MOCK)
    else:
        raw = []
        try:
            raw += collect_hn(cfg)
        except Exception as e:
            print(f"[warn] HN collect failed: {e}", file=sys.stderr)
        raw += collect_reddit(cfg)
        try:
            raw += collect_appstore(cfg)
        except Exception as e:
            print(f"[warn] App Store collect failed: {e}", file=sys.stderr)
        raw += collect_producthunt(cfg)

    seen = load_seen()
    new = filter_new(raw, seen)[: cfg["max_candidates_out"]]

    out_path = os.path.join(OUT_DIR, f"candidates-{today}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "date": today,
            "scanned": len(raw),
            "new": len(new),
            "by_source": {s: sum(1 for c in raw if c["source"] == s)
                          for s in ("hn", "reddit", "appstore", "producthunt")},
            "candidates": new,
        }, f, ensure_ascii=False, indent=2)

    if not args.no_update_seen and not args.dry_run:
        for c in new:
            seen[ckey(c)] = today
        seen = rotate_seen(seen, cfg["seen_retention_days"])
        save_seen(seen)

    print(f"scanned={len(raw)} new={len(new)} -> {out_path}")


if __name__ == "__main__":
    main()
