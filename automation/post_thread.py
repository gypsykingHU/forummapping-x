#!/usr/bin/env python3
"""Forummapping thread engine.

Posts the next pre-written thread from threads/queue/ as a reply chain,
then moves it to threads/sent/.

Thread file format (JSON):
{
  "id": "001-slug",
  "posts": [
    {"text": "post text", "image": "optional filename in Posts/"},
    ...
  ]
}

Usage:
  python3 automation/post_thread.py --dry-run
  python3 automation/post_thread.py
"""
import csv, datetime, json, os, sys, glob, shutil, time, mimetypes
from requests_oauthlib import OAuth1Session

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(REPO, "threads", "queue")
SENT = os.path.join(REPO, "threads", "sent")
POSTS_DIR = os.path.join(REPO, "Posts")
MEDIA_UPLOAD = "https://api.x.com/2/media/upload"
CREATE_POST = "https://api.x.com/2/tweets"

# RECYCLE FALLBACK (Milan, 2026-11-28): if threads/queue/ is empty (e.g. no Claude
# credits for a week), re-post the sent thread that has rested longest, as is, once it
# has been off the timeline >= RECYCLE_MIN_DAYS. Fresh queued threads always go first.
# Each recycle is reserved in threads/RECYCLE_LOG.csv BEFORE posting, so a refused
# thread is never retried in a loop.
THREAD_LOG = os.path.join(REPO, "threads", "THREAD_LOG.csv")
RECYCLE_LOG = os.path.join(REPO, "threads", "RECYCLE_LOG.csv")
RECYCLE_MIN_DAYS = 60


def x_call(r, what="request"):
    """Turn an X API failure into a readable log line instead of a traceback.
    429 exits clean (normal condition, no failure email); auth/credit problems
    exit 1 with a checklist; anything else prints the status and body."""
    if r.ok:
        return r
    body = (r.text or "")[:400]
    if r.status_code == 429:
        print(f"Rate limited (429) on {what}. Skipping this slot rather than failing.")
        raise SystemExit(0)
    if r.status_code in (401, 403):
        print(f"X API REFUSED ({r.status_code}) on {what}. Check, in order:")
        print("   1. console.x.com credit balance (zero blocks everything)")
        print("   2. console.x.com billing-cycle spend cap")
        print("   3. tokens valid and set to Read and Write")
        print(f"  X said: {body}")
        raise SystemExit(1)
    if 500 <= r.status_code < 600:
        print(f"X server error {r.status_code} on {what} — transient, skipping. {body}")
        raise SystemExit(0)
    print(f"X API error {r.status_code} on {what}: {body}")
    raise SystemExit(1)



def oauth():
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )


def upload_media(session, path):
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        resp = session.post(MEDIA_UPLOAD, files={"media": (os.path.basename(path), f, mime)},
                            data={"media_category": "tweet_image"})
    x_call(resp, "media upload")
    d = resp.json()
    return d.get("data", d).get("id") or d.get("media_id_string")


def _last_posted():
    last = {}
    for path, key in ((THREAD_LOG, "posted_date"), (RECYCLE_LOG, "date")):
        if os.path.exists(path):
            with open(path, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    d = (r.get(key) or "")[:10]
                    tid = r.get("thread_id", "")
                    if d and d > last.get(tid, ""):
                        last[tid] = d
    return last


def recycle_pick():
    """Oldest-rested sent thread that is >= RECYCLE_MIN_DAYS old and whose images exist."""
    last = _last_posted()
    cutoff = (datetime.date.today() - datetime.timedelta(days=RECYCLE_MIN_DAYS)).isoformat()
    best = None
    for path in glob.glob(os.path.join(SENT, "*.json")):
        tid = os.path.splitext(os.path.basename(path))[0]
        d = last.get(tid)
        if not d or d >= cutoff:
            continue
        try:
            t = json.load(open(path))
        except Exception:
            continue
        imgs = [p["image"] for p in t["posts"] if p.get("image")]
        if any(i.startswith("owid-") or not os.path.exists(os.path.join(POSTS_DIR, i)) for i in imgs):
            continue
        if best is None or (d, tid) < best[0]:
            best = ((d, tid), path)
    return best[1] if best else None


def reserve_recycle(tid):
    new = not os.path.exists(RECYCLE_LOG)
    with open(RECYCLE_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["thread_id", "date"])
        w.writerow([tid, datetime.date.today().isoformat()])


def main():
    files = sorted(glob.glob(os.path.join(QUEUE, "*.json")))
    recycled = False
    if files:
        path = files[0]
    else:
        path = recycle_pick()
        if not path:
            print("Thread queue is empty and no sent thread has rested "
                  f"{RECYCLE_MIN_DAYS}+ days -- nothing to post.")
            return
        recycled = True
        print(f"queue empty -- recycling {os.path.basename(path)} (rested longest)")
    thread = json.load(open(path))

    if "--dry-run" in sys.argv:
        print(f"WOULD POST thread {thread['id']} ({len(thread['posts'])} posts)")
        for i, p in enumerate(thread["posts"], 1):
            print(f"  {i}. [{len(p['text'])} ch]{' +img' if p.get('image') else ''} {p['text'][:70]}")
        return

    if recycled:
        reserve_recycle(os.path.splitext(os.path.basename(path))[0])
    session = oauth()
    prev_id = None
    for i, post in enumerate(thread["posts"], 1):
        payload = {"text": post["text"]}
        if post.get("image"):
            media_id = upload_media(session, os.path.join(POSTS_DIR, post["image"]))
            payload["media"] = {"media_ids": [str(media_id)]}
        if prev_id:
            payload["reply"] = {"in_reply_to_tweet_id": prev_id}
        resp = session.post(CREATE_POST, json=payload)
        x_call(resp, "create post")
        prev_id = resp.json()["data"]["id"]
        print(f"posted {i}/{len(thread['posts'])}: {prev_id}")
        time.sleep(3)

    if recycled:
        print(f"Recycled thread {thread['id']} complete: https://x.com/forummapping")
        return
    os.makedirs(SENT, exist_ok=True)
    shutil.move(path, os.path.join(SENT, os.path.basename(path)))
    # keep threads/THREAD_LOG.csv current (exact posted date); never let log
    # bookkeeping fail a thread that already went out
    try:
        import thread_log
        thread_log.sync(posted_today_id=thread["id"])
    except Exception as e:
        print(f"note: thread log not updated ({e}); run thread_log.py sync later")
    print(f"Thread {thread['id']} complete: https://x.com/forummapping")


if __name__ == "__main__":
    main()
