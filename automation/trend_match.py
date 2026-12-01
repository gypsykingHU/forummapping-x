#!/usr/bin/env python3
"""Keyword matching between a piece of text (a viral post, a mention) and our map library.

Deliberately strict: the map's TITLE must name a place/person/year from the text, plus at least
one more clue anywhere in title/caption/region. Used by trend_watch.py (viral topics -> maps for
the feed) and mentions_reply.py (someone asks us for a map). No Claude, no API cost.
"""
import re

STOP = set("""the and for with from that this what when where which their there were have been into about
than then they them your more most very just like over only also some such many much each other these those
map maps history historical geography world country countries people today years year does dont doesnt
europe european europes america american asia africa please thanks thank anyone someone know show share
forummapping mapping cartography""".split())
# capitalised at the start of a sentence but not names
COMMON = set("""origin origins some various countries country places place people most every which what where when
here there this that these those their they after before during since until largest smallest biggest
history historical first last best worst only other another many more less ever never top new old
""".split())
BLOCK = re.compile(r"\b(kill\w*|dead|death\w*|died|dies|murder\w*|shoot\w*|bomb\w*|attack\w*|massacre|genocide|"
                   r"terror\w*|war crime\w*|rape\w*|abuse\w*|victim\w*|hostage\w*|crash\w*|disaster\w*|earthquake|"
                   r"flood\w*|election\w*|vote\w*|trump|biden|harris|maga|democrat\w*|republican\w*|gaza|israel\w*|"
                   r"palestin\w*|hamas|netanyahu|putin|zelensk\w*|immigra\w*|migrant\w*|refugee\w*|nsfw|onlyfans|giveaway|"
                   r"crypto|airdrop|promo\w*|discount)\b", re.I)


def tokens(text):
    text = re.sub(r"@\w+|https?://\S+|#", " ", text)
    names = {w.lower() for w in re.findall(r"\b[A-Z][a-z]{3,}\b", text)} - STOP - COMMON
    years = set(re.findall(r"\b1[0-9]{3}\b|\b20[0-2][0-9]\b", text))
    words = {w for w in re.findall(r"[a-z]{4,}", text.lower())} - STOP
    return names, years, words


def score(text, row, need=2):
    names, years, words = tokens(text)
    title = row["title"].lower()
    hay = f"{row['title']} {row.get('caption', '')} {row.get('region', '')}".lower()
    t_hit = sum(1 for n in names if re.search(rf"\b{re.escape(n)}", title)) + sum(1 for y in years if y in title)
    a_hit = sum(1 for n in names if re.search(rf"\b{re.escape(n)}", hay)) + sum(1 for y in years if y in hay)
    w_hit = sum(1 for w in words if re.search(rf"\b{re.escape(w)}\b", title))
    if t_hit >= 1 and (a_hit + w_hit) >= need:
        return 4 * t_hit + 2 * a_hit + w_hit
    return 0


def best_maps(text, rows, n=3, min_score=9, need=2):
    """Top-n matching active maps (not OWID), best first. [] if nothing clearly matches."""
    scored = []
    for r in rows:
        if r.get("status") != "active" or r["filename"].startswith("owid-"):
            continue
        s = score(text, r, need)
        if s >= min_score:
            scored.append((s, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:n]]


def topic_key(text, row):
    """Stable short key for 'what this is about' (first name/year shared by text and map title)."""
    names, years, _ = tokens(text)
    title = row["title"].lower()
    for y in sorted(years):
        if y in title:
            return y
    for n in sorted(names):
        if re.search(rf"\b{re.escape(n)}", title):
            return n
    return row["map_id"]
