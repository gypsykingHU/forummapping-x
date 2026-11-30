#!/usr/bin/env python3
"""Instagram daily poster (Milan, 2026-11-30): 1 map a day, 20:00 Brussels via cron-job.org.

Picks the next map from ig_captions.csv (captions written by the daily Claude task, in file
order), skipping anything already posted to Instagram. If that queue is empty it falls back to
the least-recently-IG-posted historical map with a template caption, so posting never depends
on Claude credits.

Image: the JPEG copy (Posts_jpeg/ or a JPEG already in Posts/), served from the public repo via
raw.githubusercontent.com -- Instagram fetches it from there.

Token (GitHub secret IG_ACCESS_TOKEN), route auto-detected:
  * Instagram Login token (IGAA...)  -> graph.instagram.com, refreshed every run (60-day expiry)
  * Facebook token (EAA...)          -> graph.facebook.com via the Page linked to the IG account
                                       (a Page token from a long-lived user token does not expire)

  python3 automation/ig_post.py --dry-run   # check token/account/limit, show next post; publishes nothing
  python3 automation/ig_post.py             # publish
State: state/ig_log.csv (claimed before publishing, so a failure never double-posts).
"""
import csv, datetime, os, re, sys, time, urllib.parse
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jpeg_util

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(REPO, "content_database.csv")
CAPTIONS = os.path.join(REPO, "ig_captions.csv")
LOG = os.path.join(REPO, "state", "ig_log.csv")
RAW = "https://raw.githubusercontent.com/gypsykingHU/forummapping-x/main/"
V = "v21.0"
IG_REPOST_DAYS = 180
FOLLOW = "👥Follow my main, and find us on X & Facebook for more content."
RULE = "—————————"
HISTORICAL = {"Empires & borders", "Wars & conflicts", "Royal houses", "Religion & culture"}


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


# ---------- auth / account ----------
def resolve(token):
    """Return (base_url, ig_user_id, publish_token, route)."""
    r = requests.get(f"https://graph.instagram.com/{V}/me", params={"fields": "user_id,username", "access_token": token}, timeout=30)
    if r.ok:
        d = r.json()
        print(f"route: Instagram Login, account @{d.get('username')}")
        return f"https://graph.instagram.com/{V}", d.get("user_id") or d["id"], token, "ig"
    fb = f"https://graph.facebook.com/{V}"
    ig_err = r.text[:200]
    r = requests.get(f"{fb}/me/accounts", params={"fields": "name,access_token,instagram_business_account{id,username}", "access_token": token}, timeout=30)
    if r.ok:
        for p in r.json().get("data", []):
            ig = p.get("instagram_business_account")
            if ig:
                print(f"route: Facebook Login via Page '{p['name']}', account @{ig.get('username')}")
                return fb, ig["id"], p["access_token"], "fb"
    r2 = requests.get(f"{fb}/me", params={"fields": "name,instagram_business_account{id,username}", "access_token": token}, timeout=30)
    if r2.ok and r2.json().get("instagram_business_account"):
        ig = r2.json()["instagram_business_account"]
        print(f"route: Facebook Page token, account @{ig.get('username')}")
        return fb, ig["id"], token, "fb"
    pages = r.json().get("data", []) if r.ok else None
    hint = ("This is a Facebook user token that can see NO Facebook Pages -- link the Instagram account to a "
            "Facebook Page (or use an Instagram Login token starting IGAA)." if pages == [] else
            "No Page with a linked Instagram professional account was found.")
    fail(f"IG_ACCESS_TOKEN works on neither route. {hint} Instagram said: {ig_err} | Facebook said: "
         + (r.text[:150] if not r.ok else f"{len(pages or [])} page(s)") + " / " + r2.text[:150])


def refresh_ig_token(token):
    r = requests.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
    if not r.ok:
        print(f"note: token refresh failed ({r.status_code}): {r.text[:200]}"); return
    d = r.json()
    days = int(d.get("expires_in", 0)) // 86400
    print(f"token refreshed: valid for {days} more days")
    if d.get("access_token") and d["access_token"] != token:
        print("::warning::Instagram returned a NEW token string. If posting starts failing, generate a "
              "fresh token and update the IG_ACCESS_TOKEN secret.")
    if days and days < 10:
        print(f"::warning::Instagram token expires in {days} days -- generate a new one and update the secret.")


# ---------- picking ----------
def load_log():
    if not os.path.exists(LOG):
        return []
    with open(LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_log(row):
    new = not os.path.exists(LOG)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "map_id", "status", "media_id", "caption_source", "detail"], lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)


def usable(r):
    if r["status"] != "active" or r["filename"].startswith("owid-"):
        return False
    p = jpeg_util.jpeg_path(r["filename"])
    return os.path.exists(p)


def hashtags_for(r):
    tags = ["map", "maps", "history", "geography", "cartography", "historymaps", "mapsdaily", "infographic"]
    reg = (r.get("region") or "").lower()
    extra = {"europe": ["europe", "europeanhistory", "eu"], "north america": ["usa", "canada", "americanhistory"],
             "asia": ["asia", "asianhistory"], "world": ["world", "worldhistory"], "africa": ["africa", "africanhistory"],
             "middle east": ["middleeast"], "south america": ["southamerica", "latinamerica"]}
    for k, v in extra.items():
        if k in reg:
            tags += v
    cat = {"Empires & borders": ["empire", "borders", "historyfacts"], "Wars & conflicts": ["war", "militaryhistory", "ww2"],
           "Royal houses": ["royalty", "monarchy", "royalfamily"], "Religion & culture": ["religion", "culture"],
           "Economy & society": ["economy", "data", "dataviz"], "Demographics & language": ["languages", "demographics"],
           "Oddities & superlatives": ["didyouknow", "funfacts"]}.get(r.get("category", ""), [])
    tags += cat
    out = []
    for t in tags:
        if t not in out:
            out.append(t)
    return " ".join("#" + t for t in out[:20])


def template_caption(r):
    emoji = {"Wars & conflicts": "⚔️", "Royal houses": "👑", "Religion & culture": "⛪", "Economy & society": "💰",
             "Demographics & language": "🗣️", "Empires & borders": "🏰"}.get(r.get("category", ""), "🗺️")
    return (f"{r['title']} {emoji}🗺️\n\n{r['caption'].strip()}\n\n📚 Source: as credited on the map\n"
            f"{RULE}\n{FOLLOW}\n{RULE}\n{hashtags_for(r)}")


def pick(db, log):
    posted_recent = {l["map_id"] for l in log if l["status"] in ("posted", "claimed")
                     and l["date"] >= (datetime.date.today() - datetime.timedelta(days=IG_REPOST_DAYS)).isoformat()}
    ever = {l["map_id"] for l in log if l["status"] in ("posted", "claimed")}
    if os.path.exists(CAPTIONS):
        with open(CAPTIONS, newline="", encoding="utf-8") as f:
            for c in csv.DictReader(f):
                r = db.get(c["map_id"])
                if r and c["map_id"] not in ever and usable(r) and c["caption"].strip():
                    return r, c["caption"].strip(), "queue"
    pool = [r for r in db.values() if usable(r) and r["map_id"] not in posted_recent]
    if not pool:
        return None, None, None
    pool.sort(key=lambda r: (r.get("category") not in HISTORICAL, r["map_id"] in ever, r["map_id"]))
    r = pool[0]
    return r, template_caption(r), "template"


def check_caption(c):
    if len(c) > 2200:
        fail(f"caption is {len(c)} chars (Instagram max 2200)")
    if len(re.findall(r"#\w+", c)) > 30:
        fail("caption has more than 30 hashtags (Instagram max)")


# ---------- publish ----------
def main():
    dry = "--dry-run" in sys.argv
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        fail("IG_ACCESS_TOKEN secret is missing")
    base, ig_id, ptoken, route = resolve(token)
    lim = requests.get(f"{base}/{ig_id}/content_publishing_limit", params={"fields": "quota_usage,config", "access_token": ptoken}, timeout=30)
    if lim.ok:
        print(f"publishing limit: {lim.json().get('data')}")
    db = {r["map_id"]: r for r in csv.DictReader(open(DB, newline="", encoding="utf-8"))}
    log = load_log()
    today = datetime.date.today().isoformat()
    if any(l["date"] == today and l["status"] in ("posted", "claimed") for l in log) and not dry:
        print("already posted to Instagram today -- skipping"); return
    r, caption, src = pick(db, log)
    if not r:
        print("nothing eligible to post"); return
    check_caption(caption)
    img = jpeg_util.jpeg_path(r["filename"])
    url = RAW + urllib.parse.quote(os.path.relpath(img, REPO))
    print(f"next: {r['map_id']} '{r['title']}' (caption from {src})\nimage: {url}\n--- caption ---\n{caption}\n---------------")
    if dry:
        if route == "ig":
            print("(dry run: token not refreshed, nothing published)")
        return
    if route == "ig":
        refresh_ig_token(token)
    write_log({"date": today, "map_id": r["map_id"], "status": "claimed", "media_id": "", "caption_source": src, "detail": ""})
    c = requests.post(f"{base}/{ig_id}/media", data={"image_url": url, "caption": caption, "access_token": ptoken}, timeout=60)
    if not c.ok:
        write_log({"date": today, "map_id": r["map_id"], "status": "failed", "media_id": "", "caption_source": src, "detail": c.text[:180]})
        fail(f"container creation failed {c.status_code}: {c.text[:300]}")
    cid = c.json()["id"]
    for _ in range(12):                       # wait up to ~60s for Instagram to fetch/process the image
        s = requests.get(f"{base}/{cid}", params={"fields": "status_code", "access_token": ptoken}, timeout=30)
        st = s.json().get("status_code") if s.ok else None
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            write_log({"date": today, "map_id": r["map_id"], "status": "failed", "media_id": cid, "caption_source": src, "detail": st})
            fail(f"container {cid} status {st}")
        time.sleep(5)
    p = requests.post(f"{base}/{ig_id}/media_publish", data={"creation_id": cid, "access_token": ptoken}, timeout=60)
    if not p.ok:
        write_log({"date": today, "map_id": r["map_id"], "status": "failed", "media_id": cid, "caption_source": src, "detail": p.text[:180]})
        fail(f"publish failed {p.status_code}: {p.text[:300]}")
    mid = p.json().get("id", "")
    write_log({"date": today, "map_id": r["map_id"], "status": "posted", "media_id": mid, "caption_source": src, "detail": ""})
    print(f"published {r['map_id']} to Instagram: media {mid}")


if __name__ == "__main__":
    main()
