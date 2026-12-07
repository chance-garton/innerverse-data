#!/usr/bin/env python3
"""Build shorts.json: every YouTube Short on the InnerVerse channel, each matched to
its full episode, for the Reels feed in the app and on the website.

Sources, no key or token needed:
  1. The channel's Shorts feed (the last 15 Shorts):
     https://www.youtube.com/feeds/videos.xml?playlist_id=UUSH<channel id without UC>
  2. data/shorts-seed.json, every Short on the channel as of 2026-12-06.
  3. data/shorts-work.json, what the last run read, so a Short once listed is never dropped
     because it fell off the end of the feed.

Each Short's own page gives its title, date, length and description, and the
"related video" button Chance sets in YouTube Studio ("Full episode in the related
video"). That video is looked up in episodes/<slug>.json ("Video URL") to find the
episode. When a Short has no related video, a guest name in its title or description
is matched to that guest's nearest episode (marked match "guest"). Hand fixes in
data/shorts-overrides.json win over both.

Safe by design: if YouTube cannot be reached at all, shorts.json is left exactly as
it was. A Short whose page fails keeps what it had and is tried again next run.
"""
import glob
import html
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANNEL = "UCrqPdnXaoZ18JoXSXN5MjjA"
FEED = "https://www.youtube.com/feeds/videos.xml?playlist_id=UUSH" + CHANNEL[2:]
OUT = os.path.join(ROOT, "shorts.json")
WORK = os.path.join(ROOT, "data", "shorts-work.json")  # what each page said last time, for the next run
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
MAX_PAGES = int(os.environ.get("SHORTS_MAX_PAGES", "220"))  # page reads per run
RECHECK_DAYS = 7  # a Short with no episode yet is looked at again after this long, while under 60 days old


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
                                               "Cookie": "CONSENT=YES+1; SOCS=CAI"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def yt_id(url):
    m = re.search(r"(?:youtu\.be/|[?&]v=|/live/|/shorts/|/embed/)([\w-]{11})", url or "")
    return m.group(1) if m else ""


def clean_title(t):
    # hashtags are for YouTube search, not for a card: a run of them at the end goes ("#shorts #astrology"),
    # one inside the sentence keeps its word ("What #Plants and #Herbs" reads "What Plants and Herbs")
    t = (t or "").strip()
    t = re.sub(r"(?:[\s,]*#\w+)+[\s,]*$", "", t)
    t = re.sub(r"#(\w+)", r"\1", t)
    t = re.sub(r"\s*[–—]\s*", ", ", t)  # no em or en dashes reach a card
    return re.sub(r"\s{2,}", " ", t).strip(" ,")


def read_feed():
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
          "m": "http://search.yahoo.com/mrss/"}
    root = ET.fromstring(get(FEED))
    out = []
    for e in root.findall("a:entry", ns):
        vid = e.findtext("yt:videoId", "", ns)
        if not vid:
            continue
        g = e.find("m:group", ns)
        out.append({"id": vid, "title": e.findtext("a:title", "", ns),
                    "date": e.findtext("a:published", "", ns),
                    "desc": g.findtext("m:description", "", ns) if g is not None else ""})
    return out


def read_page(vid):
    """Title, date, length, description and related video from the Short's own page."""
    h = get("https://www.youtube.com/shorts/" + vid)
    # parts of the page are JavaScript-escaped JSON
    flat = h.replace("\\x22", '"').replace("\\x7b", "{").replace("\\x7d", "}").replace("\\/", "/").replace("\\x3d", "=")
    info = {}
    m = re.search(r'reelCarouselButtonViewModel.{0,2500}?"watchEndpoint":\{"videoId":"([\w-]{11})"', flat, re.S)
    info["related"] = m.group(1) if m and m.group(1) != vid else ""
    m = re.search(r'"publishDate":"([^"]+)"', h)
    if m:
        info["date"] = m.group(1)
    m = re.search(r'"lengthSeconds":"(\d+)"', h)
    if m:
        info["seconds"] = int(m.group(1))
    m = re.search(r'"videoDetails":\{"videoId":"%s","title":"((?:[^"\\]|\\.)*)"' % re.escape(vid), h)
    if m:
        info["title"] = json.loads('"' + m.group(1) + '"')
    m = re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"', h)
    if m:
        info["desc"] = json.loads('"' + m.group(1) + '"')
    if not info.get("title") and not info.get("date"):
        raise RuntimeError("page had no video details (blocked or removed)")
    return info


def day_gap(a, b):
    try:
        return abs((datetime.fromisoformat((a or "")[:10]) - datetime.fromisoformat((b or "")[:10])).days)
    except ValueError:
        return 99999


def iso_utc(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def main():
    old = load(OUT, {"shorts": []})
    have = {s["id"]: s for s in load(WORK, {}).get("shorts", [])}
    seed = load(os.path.join(ROOT, "data/shorts-seed.json"), {}).get("ids", [])
    over = load(os.path.join(ROOT, "data/shorts-overrides.json"), {}).get("shorts", {})

    # episodes: which slug owns each YouTube video, and the guest list for the fallback
    index = load(os.path.join(ROOT, "episodes-index.json"), {}).get("episodes", [])
    listed = {e["slug"]: e for e in index}
    # members-only episodes with no free page (Inner Circle): a Short can link there too (2026-12-07)
    plus_only = {}
    for e in load(os.path.join(ROOT, "plus-index.json"), {}).get("episodes", []):
        if e.get("slug") and e["slug"] not in listed and (e.get("freeSlug") or e["slug"]) not in listed:
            plus_only[e["slug"]] = dict(e, title=re.sub(r"\s*\(PLUS\)\s*$", "", e.get("title") or ""))
    by_video = {}
    for f in glob.glob(os.path.join(ROOT, "episodes", "*.json")):
        slug = os.path.basename(f)[:-5]
        if slug.startswith("_"):
            continue
        fl = load(f, {}).get("fields") or {}
        v = yt_id(fl.get("Video URL") or "")
        if not v:
            continue
        # two files can share a video (an old alias); the one in the index wins
        if v not in by_video or (slug in listed and by_video[v] not in listed):
            by_video[v] = slug

    try:
        feed = read_feed()
    except Exception as e:  # noqa: BLE001
        print("Shorts feed failed:", e)
        feed = []
    if not feed and not have and not seed:
        print("No feed and no earlier list; leaving shorts.json alone.")
        return 0

    for f in feed:
        s = have.setdefault(f["id"], {"id": f["id"]})
        s.setdefault("title", f["title"])
        s.setdefault("date", f["date"])
        s.setdefault("desc", f["desc"])
    for vid in seed:
        have.setdefault(vid, {"id": vid})

    now = datetime.now(timezone.utc)
    pages = fails = 0

    # a "related video" that is not one of the episodes is YouTube's own suggestion, not Chance's link
    def has_episode(x):
        return bool(x.get("related")) and x["related"] in by_video
    for s in sorted(have.values(), key=lambda x: x.get("date") or "9999", reverse=True):
        checked = iso_utc(s.get("checked") or "")
        made = iso_utc(s.get("date") or "")
        due = (not checked) or (not has_episode(s) and made and now - made < timedelta(days=60)
                                and now - checked > timedelta(days=RECHECK_DAYS))
        if not due or pages >= MAX_PAGES:
            continue
        pages += 1
        try:
            info = read_page(s["id"])
        except Exception as e:  # noqa: BLE001
            fails += 1
            print("page failed", s["id"], e)
            if fails >= 8 and fails == pages:
                print("YouTube pages are not answering; stopping page reads for this run.")
                break
            continue
        s.update({k: v for k, v in info.items() if v not in (None, "")})
        s["related"] = info.get("related", "")
        s["checked"] = now_iso()
        time.sleep(0.4)
    print("pages read:", pages, "failed:", fails)

    # guests for the fallback match, longest names first so "Dr. Greg Little" beats "Greg"
    guests = {}
    for e in index:
        for g in e.get("guests") or []:
            if len(g) >= 6 and g.lower() != "chance garton":
                guests.setdefault(g, []).append(e)

    rows = []
    for s in have.values():
        if not s.get("title") and not s.get("date"):
            continue  # never read yet; it shows once its page has been read
        o = over.get(s["id"], {})
        if o.get("hide"):
            continue
        ep, how = "", ""
        if "episode" in o:
            ep, how = o["episode"], "hand"
        elif s.get("related") and s["related"] in by_video:
            ep, how = by_video[s["related"]], "related"
        else:
            desc = s.get("desc", "")
            # a link to the full episode in the description (YouTube or the site)
            for v in re.findall(r"(?:youtu\.be/|[?&]v=|/live/|/embed/)([\w-]{11})", desc):
                if v in by_video:
                    ep, how = by_video[v], "link"
                    break
            if not ep:
                for sl in re.findall(r"innerversepodcast\.com/(?:episodes|plus)/([\w-]+)", desc):
                    if sl in listed:
                        ep, how = sl, "link"
                        break
            if not ep:
                text = (s.get("title", "") + " " + desc).lower()
                made = (s.get("date") or "")[:10]
                for g in sorted(guests, key=len, reverse=True):
                    if re.search(r"\b" + re.escape(g.lower()) + r"\b", text):
                        ep, how = min(guests[g], key=lambda e: day_gap(e.get("date"), made))["slug"], "guest"
                        break
        e = (listed.get(ep) or plus_only.get(ep)) if ep else None
        # a Short about Biofield Tuning sessions with no episode leads to the sessions page instead
        txt = (s.get("title", "") + " " + s.get("desc", "")).lower()
        sessions = bool(o.get("sessions")) or ((not e) and "biofield" in txt and bool(
            re.search(r"\b(book|booking|session|sessions|calendly|ceremony|discount|code)\b", txt)))
        rows.append({
            "id": s["id"],
            "title": clean_title(s.get("title", "")),
            "date": (s.get("date") or "")[:10],
            "seconds": s.get("seconds") or 0,
            "episode": ep if e else "",
            "episodeTitle": e["title"] if e else "",
            "match": how if e else "",
            "sessions": sessions,
            **({"plusOnly": True} if e and ep in plus_only else {}),
        })
    rows.sort(key=lambda r: (r["date"], r["id"]), reverse=True)

    # keep the working fields (related, checked, desc) for the next run
    keep = []
    for s in sorted(have.values(), key=lambda x: x.get("date") or "", reverse=True):
        keep.append({k: s[k] for k in ("id", "title", "date", "seconds", "desc", "related", "checked") if k in s})

    out = {"generated": now_iso(), "count": len(rows), "matched": sum(1 for r in rows if r["episode"]),
           "shorts": rows}
    if not rows:
        print("Nothing could be read; leaving shorts.json alone.")
        return 0
    if old.get("shorts") and len(rows) < len(old["shorts"]) * 0.8:
        print("New list is much shorter than the old one (%d vs %d); not writing." % (len(rows), len(old["shorts"])))
        return 1
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0, separators=(",", ":"))
        f.write("\n")
    with open(WORK, "w", encoding="utf-8") as f:
        json.dump({"shorts": keep}, f, ensure_ascii=False, indent=0, separators=(",", ":"))
        f.write("\n")
    print("shorts:", out["count"], "matched to an episode:", out["matched"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
