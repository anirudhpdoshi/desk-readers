"""CBOT futures settlements minutes after the close, from Massive (repository secret MASSIVE_API_KEY, sent in a header).

Owner, Dec 21 2026: "Prices as they do come 15-20 mins after market close … use other source, we can't be waiting."
Massive's session aggregates carry the exchange settlement (`settlement_price`) once CBOT publishes it (~2:35 pm ET for grains).
Checked Dec 21: Dec 16-18 values equal the official settlements the desk already holds (ZCH27 4.4125, ZSF27 12.7125, ZSK28 12.33).

Every curve contract of corn, soybeans and wheat -> DATA.grains.<g>.settle_official = {date, px, src "CBOT settlement via Massive …"},
then ud_grains.apply_official() carries it into the curve, roll legs, quotes and fan. The key's plan allows ~5 calls a minute,
so calls are spaced and the desk's own contracts go first; a later run fills whatever is still missing.
Options on futures are not on this plan: option settlements still come from the IBKR evening run.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ud_common import TOR  # noqa: E402
import ud_grains  # noqa: E402
from ibkr_px import trade_date  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.massive.com/futures/v1/aggs/"
SPACING = 12.5          # seconds between calls (5 a minute)
BUDGET = 9 * 60         # seconds per run
SRC = "CBOT settlement via Massive"


def session_date(now):
    """The CBOT session whose settlement should exist now: today from 2:30 pm ET on a trade date, else the previous trade
    date. Trade dates follow the app's CBOT grain calendar (market-hours.js via ibkr_px), so holidays such as Dec 25 or a
    Monday with no day session are skipped instead of asking Massive for a settlement that does not exist."""
    d = now.date()
    if not (trade_date(d) and now.hour * 60 + now.minute >= 14 * 60 + 30):
        d -= timedelta(days=1)
    while not trade_date(d):
        d -= timedelta(days=1)
    return d.isoformat()


def ticker(code):
    """Desk code ZCH27 -> Massive ticker ZCH7 (one-digit year)."""
    return code[:-2] + code[-1]


def order(g):
    """Contracts the desk shows first (roll legs, option underlyings), then the rest of the curve."""
    out = []
    for c in [r.get("contract") for r in (g.get("roll") or [])[:3]] + [(g.get(l) or {}).get("contract") for l in ("near", "far")] + [c.get("contract") for c in g.get("curve") or []]:
        if c and c not in out:
            out.append(c)
    return out


def fetch(code, day, key, get=requests.get):
    """Settlement of `code` for session `day` (YYYY-MM-DD) in $/bu, or None if not published yet."""
    start = (datetime.fromisoformat(day) - timedelta(days=6)).date().isoformat()
    for attempt in (0, 1):
        r = get(BASE + ticker(code), headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                params={"resolution": "1session", "window_start.gte": start, "sort": "window_start.desc", "limit": 5}, timeout=30)
        if r.status_code == 429 and not attempt:
            time.sleep(61); continue
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        for row in r.json().get("results") or []:
            if row.get("session_end_date") == day and row.get("settlement_price"):
                return round(float(row["settlement_price"]) / 100.0, 4)      # cents -> $/bu
        return None
    raise RuntimeError("rate limited")


def run(D, key, now=None, get=requests.get, sleep=time.sleep, budget=BUDGET):
    now = now or datetime.now(TOR)
    day = session_date(now)
    t0, calls, wrote, miss = time.monotonic(), 0, [], []
    for k in ("corn", "soybeans", "wheat"):
        g = D["grains"][k]
        O = g.get("settle_official") or {}
        if O.get("date") and O["date"] > day:
            continue
        have = dict(O.get("px") or {}) if O.get("date") == day and str(O.get("src", "")).startswith(SRC) else {}
        ref = {c.get("contract"): c.get("settle") for c in g.get("curve") or []}
        new = {}
        for code in order(g):
            if code in have or code not in ref:
                continue
            if time.monotonic() - t0 > budget:
                miss.append(code); continue
            if calls:
                sleep(SPACING)
            calls += 1
            try:
                v = fetch(code, day, key, get)
            except Exception as e:
                print(f"  {code}: {e}"); miss.append(code); continue
            if v is None:
                miss.append(code); continue
            r = ref.get(code)
            if not r or abs(v / float(r) - 1) > 0.03:
                print(f"  {code} {day}: settlement {v} vs stored {r} — left out"); miss.append(code); continue
            new[code] = v
        if new:
            px = {**have, **new}
            g["settle_official"] = {"date": day, "px": px, "src": f"{SRC}, read {now.strftime('%b %d %Y %-I:%M %p')} ET"}
            ud_grains.apply_official(g)
            try:      # fan, averages and EMAs on the settlement, so they stay consistent with their own closes
                ud_grains.refan(g)
            except Exception as e:
                print(f"  {k} fan not rebuilt ({type(e).__name__}); the next refresh rebuilds it")
            wrote.append(f"{k} {len(new)}")
    print(f"settlements {day}: wrote {', '.join(wrote) or 'nothing'}; {calls} calls" + (f"; not yet: {' '.join(miss)}" if miss else ""))
    return wrote, miss


def main():
    key = os.environ.get("MASSIVE_API_KEY", "")
    if not key:
        sys.exit("MASSIVE_API_KEY is not set")
    p = ROOT / "data.json"
    doc = json.loads(p.read_text())
    wrote, _ = run(doc["DATA"], key)
    if wrote:
        doc["DATA"].setdefault("meta", {}).setdefault("asof", {})["settles_official"] = datetime.now(TOR).isoformat(timespec="seconds")
        p.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
