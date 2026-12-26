"""Breakouts engine — a timestamped stream of price events for the desk's Breakouts menu.

Universe (owner, Nov 17 2026): the US Markets earnings watchlist, the North American indexes, the currency market
and the S&P 100 constituents. Prices: Yahoo Finance, delayed ~15 min (free). Runs every 15 min on weekdays.

Events, each stamped with the time of the bar that produced it (ET):
  · new day high / new day low (5-minute bars; the first 15 min of the session only set the range, no event)
  · 52-week high / low touched intraday
  · price crossed its 20/50/100/200-day moving average (intraday vs the prior close's side — provisional until the close)
  · closed above / below an MA, and MA crossovers (20/50, 50/200 golden/death, 100/200) — on the completed daily close
Desk markets (owner, Dec 24 2026: "streamline and add more information"): grains, energy and metals are scanned too, day and
night, against the desk's own daily closes (history branch) and the price the tiles show. Every market also carries its levels
(20-day, 55-day and 52-week closing extremes, the averages), its normal daily move, and the closing breaks of the last five
sessions with how long it had been since the previous one, so the page can rank breaks and say whether they hold.
The previous breakouts.json carries the session state, so an event is reported once. Publishes breakouts.json to the
`breakouts` branch. Nothing is estimated: a symbol Yahoo does not return this run is left out and counted.
"""
import json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live
import prior_close as PC   # one prior close per contract (owner, Dec 23 2026)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NY = ZoneInfo("America/New_York")
MAS = (20, 50, 100, 200)
EMAS = (9, 21, 50, 200)          # exponential averages shown for every name
EMA_LIVE = (21, 50, 200)         # crossings reported intraday (the 9-day flips too often to be news)
EPAIRS = ((9, 21), (21, 50), (50, 200))
PAIRS = ((20, 50), (50, 200), (100, 200))

INDEXES = [("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^IXIC", "Nasdaq Composite"), ("^DJI", "Dow Jones"), ("^RUT", "Russell 2000"),
           ("^GSPTSE", "S&P/TSX Composite"), ("^MXX", "Mexico IPC"), ("^VIX", "VIX")]
FX = [("CAD=X", "USD/CAD"), ("DX-Y.NYB", "US Dollar Index"), ("EURUSD=X", "EUR/USD"), ("JPY=X", "USD/JPY"), ("GBPUSD=X", "GBP/USD"),
      ("MXN=X", "USD/MXN"), ("AUDUSD=X", "AUD/USD"), ("CHF=X", "USD/CHF"), ("CNY=X", "USD/CNY")]
# desk markets: history series, world.json id (= the tile), name, group
DESK = [("corn", "corn", "Corn", "grain"), ("soybeans", "soy", "Soybeans", "grain"), ("wheat", "wheat", "Wheat", "grain"), ("soymeal", "soymeal", "Soybean meal", "grain"),
        ("soyoil", "soyoil", "Soybean oil", "grain"), ("oats", "oats", "Oats", "grain"), ("wti", "wti", "WTI crude", "energy"), ("brent", "brent", "Brent crude", "energy"),
        ("natgas", "natgas", "Natural gas", "energy"), ("rbob", "rbob", "Gasoline", "energy"), ("heatoil", "heatoil", "Heating oil", "energy"), ("gold", "gold", "Gold", "metal"),
        ("silver", "silver", "Silver", "metal"), ("platinum", "platinum", "Platinum", "metal"), ("palladium", "palladium", "Palladium", "metal"), ("copper", "copper", "Copper", "metal"),
        ("aluminium", "aluminium", "Aluminium", "metal"), ("steelhrc", "steelhrc", "Steel (HRC)", "metal"), ("ironore", "ironore", "Iron ore", "metal")]
SPAN = (252, 55, 20)             # sessions: 52 weeks, 55 days, 20 days
SP100 = ("AAPL ABBV ABT ACN ADBE AIG AMD AMGN AMT AMZN AVGO AXP BA BAC BK BKNG BLK BMY BRK-B C CAT CHTR CL CMCSA COF COP COST CRM CSCO CVS CVX "
         "DE DHR DIS DUK EMR F FDX GD GE GILD GM GOOG GOOGL GS HD HON IBM INTC INTU ISRG JNJ JPM KO LIN LLY LMT LOW MA MCD MDLZ MDT MET META "
         "MMM MO MRK MS MSFT NEE NFLX NKE NOW NVDA ORCL PEP PFE PG PLTR PM PYPL QCOM RTX SBUX SCHW SO SPG T TGT TMO TMUS TSLA TXN UBER UNH UNP "
         "UPS USB V VZ WFC WMT XOM").split()


def sp100():
    """current constituents from Wikipedia's S&P 100 table; the list above if the page cannot be read or looks wrong"""
    try:
        req = urllib.request.Request("https://en.wikipedia.org/wiki/S%26P_100", headers={"User-Agent": "AGRITrade desk (breakouts)"})
        html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        t = html[html.index('id="constituents"'):]
        t = t[:t.index("</table>")]
        syms = [s.replace(".", "-") for s in re.findall(r"<tr>\s*<td>(?:<a[^>]*>)?([A-Z.]{1,6})(?:</a>)?\s*</td>", t)]
        if 95 <= len(set(syms)) <= 105:
            return sorted(set(syms)), "Wikipedia S&P 100 constituents"
    except Exception as e:
        print(f"  S&P 100 list from Wikipedia unavailable ({type(e).__name__}); using the built-in list")
    return SP100, "built-in S&P 100 list (Nov 2026)"


# company names for the Desk's Breakouts window (owner, Dec 2 2026: show the company, not the ticker)
COMPANY = {
    "ADM": "Archer-Daniels-Midland", "BG": "Bunge", "DE": "Deere", "CTVA": "Corteva", "MOS": "Mosaic", "NTR": "Nutrien", "CF": "CF Industries",
    "ANDE": "Andersons", "INGR": "Ingredion", "TSN": "Tyson Foods",
    "AAPL": "Apple", "ABBV": "AbbVie", "ABT": "Abbott", "ACN": "Accenture", "ADBE": "Adobe", "AIG": "AIG", "AMD": "AMD", "AMGN": "Amgen",
    "AMT": "American Tower", "AMZN": "Amazon", "AVGO": "Broadcom", "AXP": "American Express", "BA": "Boeing", "BAC": "Bank of America",
    "BK": "BNY Mellon", "BKNG": "Booking", "BLK": "BlackRock", "BMY": "Bristol-Myers Squibb", "BRK-B": "Berkshire Hathaway", "C": "Citigroup",
    "CAT": "Caterpillar", "CHTR": "Charter", "CL": "Colgate-Palmolive", "CMCSA": "Comcast", "COF": "Capital One", "COP": "ConocoPhillips",
    "COST": "Costco", "CRM": "Salesforce", "CSCO": "Cisco", "CVS": "CVS Health", "CVX": "Chevron", "DHR": "Danaher", "DIS": "Disney",
    "DUK": "Duke Energy", "EMR": "Emerson", "F": "Ford", "FDX": "FedEx", "GD": "General Dynamics", "GE": "GE Aerospace", "GILD": "Gilead",
    "GM": "General Motors", "GOOG": "Alphabet (C)", "GOOGL": "Alphabet (A)", "GS": "Goldman Sachs", "HD": "Home Depot", "HON": "Honeywell",
    "IBM": "IBM", "INTC": "Intel", "INTU": "Intuit", "ISRG": "Intuitive Surgical", "JNJ": "Johnson & Johnson", "JPM": "JPMorgan Chase",
    "KO": "Coca-Cola", "LIN": "Linde", "LLY": "Eli Lilly", "LMT": "Lockheed Martin", "LOW": "Lowe's", "MA": "Mastercard", "MCD": "McDonald's",
    "MDLZ": "Mondelez", "MDT": "Medtronic", "MET": "MetLife", "META": "Meta Platforms", "MMM": "3M", "MO": "Altria", "MRK": "Merck",
    "MS": "Morgan Stanley", "MSFT": "Microsoft", "NEE": "NextEra Energy", "NFLX": "Netflix", "NKE": "Nike", "NOW": "ServiceNow",
    "NVDA": "Nvidia", "ORCL": "Oracle", "PEP": "PepsiCo", "PFE": "Pfizer", "PG": "Procter & Gamble", "PLTR": "Palantir", "PM": "Philip Morris",
    "PYPL": "PayPal", "QCOM": "Qualcomm", "RTX": "RTX", "SBUX": "Starbucks", "SCHW": "Charles Schwab", "SO": "Southern Co.",
    "SPG": "Simon Property", "T": "AT&T", "TGT": "Target", "TMO": "Thermo Fisher", "TMUS": "T-Mobile", "TSLA": "Tesla", "TXN": "Texas Instruments",
    "UBER": "Uber", "UNH": "UnitedHealth", "UNP": "Union Pacific", "UPS": "UPS", "USB": "U.S. Bancorp", "V": "Visa", "VZ": "Verizon",
    "WFC": "Wells Fargo", "WMT": "Walmart", "XOM": "Exxon Mobil"}


def watchlist():
    try:
        return json.load(open(os.path.join(ROOT, "scripts", "data", "earnings_watchlist.json"))).get("symbols", [])
    except Exception:
        return []


def f(x):
    """price text: 50,870.12 · 246.30 · 1.4312 (never scientific notation)"""
    a = abs(x)
    return f"{x:,.2f}" if a >= 1000 else f"{x:.2f}" if a >= 10 else f"{x:.4f}"


def sma(c, n, end):
    return None if end + 1 < n else sum(c[end - n + 1:end + 1]) / n


def ema_series(c, n):
    """standard EMA (alpha 2/(n+1)) seeded with the simple average of the first n closes; None until then"""
    if len(c) < n:
        return [None] * len(c)
    k, out = 2 / (n + 1), [None] * (n - 1)
    e = sum(c[:n]) / n
    out.append(e)
    for x in c[n:]:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def ma_state(closes):
    """SMAs and EMAs on completed daily closes, now and one close earlier"""
    e = len(closes) - 1
    if e < 21:
        return None
    es = {n: ema_series(closes, n) for n in EMAS}
    return {"now": {n: sma(closes, n, e) for n in MAS}, "prev": {n: sma(closes, n, e - 1) for n in MAS},
            "enow": {n: es[n][e] for n in EMAS}, "eprev": {n: es[n][e - 1] for n in EMAS}, "close": closes[e], "prev_close": closes[e - 1]}


def close_events(ms):
    """what the latest completed close changed: closed through an MA, or one MA crossed another"""
    out = []
    if not ms:
        return out
    c1, c0 = ms["close"], ms["prev_close"]
    for n in MAS:
        m1, m0 = ms["now"][n], ms["prev"][n]
        if m1 is None or m0 is None:
            continue
        if c0 <= m0 and c1 > m1:
            out.append(("ma_close", f"Closed above its {n}-day MA ({f(m1)})", 1))
        elif c0 >= m0 and c1 < m1:
            out.append(("ma_close", f"Closed below its {n}-day MA ({f(m1)})", -1))
    for a, b in PAIRS:
        a1, b1, a0, b0 = ms["now"][a], ms["now"][b], ms["prev"][a], ms["prev"][b]
        if None in (a1, b1, a0, b0):
            continue
        tag = " — golden cross" if (a, b) == (50, 200) else ""
        if a0 <= b0 and a1 > b1:
            out.append(("ma_cross", f"{a}-day MA crossed above the {b}-day{tag}", 1))
        elif a0 >= b0 and a1 < b1:
            out.append(("ma_cross", f"{a}-day MA crossed below the {b}-day{' — death cross' if (a, b) == (50, 200) else ''}", -1))
    en, ep = ms.get("enow") or {}, ms.get("eprev") or {}
    for n in EMA_LIVE:
        m1, m0 = en.get(n), ep.get(n)
        if m1 is None or m0 is None:
            continue
        if c0 <= m0 and c1 > m1:
            out.append(("ema_close", f"Closed above its {n}-day EMA ({f(m1)})", 1))
        elif c0 >= m0 and c1 < m1:
            out.append(("ema_close", f"Closed below its {n}-day EMA ({f(m1)})", -1))
    for a, b in EPAIRS:
        a1, b1, a0, b0 = en.get(a), en.get(b), ep.get(a), ep.get(b)
        if None in (a1, b1, a0, b0):
            continue
        if a0 <= b0 and a1 > b1:
            out.append(("ema_cross", f"{a}-day EMA crossed above the {b}-day EMA", 1))
        elif a0 >= b0 and a1 < b1:
            out.append(("ema_cross", f"{a}-day EMA crossed below the {b}-day EMA", -1))
    return out


def _plus(ts, minutes):
    return (datetime.fromisoformat(ts) + timedelta(minutes=minutes)).isoformat()


def year_range(dd, n_done):
    """52-week high/low from the last 252 COMPLETED daily bars' High and Low (a missing High/Low falls back to that day's
    close), so it is on the same basis as the 5-minute highs and lows it is tested against. None with under 200 sessions."""
    def col(c):
        v = [float(x) for x in (dd[c] if c in dd.columns else dd["Close"])][:n_done]
        return [x if x == x else float(cl) for x, cl in zip(v, dd["Close"])]
    hi, lo = col("High")[-252:], col("Low")[-252:]
    return {"hi": max(hi), "lo": min(lo)} if len(hi) >= 200 else None


def intraday_events(bars, prior_close, mas, w52, st, open_ts, emas=None):
    """bars [(ts_utc_iso, high, low, close)] of today's session, oldest first; st = this symbol's saved state (mutated).
    Returns [(ts, kind, text, dir)]."""
    out = []
    hi, lo = st.get("hi"), st.get("lo")
    side = st.setdefault("side", {})
    for ts, h, l, c in bars:
        if st.get("last_ts") and ts <= st["last_ts"]:
            continue
        settle = open_ts is None or ts >= open_ts   # the opening 15 min only set the range
        # a trend day prints a new high every few bars: one event per symbol per 30 minutes (the tile always shows the current high)
        if hi is None or h > hi:
            if hi is not None and settle and (not st.get("eh") or ts >= st["eh"]):
                out.append((ts, "day_high", f"New day high {f(h)}", 1)); st["eh"] = _plus(ts, 30)
            hi = h
        if lo is None or l < lo:
            if lo is not None and settle and (not st.get("el") or ts >= st["el"]):
                out.append((ts, "day_low", f"New day low {f(l)}", -1)); st["el"] = _plus(ts, 30)
            lo = l
        if w52 and w52.get("hi") is not None and h > w52["hi"] and not st.get("w52h"):
            st["w52h"] = 1; out.append((ts, "w52_high", f"52-week high {f(h)} (prior {f(w52['hi'])})", 1))
        if w52 and w52.get("lo") is not None and l < w52["lo"] and not st.get("w52l"):
            st["w52l"] = 1; out.append((ts, "w52_low", f"52-week low {f(l)} (prior {f(w52['lo'])})", -1))
        for n in MAS:
            m = mas.get(n) if mas else None
            if m is None or prior_close is None:
                continue
            s0 = side.get(str(n), 1 if prior_close > m else -1)
            s1 = 1 if c > m else -1 if c < m else s0
            if s1 != s0:
                out.append((ts, "ma_px", f"Crossed {'above' if s1 > 0 else 'below'} its {n}-day MA ({f(m)}) — provisional until the close", s1))
            side[str(n)] = s1
        for n in EMA_LIVE:
            m = emas.get(n) if emas else None
            if m is None or prior_close is None:
                continue
            s0 = side.get("e" + str(n), 1 if prior_close > m else -1)
            s1 = 1 if c > m else -1 if c < m else s0
            if s1 != s0:
                out.append((ts, "ema_px", f"Crossed {'above' if s1 > 0 else 'below'} its {n}-day EMA ({f(m)}) — provisional until the close", s1))
            side["e" + str(n)] = s1
        st["last_ts"] = ts
    st["hi"], st["lo"] = hi, lo
    return out


def levels(c):
    """what the next price is measured against: the highest and lowest CLOSE of the last 20, 55 and 252 completed sessions, and the
    average absolute daily move of the last 20 (%)"""
    out = {}
    for n in SPAN:
        if len(c) >= n * 0.95:
            out[f"h{n}"], out[f"l{n}"] = round(max(c[-n:]), 6), round(min(c[-n:]), 6)
    mv = [abs(b / a - 1) * 100 for a, b in zip(c[-21:-1], c[-20:]) if a > 0]
    return out, (round(sum(mv) / len(mv), 3) if len(mv) >= 10 else None)


def recent(dates, c, back=5):
    """closing breaks of the last `back` completed sessions, newest first, the strongest per session and direction:
    [level, date, level price, direction, sessions since the last break of the same kind (None: none in the data)]"""
    out, N = [], len(c)
    def brk(t, k, up):
        if k[0] == "r":
            n = int(k[1:]); w = c[t - n:t]
            return t >= n and (c[t] > max(w) if up else c[t] < min(w))
        n = int(k[1:]); a, b = sma(c, n, t), sma(c, n, t - 1)
        return a is not None and b is not None and (c[t] > a and c[t - 1] <= b if up else c[t] < a and c[t - 1] >= b)
    for t in range(N - 1, max(N - 1 - back, 1), -1):
        for up in (True, False):
            for k in ("r252", "r55", "m200", "r20", "m50"):
                if not brk(t, k, up):
                    continue
                n = int(k[1:]); q = next((t - u for u in range(t - 1, n, -1) if brk(u, k, up)), None)
                if k[0] == "r" and q == 1:
                    break                     # the second day of the same run is not a new break
                out.append([k, dates[t], round(sma(c, n, t) if k[0] == "m" else (max if up else min)(c[t - n:t]), 6), 1 if up else -1, q]); break
    return out


def range_events(bars, lv, st, wide):
    """price through a 20-day, 55-day (desk markets: also 52-week) closing extreme: one event per side and level per session"""
    out, SP = [], SPAN if wide else (55, 20)
    for ts, h, l, c in bars:
        if st.get("r_ts") and ts <= st["r_ts"]:
            continue
        for up in (1, -1):
            for n in SP:
                v = lv.get(("h" if up > 0 else "l") + str(n))
                if v is None or not (c > v if up > 0 else c < v):
                    continue
                k = f"r{n}{'u' if up > 0 else 'd'}"
                if not st.get(k):
                    nm = "52-week" if n == 252 else f"{n}-day"
                    out.append((ts, ("hi" if up > 0 else "lo") + str(n), f"{'Above' if up > 0 else 'Below'} its {nm} closing {'high' if up > 0 else 'low'} ({f(v)})", up))
                for m in SP:                  # a 55-day break is also a 20-day break: say it once
                    if m <= n:
                        st[f"r{m}{'u' if up > 0 else 'd'}"] = 1
                break
        st["r_ts"] = ts
    return out


def break_times(bars, lv, mas, pc, was, tracked):
    """when the price went through each level it is now beyond (owner, Dec 24 2026: "Time is very critical"): {"r252+": [time, 0|1]}.
    bars: [(time, high, low, close)] of this session, all of them (5-minute bars) or only the newest quote. The time is the first bar of the
    current stay beyond the level, so a level lost and retaken shows the retake. was: what earlier runs of this session found; with one quote
    a run that is all there is. The second number is 1 when the crossing itself was not seen (the first look of the session was already
    beyond the level): the time is then "by", not "at"."""
    out = {}
    for up in (1, -1):
        for k in ("r252", "r55", "m200", "r20", "m50"):
            n = k[1:]
            if k[0] == "r":
                v = lv.get(("h" if up > 0 else "l") + n)
            else:
                v = (mas or {}).get(int(n))
                if v is None or pc is None or (pc > v if up > 0 else pc < v):
                    continue                                   # it was already on that side at the last close
            if v is None or not bars:
                continue
            q, t0, seen_in = k + ("+" if up > 0 else "-"), None, False
            for ts, h, l, c in bars:
                if c > v if up > 0 else c < v:
                    t0 = t0 or ts
                else:
                    t0, seen_in = None, True
            if t0 is None:
                continue
            old = (was or {}).get(q)
            if t0 == bars[0][0] and not seen_in and old:
                out[q] = old                                   # beyond it since an earlier run
            else:
                out[q] = [t0, 0 if seen_in or tracked or len(bars) > 1 else 1]
    return out


def close_stamp(today, bars):
    """the time of the closing signals: 4:00 PM ET, or the end of the last bar on a day the exchange shut early (1:00 PM on Dec 24)"""
    t = datetime.combine(datetime.fromisoformat(today), datetime.min.time(), NY).replace(hour=16)
    if bars:
        e = datetime.fromisoformat(bars[-1][0]).astimezone(NY) + timedelta(minutes=5)
        if e < t - timedelta(minutes=30):
            t = e.replace(second=0, microsecond=0)
    return t.astimezone(timezone.utc).isoformat()


def spark(c, n=40):
    return [float(f"{x:.6g}") for x in c[-n:]]


def jget(branch, name):
    return DF.maybe(branch, name)


def desk_rows(now, H, W, L):
    """[(series, tile id, name, group, contract, completed dates, completed closes, last price, its time)]. The session a price belongs to
    starts at 6 PM ET the evening before, so a price at 9 PM is measured against that afternoon's close."""
    et = now.astimezone(NY); sess = (et + timedelta(hours=6)).date().isoformat() if et.hour >= 18 else et.date().isoformat()
    w = {i["id"]: i for i in (W or {}).get("instruments", [])}; out = []
    for key, wid, name, cls in DESK:
        S = (H.get("series") or {}).get(key)
        if not S:
            continue
        d = [r for r in S["d"] if r[0] < sess and r[1]]
        if len(d) < 60:
            continue
        ct = re.search(r"\bZ[CSW][FHKNQUXZ]\d\d\b", S.get("src", "")); ct = ct.group(0) if ct and cls == "grain" else None
        q = (((L or {}).get("grains") or {}).get(key) or {}).get("quotes", {}).get(ct) if ct else None
        x = (q.get("px"), q.get("ts")) if q else ((w[wid].get("last"), w[wid].get("ts")) if wid in w and not ct else (None, None))
        if not x[0] or abs(x[0] / d[-1][1] - 1) > 0.25:
            x = (None, None)
        out.append((key, wid, name, cls, ct, [r[0] for r in d], [float(r[1]) for r in d], x[0], x[1]))
    return out


def fetch(syms):
    import yfinance as yf
    daily = yf.download(syms, period="15mo", interval="1d", auto_adjust=False, progress=False, threads=True, group_by="ticker")
    intra = yf.download(syms, period="1d", interval="5m", auto_adjust=False, progress=False, threads=True, group_by="ticker", prepost=False)
    return daily, intra


def fill_gaps(daily, syms):
    """{symbol: frame} for symbols whose daily series skips a recent weekday, with the skipped sessions put back from 15-minute
    bars. One extra request, made only while there is a gap; a holiday simply adds nothing."""
    have = set(daily.columns.get_level_values(0))
    gap = [s for s in syms if s in have and not PC.is_future(s) and PC.weekday_gap([x.date() for x in daily[s].dropna(subset=["Close"]).index])]
    out = {}
    if not gap:
        return out
    try:
        import yfinance as yf
        it = yf.download(gap, period="5d", interval="15m", auto_adjust=False, progress=False, threads=True, group_by="ticker", prepost=False)
    except Exception as e:
        print("  session gaps left as they are:", type(e).__name__); return out
    ik, today = set(it.columns.get_level_values(0)), datetime.now(NY).date()
    for s in gap:
        try:
            if s not in ik:
                continue
            # the few indexes also ask for the exchange's own previous close, so they match World Markets to the cent
            f, added = PC.fill_frame(daily[s].dropna(subset=["Close"]), it[s].dropna(subset=["Close"]), NY, today, s,
                                     (lambda s=s: PC.quoted_prev(yf, s, NY)) if s.startswith("^") else None)
            if added:
                out[s] = f
        except Exception:
            continue
    if out:
        print(f"  daily sessions put back for {len(out)} of {len(gap)} symbols with a gap")
    return out


# quick quotes (owner, Dec 17 2026: "try to get prices for frozen fields"): the Desk's futures cards come from the World Markets job
# every 15 min. This job already runs every 5 min in the US day, so it also takes the latest 1-minute bar of the same Yahoo
# contracts; the Desk uses it only when it is newer than World Markets and within 3 % of it. Nothing here can stop a publish.
QUICK = {"es": "ES=F", "nq": "NQ=F", "ym": "YM=F", "rty": "RTY=F", "gold": "GC=F", "silver": "SI=F", "platinum": "PL=F",
         "palladium": "PA=F", "copper": "HG=F", "wti": "CL=F", "brent": "BZ=F", "natgas": "NG=F", "heatoil": "HO=F", "vix": "^VIX"}


def quick():
    out = {}
    try:
        import yfinance as yf
        df = yf.download(list(QUICK.values()), period="1d", interval="1m", auto_adjust=False, progress=False, threads=True,
                         group_by="ticker", prepost=True)
        for k, sym in QUICK.items():
            try:
                c = df[sym]["Close"].dropna()
                if not len(c):
                    continue
                ts = c.index[-1]
                ts = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
                v = float(c.iloc[-1])
                if v > 0:
                    out[k] = {"last": round(v, 6), "ts": ts.isoformat().replace("+00:00", "Z"), "sym": sym}
            except Exception:
                continue
    except Exception as e:
        print("  quick quotes skipped:", e)
    return out


def publish(body):
    DF.put("breakouts", {"breakouts.json": body}, body["updated_at"])


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(NY).date().isoformat()
    sp, sp_src = sp100()
    wl = watchlist()
    U = [(s, n, "index") for s, n in INDEXES] + [(s, n, "fx") for s, n in FX] + [(s, COMPANY.get(s, s), "watch") for s in wl] + [(s, COMPANY.get(s, s), "sp100") for s in sp if s not in wl]
    et = now.astimezone(NY); day = et.weekday() < 5 and 8 <= et.hour < 18     # outside US hours only the desk markets and currencies are read
    keep = {}
    prev = DF.get("breakouts", "breakouts.json", {})
    if not day and "--all" not in sys.argv:
        keep = {i["s"]: i for i in prev.get("items", []) if i.get("c") in ("index", "watch", "sp100") and i.get("lv")}
        U = [u for u in U if u[2] == "fx" or u[0] not in keep]
    syms = [u[0] for u in U]
    state = prev.get("state", {}) if prev.get("session") == today else {}
    BT = prev.get("bt", {})                                                    # symbol -> last completed date -> level -> [time, approximate]
    old = (now - timedelta(hours=30)).isoformat()
    events = [e for e in prev.get("events", []) if e.get("t", "") >= old]     # a day and a bit, so the evening and the night stay in view
    for e in events:   # signals stored before names were added carry the ticker
        if e.get("n") == e.get("s") and e.get("s") in COMPANY: e["n"] = COMPANY[e["s"]]
    seen = {e["id"] for e in events}
    daily, intra = fetch(syms)
    patched = fill_gaps(daily, syms)
    items, missing = [], []

    def note(s, name, cls, evs, last, pct, w=None):
        for ts, kind, txt, dr in evs:
            eid = f"{s}|{kind}|{ts[:16]}" if kind in ("day_high", "day_low") else f"{s}|{kind}|{txt.split('(')[0].strip()}|{ts[:16]}"
            if eid in seen:
                continue
            seen.add(eid)
            events.append({"id": eid, "d": today, "t": ts, "s": s, "n": name, "c": cls, "k": kind, "txt": txt, "dir": dr,
                           "px": round(last, 6), "pct": None if pct is None else round(pct, 2), **({"w": w} if w else {})})

    def item(s, name, cls, last, pct, ts, hi, lo, mas_now, ema_now, dates, closes, bars=None, **k):
        lv, adr = levels(closes)
        m = {d: v for d, v in BT.get(s, {}).items() if d in dates[-9:]}
        cur = break_times(bars or [], lv, mas_now, closes[-1], (m.get(dates[-1]) or {}).get("b"), dates[-1] in m)
        if bars or dates[-1] in m:
            m[dates[-1]] = {"b": cur if bars else m[dates[-1]]["b"]}
        BT[s] = m
        rec = []
        for x in recent(dates, closes):                                        # a break of an earlier session: its time, if this scanner saw it
            j = dates.index(x[1])
            rec.append(x + [((m.get(dates[j - 1]) or {}).get("b") or {}).get(x[0] + ("+" if x[3] > 0 else "-")) if j else None])
        items.append({"s": s, "n": name, "c": cls, "last": round(last, 6), "pct": None if pct is None else round(pct, 2), "hi": hi, "lo": lo, "ts": ts,
                      "ma": {str(n): (None if mas_now.get(n) is None else round(mas_now[n], 6)) for n in MAS},
                      "above": {str(n): (None if mas_now.get(n) is None else last > mas_now[n]) for n in MAS},
                      "ema": {str(n): (None if ema_now.get(n) is None else round(ema_now[n], 6)) for n in EMAS},
                      "above_ema": {str(n): (None if ema_now.get(n) is None else last > ema_now[n]) for n in EMAS},
                      "pc": round(closes[-1], 6), "pd": dates[-1], "lv": lv, "adr": adr, "rec": rec, "bt": (m.get(dates[-1]) or {}).get("b") or {}, "sp": spark(closes), **k})
    FXP = {}                                                                   # currencies: the 5 PM New York close every page measures from
    # ---------- the desk's own markets: grains, energy, metals ----------
    try:
        H = jget("history", "history.json")
        W, L = (jget("world", "world.json"), jget("live", "live.json"))
        FXP = {i["sym"]: i["prev_close"] for i in (W or {}).get("instruments", []) if PC.is_fx(i.get("sym")) and i.get("prev_close")}
        for key, wid, name, cls, ct, dd, cc, last, ts in desk_rows(now, H, W, L):
            ms = ma_state(cc)
            if last is None:
                missing.append(name); last = cc[-1]
            pct, st = (last / cc[-1] - 1) * 100 if ts else None, state.setdefault("d:" + key, {})
            if st.get("pd") != dd[-1]:                                       # a new session: a new count
                st.clear(); st["pd"] = dd[-1]
            bars = [(datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(), last, last, last)] if ts else []
            lv, _ = levels(cc)
            evs = range_events(bars, lv, st, True) + [e for e in intraday_events(bars, cc[-1], ms["now"], None, st, None, ms["enow"]) if e[1] in ("ma_px", "ema_px")]
            note("d:" + key, name, cls, evs, last, pct, key)
            item("d:" + key, name, cls, last, pct, bars[0][0] if bars else None, None, None, ms["now"], ms["enow"], dd, cc, bars=bars, w=key, **({"ct": ct} if ct else {}))
    except Exception as e:
        print("  desk markets skipped this run:", type(e).__name__, str(e)[:120])
        items += [i for i in prev.get("items", []) if i["c"] in ("grain", "energy", "metal")]
    for s, name, cls in U:
        try:
            dd = patched.get(s)
            if dd is None:
                dd = daily[s].dropna(subset=["Close"]) if s in daily.columns.get_level_values(0) else None
        except Exception:
            dd = None
        if dd is None or len(dd) < 30:
            missing.append(s); continue
        dates = [i.strftime("%Y-%m-%d") for i in dd.index]
        closes = [float(x) for x in dd["Close"]]
        try:
            bi = intra[s].dropna(subset=["Close"]) if s in intra.columns.get_level_values(0) else None
        except Exception:
            bi = None
        bars = []
        if bi is not None and len(bi):
            for ix, r in bi.iterrows():
                t = ix.tz_convert("UTC") if ix.tzinfo else ix.tz_localize("UTC")
                if cls == "fx" and not PC.fx_trading(t.to_pydatetime()):      # copies of Friday's last price over the weekend
                    continue
                if t.astimezone(NY).date().isoformat() == today:
                    bars.append((t.isoformat(), float(r["High"]), float(r["Low"]), float(r["Close"])))
        # completed closes: exclude today's daily row while today's session is still printing bars
        live_today = bool(bars) and dates[-1] == today and (now - datetime.fromisoformat(bars[-1][0])) < timedelta(minutes=40)
        done_c = closes[:-1] if live_today else closes
        done_d = dates[:-1] if live_today else dates
        ms = ma_state(done_c)
        prior_close = done_c[-1] if done_c else None
        mas_now = ms["now"] if ms else {}
        w52 = year_range(dd, len(done_c))
        st = state.setdefault(s, {})
        open_ts = None
        if bars and cls in ("index", "watch", "sp100"):
            o = datetime.fromisoformat(bars[0][0]); open_ts = (o + timedelta(minutes=15)).isoformat()
        ema_now = ms["enow"] if ms else {}
        evs = intraday_events(bars, prior_close, mas_now, w52, st, open_ts, ema_now)
        if ms and not live_today and st.get("close_done") != done_d[-1] and done_d[-1] == today:
            st["close_done"] = done_d[-1]
            ct = close_stamp(today, bars)
            evs += [(ct, k, txt, dr) for k, txt, dr in close_events(ms)]
        last = bars[-1][3] if bars else closes[-1]
        # after the close today's close is compared with yesterday's, never with itself
        ref = prior_close if live_today or len(done_c) < 2 or (bars and done_d[-1] != today) else done_c[-2]
        if cls == "fx" and bars and FXP.get(s) and abs(last / FXP[s] - 1) < 0.04:
            ref = FXP[s]
        pct = (last / ref - 1) * 100 if ref else None
        # breaks of a range are measured against the closes before today's session
        base_c, base_d = (done_c, done_d) if done_d[-1] != today else (done_c[:-1], done_d[:-1])
        evs += range_events([b for b in bars if open_ts is None or b[0] >= open_ts], levels(base_c)[0], st, False)
        note(s, name, cls, evs, last, pct)
        item(s, name, cls, last, pct, bars[-1][0] if bars else None, st.get("hi"), st.get("lo"), mas_now, ema_now, base_d, base_c, bars=[b for b in bars if open_ts is None or b[0] >= open_ts])
    items += list(keep.values())
    events.sort(key=lambda e: e["t"], reverse=True)
    body = {"updated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"), "session": today,
            "provider": "Yahoo Finance, delayed ~15 min (free)", "universe_src": sp_src,
            "counts": {"index": len(INDEXES), "fx": len(FX), "watch": len(wl), "sp100": len([i for i in items if i["c"] == "sp100"]), "desk": len([i for i in items if i["c"] in ("grain", "energy", "metal")]), "missing": missing},
            "items": items, "events": events[:700], "state": state, "bt": BT, "quotes": quick()}
    print(f"  {len(items)} symbols, {len(events)} events today, {len(missing)} missing")
    if "--dry-run" in sys.argv:
        print(json.dumps(events[:10], indent=1)); return
    if len([i for i in items if i["s"] in syms]) < len(U) * 0.6:
        sys.exit("too few symbols returned; not publishing")
    publish(body)


if __name__ == "__main__":
    main()
