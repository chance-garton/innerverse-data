#!/usr/bin/env python3
"""Transcripts made with Whisper for free /episodes pages that have no usable
filed transcript (part C of the transcript backfill, 2026-12-07).

Run by .github/workflows/transcripts-whisper.yml in three steps:

    python scripts/transcripts_whisper.py plan --count 40 --shards 10 --site site [--slugs a,b]
    python scripts/transcripts_whisper.py run --shard 3 --site site
    python scripts/transcripts_whisper.py collect --mode test|apply --out-dir art

plan     picks live free pages (slug in episodes-index.json) with no transcript
         yet (transcripts/<slug>.json here or data/transcripts/<slug>.json in the
         site repo), Chance Guest Spots left out, newest Publish Date first, and
         splits them into shards (plan.json). Everything it needs is in
         episodes/<slug>.json, so no token is used.
run      for each row of one shard: downloads the public free mp3 (the row's
         audio URL), transcribes it with faster-whisper, moves every time onto
         the video clock (video = audio minus Audio Offset Seconds, the same rule
         the site's player uses), lays it out in the block format the site's
         tools/episode-notes/build_transcript.py reads, builds the page JSON with
         it, applies the name fixes and runs the same checks as the filed-file
         backfill (scripts/transcripts_backfill.py), plus two Whisper checks:
         no line repeated over and over, and a sane number of words a minute.
collect  gathers the shards' results. mode apply copies each passing file to
         transcripts/<slug>.json; both modes write transcripts/_whisper_report.json
         (test writes the built files to _whisper_test/ instead).

Words are never rewritten: only the builder's FIXES and _name_fixes.json apply,
and an em or en dash Whisper prints becomes a comma.
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from transcripts_backfill import check, runtime_seconds, apply_fixes, HOST_NAMES, GUEST_SPOTS, MAX_STAMP_GAP  # noqa: E402

MODEL = os.environ.get("WHISPER_MODEL", "small.en")
PROFILE = os.environ.get("WHISPER_PROFILE", "fast")  # fast, or careful for a second pass
BLOCK_MIN = 25      # seconds: a block ends at the first sentence end after this
BLOCK_MAX = 60      # seconds: and always by this
PARA_WORDS = 120    # a paragraph break at the first sentence end after this many words
MIN_WPM = 70        # fewer words a minute than this over the runtime means missing speech
REPEAT_MAX = 4      # the same line this many times in a row means Whisper looped
FIRST_MAX_HEARD = 300   # Whisper's first time is measured, not guessed: a music intro is fine, five minutes is not
END_TOLERANCE_HEARD = 0.08  # last speech may sit an outro's length before the runtime


def clock(t):
    t = int(t)
    return "(%d:%02d:%02d)" % (t // 3600, t // 60 % 60, t % 60)


def load_rows(site):
    live = {e["slug"] for e in json.load(open("episodes-index.json", encoding="utf-8"))["episodes"]}
    rows = []
    for p in glob.glob("episodes/*.json"):
        if os.path.basename(p).startswith("_"):
            continue
        d = json.load(open(p, encoding="utf-8"))
        f = d.get("fields") or {}
        slug = f.get("Slug")
        if not slug or slug not in live:
            continue
        guests_by_id = d.get("_guestsById") or {}
        if isinstance(guests_by_id, str):
            guests_by_id = {}
        names = []
        for g in f.get("Guests") or []:
            n = ((guests_by_id.get(g) or {}).get("Name") or "").strip() if isinstance(g, str) else ""
            if n and n.lower() not in HOST_NAMES:
                names.append(n)
        rows.append({
            "slug": slug,
            "title": f.get("Title"),
            "date": f.get("Publish Date"),
            "duration": f.get("Duration"),
            "runtime": runtime_seconds(f.get("Duration")),
            "offset": float(f.get("Audio Offset Seconds") or 0),
            "audio": f.get("Acast Audio URL") or "",
            "shows": list(f.get("Show Categories") or []),
            "guests": names,
        })
    return rows


def has_transcript(site, slug):
    return (os.path.exists(os.path.join("transcripts", slug + ".json"))
            or os.path.exists(os.path.join(site, "data", "transcripts", slug + ".json")))


def cmd_plan(args):
    rows = load_rows(args.site)
    if args.slugs.strip():
        want = [s.strip() for s in args.slugs.split(",") if s.strip()]
        by = {r["slug"]: r for r in rows}
        queue = [by[s] for s in want if s in by]
        missing = [s for s in want if s not in by]
        if missing:
            print("not live, skipped:", ", ".join(missing))
    else:
        queue = [r for r in rows if GUEST_SPOTS not in r["shows"] and not has_transcript(args.site, r["slug"])]
        queue.sort(key=lambda r: (r["date"] or "0000", r["slug"]), reverse=True)
        queue = queue[:args.count]
    # Spread long and short episodes over the shards: longest first, dealt round robin.
    order = sorted(queue, key=lambda r: -(r["runtime"] or 0))
    shards = [[] for _ in range(max(1, args.shards))]
    for i, r in enumerate(order):
        shards[i % len(shards)].append(r)
    shards = [s for s in shards if s]
    json.dump({"shards": shards}, open("plan.json", "w", encoding="utf-8"), indent=1)
    matrix = list(range(len(shards)))
    print("%d rows in %d shards" % (len(queue), len(shards)))
    for r in queue:
        print("  %s %s %s offset %s" % (r["date"], r["slug"], r["duration"], r["offset"]))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write("matrix=%s\n" % json.dumps(matrix))
            fh.write("rows=%d\n" % len(queue))


def download(url, dest):
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "innerverse-transcripts"})
            with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as fh:
                shutil.copyfileobj(r, fh, 1 << 20)
            return
        except Exception:
            if attempt == 4:
                raise
            time.sleep(5 * 2 ** attempt)


CHUNK = 1800  # seconds of audio decoded and transcribed at a time, so a 6 hour show fits in memory


def transcribe(model, path, guests):
    import numpy as np
    prompt = "The InnerVerse podcast with Chance Garton."
    if guests:
        prompt += " Guest: " + ", ".join(guests) + "."
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                                  check=True, capture_output=True, text=True).stdout.strip() or 0)
    out, t = [], 0.0
    while t < length:
        pcm = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", str(t), "-t", str(CHUNK), "-i", path,
                              "-f", "s16le", "-ac", "1", "-ar", "16000", "-"], check=True, stdout=subprocess.PIPE).stdout
        audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        del pcm
        if PROFILE == "careful":
            # Second pass for rows the fast pass failed: a more sensitive voice
            # detector (quiet guests), and Whisper skips text it "hears" in
            # silence longer than 2 s, the usual cause of a looped line.
            segs, _ = model.transcribe(audio, beam_size=1, condition_on_previous_text=False, vad_filter=True,
                                       vad_parameters={"threshold": 0.3, "min_silence_duration_ms": 1000,
                                                       "speech_pad_ms": 400},
                                       word_timestamps=True, hallucination_silence_threshold=2.0,
                                       initial_prompt=prompt)
        else:
            segs, _ = model.transcribe(audio, beam_size=1, condition_on_previous_text=False, vad_filter=True,
                                       initial_prompt=prompt)
        for s in segs:
            txt = s.text.strip()
            if txt:
                out.append((t + s.start, t + s.end, txt))
        del audio
        t += CHUNK
    return out, length


def layout(segs):
    """Whisper segments (already on the video clock) to the builder's block text."""
    blocks, cur, t0 = [], [], None
    for start, end, txt in segs:
        if t0 is None:
            t0 = start
        cur.append(txt)
        ends = re.search(r"[.?!\"”]$", txt)
        if (end - t0 >= BLOCK_MIN and ends) or end - t0 >= BLOCK_MAX:
            blocks.append((t0, cur))
            cur, t0 = [], None
    if cur:
        blocks.append((t0, cur))
    lines = []
    for t, parts in blocks:
        lines.append(clock(t))
        para, words = [], 0
        for p in parts:
            para.append(p)
            words += len(p.split())
            if words >= PARA_WORDS and re.search(r"[.?!\"”]$", p):
                lines.append(" ".join(para))
                lines.append("")
                para, words = [], 0
        if para:
            lines.append(" ".join(para))
        lines.append("")
    return "\n".join(lines), [b[0] for b in blocks]


def looped(segs):
    run, last = 1, None
    for _, _, txt in segs:
        key = re.sub(r"\W+", " ", txt.lower()).strip()
        run = run + 1 if key and key == last else 1
        last = key
        if run >= REPEAT_MAX:
            return txt
    return None


def cmd_run(args):
    plan = json.load(open("plan.json", encoding="utf-8"))
    rows = plan["shards"][args.shard]
    builder = os.path.join(args.site, "tools", "episode-notes", "build_transcript.py")
    fixes_all = {}
    if os.path.exists("transcripts/_name_fixes.json"):
        fixes_all = json.load(open("transcripts/_name_fixes.json", encoding="utf-8"))
    from faster_whisper import WhisperModel
    model = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    os.makedirs("out", exist_ok=True)
    for r in rows:
        slug, item = r["slug"], dict(r)
        item["model"] = MODEL
        item["profile"] = PROFILE
        t_start = time.time()
        try:
            if "audio.innerversepodcast.com" not in r["audio"]:
                raise ValueError("no free audio URL on the row")
            with tempfile.TemporaryDirectory() as tmp:
                mp3 = os.path.join(tmp, "a.mp3")
                download(r["audio"], mp3)
                segs, audio_len = transcribe(model, mp3, r["guests"])
                item["audioSeconds"] = round(audio_len)
                off = r["offset"]
                segs = [(max(0.0, s - off), e - off, t.replace("—", ", ").replace("–", ", ").replace(" ,", ","))
                        for s, e, t in segs if e - off > 0]
                if not segs:
                    raise ValueError("Whisper heard no speech")
                text, starts = layout(segs)
                norm = os.path.join(tmp, "norm.txt")
                built = os.path.join(tmp, "out.json")
                open(norm, "w", encoding="utf-8").write(text)
                runtime = r["runtime"]
                last_stamp = starts[-1]
                edges = starts + [max(runtime or 0, segs[-1][1])]
                item["maxStampGap"] = round(max((b - a for a, b in zip(edges, edges[1:])), default=0))
                total = max(runtime or 0, last_stamp + 30)
                b = subprocess.run([sys.executable, "-I", builder, norm, str(total), built], capture_output=True, text=True)
                if b.returncode:
                    err = (b.stderr or b.stdout).strip().splitlines()
                    raise ValueError("build: " + (err[-1] if err else "failed"))
                paras = json.load(open(built, encoding="utf-8"))
            apply_fixes(paras, fixes_all.get("*", []) + fixes_all.get(slug, []))
            item["paragraphs"] = len(paras)
            item["words"] = sum(len(p["text"].split()) for p in paras)
            item["firstSeek"] = paras[0]["seek"] if paras else None
            item["lastSeek"] = paras[-1]["seek"] if paras else None
            # The filed-file checks, except that the first and last times are
            # measured here, so they get their own (looser) limits below.
            reasons = [x for x in check(paras, runtime, r["guests"])
                       if not x.startswith(("first paragraph starts", "ends at "))]
            if item["firstSeek"] is not None and item["firstSeek"] >= FIRST_MAX_HEARD:
                reasons.append("first speech at %ds" % item["firstSeek"])
            item["lastSpeech"] = round(segs[-1][1])
            if runtime and runtime - item["lastSpeech"] > END_TOLERANCE_HEARD * runtime:
                reasons.append("speech ends at %ds, %ds before the %ds runtime" % (
                    item["lastSpeech"], runtime - item["lastSpeech"], runtime))
            if item["maxStampGap"] > MAX_STAMP_GAP:
                reasons.append("a %ds stretch with no speech heard" % item["maxStampGap"])
            loop = looped(segs)
            if loop:
                reasons.append("Whisper repeated a line %d times (%s)" % (REPEAT_MAX, loop[:60]))
            if runtime and item["words"] < MIN_WPM * runtime / 60:
                reasons.append("only %d words a minute" % (item["words"] * 60 // runtime))
            item["status"] = "fail" if reasons else "pass"
            item["reasons"] = reasons
            json.dump(paras, open(os.path.join("out", slug + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
        except Exception as e:  # one bad row never stops the shard
            item["status"] = "fail"
            item["reasons"] = [str(e)[:300]]
        item["seconds"] = round(time.time() - t_start)
        json.dump(item, open(os.path.join("out", slug + ".meta.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("%-4s %s (%ss) %s" % (item["status"].upper(), slug, item["seconds"], "; ".join(item["reasons"])), flush=True)


def cmd_collect(args):
    metas = sorted(glob.glob(os.path.join(args.out_dir, "**", "*.meta.json"), recursive=True))
    dest_dir = "transcripts" if args.mode == "apply" else "_whisper_test"
    os.makedirs(dest_dir, exist_ok=True)
    results = []
    for m in metas:
        item = json.load(open(m, encoding="utf-8"))
        built = m[:-len(".meta.json")] + ".json"
        if os.path.exists(built) and (args.mode == "test" or item["status"] == "pass"):
            shutil.copy(built, os.path.join(dest_dir, item["slug"] + ".json"))
        results.append(item)
        print("%-4s %s %s" % (item["status"].upper(), item["slug"], "; ".join(item.get("reasons") or [])))
    # Keep earlier runs' results for rows this run did not touch.
    prev_path = os.path.join(dest_dir, "_whisper_report.json")
    if os.path.exists(prev_path):
        done = {r["slug"] for r in results}
        results += [r for r in json.load(open(prev_path, encoding="utf-8")).get("results", []) if r["slug"] not in done]
    report = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": args.mode,
        "model": MODEL,
        "passed": sum(1 for r in results if r["status"] == "pass"),
        "failed": sum(1 for r in results if r["status"] == "fail"),
        "results": results,
    }
    json.dump(report, open(os.path.join(dest_dir, "_whisper_report.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("passed %d, failed %d" % (report["passed"], report["failed"]))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--count", type=int, default=40)
    p.add_argument("--shards", type=int, default=10)
    p.add_argument("--slugs", default="")
    p.add_argument("--site", default="site")
    r = sub.add_parser("run")
    r.add_argument("--shard", type=int, required=True)
    r.add_argument("--site", default="site")
    c = sub.add_parser("collect")
    c.add_argument("--mode", choices=["test", "apply"], default="test")
    c.add_argument("--out-dir", default="art")
    args = ap.parse_args()
    {"plan": cmd_plan, "run": cmd_run, "collect": cmd_collect}[args.cmd](args)


if __name__ == "__main__":
    main()
