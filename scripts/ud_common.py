"""Shared plumbing for the desk data blocks: paths, time zone, run clock, HTTP get and the helpers more than one area uses.

Split out of update_data.py (Nov 2026). Functions were moved unchanged; update_data.py re-exports every name, so
`import update_data as U; U.<name>` keeps working. The run clock lives in ud_common.NOW (read here as UDC.NOW) so the
live loop can advance it for every module at once.
"""

import argparse, csv, io, json, os, re, statistics, sys, time, traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo

import requests


ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data.json"
TOR = ZoneInfo("America/Toronto")
UA = {"User-Agent": "agritrade-desk/1.0 (+https://github.com/anirudhpdoshi/desk-readers)"}
NOW = datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(TOR).isoformat(timespec="seconds")


import prior_close as PC  # noqa: E402  (one prior close per contract)
from desknet import redact, SECRET_ENV  # noqa: E402,F401  (shared: every job redacts the same secrets)


def get(url, headers=None, **kw):
    r = requests.get(url, headers={**UA, **(headers or {})}, timeout=25, **kw)
    r.raise_for_status()
    return r


def yf():
    from yfix import yf as y      # imported lazily so blocks without Yahoo still run if it is missing
    return y


def yahoo_last(symbol, interval="5m"):
    """(last price, bar time UTC, previous close) from Yahoo intraday bars."""
    t = yf().Ticker(symbol)
    h = t.history(period="2d", interval=interval)
    if PC.is_fx(symbol) and len(h):      # not the copies of Friday's last price that Yahoo adds over the weekend
        h = h[[PC.fx_trading(i.to_pydatetime()) for i in h.index]]
    if h.empty:
        raise RuntimeError(f"no bars for {symbol}")
    last_ts = h.index[-1].to_pydatetime().astimezone(timezone.utc)
    d = t.history(period="7d", interval="1d")
    prev = None
    if len(d) >= 2:
        # previous session's close = the last daily bar dated before the latest bar's date
        days = [i for i in d.index if i.date() < h.index[-1].date()]
        prev = float(d.loc[days[-1], "Close"]) if days else float(d["Close"].iloc[-2])
        day = h.index[-1].date()
        try:
            if symbol.endswith("=F"):   # the quoted contract's own previous close, never the expired month's (Brent read -5.84 % on Dec 23 2026)
                own = PC.contract_prev(yf(), symbol, day)
                if own and (not days or own[1] >= days[-1].date().isoformat()):
                    prev = own[2]
            elif PC.is_fx(symbol):      # FX and the dollar index: the day ends at 5 pm New York, the same prior close as World Markets
                by = PC.sessions_from_bars(PC.frame_bars(h), timezone.utc, fx=True)
                if len(by) >= 2:
                    prev = by[sorted(by)[-2]][3]
            elif days and not PC.is_future(symbol):   # a session the daily series skipped: its last intraday bar
                rows, add = PC.add_sessions([(i.date().isoformat(), float(d.loc[i, "Close"])) for i in days], h["Close"], h.index.tz or timezone.utc)
                if add and rows[-1][0] == add[-1]:
                    prev = rows[-1][1]
        except Exception as e:
            print(f"  {symbol}: prior close from the daily series ({type(e).__name__})")
    return float(h["Close"].iloc[-1]), last_ts, prev


def pctile(values, x):
    vals = [v for v in values if v is not None]
    return round(100.0 * sum(1 for v in vals if v <= x) / len(vals), 1) if vals else None


def valet(path):
    return get("https://www.bankofcanada.ca/valet/" + path).json()


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None  # BLS prints "-" for months it never published


# FRED's CSV service answers runners in ~10 s per series (Dec 10-12 2026), so the ~40 series of the macro block, read one after
# another, overran the block's 150 s limit every run and macro / US states stopped updating. Series are now fetched in parallel
# up front (fred_prefetch) and _fred reads them from this per-run cache; a series that failed in the prefetch raises the same
# error when read, so one slow source still costs one wait, not two.
_FRED_CACHE = {}               # (id, start) -> (monotonic time, rows or exception); entries live FRED_TTL_S so the live loop re-reads
FRED_TTL_S = 300
FRED_WORKERS = int(os.environ.get("FRED_WORKERS", "6"))


def _fred_ids(sid):
    """The plain FRED ids a series spec needs ("TOTALSL:1000/PI" -> TOTALSL, PI)."""
    return [x.split(":")[0] for x in sid.split("/")]


def _fred_cached(sid, start):
    e = _FRED_CACHE.get((sid, start))
    return e[1] if e and time.monotonic() - e[0] < FRED_TTL_S else None


_FRED_V2 = None


def fred_v2_file():
    """fred.json as scripts/fred_v2.py saved it (FRED API v2, key in a header, run by fred-sync.yml), or {}."""
    global _FRED_V2
    if _FRED_V2 is None:
        import desk_files
        _FRED_V2 = desk_files.maybe("fred", "fred.json") or {}
    return _FRED_V2


def _fred_v2(sid, start, max_age_h=None):
    F = fred_v2_file()
    S = (F.get("series") or {}).get(sid)
    if not S:
        return None
    if max_age_h is not None:
        try:
            if NOW - datetime.fromisoformat(F["updated_at"]) > timedelta(hours=max_age_h):
                return None
        except Exception:
            return None
    return [(d, float(v)) for d, v in S["d"] if d >= start]


def _fred_fetch(sid, start):
    """FRED series observations from `start`: FRED API v2 snapshot (fred.json) when it is under 36 h old, else the public
    graph CSV, else any older snapshot. The graph CSV has refused GitHub's runners since Dec 18 2026 (Akamai 403)."""
    hit = _fred_v2(sid, start, max_age_h=36)
    if hit:
        return hit
    try:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
        rows = list(csv.reader(io.StringIO(get(url).text)))
        return [(r[0], float(r[1])) for r in rows[1:] if len(r) > 1 and _num(r[1]) is not None]
    except Exception:
        old = _fred_v2(sid, start)
        if old:
            return old
        raise


def parallel(fn, items, workers=None, deadline_s=None):
    """[(item, result or exception)] with fn run over items on a small thread pool. Never waits for stragglers when the
    calling block is stopped by its time limit (threads are left to finish their own 25 s HTTP timeout). With deadline_s,
    returns after that many seconds with what has finished; the rest come back as TimeoutError."""
    from concurrent.futures import ThreadPoolExecutor
    items = list(items)
    if not items:
        return []
    ex = ThreadPoolExecutor(max_workers=max(1, min(workers or FRED_WORKERS, len(items))))
    out, end = [], (time.monotonic() + deadline_s) if deadline_s else None
    try:
        futs = [(it, ex.submit(fn, it)) for it in items]
        for it, f in futs:
            try:
                out.append((it, f.result(timeout=None if end is None else max(0.0, end - time.monotonic()))))
            except Exception as e:
                out.append((it, e))   # includes TimeoutError for work still running at the deadline
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out


def fred_prefetch(sids, start, workers=None):
    """Fetch every FRED series in `sids` (specs as used by _fred) at once into the per-run cache."""
    ids = sorted({i for s in sids for i in _fred_ids(s) if _fred_cached(i, start) is None})
    t0 = time.monotonic()
    res = parallel(lambda i: _fred_fetch(i, start), ids, workers)
    for i, r in res:
        _FRED_CACHE[(i, start)] = (time.monotonic(), r)
    bad = [i for i, r in res if isinstance(r, Exception)]
    if ids:
        print(f"  FRED: {len(ids) - len(bad)}/{len(ids)} series in {time.monotonic() - t0:.0f} s" + (f"; failed {bad[:8]}" if bad else ""), flush=True)
    return bad


def _fred(sid, start):
    if "/" in sid:   # calculated ratio of two FRED series on matching dates, in % (e.g. TOTALSL/PI)
        a, b = sid.split("/")
        a, k = (a.split(":") + ["1"])[:2]   # "TOTALSL:1000" = numerator is in millions, divide to match a billions denominator
        den = dict(_fred(b, start))
        return [(d, v / float(k) / den[d] * 100) for d, v in _fred(a, start) if den.get(d)]
    hit = _fred_cached(sid, start)
    if hit is None:
        hit = _fred_fetch(sid, start)
        _FRED_CACHE[(sid, start)] = (time.monotonic(), hit)
    if isinstance(hit, Exception):
        raise hit
    return hit


def _valet_series(sid, n, start=None):
    j = valet(f"observations/{sid}/json?" + (f"start_date={start}" if start else f"recent={n}"))
    return sorted((o["d"], _num(o.get(sid, {}).get("v"))) for o in j["observations"] if _num(o.get(sid, {}).get("v")) is not None)


def _release_times(D, kind):
    """Scheduled release instants (aware datetimes) in the last 8 days for a block."""
    today = NOW.astimezone(TOR).date()
    days = [today - timedelta(days=i) for i in range(8)]
    at = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=TOR)
    if kind == "macro":
        out = []
        for v in (D.get("release_cal") or {}).values():
            for s_ in v.get("dates", []):
                try:
                    out.append(datetime.fromisoformat(s_).replace(tzinfo=TOR))
                except ValueError:
                    pass
            if v.get("rule") == "thu0830":
                out += [at(d, 8, 30) for d in days if d.weekday() == 3]
        return out
    if kind == "exports":   # USDA moves the report in holiday weeks (ud_events: its notice, else its rule); an unconfirmed day keeps the Thursday watched too
        X = (D.get("evcal") or {}).get("exports") or []
        dd, sure = {x["d"] for x in X}, {x["we"] for x in X if x["src"] != "holiday"}
        import rel_cal
        early = lambda d: d.weekday() == 2 and (d + timedelta(days=1) in rel_cal.federal(d.year) or d + timedelta(days=2) in rel_cal.federal(d.year))   # a holiday right after: it may come a day early
        return [at(d, 8, 30) for d in days if d.isoformat() in dd or early(d) or (d.weekday() == 3 and (d - timedelta(days=7)).isoformat() not in sure)]
    if kind == "cftc":
        Y = (D.get("cot_schedule") or {}).get("years") or {}   # the CFTC's own calendar: Wednesdays and Fridays since Dec 16 2026, moved by holidays
        dd = {str(x[0] if isinstance(x, (list, tuple)) else x)[:10] for y in {d.year for d in days} for x in Y.get(str(y)) or []}
        return [at(d, 15, 30) for d in days if (d.isoformat() in dd if dd else d.weekday() in (2, 4))]
    if kind == "wasde":
        return [at(datetime.fromisoformat(d).date(), 12, 0) for d in WASDE_DATES]
    return []


def recent_release(D, kind, hours=3):
    """True while a scheduled release for this block happened within the last `hours` —
    the 2-6 h 'checked recently' throttles are lifted so new numbers land within minutes."""
    return any(NOW - timedelta(hours=hours) <= t <= NOW for t in _release_times(D, kind))
# USDA's published schedule, 12:00 pm ET: https://www.usda.gov/about-usda/general-information/staff-offices/office-chief-economist/commodity-markets/wasde-report
# ("2027 WASDE Release Dates (12:00pm ET)"). Add the next year's dates when USDA posts them; wasde_dates_exhausted() stops the
# block from labelling a new report with an old month once the list runs out.
WASDE_DATES = ["2026-01-12", "2026-02-10", "2026-03-10", "2026-04-09", "2026-05-12", "2026-06-11", "2026-07-10",
               "2026-08-12", "2026-09-11", "2026-10-09", "2026-11-10", "2026-12-10",
               "2027-01-12", "2027-02-10", "2027-03-10", "2027-04-09", "2027-05-12", "2027-06-11", "2027-07-09",
               "2027-08-12", "2027-09-10", "2027-10-08", "2027-11-10", "2027-12-10"]


def wasde_dates_exhausted(now=None):
    """True when today is more than 40 days past the last listed WASDE date: a newer report has (or soon will have) come out
    that the list does not know, so its numbers would be stored under the previous month's label."""
    now = now or NOW
    return now.date() > datetime.fromisoformat(WASDE_DATES[-1]).date() + timedelta(days=40)
