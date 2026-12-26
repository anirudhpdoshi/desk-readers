"""One prior close per contract (owner, Dec 23 2026 — redesign sprint 0). Shared by every job that prints a day change.

Two faults this module removes:
  1. Missing sessions. On Dec 23 2026 Yahoo's daily series had no row for Tue Dec 22 for every cash index, so "previous
     close" silently became Monday's close (Nasdaq 100 showed -0.48 % on a day it was up 0.89 %). A session that has 5-minute
     bars but no daily row is put back from those bars; for the latest one the exchange's own previous close (Yahoo's quote)
     is used when it agrees with the last bar.
  2. Contract rolls. A continuous '=F' symbol compares the new contract with the old contract's close on roll days
     (natural gas showed -11.12 % while the contract was unchanged). The prior close of a future is always the close of the
     contract being quoted.
Nothing is estimated: when neither source has the session, the caller keeps what it had."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
QUOTE_TOL = 0.005        # the quoted previous close must be within 0.5 % of the session's last 5-minute bar
FUT_SUFFIX = ("=F", ".CBT", ".CME", ".NYM", ".CMX", ".NYB")


def is_future(sym):
    return str(sym or "").endswith(FUT_SUFFIX) and sym != "DX-Y.NYB"   # the dollar index is a cash index with a futures-style suffix


def is_fx(sym):
    return str(sym or "").endswith("=X") or sym == "DX-Y.NYB"


def session_key(ts, tz, fx=False):
    """Session date of a bar: the exchange's calendar date; for FX the day that ends at 5 pm New York."""
    if fx:
        return (ts.astimezone(NY) + timedelta(hours=7)).date()
    return ts.astimezone(tz).date()


def sessions_from_bars(bars, tz, fx=False):
    """bars: ascending [(aware datetime, open, high, low, close)] -> {date: [open, high, low, close]}"""
    out = {}
    for ts, o, h, l, c in bars:
        k = session_key(ts, tz, fx)
        if fx and k.weekday() >= 5:
            continue
        r = out.get(k)
        if r is None:
            out[k] = [o, h, l, c]
        else:
            r[1] = max(r[1], h); r[2] = min(r[2], l); r[3] = c
    return out


def missing_sessions(dates, by_session, sess):
    """Sessions before `sess` that have intraday bars but no daily row. Only gaps after the first daily row count."""
    have = set(dates)
    if not have:
        return []
    lo = min(have)
    return sorted(d for d in by_session if lo < d < sess and d not in have)


def weekday_gap(dates, back=7):
    """True when a weekday within the last `back` days of the series is absent (a holiday also reads as a gap; the bars then
    simply have nothing to add)."""
    if not dates:
        return False
    s = {d if isinstance(d, date) else date.fromisoformat(d) for d in dates[-15:]}
    end = max(s)
    return any((end - timedelta(days=i)).weekday() < 5 and (end - timedelta(days=i)) not in s for i in range(1, back + 1))


def frame_bars(it):
    """5-minute DataFrame -> [(aware UTC datetime, open, high, low, close)]"""
    out = []
    if it is None or not len(it):
        return out
    for ts, r in it.iterrows():
        c = r.get("Close")
        if c is None or c != c:
            continue
        t = ts.to_pydatetime()
        t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
        g = lambda k: float(r[k]) if r.get(k) is not None and r[k] == r[k] else float(c)
        out.append((t, g("Open"), g("High"), g("Low"), float(c)))
    return out


def fill_frame(d, it, tz, sess, sym="", quote=None):
    """Daily DataFrame with the missing sessions put back. quote: callable -> {"prev", "sess"} (Yahoo's quoted previous close),
    called only when the session right before `sess` is one of the missing ones. Returns (frame, [filled ISO dates])."""
    if d is None or not len(d) or is_future(sym):
        return d, []
    import pandas as pd
    by = sessions_from_bars(frame_bars(it), tz, is_fx(sym))
    miss = missing_sessions([x.date() for x in d.index], by, sess)
    if not miss:
        return d, []
    q = None
    if quote and miss[-1] >= max(x.date() for x in d.index if x.date() < sess):
        try:
            q = quote()
        except Exception:
            q = None
    rows, idx = [], []
    for k in miss:
        o, h, l, c = by[k]
        if k == miss[-1] and q and q.get("prev") and q.get("sess") == sess.isoformat() and abs(q["prev"] / c - 1) <= QUOTE_TOL:
            c = float(q["prev"])
        rows.append({"Open": o, "High": max(h, c), "Low": min(l, c), "Close": c})
        idx.append(pd.Timestamp(k) if d.index.tz is None else pd.Timestamp(k, tz=d.index.tz))
    out = pd.concat([d, pd.DataFrame(rows, index=idx)]).sort_index()
    return out, [k.isoformat() for k in miss]


def quoted_prev(yf, sym, tz):
    """Yahoo's quoted previous (official) close and the session it is previous to."""
    t = yf.Ticker(sym)
    t.history(period="1d", interval="5m")
    m = t.history_metadata or {}
    pc, mt = m.get("chartPreviousClose") or m.get("previousClose"), m.get("regularMarketTime")
    if not pc or mt is None:
        return None
    if isinstance(mt, (int, float)):
        when = datetime.fromtimestamp(int(mt), timezone.utc)
    else:
        import pandas as pd
        when = pd.Timestamp(mt)
        when = (when.tz_localize("UTC") if when.tzinfo is None else when).to_pydatetime()
    return {"prev": float(pc), "sess": when.astimezone(tz).date().isoformat()}


def exchange_tz(h):
    """Time zone of a Ticker.history() frame (Yahoo indexes it in the exchange's own zone)."""
    return getattr(getattr(h, "index", None), "tz", None) or NY


def ticker_daily(yf, sym, **kw):
    """Ticker(sym).history(interval='1d') with missing recent sessions put back. Costs one more request only while there is a
    gap in the last week."""
    t = yf.Ticker(sym)
    h = t.history(interval="1d", auto_adjust=False, **kw)
    if h is None or not len(h) or is_future(sym):
        return h
    h = h.dropna(subset=["Close"])
    if not len(h) or not weekday_gap([x.date() for x in h.index]):
        return h
    try:
        it = t.history(period="5d", interval="5m", auto_adjust=False)
        tz = exchange_tz(h)
        bars = frame_bars(it)
        if not bars:
            return h
        sess = max(session_key(bars[-1][0], tz, is_fx(sym)), h.index[-1].date())
        h2, filled = fill_frame(h, it, tz, sess, sym, lambda: quoted_prev(yf, sym, tz))
        if filled:
            print(f"  {sym}: daily rows put back from 5-minute bars: {', '.join(filled)}")
        return h2
    except Exception as e:
        print(f"  {sym}: session gap left as is ({type(e).__name__})")
        return h


def fx_trading(t):
    """does the currency market trade at this moment? It is shut from Friday 5 PM to Sunday 5 PM New York. Yahoo goes on repeating Friday's last
    price in that time: on Christmas Day 2026 the desk took such a copy for a new day and showed USD/CAD at 0.00 % instead of Friday's move"""
    n = t.astimezone(NY); d = n.weekday()
    return not (d == 5 or (d == 4 and n.hour >= 17) or (d == 6 and n.hour < 17))


def ny_close(bars):
    """the previous close of a currency: the last price before the latest 5 PM New York roll. bars = [(time, price), ...] in time order; None when
    there is none that old. Yahoo's daily currency bar follows London's day, and the Bank of Canada's daily rate is an average of its day, not a
    close (Dec 25 2026: USD/CAD was down on the Desk and up on the FX page)."""
    bars = [b for b in bars if fx_trading(b[0])]
    if not bars:
        return None
    n = bars[-1][0].astimezone(NY); cut = n.replace(hour=17, minute=0, second=0, microsecond=0)
    if n < cut:
        cut -= timedelta(days=1)
    return next((float(p) for t, p in reversed(bars) if t.astimezone(NY) < cut), None)


def own_prev(closes, sess):
    """Last close dated before `sess` in a contract's own [[ISO date, close], ...]; None when there is none."""
    s = sess if isinstance(sess, str) else sess.isoformat()
    p = [x for x in closes or [] if x[0] < s and x[1] and x[1] > 0]
    return (p[-1][0], float(p[-1][1])) if p else None


_OWN = {}


def contract_prev(yf, sym, day, now=None, ttl=1800):
    """(contract, prior close date, prior close) of the contract a continuous symbol quotes now. Cached for `ttl` seconds, so
    the one-minute loop does not ask again on every pass. None when Yahoo names no contract."""
    now = now or datetime.now(timezone.utc)
    k = (sym, str(day))
    if k in _OWN and (now - _OWN[k][0]).total_seconds() < ttl:
        return _OWN[k][1]
    res = None
    cs = (yf.Ticker(sym).info or {}).get("underlyingSymbol")
    if cs and cs != sym:
        h = yf.Ticker(cs).history(period="10d", interval="1d", auto_adjust=False)
        p = own_prev([[x.strftime("%Y-%m-%d"), float(c)] for x, c in zip(h.index, h["Close"]) if c == c], day)
        if p:
            res = (cs, p[0], p[1])
    _OWN[k] = (now, res)
    return res


def add_sessions(rows, series, tz=NY):
    """rows: ascending [(ISO date, close)]; series: 5-minute closes (pandas Series). Puts back the sessions the daily rows skip,
    except the newest date in the bars (callers treat that one as today's price). Returns (rows, [added dates])."""
    if not rows or series is None or not len(series):
        return rows, []
    by = {}
    for ts, c in series.items():
        if c != c:
            continue
        t = ts.to_pydatetime()
        t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t
        by[t.astimezone(tz).date().isoformat()] = float(c)
    if not by:
        return rows, []
    have, new = {d for d, _ in rows}, max(by)
    add = sorted(d for d in by if rows[0][0] < d < new and d not in have)
    return (sorted(list(rows) + [(d, by[d]) for d in add]), add) if add else (rows, [])
