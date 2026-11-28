#!/usr/bin/env python3
"""Learn from the engage runs (Milan, 2026-11-29).

Every daily engage search archives what it saw, tagged by topic and format, and measures
how our own replies did. A rolling report turns that into a short "what the community
engages with" brief that the daily Claude task reads on Mondays.

  archive(items)        -> engage/history/YYYY-MM.jsonl  (one line per candidate, deduped)
  measure_replies(s)    -> state/engage_results.csv      (our replies, metrics at 2-7 days old)
  python3 automation/engage_insights.py report  -> reports/ENGAGE-REPORT.md

Cost: the archive uses data the search already returns ($0). Measuring our own replies is
an owned read ($0.001 each) -> about $0.01/day.
"""
import csv, datetime, glob, json, os, re, statistics, sys
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HIST = os.path.join(REPO, "engage", "history")
LOG = os.path.join(REPO, "state", "engage_log.csv")
RESULTS = os.path.join(REPO, "state", "engage_results.csv")
DB = os.path.join(REPO, "content_database.csv")
REPORT = os.path.join(REPO, "reports", "ENGAGE-REPORT.md")

TOPICS = {   # same families as content_database categories, plus what we see on the timeline
    "Empires & borders": r"empire|kingdom|border|territor|annex|partition|colon|dynasty|ottoman|habsburg|roman|byzant|mongol|soviet|ussr|yugoslav|prussia|austro|commonwealth",
    "Wars & conflicts": r"\bwar\b|wwi|ww1|ww2|wwii|battle|army|invasion|front\b|siege|military|conquest|napoleon",
    "Royal houses": r"\bking\b|\bqueen\b|royal|monarch|crown|throne|emperor|tsar|czar|pharaoh|sultan",
    "Religion & culture": r"relig|church|christian|catholic|orthodox|muslim|islam|jewish|hindu|buddh|god\b|temple|mosque|cathedral|culture|tradition",
    "Demographics & language": r"language|speak|dialect|population|ethnic|migrat|diaspora|census|surname|names?\b|people per",
    "Economy & society": r"gdp|economy|income|wage|salary|price|cost|rich|poor|tax|trade|export|industr|unemploy|money",
    "Flags & symbols": r"\bflag|coat of arms|emblem|anthem|symbol|motto",
    "Geography & nature": r"river|mountain|island|lake|sea\b|ocean|climate|forest|desert|volcan|earth|continent|capital|city|cities|largest|smallest",
    "Ancient & medieval": r"ancient|medieval|middle ages|bronze age|iron age|\b1[0-4]\d\d\b|\b[1-9]\d{2}\b ?(ad|bc)|greek|egypt|viking|celt",
    "Modern politics": r"elect|vote|president|minister|parliament|government|nato|\beu\b|policy|sanction",
}


def tag(text):
    t = text.lower()
    return [k for k, rx in TOPICS.items() if re.search(rx, t)] or ["Other"]


def features(t):
    text = t["text"]
    ent = t.get("entities") or {}
    media = len((t.get("attachments") or {}).get("media_keys") or [])
    created = t.get("created_at", "")
    return {
        "has_media": media > 0, "media_count": media,
        "has_link": bool(ent.get("urls")) and not all("x.com" in (u.get("expanded_url") or "") or "twitter.com" in (u.get("expanded_url") or "") for u in ent.get("urls", [])),
        "hashtags": len(ent.get("hashtags") or []),
        "mentions": len(ent.get("mentions") or []),
        "is_question": "?" in text,
        "length": len(re.sub(r"https?://\S+", "", text).strip()),
        "has_year": bool(re.search(r"\b1\d{3}\b|\b20[0-2]\d\b", text)),
        "has_number": bool(re.search(r"\d+%|\b\d{2,}\b", text)),
        "hour_utc": int(created[11:13]) if len(created) >= 13 else None,
        "weekday": datetime.datetime.fromisoformat(created.replace("Z", "+00:00")).strftime("%a") if created else "",
    }


def archive(raw_tweets, fetched_at):
    """raw_tweets: the API 'data' list (with attachments/entities)."""
    os.makedirs(HIST, exist_ok=True)
    path = os.path.join(HIST, fetched_at[:7] + ".jsonl")
    seen = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            seen = {json.loads(l)["tweet_id"] for l in f if l.strip()}
    n = 0
    with open(path, "a", encoding="utf-8") as f:
        for t in raw_tweets:
            if t["id"] in seen:
                continue
            m = t.get("public_metrics", {})
            rec = {"tweet_id": t["id"], "seen": fetched_at[:10], "created_at": t.get("created_at"),
                   "text": t["text"], "topics": tag(t["text"]),
                   "likes": m.get("like_count", 0), "reposts": m.get("retweet_count", 0),
                   "replies": m.get("reply_count", 0), "quotes": m.get("quote_count", 0),
                   "bookmarks": m.get("bookmark_count", 0), "impressions": m.get("impression_count", 0)}
            rec.update(features(t))
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    print(f"insights: archived {n} new candidate(s) -> {os.path.relpath(path, REPO)}")


def measure_replies(session):
    """Fetch metrics for our replies posted 2-7 days ago that are not measured yet."""
    if not os.path.exists(LOG):
        return
    done = set()
    if os.path.exists(RESULTS):
        with open(RESULTS, newline="", encoding="utf-8") as f:
            done = {r["reply_id"] for r in csv.DictReader(f)}
    today = datetime.date.today()
    todo = []
    with open(LOG, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["status"] != "posted" or not r["detail"].isdigit() or r["detail"] in done:
                continue
            age = (today - datetime.date.fromisoformat(r["date"])).days
            if 2 <= age <= 7:
                todo.append(r)
    if not todo:
        return
    resp = session.get("https://api.x.com/2/tweets", params={
        "ids": ",".join(r["detail"] for r in todo[:100]), "tweet.fields": "public_metrics"})
    if not resp.ok:
        print(f"insights: could not measure replies ({resp.status_code})"); return
    metrics = {t["id"]: t.get("public_metrics", {}) for t in resp.json().get("data", [])}
    db = {}
    if os.path.exists(DB):
        with open(DB, newline="", encoding="utf-8") as f:
            db = {r["map_id"]: r for r in csv.DictReader(f)}
    target_topics = {}
    for p in glob.glob(os.path.join(HIST, "*.jsonl")):
        with open(p, encoding="utf-8") as f:
            for l in f:
                if l.strip():
                    j = json.loads(l); target_topics[j["tweet_id"]] = "|".join(j["topics"])
    new = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["reply_id", "date", "target_id", "target_topics", "map_id", "map_category",
                        "likes", "replies", "reposts", "impressions", "profile_clicks_na", "measured"])
        for r in todo:
            m = metrics.get(r["detail"])
            if not m:
                continue
            w.writerow([r["detail"], r["date"], r["tweet_id"], target_topics.get(r["tweet_id"], ""),
                        r["map_id"], db.get(r["map_id"], {}).get("category", ""),
                        m.get("like_count", 0), m.get("reply_count", 0), m.get("retweet_count", 0),
                        m.get("impression_count", 0), "", today.isoformat()])
    print(f"insights: measured {len(metrics)} of our replies (~${0.001 * len(todo):.3f})")


def _load(days):
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    rows = []
    for p in sorted(glob.glob(os.path.join(HIST, "*.jsonl"))):
        with open(p, encoding="utf-8") as f:
            rows += [j for j in (json.loads(l) for l in f if l.strip()) if j["seen"] >= cutoff]
    return rows


def _med(xs):
    return int(statistics.median(xs)) if xs else 0


def report(days=30):
    rows = _load(days)
    lines = [f"# Engage report: what the community engages with (last {days} days)",
             f"_Generated {datetime.date.today().isoformat()} from {len(rows)} viral posts seen by the daily engage search._", ""]
    if not rows:
        lines.append("No data yet. The first rows arrive with tomorrow's search.")
    else:
        def table(title, groups):
            out = [f"## {title}", "", "| Group | Posts | Median likes | Median reposts | Median impressions |", "|---|---|---|---|---|"]
            for g, rs in sorted(groups.items(), key=lambda kv: -_med([r["likes"] for r in kv[1]])):
                out.append(f"| {g} | {len(rs)} | {_med([r['likes'] for r in rs])} | {_med([r['reposts'] for r in rs])} | {_med([r['impressions'] for r in rs])} |")
            return out + [""]
        by_topic = defaultdict(list)
        for r in rows:
            for t in r["topics"]:
                by_topic[t].append(r)
        lines += table("By topic", by_topic)
        fmt = defaultdict(list)
        for r in rows:
            fmt["image/video attached" if r["has_media"] else "text only"].append(r)
            fmt["asks a question" if r["is_question"] else "no question"].append(r)
            fmt["has a year" if r["has_year"] else "no year"].append(r)
            fmt["has numbers/%" if r["has_number"] else "no numbers"].append(r)
            fmt["external link" if r["has_link"] else "no external link"].append(r)
            fmt["hashtags" if r["hashtags"] else "no hashtags"].append(r)
            fmt["short (<100 chars)" if r["length"] < 100 else ("medium (100-200)" if r["length"] <= 200 else "long (>200)")].append(r)
        lines += table("By format", fmt)
        hrs = defaultdict(list)
        for r in rows:
            if r["hour_utc"] is not None:
                h = (r["hour_utc"] + 1) % 24          # Brussels (winter); close enough for buckets
                hrs[f"{h // 3 * 3:02d}-{h // 3 * 3 + 2:02d}h Brussels"].append(r)
        lines += table("By posting time (when the viral post was created)", hrs)
        lines += ["## Top 10 posts by likes", ""]
        for r in sorted(rows, key=lambda r: -r["likes"])[:10]:
            lines.append(f"- {r['likes']} likes, {r['reposts']} reposts [{', '.join(r['topics'])}] "
                         f"{'(media) ' if r['has_media'] else ''}https://x.com/i/status/{r['tweet_id']} -- "
                         + re.sub(r"\s+", " ", r["text"])[:140])
        lines.append("")
        top = sorted(((t, _med([r['likes'] for r in rs])) for t, rs in by_topic.items() if len(rs) >= 3 and t != "Other"),
                     key=lambda x: -x[1])[:3]
        media = _med([r['likes'] for r in fmt["image/video attached"]]), _med([r['likes'] for r in fmt["text only"]])
        q = _med([r['likes'] for r in fmt["asks a question"]]), _med([r['likes'] for r in fmt["no question"]])
        lines += ["## Signals for our content (automatic, check sample sizes)", ""]
        if top:
            lines.append("- Strongest topics right now: " + ", ".join(f"{t} (median {m} likes)" for t, m in top)
                         + ". Prefer these themes for threads, captions and engage targets.")
        if media[0] and media[1]:
            lines.append(f"- Posts with an image/video get median {media[0]} likes vs {media[1]} for text only.")
        if q[0] and q[1]:
            lines.append(f"- Posts asking a question: median {q[0]} likes vs {q[1]} without. "
                         + ("Consider ending more captions/thread openers with a question." if q[0] > q[1] else "Questions are not helping here."))
        lines.append("")
    # our replies
    lines += ["## How our replies did (measured 2-7 days after posting)", ""]
    if os.path.exists(RESULTS):
        with open(RESULTS, newline="", encoding="utf-8") as f:
            res = list(csv.DictReader(f))
        if res:
            imp = [int(r["impressions"] or 0) for r in res]
            lines.append(f"{len(res)} replies, median {_med(imp)} impressions, median {_med([int(r['likes'] or 0) for r in res])} likes.")
            lines += ["", "| Map category | Replies | Median impressions | Median likes |", "|---|---|---|---|"]
            g = defaultdict(list)
            for r in res:
                g[r["map_category"] or "?"].append(r)
            for k, rs in sorted(g.items(), key=lambda kv: -_med([int(r['impressions'] or 0) for r in kv[1]])):
                lines.append(f"| {k} | {len(rs)} | {_med([int(r['impressions'] or 0) for r in rs])} | {_med([int(r['likes'] or 0) for r in rs])} |")
        else:
            lines.append("No replies measured yet.")
    else:
        lines.append("No replies measured yet.")
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    open(REPORT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"insights: report -> {os.path.relpath(REPORT, REPO)} ({len(rows)} posts)")


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        report(int(sys.argv[2]) if len(sys.argv) > 2 else 30)
