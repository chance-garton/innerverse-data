"""Read-only: rebuild members' free-chapter lists (Plus Free Chapters JSON) from
the free Chapters JSON by aligning the free and Plus transcripts.

For each listed row it maps every free chapter start onto the Plus clock using
shared 5-word phrases between the two transcripts, calibrated against the
chapters both lists already share by title. Nothing is written to Airtable;
the plan goes to chapter-align-out/plan.json for review.
"""
import json, os, re, statistics, sys, urllib.parse, urllib.request

BASE, TABLE = "appg1ujebSIw7TyFW", "tbl8lZF3m1yZZ1hcQ"
TOKEN = os.environ["AIRTABLE_TOKEN"]
ROWS = set(json.load(open("data/chapter-align-rows.json")))
FIELDS = ["Slug", "Chapters JSON", "Plus Free Chapters JSON", "Plus Chapters JSON",
          "Transcript File", "Plus Transcript File", "Audio Offset Seconds"]


def get(url, auth=True):
    h = {"User-Agent": "innerverse-chapter-align"}
    if auth:
        h["Authorization"] = "Bearer " + TOKEN
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=120) as r:
        return r.read()


def records():
    out, off = [], None
    while True:
        q = [("fields[]", f) for f in FIELDS] + [("pageSize", "100")]
        if off:
            q.append(("offset", off))
        d = json.loads(get("https://api.airtable.com/v0/%s/%s?%s" % (BASE, TABLE, urllib.parse.urlencode(q))))
        out += [r for r in d["records"] if r["id"] in ROWS]
        off = d.get("offset")
        if not off:
            return out


STAMP = re.compile(r"\((?:(\d+):)?(\d+):(\d+(?:\.\d+)?)\)")


def norm(w):
    return re.sub(r"[^a-z0-9]", "", w.lower().replace("’", "'"))


CUE = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:[.,]\d+)?)\s*-->\s*(?:(\d+):)?(\d+):(\d+(?:[.,]\d+)?)", re.M)


def cue_words(txt):
    out = []
    hits = list(CUE.finditer(txt))
    for k, m in enumerate(hits):
        g = m.groups()
        t0 = int(g[0] or 0) * 3600 + int(g[1]) * 60 + float(g[2].replace(",", "."))
        t1 = int(g[3] or 0) * 3600 + int(g[4]) * 60 + float(g[5].replace(",", "."))
        end = hits[k + 1].start() if k + 1 < len(hits) else len(txt)
        lines = [l for l in txt[m.end():end].splitlines() if l.strip() and not l.strip().isdigit()]
        seg = re.sub(r"<[^>]+>", " ", " ".join(lines))
        ws = [w for w in (norm(x) for x in seg.split()) if w]
        for i, w in enumerate(ws):
            out.append((t0 + (t1 - t0) * i / max(1, len(ws)), w))
    # rolling captions repeat words: drop a word equal to one of the previous 12
    ded = []
    for t, w in out:
        if len(ded) >= 3 and any(ded[-j][1] == w for j in range(1, 2)):
            continue
        ded.append((t, w))
    return ded


def words(txt):
    """List of (time, word): each stamp's text spread evenly to the next stamp."""
    if CUE.search(txt):
        return cue_words(txt)
    lead = re.compile(r"^(?:\d+\t)?(?:(\d+):)?(\d+):(\d\d(?:\.\d+)?)[ \t]+(\S.*)$", re.M)
    if len(lead.findall(txt)) > 20 and not STAMP.search(txt[:2000]):
        txt = lead.sub(lambda m: "(%s:%s:%s) %s" % (m.group(1) or "0", m.group(2), m.group(3), m.group(4)), txt)
    hits = list(STAMP.finditer(txt))
    out = []
    for k, m in enumerate(hits):
        h, mi, s = m.groups()
        t0 = int(h or 0) * 3600 + int(mi) * 60 + float(s)
        end = hits[k + 1].start() if k + 1 < len(hits) else len(txt)
        nxt = hits[k + 1] if k + 1 < len(hits) else None
        if nxt:
            h2, m2, s2 = nxt.groups()
            t1 = int(h2 or 0) * 3600 + int(m2) * 60 + float(s2)
        else:
            t1 = None
        seg = txt[m.end():end]
        # drop a trailing speaker header like "speaker-0" before the next stamp
        ws = [norm(w) for w in seg.split()]
        ws = [w for w in ws if w]
        if not ws:
            continue
        span = (t1 - t0) if (t1 and t1 > t0) else len(ws) * 0.4
        for i, w in enumerate(ws):
            out.append((t0 + span * i / len(ws), w))
    return out


def grams(ws, n=5):
    d = {}
    for i in range(len(ws) - n + 1):
        g = " ".join(w for _, w in ws[i:i + n])
        d.setdefault(g, []).append(ws[i][0])
    return {g: v[0] for g, v in d.items() if len(v) == 1}


def pairs(fw, pw):
    gf, gp = grams(fw), grams(pw)
    return sorted((gf[g], gp[g]) for g in gf if g in gp)


def mapt(P, t):
    """Plus time for free time t, from phrases just after t (chapter content)."""
    for lo, hi in ((0, 90), (0, 180), (-60, 0)):
        d = [tp - tf for tf, tp in P if t + lo <= tf <= t + hi]
        if len(d) >= 5:
            med = statistics.median(d)
            close = [x for x in d if abs(x - med) <= 8]
            if len(close) >= 0.6 * len(d):
                return t + med, len(d)
    return None, 0


def hms(s):
    s = int(round(s))
    return "%d:%02d:%02d" % (s // 3600, s % 3600 // 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def main():
    os.makedirs("chapter-align-out", exist_ok=True)
    plan = []
    for r in records():
        f = r["fields"]
        slug = f.get("Slug")
        item = {"slug": slug, "rid": r["id"], "flags": []}
        plan.append(item)
        try:
            A = json.loads(f.get("Chapters JSON") or "[]")
            B = json.loads(f.get("Plus Free Chapters JSON") or "[]")
            PC = json.loads(f.get("Plus Chapters JSON") or "[]")
            ft = (f.get("Transcript File") or [{}])[0]
            pt = (f.get("Plus Transcript File") or [{}])[0]
            if not ft.get("url"):
                raise ValueError("missing free transcript")
            ftx = get(ft["url"], False).decode("utf-8-sig", "replace")
            if pt.get("url"):
                ptx = get(pt["url"], False).decode("utf-8-sig", "replace")
            else:
                raise ValueError("missing plus transcript")
            head = lambda t: [l.strip()[:70] for l in t.splitlines() if l.strip()][:6]
            item["fhead"], item["phead"] = head(ftx), head(ptx)
            item["files"] = [ft.get("filename"), pt.get("filename")]
            fw, pw = words(ftx), words(ptx)
            item["words"] = [len(fw), len(pw)]
            P = pairs(fw, pw)
            item["phrasePairs"] = len(P)
            bt = {b["title"]: b["seek"] for b in B}
            anchors = [(a["seek"], bt[a["title"]]) for a in A if a["title"] in bt and a["seek"] > 0]
            # clock difference between the free chapter seeks and the free transcript
            best = (None, 1e9)
            for c in range(-400, 401, 2):
                errs = []
                for s, p in anchors:
                    m, _ = mapt(P, s + c)
                    if m is not None:
                        errs.append(abs(m - p))
                if len(errs) >= max(2, len(anchors) // 2):
                    cost = statistics.median(errs)
                    if cost < best[1] - 0.5 or (abs(cost - best[1]) <= 0.5 and abs(c) < abs(best[0])):
                        best = (c, cost)
            c = best[0] if best[0] is not None else int(f.get("Audio Offset Seconds") or 0) * -1
            if best[0] is None:
                item["flags"].append("no anchors to calibrate; used audio offset")
            item["clock"] = c
            item["anchorMedianErr"] = None if best[0] is None else round(best[1], 1)
            pstart = min([x["seek"] for x in PC] or [1e9])
            new, dropped = [], []
            for a in A:
                m, n = mapt(P, a["seek"] + c) if a["seek"] > 0 else (0.0, 99)
                old = bt.get(a["title"])
                if old is not None and m is not None and abs(m - old) > 45:
                    item["flags"].append("anchor '%s' kept at %s, transcript says %s" % (a["title"][:40], old, round(m)))
                if old is not None:
                    seek, src = old, "kept"
                elif m is not None:
                    seek, src = int(round(m)), "mapped"
                else:
                    dropped.append(a["title"])
                    continue
                new.append({"seek": seek, "time": hms(seek), "title": a["title"], "src": src, "n": n})
            if any(new[i]["seek"] >= new[i + 1]["seek"] for i in range(len(new) - 1)):
                item["flags"].append("seeks out of order")
            inside = [x["title"] for x in new if x["src"] == "mapped" and pstart <= x["seek"] < pstart + 30]
            if inside:
                item["flags"].append("mapped chapter at members' section start: %s" % inside)
            item["new"] = new
            item["dropped"] = dropped
            item["oldTitles"] = [b["title"] for b in B]
        except Exception as e:
            item["flags"].append("error: %s" % e)
        print(slug, item.get("clock"), item.get("anchorMedianErr"), len(item.get("new", [])),
              "dropped", len(item.get("dropped", [])), item["flags"])
    json.dump(plan, open("chapter-align-out/plan.json", "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
