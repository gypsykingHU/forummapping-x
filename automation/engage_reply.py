#!/usr/bin/env python3
"""Post the day's engagement replies picked by the Claude picker task.

Reads engage/queue.json: {"date": "YYYY-MM-DD", "replies": [{"tweet_id", "map_id", "title"}]}
Each reply = the map's JPEG attached, text = the map title (no emojis, no links).

SAFETY
  * Dry run unless --live (the workflow passes it only when its input live=true).
  * At most MAX_PER_DAY replies; the queue must be dated today; each target tweet only once ever
    (state/engage_log.csv); text must be the map's own title with no emoji or URL.
  * If X refuses the reply (403 etc., e.g. its 2026 restriction on programmatic replies to posts
    that did not mention us), stop at once, do not retry, and write engage/today.md so the reply
    can be posted by hand.
"""
import csv, datetime, json, os, random, re, sys, time
from requests_oauthlib import OAuth1Session

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jpeg_util

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(REPO, "engage", "queue.json")
LOG = os.path.join(REPO, "state", "engage_log.csv")
TODAY_MD = os.path.join(REPO, "engage", "today.md")
DB = os.path.join(REPO, "content_database.csv")
MAX_PER_DAY = 3
MAX_JITTER_S = 420        # random 0-7 min delay before posting, so fire times are never exact
BREAKER_N = 3             # this many refusals in a row halt the feature until engage/RESUME exists
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]")
URL = re.compile(r"https?://|www\.", re.I)


def seen_ids():
    if not os.path.exists(LOG):
        return set()
    with open(LOG, newline="", encoding="utf-8") as f:
        return {r["tweet_id"] for r in csv.DictReader(f)}


def log(tweet_id, map_id, status, detail=""):
    new = not os.path.exists(LOG)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["date", "tweet_id", "map_id", "status", "detail"])
        w.writerow([datetime.date.today().isoformat(), tweet_id, map_id, status, detail[:200]])


# AUTO-PICK FALLBACK (Milan, 2026-11-28): if the Claude picker (daily intake task) has not
# written today's queue -- e.g. no Claude credits -- the first reply run builds one itself
# from engage/candidates.json by plain keyword matching. Conservative on purpose: 1-2
# replies, a sensitive-topic blocklist, and a minimum match on a place/name or a year.
CANDIDATES = os.path.join(REPO, "engage", "candidates.json")
AUTO_MAX = 2
BLOCK = re.compile(r"\b(kill\w*|dead|death\w*|died|dies|murder\w*|shoot\w*|bomb\w*|attack\w*|massacre|genocide|"
                   r"terror\w*|war crime\w*|rape\w*|abuse\w*|victim\w*|hostage\w*|crash\w*|disaster\w*|earthquake|"
                   r"flood\w*|election\w*|vote\w*|trump|biden|harris|maga|democrat\w*|republican\w*|gaza|israel\w*|"
                   r"palestin\w*|hamas|netanyahu|putin|zelensk\w*|immigra\w*|migrant\w*|refugee\w*|nsfw|onlyfans|giveaway|"
                   r"crypto|airdrop|promo\w*|discount|sale)\b", re.I)
STOP = set("""the and for with from that this what when where which their there were have been into about
than then they them your more most very just like over only also some such many much each other these those
map maps history historical geography world country countries people today years year
europe european europes america american asia africa""".split())


def _tokens(text):
    names = {w.lower() for w in re.findall(r"\b[A-Z][a-z]{3,}\b", text)} - STOP
    years = set(re.findall(r"\b1[0-9]{3}\b|\b20[0-2][0-9]\b", text))
    words = {w for w in re.findall(r"[a-z]{4,}", text.lower())} - STOP
    return names, years, words


def auto_queue(db, done, today):
    if not os.path.exists(CANDIDATES):
        return None
    c = json.load(open(CANDIDATES, encoding="utf-8"))
    if (c.get("fetched_at") or "")[:10] != today:
        return None
    maps = [r for r in db.values() if r["status"] == "active" and not r["filename"].startswith("owid-")]
    used_maps, picks = set(), []
    for item in c.get("items", []):
        tid = str(item["tweet_id"])
        if tid in done or BLOCK.search(item["text"]) or "http" in item["text"].split()[0:1]:
            continue
        names, years, words = _tokens(item["text"])
        if not names and not years:
            continue
        best, best_score = None, 0
        for r in maps:
            if r["map_id"] in used_maps:
                continue
            title = r["title"].lower()
            hay = f"{r['title']} {r['caption']} {r['region']}".lower()
            t_hit = sum(1 for n in names if re.search(rf"\b{re.escape(n)}", title)) + sum(1 for y in years if y in title)
            a_hit = sum(1 for n in names if re.search(rf"\b{re.escape(n)}", hay)) + sum(1 for y in years if y in hay)
            w_hit = sum(1 for w in words if re.search(rf"\b{re.escape(w)}\b", title))
            score = 4 * t_hit + 2 * a_hit + w_hit
            # the map's TITLE must name the post's place/person/year, plus one more clue anywhere
            if t_hit >= 1 and (a_hit + w_hit) >= 2 and score > best_score:
                best, best_score = r, score
        if best:
            picks.append({"tweet_id": tid, "map_id": best["map_id"], "title": best["title"].strip(),
                          "score": best_score})
            used_maps.add(best["map_id"])
    picks.sort(key=lambda p: -p["score"])
    picks = picks[:random.randint(1, AUTO_MAX)]
    now = datetime.datetime.now(datetime.timezone.utc)
    end = now.replace(hour=19, minute=30, second=0, microsecond=0)
    t, out = now, []
    for i, p in enumerate(picks):
        gap = 0 if i == 0 else 5400                       # >= 90 min between replies
        room = (end - t).total_seconds() - gap
        if room <= 0:
            break
        t = t + datetime.timedelta(seconds=gap + random.uniform(0, min(room, 3 * 3600)))
        p["not_before"] = t.isoformat(timespec="seconds")
        p.pop("score", None)
        out.append(p)
    return {"date": today, "source": "auto-fallback", "replies": out}


def breaker_open():
    if os.path.exists(os.path.join(REPO, "engage", "RESUME")) or not os.path.exists(LOG):
        return False
    with open(LOG, newline="", encoding="utf-8") as f:
        st = [r["status"] for r in csv.DictReader(f) if r["status"] != "claimed"]
    return len(st) >= BREAKER_N and all(x.startswith(("refused", "upload-failed")) for x in st[-BREAKER_N:])


def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"])


def main():
    live = "--live" in sys.argv
    if breaker_open():
        print("CIRCUIT BREAKER: last refusals in a row -- replies halted. Create engage/RESUME to re-enable.")
        return
    today = datetime.date.today().isoformat()
    db = {r["map_id"]: r for r in csv.DictReader(open(DB, newline="", encoding="utf-8"))}
    done = seen_ids()
    q = json.load(open(QUEUE, encoding="utf-8")) if os.path.exists(QUEUE) else {}
    if q.get("date") != today:
        q = auto_queue(db, done, today)
        if q is None:
            print("no queue for today and no fresh candidates -- nothing to do"); return
        os.makedirs(os.path.dirname(QUEUE), exist_ok=True)
        json.dump(q, open(QUEUE, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        print(f"auto-picked {len(q['replies'])} reply target(s) (Claude picker had not run): "
              + ", ".join(f"{r['tweet_id']}->{r['map_id']}" for r in q["replies"]))
    replies = q.get("replies", [])[:MAX_PER_DAY]
    session = oauth() if live else None
    manual = []
    now = datetime.datetime.now(datetime.timezone.utc)
    sent_this_run = 0
    for rp in replies:
        if sent_this_run >= 1:
            break                          # at most one reply per run; the cron fires several times a day
        nb = rp.get("not_before")
        if nb and now < datetime.datetime.fromisoformat(nb.replace("Z", "+00:00")):
            print(f"not yet: {rp['tweet_id']} due {nb}"); continue
        tid, mid, title = str(rp["tweet_id"]), rp["map_id"], rp["title"].strip()
        row = db.get(mid)
        if tid in done:
            print(f"skip {tid}: already replied/seen"); continue
        if not row or row["status"] != "active":
            print(f"skip {tid}: {mid} not an active library map"); continue
        if title != row["title"].strip() or EMOJI.search(title) or URL.search(title) or len(title) > 280:
            print(f"skip {tid}: text must be the map's exact title, no emoji or link"); continue
        img = jpeg_util.jpeg_path(row["filename"])
        if not os.path.exists(img):
            print(f"skip {tid}: JPEG missing for {mid}"); continue
        if not live:
            print(f"DRY RUN: would reply to {tid} with [{mid}] '{title}' + {os.path.basename(img)}")
            continue
        time.sleep(random.uniform(0, MAX_JITTER_S))
        sent_this_run += 1
        with open(img, "rb") as f:
            up = session.post("https://api.x.com/2/media/upload",
                              files={"media": (os.path.basename(img), f, "image/jpeg")},
                              data={"media_category": "tweet_image"})
        if not up.ok:
            print(f"media upload failed {up.status_code}: {up.text[:200]}")
            log(tid, mid, "upload-failed", up.text); manual.append(rp); break
        d = up.json(); media_id = d.get("data", d).get("id") or d.get("media_id_string")
        log(tid, mid, "claimed")          # reserve first, as with the other posters
        r = session.post("https://api.x.com/2/tweets", json={
            "text": title, "reply": {"in_reply_to_tweet_id": tid},
            "media": {"media_ids": [str(media_id)]}})
        if r.ok:
            log(tid, mid, "posted", r.json()["data"]["id"])
            print(f"replied to {tid}: https://x.com/forummapping/status/{r.json()['data']['id']}")
        else:
            log(tid, mid, f"refused-{r.status_code}", r.text)
            print(f"X refused the reply ({r.status_code}): {r.text[:300]}")
            manual.append(rp)
            break                          # never retry or hammer a policy refusal
    if manual:
        lines = ["# Post by hand today (X refused the automated reply)", ""]
        for rp in manual:
            row = db.get(rp["map_id"], {})
            lines += [f"- Reply to https://x.com/i/status/{rp['tweet_id']}",
                      f"  - image: {row.get('filename','?')} (JPEG: {os.path.basename(jpeg_util.jpeg_path(row.get('filename','x.png')))})",
                      f"  - text: {rp['title']}", ""]
        open(TODAY_MD, "w", encoding="utf-8").write("\n".join(lines))
        print("wrote engage/today.md for manual posting")


if __name__ == "__main__":
    main()
