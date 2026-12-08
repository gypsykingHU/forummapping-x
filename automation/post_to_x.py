#!/usr/bin/env python3
"""Forummapping feed poster (GitHub Actions edition).

Picks the least-recently-posted active map from content_database.csv,
posts it to X with its caption, and updates the database.

Credentials come from environment variables (GitHub Actions secrets):
  X_API_KEY, X_API_KEY_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET

Usage:
  python3 automation/post_to_x.py --check     # verify credentials only
  python3 automation/post_to_x.py --dry-run   # show what would be posted
  python3 automation/post_to_x.py             # post for real
"""
import csv, os, random, sys, time, datetime, mimetypes
from requests_oauthlib import OAuth1Session

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import state_store

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(REPO, "content_database.csv")
POSTS_DIR = os.path.join(REPO, "Posts")

MEDIA_UPLOAD = "https://api.x.com/2/media/upload"
CREATE_POST = "https://api.x.com/2/tweets"
ME = "https://api.x.com/2/users/me"
MAX_CHARS = 280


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
    missing = [k for k in ("X_API_KEY", "X_API_KEY_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")
               if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing environment variables: {missing}")
    return OAuth1Session(
        os.environ["X_API_KEY"], client_secret=os.environ["X_API_KEY_SECRET"],
        resource_owner_key=os.environ["X_ACCESS_TOKEN"],
        resource_owner_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )


class DuplicatePost(Exception):
    """X refused this exact caption as a repeat post. Distinct from an auth/credit
    403: nothing is misconfigured, this one map just can't go out. Most likely
    explanation: it actually posted during the Aug 27 - Sep 2 outage, when the old
    "Save state" step could fail silently and never record it (fixed in 15e91c5 /
    ee58f50). The caller should move to the next slot, not abort the run."""


def x_post(session, url, **kw):
    """POST to X and explain failures in plain language.
    Returns the response on success; raises SystemExit with a readable message
    on genuine auth/credit failures, or DuplicatePost when X's own duplicate-
    content filter is the reason (see DuplicatePost docstring)."""
    r = session.post(url, **kw)
    if r.ok:
        return r
    body = (r.text or "")[:400]
    if r.status_code == 403 and "duplicate content" in body.lower():
        print(f"X REFUSED this post as a duplicate of something already on the "
              f"timeline. The claim is already saved, so this row won't be picked "
              f"again — moving to the next slot rather than failing the run.")
        print(f"  X said: {body}")
        raise DuplicatePost(body)
    if r.status_code in (401, 403):
        print(f"X API REFUSED ({r.status_code}). This is almost never a code problem.")
        print("  Check, in order:")
        print("   1. console.x.com — credit balance at or below zero blocks ALL requests")
        print("   2. console.x.com — monthly spending limit reached blocks until next cycle")
        print("   3. app keys/tokens still valid and set to Read and Write")
        print(f"  X said: {body}")
        raise SystemExit(1)
    if r.status_code == 429:
        print(f"Rate limited (429). Skipping this slot rather than failing the run. {body}")
        raise SystemExit(0)          # exit clean: no failure email for a normal condition
    print(f"X API error {r.status_code}: {body}")
    raise SystemExit(1)



SPACING_SECONDS = 120     # catch-up gap — short, to keep total job time low
COOLDOWN_DAYS = 60        # preferred gap before a map may reappear
HARD_MIN_DAYS = 7         # absolute floor — never relaxed, even if it means skipping





def slots_missed(rows, per_day=12, cap=2):
    """GitHub drops most scheduled runs, so treat each run as responsible for every
    slot since the last successful post rather than exactly one."""
    stamps = [r["last_posted"] for r in rows if r["last_posted"]]
    if not stamps:
        return 1
    try:
        last = datetime.datetime.fromisoformat(max(stamps))
    except ValueError:
        return 1
    if last.tzinfo is None:
        last = last.replace(tzinfo=datetime.timezone.utc)
    hours = (datetime.datetime.now(datetime.timezone.utc) - last).total_seconds() / 3600
    return max(1, min(cap, int(hours / (24 / per_day))))


def is_owid(r):
    return r["filename"].startswith("owid-") or "OWID" in (r["notes"] or "")


# TIRED REPEATS (Milan's analysis, 2026-12-08): original maps on their 2nd/3rd posting fell
# from ~1,920 to ~1,432 median impressions. A map whose latest measured post (state/post_perf.csv,
# 48-72h after posting) got fewer than WEAK_IMPRESSIONS rests WEAK_REST_DAYS instead of
# COOLDOWN_DAYS before it may come back. Never empties the pool on its own.
WEAK_IMPRESSIONS = 1000
WEAK_REST_DAYS = 120


def _weak_maps():
    path = os.path.join(REPO, "state", "post_perf.csv")
    latest = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("type") == "map" and r.get("ref_id"):
                    if r["created_at"] >= latest.get(r["ref_id"], ("", 0))[0]:
                        latest[r["ref_id"]] = (r["created_at"], int(r["impressions"] or 0))
    return {mid for mid, (_, imp) in latest.items() if imp < WEAK_IMPRESSIONS}


def _pick_within_group(pool_rows):
    """The original whole-library algorithm, scoped to one group (original or
    OWID). Least-posted first within the group; within that tier, whatever has
    been off the feed longest. This is what makes rotation continuous: once
    every map in a group has been posted the same number of times, the next
    pick is just the oldest last_posted in the group -- it keeps cycling
    forever rather than ever treating "already posted" as disqualifying."""
    def last_posted(r):
        return r["last_posted"] or ""          # never-posted sorts first

    min_posted = min(int(r["times_posted"] or 0) for r in pool_rows)
    tier = [r for r in pool_rows if int(r["times_posted"] or 0) == min_posted]

    cutoff = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=COOLDOWN_DAYS)).isoformat()
    eligible = [r for r in tier if last_posted(r) < cutoff or not r["last_posted"]]
    weak = _weak_maps()
    if weak and eligible:
        weak_cut = (datetime.datetime.now(datetime.timezone.utc)
                    - datetime.timedelta(days=WEAK_REST_DAYS)).isoformat()
        rested = [r for r in eligible if r.get("map_id") not in weak or last_posted(r) < weak_cut]
        if rested:
            eligible = rested
    if not eligible:
        floor = (datetime.datetime.now(datetime.timezone.utc)
                 - datetime.timedelta(days=HARD_MIN_DAYS)).isoformat()
        eligible = [r for r in pool_rows if last_posted(r) < floor or not r["last_posted"]]
        if not eligible:
            return None
        print(f"note: group too small for the {COOLDOWN_DAYS}-day target — using "
              f"oldest eligible map (still >={HARD_MIN_DAYS} days old)")

    today = datetime.date.today().isoformat()
    todays_cats = {r["category"] for r in pool_rows if (r["last_posted"] or "")[:10] == today}
    varied = [r for r in eligible if r["category"] not in todays_cats]
    return min(varied or eligible, key=last_posted)


MAX_STREAK = 4        # hard cap on consecutive same-group posts, kept as a
                      # safety net alongside the rolling window below
ROLLING_WINDOW = 20   # how many of the most-recent posts define "the current
                      # mix" -- see the ROLLING BASIS note in pick_row()
ROLLING_MIN_SAMPLE = 10   # below this many recent posts, the window is too
                          # thin to trust -- fall back to lifetime totals


FRESH_TAG = "src:claude-maps"   # stamped into notes by ingest_approved.py
FRESH_WINDOW = 8                # look at the last 8 posts (~1 day of map slots)...
FRESH_MAX_IN_WINDOW = 3         # ...and let new maps take at most 3 of them (analysis 2026-11-07:
                                # new data maps median ~450 impressions vs ~1,600 for historical originals)
                                # so the rest of the library keeps at least 5 of every 8 slots


def _is_fresh_src(r):
    return FRESH_TAG in (r["notes"] or "")


def _fresh_unposted(r):
    return _is_fresh_src(r) and int(r["times_posted"] or 0) == 0


def _fresh_lane_post(r):
    """A new map that has been posted exactly once -- i.e. the post it got from
    the fresh lane. Excluded from the OWID/original ratio window and the streak
    check so a day of priority posts doesn't make the rest of the schedule
    swing toward OWID to 'rebalance' (Milan wants originals favoured, not OWID)."""
    return _is_fresh_src(r) and int(r["times_posted"] or 0) == 1 and bool(r["last_posted"])


def _recent_owid_share(active, window):
    """The OWID fraction of the `window` most-recently-posted active rows.
    Each row's last_posted is that row's own most recent posting, and
    COOLDOWN_DAYS/HARD_MIN_DAYS make a repeat inside a 20-post span rare, so
    the most-recently-stamped `window` rows are effectively the last `window`
    real post events, each counted once. Returns (share, sample_size);
    sample_size lets the caller decide whether to trust it."""
    posted = sorted((r for r in active if r["last_posted"]),
                     key=lambda r: r["last_posted"], reverse=True)[:window]
    if not posted:
        return None, 0
    owid_n = sum(1 for r in posted if is_owid(r))
    return owid_n / len(posted), len(posted)


def _recent_streak(active):
    """How many of the most-recently-posted active rows, taken in last_posted
    order, share the same group -- and which group that is. Each row's
    last_posted is that row's own most recent posting, and COOLDOWN_DAYS /
    HARD_MIN_DAYS make a repeat within a few days rare, so the most-recently-
    stamped N rows are effectively the last N real post events, in order."""
    posted = sorted((r for r in active if r["last_posted"]),
                     key=lambda r: r["last_posted"], reverse=True)
    if not posted:
        return 0, None
    streak_is_owid = is_owid(posted[0])
    n = 0
    for r in posted:
        if is_owid(r) != streak_is_owid:
            break
        n += 1
    return n, ("owid" if streak_is_owid else "original")


# TREND LANE (Milan, 2026-12-01): trends/today.json (written daily by trend_watch.py) lists
# today's viral topics in our niche with matching maps. Up to TREND_SLOTS_PER_DAY of the
# daytime map slots go to them -- one topic per slot, a map only if it has rested
# TREND_MAP_REST_DAYS. trend_watch already drops topics boosted in the last 3 days, so a story
# that stays viral for days doesn't bring the same content back. Posting frequency is unchanged.
TREND_SLOTS_PER_DAY = 2
TREND_HOURS = {12, 15, 18, 21}       # Brussels slot hours eligible for a trend post
TREND_MAP_REST_DAYS = 30


def _trend_pick(active):
    import json
    from zoneinfo import ZoneInfo
    path = os.path.join(REPO, "trends", "today.json")
    if not os.path.exists(path):
        return None
    try:
        t = json.load(open(path, encoding="utf-8"))
    except Exception:
        return None
    now = datetime.datetime.now(ZoneInfo("Europe/Brussels"))
    if t.get("date") != datetime.date.today().isoformat() or now.hour not in TREND_HOURS:
        return None
    by_id = {r["map_id"]: r for r in active}
    today = datetime.date.today().isoformat()
    used_topics, used = set(), 0
    for topic in t.get("topics", []):
        if any((by_id.get(m, {}).get("last_posted") or "")[:10] == today for m in topic["maps"]):
            used_topics.add(topic["topic"]); used += 1
    if used >= TREND_SLOTS_PER_DAY:
        return None
    cutoff = (datetime.date.today() - datetime.timedelta(days=TREND_MAP_REST_DAYS)).isoformat()
    for topic in t.get("topics", []):
        if topic["topic"] in used_topics:
            continue
        for mid in topic["maps"]:
            r = by_id.get(mid)
            if r and (r.get("last_posted") or "")[:10] < cutoff:
                print(f"trend slot: viral topic '{topic['topic']}' -> {mid} ({r['title'][:60]})")
                return r
    return None


def pick_row(rows):
    """Choose a map so that, over time, the split between original/historical
    maps and Our World in Data maps tracks their share of the active library
    -- Milan's call, after 138 freshly-imported OWID maps (all starting at
    times_posted=0) monopolized the old whole-library least-posted tier and
    crowded out originals for days. That old logic wasn't wrong exactly, but
    ANY future bulk import of one type reproduces the same imbalance, because
    a single times_posted tier spanning both groups always drains the newer
    group completely before the older group gets a look.

    Fix: track originals and OWID as two independent rotations (each using
    the old least-posted-then-oldest logic, so each keeps cycling
    indefinitely -- posted before is never a disqualifier). Which group gets
    THIS slot is decided by comparing each group's actual share of posts so
    far to its share of the active library, recomputed fresh every run so it
    self-adjusts to future imports without needing a hardcoded ratio: whichever
    group is furthest below its target share gets the slot. This is a
    deficit/weighted-fair-queueing scheduler, the same idea network switches
    use to split bandwidth proportionally between competing streams.

    ROLLING BASIS (2026-09-15, second pass): that share math converges
    correctly in aggregate (515 real posts landed at 26.7% OWID against a
    27.0% target), but it compared against ALL-TIME cumulative totals. With
    a library this size, one post only moves that ratio ~0.2 percentage
    points, so any time the mix drifted even slightly off target -- a bulk
    import shifting the target, or a run of cooldown-forced fallbacks to one
    side -- correcting it took a dozen-plus consecutive same-group posts,
    because that's what it takes to move a ~500-post denominator (confirmed:
    real history shows a 13-post OWID streak and, earlier, a 30-post
    original streak). A same-day MAX_STREAK cap was added to force a switch
    after a few same-group posts, but that only chopped the mega-streak into
    repeating MAX_STREAK-then-1 chunks -- the underlying cumulative math
    still wanted OWID after that single original post, so it resumed
    immediately. Net effect over the following day: still ~63% OWID, still
    visibly OWID-dominated, because a streak cap alone can't fix a metric
    that's slow to change its mind.

    Fix: stop comparing to ALL-TIME totals and compare to a ROLLING window of
    the last ROLLING_WINDOW posts instead (see _recent_owid_share). A 500-
    post lifetime denominator takes a dozen-plus posts to move a couple of
    points; a 20-post rolling denominator moves 5 points per post, so the mix
    snaps back toward target within a handful of slots instead of days, and
    stays close to it continuously rather than only in the long-run
    aggregate -- which is what "prioritize originals, on a rolling basis"
    means in practice: whichever group is under-represented in the last
    ROLLING_WINDOW posts gets this slot, every slot, forever. Falls back to
    the lifetime-totals calculation when there isn't enough posting history
    yet (cold start, or a library too young to have ROLLING_MIN_SAMPLE
    recent posts) so early runs aren't deciding off a handful of noisy
    samples. MAX_STREAK stays on as a belt-and-suspenders cap -- with the
    rolling window doing the real work, it should now rarely if ever
    trigger."""
    # OWID maps are retired (Milan, 2026-10-20): never post them, even if a row reappears.
    active = [r for r in rows if r["status"] == "active" and r["caption"].strip() and not is_owid(r)]
    if not active:
        sys.exit("No active rows in database.")

    trend = _trend_pick(active)
    if trend is not None:
        return trend

    # NEW-MAP LANE (Approved Maps pipeline, 2026-10-18). Maps ingested from
    # Claude Maps/Approved Maps that have never been posted go out first, oldest
    # ingest first, so the existing library gets a break. Capped at
    # FRESH_MAX_IN_WINDOW of the last FRESH_WINDOW posts: a big daily intake
    # can't starve the old maps completely. Once a new map has had its first
    # post it joins the normal rotation like any other original.
    fresh = [r for r in active if _fresh_unposted(r)]
    if fresh:
        rest = [r for r in active if not _fresh_unposted(r)]
        recent = sorted((r for r in active if r["last_posted"]),
                        key=lambda r: r["last_posted"], reverse=True)[:FRESH_WINDOW]
        used = sum(1 for r in recent if _fresh_lane_post(r))
        if used < FRESH_MAX_IN_WINDOW or not rest:
            # history topics first (analysis 2026-12-08: new empire/war maps ~1,500-3,500 median,
            # new demographic/economy maps ~470-590), oldest ingest first within each
            hist = {"Empires & borders", "Wars & conflicts", "Royal houses", "Religion & culture"}
            return min(fresh, key=lambda r: (r.get("category") not in hist, r["map_id"]))
        # cap reached: this slot belongs to the old library. Take the unposted
        # new maps out of the pools, or the least-posted tier (times_posted=0)
        # would hand them the slot anyway.
        active = rest

    ratio_rows = [r for r in active if not _fresh_lane_post(r)]
    owid_pool = [r for r in active if is_owid(r)]
    orig_pool = [r for r in active if not is_owid(r)]

    def group_choice():
        if not owid_pool:
            return "original"
        if not orig_pool:
            return "owid"
        target_owid_share = len(owid_pool) / len(active)

        recent_share, sample_size = _recent_owid_share(ratio_rows, ROLLING_WINDOW)
        if recent_share is not None and sample_size >= ROLLING_MIN_SAMPLE:
            current_owid_share = recent_share
        else:
            # cold start / too little history to trust a rolling window --
            # fall back to the lifetime totals this was originally built on.
            owid_posts = sum(int(r["times_posted"] or 0) for r in owid_pool)
            orig_posts = sum(int(r["times_posted"] or 0) for r in orig_pool)
            total_posts = owid_posts + orig_posts
            if total_posts == 0:
                return "owid" if target_owid_share >= 0.5 else "original"
            current_owid_share = owid_posts / total_posts
        # whichever group is furthest under its target share gets this slot
        # -- pulls the mix back toward proportional continuously, since the
        # comparison itself now looks at recent posts rather than all-time.
        return "owid" if current_owid_share < target_owid_share else "original"

    choice = group_choice()

    streak_len, streak_group = _recent_streak(ratio_rows)
    if streak_len >= MAX_STREAK and streak_group == choice:
        forced = "original" if choice == "owid" else "owid"
        # only force the switch if the other side can actually post --
        # otherwise leave choice alone and let the fallback below (or a
        # skipped slot) handle a genuinely exhausted group.
        if (owid_pool if forced == "owid" else orig_pool):
            print(f"note: last {streak_len} posts were all {streak_group} -- "
                  f"breaking the streak with a {forced} pick this slot, "
                  f"overriding the deficit-share calculation for one slot")
            choice = forced

    row = _pick_within_group(owid_pool if choice == "owid" else orig_pool)
    if row is None:
        # that group is genuinely exhausted (cooldown-locked) -- fall back to
        # the other rather than skip a slot outright.
        other = orig_pool if choice == "owid" else owid_pool
        row = _pick_within_group(other) if other else None
    return row


def trim(text):
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS - 1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut + "…"


def upload_media(session, path):
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        resp = session.post(MEDIA_UPLOAD, files={"media": (os.path.basename(path), f, mime)},
                            data={"media_category": "tweet_image"})
    x_call(resp, "media upload")
    d = resp.json()
    return d.get("data", d).get("id") or d.get("media_id_string")


# SHORT CAPTIONS (Milan, 2026-12-08): a map post's text is just a short title of what the map
# shows -- no data, no description, no source. The title column already is that; a few long
# titles are shortened in caption_overrides.csv (map_id,caption). The long 'caption' column is
# kept for matching/Instagram but never posted on X any more.
def short_caption(row):
    path = os.path.join(REPO, "caption_overrides.csv")
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["map_id"] == row.get("map_id") and r["caption"].strip():
                    return r["caption"].strip()
    return (row.get("title") or "").strip() or row["caption"].strip()


def post_one(session, rows, fieldnames):
    """Reserve the map's ID first, then post.

    Order matters. The old order was post -> record, with the record pushed by
    git at the end of the whole job; when that push failed, the post had
    happened but nothing remembered it, and the map came back around inside the
    week. Reserving first inverts the risk: the worst case is a map that gets
    marked as used without going out (one map lost from a library of ~485),
    instead of a map going out twice in front of the audience.
    """
    row = pick_row(rows)
    if row is None:
        print(f"SKIPPING: every active map was posted within the last {HARD_MIN_DAYS} days. "
              f"Add maps rather than repeat.")
        return False
    img = os.path.join(POSTS_DIR, row["filename"])
    text = trim(short_caption(row))
    mid = row.get("map_id") or row["filename"]

    if "--dry-run" in sys.argv:
        print(f"WOULD POST: [{mid}] {row['filename']}\nCaption: {text}")
        return False

    # --- 1. claim the ID, durably, before anything goes out -----------------
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    claim = {
        "last_posted": stamp,
        "times_posted": str(int(row["times_posted"] or 0) + 1),
    }
    if not state_store.update_csv_row(
            "content_database.csv", "map_id", mid, claim,
            f"claim: map {datetime.date.today().isoformat()}"):
        print(f"SKIPPING this slot: could not record the claim on {mid}, so posting it "
              f"would risk a repeat. Nothing was posted.")
        return False
    row.update(claim)          # keep the in-memory copy consistent for this run

    # --- 2. now post; the claim already stands ------------------------------
    media_id = upload_media(session, img)
    resp = x_post(session, CREATE_POST, json={"text": text, "media": {"media_ids": [str(media_id)]}})
    post_id = resp.json()["data"]["id"]

    # --- 3. annotate with the live post id (best effort; the lock is already safe)
    note = f"posted {datetime.date.today().isoformat()} id {post_id}"
    row["notes"] = f"{row['notes']}; {note}" if row["notes"] else note
    state_store.update_csv_row(
        "content_database.csv", "map_id", mid, {"notes": row["notes"]},
        f"log: map {datetime.date.today().isoformat()}")

    print(f"Posted [{mid}] {row['filename']} -> https://x.com/forummapping/status/{post_id}")
    return True


def load_database():
    """Prefer the remote copy of the database; fall back to the checkout."""
    if state_store.available():
        remote = state_store.read_csv("content_database.csv")
        if remote:
            rows, fields = remote
            print(f"database: read {len(rows)} rows from origin/main (authoritative)")
            return rows, fields
        print("database: could not read origin/main — using the checkout")
    with open(DB_PATH, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader), reader.fieldnames


def main():
    session = oauth()

    if "--check" in sys.argv:
        r = session.get(ME)
        print(r.status_code, r.text[:300])
        sys.exit(0 if r.ok else 1)

    # Read the database from the remote branch when we can. The runner's
    # checkout is a snapshot from job-start and may already be behind another
    # run's stamps; trusting it is how a "posted" map looks unposted.
    rows, fieldnames = load_database()

    # Spacing is handled by the workflow cron (every 2h), not here. The 7-day
    # no-repeat rule in pick_row() still applies and is unrelated to spacing.
    # Exactly one map per run, never a catch-up batch (Milan, 2026-10-20): a missed
    # cron means a missed slot, not two posts later. slots_missed() is kept but unused.
    n = 1
    if n > 1:
        print(f"catching up: {n} map slots elapsed since the last post")
    posted = skipped_dupes = 0
    for i in range(n):
        if i:
            time.sleep(SPACING_SECONDS)
        try:
            if not post_one(session, rows, fieldnames):
                break
        except DuplicatePost:
            # The claim for that map is already saved (it happened before the X
            # call), so it won't be picked again. Move on to the next slot instead
            # of losing the rest of this catch-up batch to one already-posted map.
            skipped_dupes += 1
            continue
        posted += 1
    extra = f", {skipped_dupes} skipped as duplicates" if skipped_dupes else ""
    print(f"done: {posted} map(s) posted{extra}")


if __name__ == "__main__":
    main()
