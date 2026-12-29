#!/usr/bin/env python3
"""Is a report that comes once a day in yet? The clock (scheduler.yml) asks this every minute; clock.py HUNT says from when to when and how often.

  TOK=<the job's signed identity> python scripts/hunt.py 2026-12-29T12:33      prints the workflows to start now, one a line

It looks in the desk's own store, never at the exchange: a report that is in is not asked for again that day, one that is not is looked for again a few minutes
later. A day that is in is noted in /tmp, so the store is asked once more only when a new clock takes over."""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clock as CK   # noqa: E402

URL = os.environ.get("DESK_STORE_URL", "https://agritrade-desk.anirudh-p-doshi.workers.dev")
NOTE = Path(os.environ.get("HUNT_NOTE", "/tmp/hunted.json"))


def eod_in(j, d):
    """the whole set: the day's option chains of both exchanges, who holds what, and the funds' cash figures, with nothing refused"""
    c = (j.get("cash_hist") or {}).get(d) or {}
    return j.get("day") == d and len(j.get("chains") or {}) == 3 and d in (j.get("part_hist") or {}) and {"FII", "DII"} <= set(c) and not j.get("errors")


def flows_in(j, d):
    return bool(((j.get("daily") or {}).get(d) or {}).get("cash"))


def read(path):
    r = urllib.request.Request(f"{URL}/in/get/{path}", headers={"Authorization": "Bearer " + os.environ.get("TOK", ""), "Accept-Encoding": "gzip", "User-Agent": "agritrade-clock"})
    with urllib.request.urlopen(r, timeout=12) as a:
        b = a.read()
    if b[:2] == b"\x1f\x8b":
        import gzip
        b = gzip.decompress(b)
    return json.loads(b)


def todo(due, get):
    """[(workflow, day)] -> (to start, already in). The derivatives page is made from the exchange files: started once those are of the day and it is not"""
    go, done = [], []
    for w, d in due:
        if w == "india-eod.yml":
            ok = eod_in(get("indiaeod/india_eod.json"), d)
        elif w == "india-flows.yml":
            ok = flows_in(get("inflows/inflows.json"), d)
        else:
            v = get("indiaeod/india_deriv.json"); ok = v.get("eod_day") == d
            if not ok and get("indiaeod/india_eod.json").get("day") != d:
                continue
        (done if ok else go).append((w, d))
    return go, done


def main(a):
    due = CK.hunts(datetime.fromisoformat(a[0]).replace(tzinfo=timezone.utc))
    try:
        seen = json.loads(NOTE.read_text())
    except (OSError, ValueError):
        seen = {}
    due = [(w, d) for w, d in due if seen.get(w) != d]
    if not due:
        return
    kept = {}

    def get(p):
        if p not in kept:
            kept[p] = read(p)
        return kept[p]
    for x in due:      # one that cannot be asked is looked for at the source: a look too many is better than one too few
        try:
            go, done = todo([x], get)
        except Exception as e:
            print(f"{x[0]}: store not answering ({type(e).__name__})", file=sys.stderr); go, done = [x], []
        for w, _ in go:
            print(w)
        for w, d in done:
            seen[w] = d
    NOTE.write_text(json.dumps(seen))


if __name__ == "__main__":
    main(sys.argv[1:])
