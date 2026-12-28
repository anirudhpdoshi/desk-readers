#!/usr/bin/env python3
"""Candles (open, high, low, close) for the Heiken Ashi charts (owner, Dec 28 2026: "Add this chart type and follow the built in logic across indices and
commodity") -> on the `pnf` branch, read only when that chart is opened:

  ha_<id>.json     d = daily candles, ten years; h = two-hour candles, two years. The page makes the weekly candles out of the days
  ha5_<id>.json    5-minute candles, 20 trading days

Two-hour candles start with the session: 9:15 in Mumbai, 9:30 in New York for the stock indexes, even hours in New York for futures. What is left of a session after its
last full candle (3:15 in Mumbai, 3:30 for the US indexes, 2:00 for the CBOT markets) is kept with k = 0: the method does not count it as a candle, but a stop can be hit in it.
Futures: the contract the desk prices from the day trading moved over to it; before that the nearest contract, with the contract changes taken out where the desk knows them.
Nothing is estimated. Runs inside pnf_bars.py, so Yahoo is asked once for both charts."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC, NY, IST = timezone.utc, ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")
CBOT = ("corn", "soybeans", "wheat", "soymeal", "soyoil")
DAYS5, KEEP_H, STEP = 20, 740, 120


def clean(rows):
    """[[minute, o, h, l, c, v]] with whole candles only: the high and the low always hold the open and the close"""
    out = []
    for t, o, h, l, c, v in rows:
        if not all(x == x and x > 0 for x in (o, h, l, c)):
            continue
        out.append([t, o, max(o, h, l, c), min(o, h, l, c), c, v])
    return out


def candles(frame, div=1.0):
    """the rows of a Yahoo frame"""
    n = lambda x: float(x) if x is not None else float("nan")
    return clean([int(t.timestamp() // 60), n(r["Open"]) / div, n(r["High"]) / div, n(r["Low"]) / div, n(r["Close"]) / div, int(n(r.get("Volume")) if n(r.get("Volume")) == n(r.get("Volume")) else 0)] for t, r in frame.iterrows())


def slot(t, k, grp):
    """the first minute of the two-hour candle a minute belongs to, and whether that candle counts (1) or is the short rest of a session (0)"""
    z = IST if grp == "in" else NY; e = datetime.fromtimestamp(t * 60, UTC).astimezone(z); m = e.hour * 60 + e.minute
    base = {"in": 555, "ix": 570}.get(grp, 0); s = base + (m - base) // STEP * STEP; off = m - s
    short = s >= 915 if grp == "in" else s >= 930 if grp == "ix" else k in CBOT and s >= 840 and s < 960
    return t - off, 0 if short else 1


def two_hours(rows, k, grp):
    """two-hour candles out of shorter ones"""
    out = []
    for t, o, h, l, c, v in rows:
        s, n = slot(t, k, grp)
        if out and out[-1][0] == s:
            q = out[-1]; q[2], q[3], q[4], q[5] = max(q[2], h), min(q[3], l), c, q[5] + v
        else:
            out.append([s, o, h, l, c, v, n])
    return out


def taken_over(own, near, n=5, share=0.5):
    """the first day from which the contract itself trades at least half of what the nearest one does, for good; both = [[date, contracts]]. When it has not yet taken
    over: the last day both have, so the price level is the desk's own"""
    O, N = dict(own), dict(near); days = sorted(set(O) & set(N))
    if not days:
        return None
    since = days[0]
    for i, d in enumerate(days):
        w = days[max(0, i - n + 1):i + 1]
        if sum(O[x] for x in w) < share * sum(N[x] for x in w) or not sum(O[x] for x in w):
            since = days[min(i + 1, len(days) - 1)]
    return since


def mend(days, hours, day_of):
    """a day that Yahoo gives as one price (thin nearest contracts of platinum, palladium, silver) takes its open, high, low and close from that day's shorter candles"""
    H = {}
    for r in hours:
        q = H.setdefault(day_of(r[0]), [r[1], r[2], r[3], r[4]]); q[1], q[2], q[3] = max(q[1], r[2]), min(q[2], r[3]), r[4]
    return [[r[0]] + H[r[0]] + [r[5]] if r[2] == r[3] and r[0] in H and H[r[0]][1] > H[r[0]][2] else r for r in days]


def real_from(rows, n=60, most=0.1):
    """the rows from which on no sixty candles in a row hold more than a tenth of candles without a high and a low"""
    f = [1 if r[2] == r[3] else 0 for r in rows]; cut = 0
    for i in range(n, len(rows) + 1):
        if sum(f[i - n:i]) > most * n:
            cut = i - 1
    while cut and cut < len(rows) and f[cut]:
        cut += 1
    return rows[cut:]


def scale(rows, f):
    return [[r[0]] + [round(x * f, 6) for x in r[1:5]] + list(r[5:]) for r in rows]


def join(old, own, since, day):
    """the contract itself from the day trading moved over to it, the nearest contract before, brought to the same level on the day they meet"""
    if not since or not own:
        return old, None
    tail = [r for r in own if day(r[0]) >= since]; O = {day(r[0]): r[4] for r in old}; T = {day(r[0]): r[4] for r in tail}
    meet = next((d for d in sorted(T) if d in O), None)
    if not tail or not meet:
        return (tail or old), None
    return scale([r for r in old if day(r[0]) < since], T[meet] / O[meet]) + tail, since


def merge(old, new, keep=None):
    d = {r[0]: r for r in old or []}; d.update({r[0]: r for r in new}); k = sorted(d)
    return [d[x] for x in k if keep is None or x >= k[-1] - keep]


def pack(rows, dec):
    """short lists instead of a row a candle: t the steps of the time, o the open against the last close, and h, l, c against the open, in the last decimal"""
    f, out, lt, lc = 10 ** dec, {"t": [], "o": [], "h": [], "l": [], "c": []}, 0, 0
    if rows and len(rows[0]) > 6:
        out["k"] = [i for i, r in enumerate(rows) if not r[6]]
    for r in rows:
        o, h, l, c = (round(x * f) for x in r[1:5]); out["t"].append(r[0] - lt); out["o"].append(o - lc); out["h"].append(h - o); out["l"].append(o - l); out["c"].append(c - o); lt, lc = r[0], c
    return out


def unpack(p, dec):
    f, out, t, c = 10 ** dec, [], 0, 0; short = set((p or {}).get("k") or [])
    for i, (a, b, h, l, d) in enumerate(zip(*[(p or {}).get(x) or [] for x in "tohlc"])):
        t += a; o = c + b; c = o + d; out.append([t, o / f, (o + h) / f, (o - l) / f, c / f, 0] + ([0 if i in short else 1] if "k" in (p or {}) else []))
    return out


def last_days(rows, n, day):
    d = sorted({day(r[0]) for r in rows})[-n:]
    return [r for r in rows if d and day(r[0]) >= d[0]]
