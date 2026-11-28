#!/usr/bin/env python3
"""Daily candidate search for the engagement reply (Milan, 2026-11-28).

One X recent-search call, 10 results, sorted by relevancy, NO expansions (user objects cost
$0.01 each; plain posts cost $0.005 each) -> about $0.05 a day. Writes engage/candidates.json
for the Claude picker task. Posts nothing.
"""
import datetime, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engage_insights
from requests_oauthlib import OAuth1Session

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUERY = ("(map OR maps OR history OR geography OR borders OR empire OR empires OR cartography) "
         "lang:en -is:retweet -is:reply -is:quote -from:forummapping")
MAX_RESULTS = 10          # API minimum; also the cost driver ($0.005 each)


def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"])


def main():
    session = oauth()
    r = session.get("https://api.x.com/2/tweets/search/recent", params={
        "query": QUERY, "max_results": MAX_RESULTS, "sort_order": "relevancy",
        "tweet.fields": "created_at,public_metrics,lang,author_id,attachments,entities"})
    if not r.ok:
        sys.exit(f"search failed {r.status_code}: {r.text[:300]}")
    data = r.json().get("data", [])
    items = []
    for t in data:
        m = t.get("public_metrics", {})
        items.append({"tweet_id": t["id"], "url": f"https://x.com/i/status/{t['id']}",
                      "created_at": t["created_at"], "text": t["text"],
                      "likes": m.get("like_count", 0), "reposts": m.get("retweet_count", 0),
                      "replies": m.get("reply_count", 0), "impressions": m.get("impression_count", 0)})
    items.sort(key=lambda x: (x["likes"] + 2 * x["reposts"]), reverse=True)
    out = {"fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "query": QUERY, "approx_cost_usd": round(0.005 * len(items), 3), "items": items}
    os.makedirs(os.path.join(REPO, "engage"), exist_ok=True)
    with open(os.path.join(REPO, "engage", "candidates.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print(f"{len(items)} candidates -> engage/candidates.json (approx ${out['approx_cost_usd']})")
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
