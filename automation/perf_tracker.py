#!/usr/bin/env python3
"""Daily self-measurement (Milan, 2026-11-29): follower count + how each of our own posts did.

Runs inside the daily engage-search workflow, right after the search.
  1. GET /2/users/me (public_metrics)                -> state/followers.csv      (1 owned read)
  2. GET /2/users/:id/tweets, posts created 48-72h ago, replies/reposts excluded
     (= map posts, facts, thread openers, newsletter thread openers)
                                                      -> state/post_perf.csv      (~14 owned reads)
  3. python3 automation/perf_tracker.py report        -> reports/PERFORMANCE-REPORT.md

Each post is classified (map / fact / thread / newsletter-thread) by matching its text to
content_database.csv, facts.csv and the sent thread files, so results carry map_id, category
and era. Replaces the manual "Analytics pull" for day-to-day learning.

COST (owned reads, $0.001 each -- matches the Nov analytics pull: ~$1 for 987 posts):
~15 reads/day = ~$0.45/month. Hard guard: MONTHLY_CAP_USD, tracked in state/insights_spend.csv;
when the month's estimate reaches it, measuring pauses until next month.
"""
import csv, datetime, glob, json, os, re, statistics, sys
from collections import defaultdict
from requests_oauthlib import OAuth1Session

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ST = os.path.join(REPO, "state")
FOLLOWERS = os.path.join(ST, "followers.csv")
PERF = os.path.join(ST, "post_perf.csv")
SPEND = os.path.join(ST, "insights_spend.csv")
REPORT = os.path.join(REPO, "reports", "PERFORMANCE-REPORT.md")
OWNED_READ_USD = 0.001
MONTHLY_CAP_USD = 0.55          # keeps engage + insights under Milan's $3/month addition
PERF_FIELDS = ["post_id", "created_at", "hour_brussels", "weekday", "type", "ref_id", "category", "era", "source",
               "has_media", "impressions", "likes", "reposts", "replies", "quotes", "bookmarks",
               "age_hours", "measured"]


def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"])


def _norm(t):
    t = re.sub(r"https?://\S+", "", t or "")
    t = t.replace("…", "")
    return re.sub(r"\W+", " ", t).strip().lower()[:60]


def _spent_this_month():
    month = datetime.date.today().isoformat()[:7]
    if not os.path.exists(SPEND):
        return 0.0
    with open(SPEND, newline="") as f:
        return sum(float(r["usd"]) for r in csv.DictReader(f) if r["date"].startswith(month))


def _log_spend(reads, what):
    new = not os.path.exists(SPEND)
    with open(SPEND, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "what", "reads", "usd"])
        w.writerow([datetime.date.today().isoformat(), what, reads, f"{reads * OWNED_READ_USD:.4f}"])


def _lookup():
    """normalized text prefix -> (type, ref_id, category, era)"""
    L = {}
    with open(os.path.join(REPO, "content_database.csv"), newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["caption"]:
                L[_norm(r["caption"])] = ("map", r["map_id"], r["category"], r["era"],
                                          "new Claude Map" if "src:claude-maps" in (r.get("notes") or "") else "original library")
    with open(os.path.join(REPO, "facts.csv"), newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            L[_norm(r["text"])] = ("fact", r["fact_id"], "", "", "")
    for kind, folder in (("thread", "threads"), ("newsletter-thread", "newsletter_threads")):
        for p in glob.glob(os.path.join(REPO, folder, "*", "*.json")):
            try:
                t = json.load(open(p, encoding="utf-8"))
                L[_norm(t["posts"][0]["text"])] = (kind, t.get("id", os.path.basename(p)), "", "", "")
            except Exception:
                pass
    return L


def collect():
    if _spent_this_month() >= MONTHLY_CAP_USD:
        print(f"perf: monthly cap ${MONTHLY_CAP_USD} reached -- skipping until next month"); return
    s = oauth()
    me = s.get("https://api.x.com/2/users/me", params={"user.fields": "public_metrics"})
    if not me.ok:
        print(f"perf: users/me failed {me.status_code}"); return
    _log_spend(1, "users/me")
    u = me.json()["data"]; pm = u.get("public_metrics", {})
    new = not os.path.exists(FOLLOWERS)
    with open(FOLLOWERS, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "followers", "following", "posts", "listed"])
        w.writerow([datetime.date.today().isoformat(), pm.get("followers_count"), pm.get("following_count"),
                    pm.get("tweet_count"), pm.get("listed_count")])
    print(f"perf: followers {pm.get('followers_count')}")

    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    start, end = now - datetime.timedelta(hours=72), now - datetime.timedelta(hours=48)
    r = s.get(f"https://api.x.com/2/users/{u['id']}/tweets", params={
        "start_time": start.isoformat().replace("+00:00", "Z"), "end_time": end.isoformat().replace("+00:00", "Z"),
        "exclude": "replies,retweets", "max_results": 40,
        "tweet.fields": "created_at,public_metrics,attachments"})
    if not r.ok:
        print(f"perf: timeline failed {r.status_code}: {r.text[:200]}"); return
    data = r.json().get("data", [])
    _log_spend(len(data), "own posts 48-72h")
    done = set()
    if os.path.exists(PERF):
        with open(PERF, newline="") as f:
            done = {x["post_id"] for x in csv.DictReader(f)}
    L = _lookup()
    new = not os.path.exists(PERF)
    with open(PERF, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=PERF_FIELDS, lineterminator="\n")
        if new:
            w.writeheader()
        for t in data:
            if t["id"] in done:
                continue
            m = t.get("public_metrics", {})
            created = datetime.datetime.fromisoformat(t["created_at"].replace("Z", "+00:00"))
            kind, ref, cat, era, src = L.get(_norm(t["text"]), ("other", "", "", "", ""))
            w.writerow({"post_id": t["id"], "created_at": t["created_at"],
                        "hour_brussels": (created.hour + 1) % 24, "weekday": created.strftime("%a"),
                        "type": kind, "ref_id": ref, "category": cat, "era": era, "source": src,
                        "has_media": bool((t.get("attachments") or {}).get("media_keys")),
                        "impressions": m.get("impression_count", 0), "likes": m.get("like_count", 0),
                        "reposts": m.get("retweet_count", 0), "replies": m.get("reply_count", 0),
                        "quotes": m.get("quote_count", 0), "bookmarks": m.get("bookmark_count", 0),
                        "age_hours": round((now - created).total_seconds() / 3600), "measured": now.date().isoformat()})
    print(f"perf: measured {len(data)} own posts (~${len(data) * OWNED_READ_USD:.3f}); month so far ${_spent_this_month():.3f}")


def _med(xs):
    return int(statistics.median(xs)) if xs else 0


def report(days=30):
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    rows = []
    if os.path.exists(PERF):
        with open(PERF, newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["created_at"][:10] >= cutoff]
    for r in rows:
        for k in ("impressions", "likes", "reposts", "replies", "bookmarks"):
            r[k] = int(r[k] or 0)
    L = [f"# Performance report: our own posts (last {days} days)",
         f"_Generated {datetime.date.today().isoformat()}. Each post measured once at 48-72h old. "
         f"Baselines from the Nov 7 analysis: historical map ~1,600, Claude data map ~450, fact ~410, thread opener ~890._", ""]

    def table(title, key, min_n=1):
        g = defaultdict(list)
        for r in rows:
            g[key(r) or "?"].append(r)
        out = [f"## {title}", "", "| Group | Posts | Median impressions | Median likes | Median reposts | Median bookmarks |", "|---|---|---|---|---|---|"]
        for k, rs in sorted(g.items(), key=lambda kv: -_med([x["impressions"] for x in kv[1]])):
            if len(rs) >= min_n:
                out.append(f"| {k} | {len(rs)} | {_med([x['impressions'] for x in rs])} | {_med([x['likes'] for x in rs])} | "
                           f"{_med([x['reposts'] for x in rs])} | {_med([x['bookmarks'] for x in rs])} |")
        return out + [""]

    if not rows:
        L.append("No posts measured yet (first measurements arrive 2-3 days after this feature went live).")
    else:
        L += table("By content type", lambda r: r["type"])
        maps = [r for r in rows if r["type"] == "map"]
        if maps:
            L += table("Maps by category", lambda r: r["category"])
            L += table("Maps by era", lambda r: r["era"])
            L += table("Maps: new Claude Maps vs original library", lambda r: r.get("source"))
        L += table("By posting hour (Brussels)", lambda r: f"{int(r['hour_brussels']):02d}h")
        L += table("By weekday", lambda r: r["weekday"])
        L += ["## Top 10 posts by impressions", ""]
        for r in sorted(rows, key=lambda r: -r["impressions"])[:10]:
            L.append(f"- {r['impressions']} imp, {r['likes']} likes - {r['type']} {r['ref_id']} {r['category']} https://x.com/forummapping/status/{r['post_id']}")
        L += ["", "## Bottom 10 posts by impressions", ""]
        for r in sorted(rows, key=lambda r: r["impressions"])[:10]:
            L.append(f"- {r['impressions']} imp - {r['type']} {r['ref_id']} {r['category']}")
        L.append("")
    # followers
    L += ["## Followers", ""]
    if os.path.exists(FOLLOWERS):
        with open(FOLLOWERS, newline="") as f:
            fr = [x for x in csv.DictReader(f) if x["followers"]]
        if fr:
            L.append(f"Now {fr[-1]['followers']} followers.")
            for d in (7, 30):
                past = [x for x in fr if x["date"] <= (datetime.date.today() - datetime.timedelta(days=d)).isoformat()]
                if past:
                    L.append(f"- {d}-day change: {int(fr[-1]['followers']) - int(past[-1]['followers']):+d}")
            # daily gains next to that day's best post
            byday = defaultdict(list)
            for r in rows:
                byday[r["created_at"][:10]].append(r)
            L += ["", "| Date | Follower change | Best post that day |", "|---|---|---|"]
            for a, b in list(zip(fr, fr[1:]))[-14:]:
                best = max(byday.get(a["date"], []), key=lambda r: r["impressions"], default=None)
                L.append(f"| {a['date']} | {int(b['followers']) - int(a['followers']):+d} | "
                         + (f"{best['type']} {best['ref_id']} {best['category']} ({best['impressions']} imp)" if best else "-") + " |")
    else:
        L.append("No follower data yet.")
    L += ["", "## Signals (automatic; act only where a group has >= 10 posts)", ""]
    types = defaultdict(list)
    for r in rows:
        types[r["type"]].append(r["impressions"])
    for k, v in sorted(types.items(), key=lambda kv: -_med(kv[1])):
        if len(v) >= 10:
            L.append(f"- {k}: median {_med(v)} impressions over {len(v)} posts")
    cats = defaultdict(list)
    for r in rows:
        if r["type"] == "map" and r["category"]:
            cats[r["category"]].append(r["impressions"])
    ranked = [(k, _med(v), len(v)) for k, v in cats.items() if len(v) >= 10]
    if ranked:
        ranked.sort(key=lambda x: -x[1])
        L.append(f"- Best map category: {ranked[0][0]} ({ranked[0][1]} median); weakest: {ranked[-1][0]} ({ranked[-1][1]}). "
                 "Use this for thread topics and which new maps to generate, not to change the fair rotation.")
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    open(REPORT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"perf: report -> reports/PERFORMANCE-REPORT.md ({len(rows)} posts)")


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        report()
    else:
        collect(); report()
