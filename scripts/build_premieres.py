#!/usr/bin/env python3
"""Build youtube-premieres.json: the InnerVerse YouTube premieres that are still to come or
playing right now, for the premiere card at the top of the website's /links page (Chance,
2026-12-21: the promo clips say "link in bio", so the bio link has to show the next premiere).
Normally there is one at a time.

Sources, no key or token needed:
  1. The channel's long-form uploads feed. A premiere is listed there as soon as it is
     scheduled, before it plays: https://www.youtube.com/feeds/videos.xml?playlist_id=UULF<channel id without UC>
     The live-streams feed (UULV) is read too, so a scheduled live stream counts the same way.
  2. Each new video's own page, which says whether it is still to come ("liveBroadcastDetails"
     with a start and no end), playing now ("isLiveNow"), or done (it has an end time).

Writes {"premieres": [{id, title, url, at, live, thumb, minutes, slug}], "updated"}, soonest first. "at" is
the start time in UTC. "minutes" is the video's length when known (2026-12-22, Chance: each card comes
down a little while after its premiere ends), from, in this order:
  1. data/premiere-lengths.json, a hand fix: {"<video id>": minutes}
  2. the episode whose Airtable "Video URL" is this video (episodes/<slug>.json "Duration", "1h 9m")
  3. the video's own page, which gives the length once the premiere has started
YouTube does not give a premiere's length before it starts. "slug" names the episode's page on the
website (/episodes/<slug>) when the episode is in episodes-index.json with this video as its "Video URL";
the home page's premiere cards link there (2026-12-22, Chance: both premieres on the home page too). The file is only rewritten when a premiere is added, moved, starts or ends,
so the website (which rebuilds when this repo gets a new commit) rebuilds only then.

Safe by design: if YouTube cannot be read, the file keeps what it had, minus anything whose
start is more than STALE_HOURS ago. A page is read from its player data (ytInitialPlayerResponse), else
from its schema.org startDate/endDate tags; a page with neither (since 2026-12 YouTube shows visitors from
data centres a sign-in check for videos that can already be played, though not for a premiere still to
come) keeps what it said last time, and the log says why in plain words. A premiere is dropped once the
website has taken its card down (20 minutes after its end, or 3 hours after its start with no length),
also when its page could not be read.
"""
import glob
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANNEL = "UCrqPdnXaoZ18JoXSXN5MjjA"
FEEDS = ["https://www.youtube.com/feeds/videos.xml?playlist_id=UULF" + CHANNEL[2:],   # long-form uploads
         "https://www.youtube.com/feeds/videos.xml?playlist_id=UULV" + CHANNEL[2:]]   # live streams
OUT = os.path.join(ROOT, "youtube-premieres.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
LOOK = 5          # the newest entries of each feed whose pages are read (a premiere is scheduled days ahead, not months)
STALE_HOURS = 6   # an entry this long past its start is dropped, also when YouTube cannot be read
AFTER_MIN = 20    # as the website: a card comes down this long after its premiere ends
UNKNOWN_HOURS = 3 # or this long after its start when its length is unknown
LENGTHS = os.path.join(ROOT, "data", "premiere-lengths.json")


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


def utc(s):
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def minutes_of(text):
    """"1h 9m", "40m", "1:09:00" or a number of minutes, as whole minutes; None when unreadable."""
    t = str(text or "").strip().lower()
    if re.fullmatch(r"\d+", t):
        return int(t)
    m = re.fullmatch(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?", t)
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d\d)", t)
    if m:
        return int(m.group(1) or 0) * 60 + int(m.group(2)) + (1 if int(m.group(3)) >= 30 else 0)
    return None


def episode_rows():
    """{video id: (minutes or None, slug or None)} from the episodes' Airtable rows (Video URL, Duration).
    The slug is kept only for an episode with a page on the website (listed in episodes-index.json)."""
    pages = {e.get("slug") for e in load(os.path.join(ROOT, "episodes-index.json"), {}).get("episodes", [])}
    out = {}
    for path in glob.glob(os.path.join(ROOT, "episodes", "*.json")):
        if path.endswith("_corpus.json"):
            continue
        f = load(path, {}).get("fields") or {}
        m = re.search(r"(?:youtu\.be/|[?&]v=|/live/|/embed/)([\w-]{11})", f.get("Video URL") or "")
        if not m:
            continue
        slug = os.path.basename(path)[:-5]
        mins, had = minutes_of(f.get("Duration")), out.get(m.group(1), (None, None))
        out[m.group(1)] = (mins or had[0], slug if slug in pages else had[1])
    return out


def read_feed(url):
    """The newest video ids in a feed, newest first."""
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    root = ET.fromstring(get(url))
    return [e.findtext("yt:videoId", "", ns) for e in root.findall("a:entry", ns) if e.findtext("yt:videoId", "", ns)]


def player_response(h):
    """The page's ytInitialPlayerResponse as a dict, or None."""
    m = re.search(r"ytInitialPlayerResponse\s*=\s*\{", h)
    if not m:
        return None
    try:
        return json.JSONDecoder().raw_decode(h, m.end() - 1)[0]
    except ValueError:
        return None


def why_unread(h, pr):
    """Why a page gave nothing to go on, in plain words, for the log."""
    ps = (pr or {}).get("playabilityStatus") or {}
    reason = str(ps.get("reason") or "")
    if "not a bot" in reason or "not a bot" in h:
        return "YouTube asked for a sign-in (its check on visitors from data centres)"
    if "consent.youtube.com" in h:
        return "YouTube's cookie consent page"
    if not pr:
        return "no player data in the page (%d bytes)" % len(h)
    return "player data without the video (%s%s)" % (ps.get("status") or "no status", ": " + reason if reason else "")


def read_page(vid):
    """None when the video is not a premiere or live stream, or is over; else its state from its own page.
    Raises when the page says nothing either way (the caller then keeps what it knew)."""
    h = get("https://www.youtube.com/watch?v=" + vid)
    pr = player_response(h) or {}
    vd = pr.get("videoDetails") or {}
    if vd.get("videoId") not in (None, vid):
        vd = {}
    mf = (pr.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    title = vd.get("title") or (mf.get("title") or {}).get("simpleText") or ""
    secs = vd.get("lengthSeconds") or mf.get("lengthSeconds")
    lbd = mf.get("liveBroadcastDetails")
    if lbd is None and not (vd or mf):
        # No player data: the page's schema.org tags still carry a broadcast's start and end.
        start = re.search(r'itemprop="startDate" content="([^"]+)"', h)
        if start:
            end_ = re.search(r'itemprop="endDate" content="([^"]+)"', h)
            lbd = {"isLiveNow": False, "startTimestamp": start.group(1)}
            if end_:
                lbd["endTimestamp"] = end_.group(1)
        t = re.search(r'<meta name="title" content="([^"]*)"', h)
        if t:
            title = title or t.group(1).replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"')
        if lbd is None:
            raise RuntimeError(why_unread(h, pr))
    if not lbd:
        return None                      # a plain upload
    if lbd.get("endTimestamp"):
        return None                      # already over
    live = bool(lbd.get("isLiveNow"))
    at = utc(lbd.get("startTimestamp"))
    slate = (((pr.get("playabilityStatus") or {}).get("liveStreamability") or {}).get("liveStreamabilityRenderer") or {})
    sched = ((slate.get("offlineSlate") or {}).get("liveStreamOfflineSlateRenderer") or {}).get("scheduledStartTime")
    if not sched:
        m = re.search(r'"scheduledStartTime":"(\d+)"', h)
        sched = m.group(1) if m else None
    if sched and not live:
        at = datetime.fromtimestamp(int(sched), timezone.utc)
    if not at:
        return None
    t = re.search(r'"url":"(https://i\.ytimg\.com/vi(?:_webp)?/%s/maxresdefault\.(?:jpg|webp)[^"]*)"' % re.escape(vid), h)
    thumb = json.loads('"' + t.group(1) + '"') if t else "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid
    p = {"id": vid, "title": re.sub(r"\s*[\u2013\u2014]\s*", ", ", title).strip(),
         "url": "https://www.youtube.com/watch?v=" + vid, "at": iso(at), "live": live, "thumb": thumb}
    if secs and str(secs).isdigit() and int(secs) > 60:     # 0 until the premiere starts
        p["minutes"] = round(int(secs) / 60)
    return p


def gone(p):
    """When the website takes a premiere's card down (the same rule as /links and the home page):
    20 minutes after it ends, or 3 hours after its start when its length is unknown."""
    at = utc(p.get("at"))
    if not at:
        return None
    return at + (timedelta(minutes=p["minutes"] + AFTER_MIN) if p.get("minutes") else timedelta(hours=UNKNOWN_HOURS))


def main():
    old = load(OUT, {"premieres": []})
    now = datetime.now(timezone.utc)
    fresh = lambda p: (utc(p.get("at")) or now) > now - timedelta(hours=STALE_HOURS)
    ids, failed = [], 0
    for url in FEEDS:
        try:
            ids += [v for v in read_feed(url)[:LOOK] if v not in ids]
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("feed failed:", url, e, file=sys.stderr)
    if failed == len(FEEDS):
        # YouTube cannot be read: keep what we had, minus anything long past.
        found = [p for p in old.get("premieres", []) if fresh(p)]
    else:
        had = {p["id"]: p for p in old.get("premieres", [])}
        found, unread = [], {}
        for vid in ids:
            try:
                p = read_page(vid)
            except Exception as e:  # noqa: BLE001
                unread.setdefault(str(e), []).append(vid)
                p = had.get(vid)          # keep what it said last time; tried again next run
            if p and fresh(p):
                found.append(p)
        for why, vids in unread.items():
            # Seen since 2026-12: YouTube shows visitors from data centres a sign-in check instead of a video
            # that can already be played, but still serves the page of a premiere that has not started. So
            # new premieres are still found; a page that cannot be read keeps what it said last time.
            print("%d of %d video pages could not be read (%s): %s" % (len(vids), len(ids), why, " ".join(vids)),
                  file=sys.stderr)
        if failed:                        # a feed that could not be read: keep what it had last time
            found += [p for v, p in had.items() if v not in ids and fresh(p)]
    # The length, for taking the card down after the premiere ends: a hand fix, then the episode's
    # Airtable row, then what the page said.
    hand = {k: minutes_of(v) for k, v in load(LENGTHS, {}).items() if not k.startswith("_")}
    rows = episode_rows()
    for p in found:
        row_mins, slug = rows.get(p["id"], (None, None))
        mins = hand.get(p["id"]) or row_mins or p.get("minutes")
        if mins:
            p["minutes"] = mins
        else:
            p.pop("minutes", None)
        # The episode's page on the website, for the home page's premiere cards.
        if slug:
            p["slug"] = slug
        else:
            p.pop("slug", None)
    # Over on the website already (20 minutes after its end, or 3 hours after its start): drop it here too,
    # also when its page could not be read to say so.
    found = [p for p in found if not gone(p) or now < gone(p)]
    found.sort(key=lambda p: p["at"])
    for p in found:
        print(("LIVE NOW " if p["live"] else "upcoming ") + p["at"] + "  " + p["id"] + "  "
              + (str(p["minutes"]) + " min  " if p.get("minutes") else "length unknown  ") + p["title"])
    if not found:
        print("No premiere coming up.")
    if found == old.get("premieres"):
        print("No change.")
        return
    note = ("YouTube premieres still to come or playing now, soonest first (scripts/build_premieres.py). "
            "The website's /links page and home page show each one until it is over.")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"_note": note, "premieres": found, "updated": iso(now)}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print("Wrote", OUT)


if __name__ == "__main__":
    main()
