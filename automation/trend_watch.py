#!/usr/bin/env python3
"""Trend watch (Milan, 2026-12-01; was engage_search.py).

Once a day: one X recent-search call (10 viral posts in our niche, ~$0.05). Posts nothing.
  * engage/candidates.json + engage/history/ + reports/ENGAGE-REPORT.md  (learning data)
  * trends/today.json: today's viral topics, each with matching maps from our library.
    The map poster (post_to_x.py) gives up to 2 of the 8 daily map slots to these
    ("viral matching"). A topic that was already boosted in the last TOPIC_REST_DAYS days is
    left out, so a story that stays viral for days does not get the same content again.
  * state/trend_log.csv: which topic/map actually went out as a trend post (read back from
    content_database last_posted), used for that rest rule.
"""
import datetime, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engage_insights
import csv
import trend_match
from requests_oauthlib import OAuth1Session

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Viral, not spam: the old keyword query returned hashtag-spam posts with 0-2 likes. Ask for
# verified authors with images and drop the usual spam hashtags. If trends/watch_accounts.txt
# lists big map/history accounts (one handle per line), watch those instead -- best signal.
QUERY = ("(map OR maps) (history OR historical OR empire OR borders OR century OR kingdom OR war) "
         "has:images is:verified lang:en -is:retweet -is:reply -is:quote -from:forummapping "
         "-#mapper -#mapping -#fyp -#memes -#dankmemes")
QUERY_FALLBACK = ("(map OR maps) (history OR empire OR borders) has:images lang:en "
                  "-is:retweet -is:reply -is:quote -from:forummapping -#mapper -#fyp")
WATCH = os.path.join(REPO, "trends", "watch_accounts.txt")


def build_query():
    if os.path.exists(WATCH):
        handles = [l.strip().lstrip("@") for l in open(WATCH, encoding="utf-8")
                   if l.strip() and not l.startswith("#")]
        if handles:
            q = "(" + " OR ".join(f"from:{h}" for h in handles) + ") has:images -is:retweet -is:reply -is:quote"
            if len(q) <= 500:
                return q
            print("watch list too long for one query (512 chars) -- using the first accounts that fit")
            while handles and len(q) > 500:
                handles.pop()
                q = "(" + " OR ".join(f"from:{h}" for h in handles) + ") has:images -is:retweet -is:reply -is:quote"
            return q
    return QUERY
MAX_RESULTS = 10          # API minimum; also the cost driver ($0.005 each)


def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"])


TRENDS = os.path.join(REPO, "trends", "today.json")
TREND_LOG = os.path.join(REPO, "state", "trend_log.csv")
DB = os.path.join(REPO, "content_database.csv")
TOPIC_REST_DAYS = 3        # a topic boosted on day 1 can't be boosted again on days 2-3
MAP_REST_DAYS = 30         # trend lane never re-uses a map posted in the last 30 days
MAX_TOPICS = 4


def record_yesterdays_trend_posts(db):
    """Which of the previous trend picks actually went out? (poster stamped last_posted)"""
    if not os.path.exists(TRENDS):
        return
    prev = json.load(open(TRENDS, encoding="utf-8"))
    logged = set()
    if os.path.exists(TREND_LOG):
        with open(TREND_LOG, newline="", encoding="utf-8") as f:
            logged = {(r["date"], r["map_id"]) for r in csv.DictReader(f)}
    new = not os.path.exists(TREND_LOG)
    with open(TREND_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "topic", "map_id", "tweet_id"])
        for t in prev.get("topics", []):
            for mid in t["maps"]:
                r = db.get(mid)
                if r and (r.get("last_posted") or "")[:10] >= prev["date"] and (prev["date"], mid) not in logged:
                    w.writerow([prev["date"], t["topic"], mid, t["tweet_id"]])


def build_trends(items, db):
    today = datetime.date.today()
    rested = set()
    if os.path.exists(TREND_LOG):
        with open(TREND_LOG, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["date"] >= (today - datetime.timedelta(days=TOPIC_REST_DAYS)).isoformat():
                    rested.add(r["topic"])
    cutoff = (today - datetime.timedelta(days=MAP_REST_DAYS)).isoformat()
    rows = [r for r in db.values() if (r.get("last_posted") or "")[:10] < cutoff]
    topics, used_maps, seen = [], set(), set()
    for it in items:                                    # already sorted by engagement
        if trend_match.BLOCK.search(it["text"]):
            continue
        maps = [m for m in trend_match.best_maps(it["text"], rows, 3) if m["map_id"] not in used_maps]
        if not maps:
            continue
        key = trend_match.topic_key(it["text"], maps[0])
        if key in rested or key in seen:
            print(f"trends: topic '{key}' skipped (boosted in the last {TOPIC_REST_DAYS} days or duplicate)")
            continue
        seen.add(key)
        used_maps.update(m["map_id"] for m in maps)
        topics.append({"topic": key, "tweet_id": it["tweet_id"], "likes": it["likes"],
                       "text": it["text"][:160], "maps": [m["map_id"] for m in maps]})
        if len(topics) >= MAX_TOPICS:
            break
    os.makedirs(os.path.dirname(TRENDS), exist_ok=True)
    json.dump({"date": today.isoformat(), "topics": topics}, open(TRENDS, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"trends: {len(topics)} topic(s) with matching maps -> trends/today.json: "
          + ", ".join(f"{t['topic']}->{t['maps'][0]}" for t in topics))


# BUDGET (Milan, 2026-12-01): the whole engage/insights addition must stay within $3/month.
# Mentions get priority (community-facing), then own-post tracking; trend searches use what is
# left. Each run projects this month's mentions + tracking spend from the pace so far
# (state/insights_spend.csv) and only searches if the remaining budget allows, spread evenly
# over the month. A skipped day costs $0 and the map poster simply has no trend slots that day.
MONTHLY_BUDGET_USD = 3.00
SEARCH_USD = 0.05             # 10 posts x $0.005
SPEND = os.path.join(REPO, "state", "insights_spend.csv")


def search_allowed_today():
    import calendar
    today = datetime.date.today()
    month = today.isoformat()[:7]
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    mentions, tracking, searches = 0.0, 0.0, 0
    if os.path.exists(SPEND):
        with open(SPEND, newline="") as f:
            for r in csv.DictReader(f):
                if not r["date"].startswith(month):
                    continue
                if r["what"].startswith("trend search"):
                    searches += 1
                elif r["what"].startswith("mentions"):
                    mentions += float(r["usd"])
                else:
                    tracking += float(r["usd"])
    day = today.day
    pace = lambda x: x / max(day - 1, 1) * days_in_month
    # projections, never above each job's own hard cap (mentions $2.30, tracking $0.55)
    if day > 1:
        projected_others = min(pace(mentions), 2.30) + min(pace(tracking), 0.55)
    else:                          # no history yet this month: assume the caps
        projected_others = 2.30 + 0.45
    budget_left = MONTHLY_BUDGET_USD - projected_others
    allowed_month = max(0, int(budget_left / SEARCH_USD))
    allowed_by_today = allowed_month * day / days_in_month
    ok = searches < allowed_by_today
    print(f"budget: others projected ${projected_others:.2f}/mo -> room for {allowed_month} searches this month; "
          f"{searches} done, {allowed_by_today:.1f} allowed by today -> {'SEARCH' if ok else 'skip today'}")
    return ok


def log_search(n_results):
    new = not os.path.exists(SPEND)
    with open(SPEND, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "what", "reads", "usd"])
        w.writerow([datetime.date.today().isoformat(), "trend search", n_results, f"{0.005 * n_results:.4f}"])


def main():
    if "--force" not in sys.argv and not search_allowed_today():
        return
    session = oauth()
    query = build_query()
    params = {"query": query, "max_results": MAX_RESULTS, "sort_order": "relevancy",
              "tweet.fields": "created_at,public_metrics,lang,author_id,attachments,entities"}
    r = session.get("https://api.x.com/2/tweets/search/recent", params=params)
    if r.status_code == 400:                      # an operator our plan doesn't support: retry plain
        print(f"query rejected ({r.text[:150]}) -- retrying with the fallback query")
        query = params["query"] = QUERY_FALLBACK
        r = session.get("https://api.x.com/2/tweets/search/recent", params=params)
    if not r.ok:
        sys.exit(f"search failed {r.status_code}: {r.text[:300]}")
    data = r.json().get("data", [])
    log_search(len(data))
    items = []
    for t in data:
        m = t.get("public_metrics", {})
        items.append({"tweet_id": t["id"], "url": f"https://x.com/i/status/{t['id']}",
                      "created_at": t["created_at"], "text": t["text"],
                      "likes": m.get("like_count", 0), "reposts": m.get("retweet_count", 0),
                      "replies": m.get("reply_count", 0), "impressions": m.get("impression_count", 0)})
    items.sort(key=lambda x: (x["likes"] + 2 * x["reposts"]), reverse=True)
    out = {"fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "query": query, "approx_cost_usd": round(0.005 * len(items), 3), "items": items}
    os.makedirs(os.path.join(REPO, "engage"), exist_ok=True)
    with open(os.path.join(REPO, "engage", "candidates.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print(f"{len(items)} candidates -> engage/candidates.json (approx ${out['approx_cost_usd']})")
    try:
        db = {r["map_id"]: r for r in csv.DictReader(open(DB, newline="", encoding="utf-8"))}
        record_yesterdays_trend_posts(db)
        build_trends(items, db)
    except Exception as e:
        print(f"trend step failed (search unaffected): {e}")
    # learning loop: never let it break the search itself
    for step in (lambda: engage_insights.archive(data, out["fetched_at"]),
                 lambda: engage_insights.measure_replies(session),
                 lambda: engage_insights.report()):
        try:
            step()
        except Exception as e:
            print(f"insights step failed (search unaffected): {e}")


if __name__ == "__main__":
    main()
