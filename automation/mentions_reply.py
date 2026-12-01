#!/usr/bin/env python3
"""Auto-reply to mentions (Milan, 2026-12-01; replaces the viral-post replies X refuses).

When someone tags @forummapping asking for a map ("@forummapping do you have a map of Poland?"),
reply with the best matching map from our library: the map's title as text + its image.
X's API allows replies to posts that mention us.

Rules: only posts that look like a map request; strict keyword match (trend_match, the map
title must name the place/year asked about) or no reply at all; sensitive topics skipped;
max MAX_REPLIES_PER_DAY replies a day, one per person per day; each mention handled once.
Cost guard: reads (assumed $0.005 each) + replies ($0.015) are logged to state/insights_spend.csv
and stop at MONTHLY_CAP_USD.

  python3 automation/mentions_reply.py            # live
  python3 automation/mentions_reply.py --dry-run  # read + decide, post nothing
"""
import csv, datetime, json, os, re, sys
from requests_oauthlib import OAuth1Session

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jpeg_util, trend_match

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(REPO, "content_database.csv")
STATE = os.path.join(REPO, "state", "mentions_state.json")
LOG = os.path.join(REPO, "state", "mentions_log.csv")
SPEND = os.path.join(REPO, "state", "insights_spend.csv")
MAX_REPLIES_PER_DAY = 5
READ_USD, REPLY_USD = 0.005, 0.015
MONTHLY_CAP_USD = 2.30          # mentions get priority inside the $3 budget; trend searches use the rest
REQUEST = re.compile(r"\bmaps?\b|\b1[0-9]{3}\b|\b20[0-2][0-9]\b", re.I)   # asks for a map, or names a year
ASKING = re.compile(r"\?|\b(do you have|got (a|any)|any (map|chance)|can you|could you|is there|share|show|please|pls|looking for|need a)\b", re.I)


def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"])


def spent_this_month(prefix="mentions"):
    if not os.path.exists(SPEND):
        return 0.0
    m = datetime.date.today().isoformat()[:7]
    with open(SPEND, newline="") as f:
        return sum(float(r["usd"]) for r in csv.DictReader(f) if r["date"].startswith(m) and r["what"].startswith(prefix))


def log_spend(what, n, usd):
    new = not os.path.exists(SPEND)
    with open(SPEND, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "what", "reads", "usd"])
        w.writerow([datetime.date.today().isoformat(), what, n, f"{usd:.4f}"])


def log(mention_id, author_id, map_id, status, detail=""):
    new = not os.path.exists(LOG)
    with open(LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "mention_id", "author_id", "map_id", "status", "detail"])
        w.writerow([datetime.date.today().isoformat(), mention_id, author_id, map_id, status, detail[:200]])


def main():
    dry = "--dry-run" in sys.argv
    if spent_this_month() >= MONTHLY_CAP_USD:
        print(f"mentions: monthly cap ${MONTHLY_CAP_USD} reached -- skipping"); return
    st = json.load(open(STATE)) if os.path.exists(STATE) else {}
    s = oauth()
    if not st.get("user_id"):
        me = s.get("https://api.x.com/2/users/me")
        if not me.ok:
            sys.exit(f"users/me failed {me.status_code}: {me.text[:200]}")
        st["user_id"] = me.json()["data"]["id"]
        log_spend("mentions users/me", 1, 0.001)
    params = {"max_results": 10, "tweet.fields": "author_id,created_at,conversation_id,in_reply_to_user_id"}
    if st.get("since_id"):
        params["since_id"] = st["since_id"]
    else:   # first run: only look at the last 12 hours, never answer old mentions
        params["start_time"] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = s.get(f"https://api.x.com/2/users/{st['user_id']}/mentions", params=params)
    if not r.ok:
        sys.exit(f"mentions read failed {r.status_code}: {r.text[:300]}")
    body = r.json()
    data = body.get("data", [])
    if data:
        log_spend("mentions read", len(data), READ_USD * len(data))
    if body.get("meta", {}).get("newest_id"):
        st["since_id"] = body["meta"]["newest_id"]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, "w"), indent=1)
    print(f"mentions: {len(data)} new")
    if not data:
        return

    db = list(csv.DictReader(open(DB, newline="", encoding="utf-8")))
    today = datetime.date.today().isoformat()
    replied_today, authors_today, seen = 0, set(), set()
    if os.path.exists(LOG):
        with open(LOG, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                seen.add(row["mention_id"])
                if row["date"] == today and row["status"] == "replied":
                    replied_today += 1; authors_today.add(row["author_id"])
    for t in sorted(data, key=lambda t: t["id"]):           # oldest first
        tid, author, text = t["id"], t.get("author_id", ""), t["text"]
        if tid in seen or author == st["user_id"]:
            continue
        clean = re.sub(r"@\w+", " ", text).strip()
        if trend_match.BLOCK.search(clean):
            log(tid, author, "", "skipped-sensitive"); continue
        if not (REQUEST.search(clean) and ASKING.search(clean)):
            log(tid, author, "", "not-a-request"); continue
        if author in authors_today:
            log(tid, author, "", "skipped-author-already-today"); continue
        if replied_today >= MAX_REPLIES_PER_DAY:
            log(tid, author, "", "skipped-daily-cap"); continue
        maps = trend_match.best_maps(clean, db, 1, min_score=6, need=1)
        if not maps:
            log(tid, author, "", "no-match"); print(f"no matching map for: {clean[:80]}"); continue
        m = maps[0]
        img = jpeg_util.jpeg_path(m["filename"])
        if not os.path.exists(img):
            log(tid, author, m["map_id"], "no-image"); continue
        if dry:
            print(f"DRY RUN: would reply to {tid} with [{m['map_id']}] {m['title']}"); continue
        if spent_this_month() + REPLY_USD > MONTHLY_CAP_USD:
            log(tid, author, m["map_id"], "skipped-monthly-cap"); continue
        with open(img, "rb") as f:
            up = s.post("https://api.x.com/2/media/upload", files={"media": (os.path.basename(img), f, "image/jpeg")},
                        data={"media_category": "tweet_image"})
        if not up.ok:
            log(tid, author, m["map_id"], "upload-failed", up.text); continue
        d = up.json(); media_id = d.get("data", d).get("id") or d.get("media_id_string")
        log(tid, author, m["map_id"], "claimed")
        rep = s.post("https://api.x.com/2/tweets", json={"text": m["title"].strip()[:280],
                                                        "reply": {"in_reply_to_tweet_id": tid},
                                                        "media": {"media_ids": [str(media_id)]}})
        if rep.ok:
            log_spend("mentions reply", 1, REPLY_USD)
            log(tid, author, m["map_id"], "replied", rep.json()["data"]["id"])
            replied_today += 1; authors_today.add(author)
            print(f"replied to {tid} with [{m['map_id']}] {m['title']}")
        else:
            log(tid, author, m["map_id"], f"refused-{rep.status_code}", rep.text)
            print(f"X refused the reply ({rep.status_code}): {rep.text[:200]}")


if __name__ == "__main__":
    main()
