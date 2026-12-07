#!/usr/bin/env python3
"""Forummapping newsletter engine.

Sends the next article from newsletter/queue/ via the Buttondown API,
then moves it to newsletter/sent/.

Article file format (markdown with a simple header block):
---
subject: The subject line
header_image: https://commons.wikimedia.org/wiki/Special:FilePath/Example.jpg?width=800
header_caption: Caption shown under the image
---
Body markdown...

Usage:
  python3 automation/send_newsletter.py --dry-run
  python3 automation/send_newsletter.py
"""
import os, sys, glob, shutil, requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(REPO, "newsletter", "queue")
SENT = os.path.join(REPO, "newsletter", "sent")
API = "https://api.buttondown.com/v1/emails"

FOOTER = (
    "\n\n---\n\n*You're reading **Lines & Legends**, the Forummapping newsletter — "
    "the lines that move the world, and the legends behind them. Follow "
    "[@forummapping on X](https://x.com/forummapping) for daily history maps, "
    "and forward this email to a friend who loves history.*"
)


UA = {"User-Agent": "Forummapping-newsletter/1.1 (https://x.com/forummapping)"}   # Wikimedia asks for a descriptive UA
IMG_EXT = (".jpg", ".jpeg", ".png", ".svg", ".gif", ".webp")


def _unquote(v):
    """Front-matter values are sometimes written with quotes ("..."). Taken literally, a quoted
    header_image is not a URL and a quoted search becomes an exact-phrase search that finds
    nothing -- which is why the digests from mid-November on went out without a header picture."""
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1].strip()
    return v.replace('\\"', '"')


def parse(path):
    raw = open(path, encoding="utf-8").read()
    _, header, body = raw.split("---", 2)
    meta = {}
    for line in header.strip().splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = _unquote(v)
    return meta, body.strip()


def image_ok(url):
    try:
        r = requests.head(url, timeout=15, allow_redirects=True, headers=UA)
        if r.status_code in (403, 405) or not r.ok:          # some hosts refuse HEAD: try a real GET
            r = requests.get(url, timeout=20, allow_redirects=True, headers=UA, stream=True)
            r.close()
        return r.ok and "image" in r.headers.get("content-type", "")
    except requests.RequestException:
        return False


def _queries(query):
    words = query.replace('"', " ").split()
    seen = []
    for n in (len(words), 5, 3, 2):
        q = " ".join(words[:n])
        if q and q not in seen:
            seen.append(q)
    return seen


def commons_search(query):
    """Find a real image on Wikimedia Commons for the query, shortening it if nothing matches."""
    import urllib.parse
    for q in _queries(query):
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "list": "search", "srsearch": q,
                "srnamespace": 6, "srlimit": 8, "format": "json",
            }, headers=UA, timeout=20)
            for hit in r.json().get("query", {}).get("search", []):
                name = hit["title"].split(":", 1)[-1]
                if not name.lower().endswith(IMG_EXT):
                    continue
                url = ("https://commons.wikimedia.org/wiki/Special:FilePath/"
                       + urllib.parse.quote(name) + "?width=800")
                if image_ok(url):
                    return url
        except (requests.RequestException, ValueError):
            continue
    return None


def wikipedia_image(query):
    """Fallback: the lead image of the best-matching English Wikipedia article."""
    for q in _queries(query):
        try:
            r = requests.get("https://en.wikipedia.org/w/api.php", params={
                "action": "query", "generator": "search", "gsrsearch": q, "gsrlimit": 3,
                "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 800, "format": "json",
            }, headers=UA, timeout=20)
            pages = sorted(r.json().get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
            for pg in pages:
                url = (pg.get("thumbnail") or {}).get("source")
                if url and image_ok(url):
                    return url
        except (requests.RequestException, ValueError):
            continue
    return None


def main():
    key = os.environ.get("BUTTONDOWN_API_KEY")
    if not key:
        sys.exit("Missing BUTTONDOWN_API_KEY")

    files = sorted(glob.glob(os.path.join(QUEUE, "*.md")))
    if not files:
        print("Newsletter queue is empty — add more articles to newsletter/queue/.")
        return
    path = files[0]
    meta, body = parse(path)

    parts = []
    img = meta.get("header_image")
    if img and not image_ok(img):
        print(f"note: header image unavailable: {img}")
        img = None
    search = meta.get("header_image_search") or meta.get("header_caption") or meta.get("subject", "")
    if not img and search:
        img = commons_search(search)
        print(f"note: resolved via Commons search: {img}")
    if not img and search:
        img = wikipedia_image(search)
        print(f"note: resolved via Wikipedia lead image: {img}")
    if not img:
        print("::warning::newsletter going out WITHOUT a header image (none of the sources worked)")
    if img:
        parts.append(f"![{meta.get('header_caption','')}]({img})")
        if meta.get("header_caption"):
            parts.append(f"*{meta['header_caption']}*")
    parts.append(body)
    full_body = "\n\n".join(parts) + FOOTER

    if "--dry-run" in sys.argv:
        print(f"WOULD SEND: {meta['subject']}\n{full_body[:500]}...")
        return

    resp = requests.post(
        API,
        headers={"Authorization": f"Token {key}", "X-Buttondown-Live-Dangerously": "true"},
        json={"subject": meta["subject"], "body": full_body, "status": "about_to_send"},
        timeout=30,
    )
    if not resp.ok:
        sys.exit(f"Buttondown error {resp.status_code}: {resp.text[:300]}")

    os.makedirs(SENT, exist_ok=True)
    shutil.move(path, os.path.join(SENT, os.path.basename(path)))
    print(f"Sent: {meta['subject']}")


if __name__ == "__main__":
    main()
