"""Order for episodes dated the same day: the later YouTube premiere counts as newer.

The indexes only carry a date. An episode leaves youtube-premieres.json once its
premiere is over, so each start time is kept in premiere-times.json ({slug: UTC start}),
which build-index.yml commits with the indexes. An episode with no known premiere
time sorts after those that have one; among themselves they keep the order they had.
"""
import json

CURRENT = "youtube-premieres.json"
KEPT = "premiere-times.json"


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def newest_first_key():
    """Sort key for sort(key=..., reverse=True). Also saves any new premiere time."""
    kept = _load(KEPT)
    times = dict(kept)
    for p in _load(CURRENT).get("premieres", []):
        if p.get("slug") and p.get("at"):
            times[p["slug"]] = p["at"]
    if times != kept:
        with open(KEPT, "w", encoding="utf-8") as fh:
            json.dump(times, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.write("\n")
    return lambda e: (e.get("date") or "", times.get(e.get("slug"), ""))
