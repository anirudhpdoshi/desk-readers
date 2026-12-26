#!/usr/bin/env python3
"""Five-year daily closes for every Market pulse tile (owner, Nov 24 2026) -> history.json on the `history` branch.

Sources (all free, no key):
  Yahoo Finance daily bars  — grains (continuous front month), USD/CAD, DXY, crude, nat gas, metals, copper, VIX
  U.S. Treasury daily par yield curve CSV — 3M…30Y;  FRED / NY Fed — Fed funds
  Bank of Canada Valet API  — Government of Canada 2Y / 10Y benchmark yields, BoC policy rate
Spreads (US–CA 2Y/10Y, 2s10s, Brent–WTI) are computed from the same dates. The page draws the chart and the
20/50/100/200-day moving averages from these closes; nothing here is estimated.
Run: python scripts/history.py [--dry-run]
"""
import csv, io, json, os, sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live
import ud_common as UDC
import prior_close as PC   # sessions Yahoo's daily series skips are put back (owner, Dec 23 2026)

ROOT = str(UDC.ROOT)
YEARS = 5
YAHOO = {   # tile key: (yahoo symbol, name, decimals)
    "corn": ("ZC=F", "Corn (CBOT, continuous front month, $/bu)", 4), "soybeans": ("ZS=F", "Soybeans (CBOT, continuous front month, $/bu)", 4),
    "wheat": ("ZW=F", "Wheat (CBOT, continuous front month, $/bu)", 4), "usdcad": ("CAD=X", "USD/CAD", 4), "dxy": ("DX-Y.NYB", "US Dollar Index (DXY)", 2),
    "wti": ("CL=F", "WTI crude (NYMEX front month, $/bbl)", 2), "brent": ("BZ=F", "Brent crude (ICE front month, $/bbl)", 2), "natgas": ("NG=F", "Natural gas (Henry Hub, $/MMBtu)", 3),
    "gold": ("GC=F", "Gold (COMEX, $/oz)", 1), "silver": ("SI=F", "Silver (COMEX, $/oz)", 3), "platinum": ("PL=F", "Platinum (NYMEX, $/oz)", 1),
    "palladium": ("PA=F", "Palladium (NYMEX, $/oz)", 1), "copper": ("HG=F", "Copper (COMEX, $/lb)", 4), "vix": ("^VIX", "VIX (S&P 500 implied volatility)", 2), "vix9d": ("^VIX9D", "VIX9D (S&P 500 9-day implied volatility)", 2), "vix3m": ("^VIX3M", "VIX3M (S&P 500 3-month implied volatility)", 2),
    "soyoil": ("ZL=F", "Soybean oil (CBOT, ¢/lb)", 2), "soymeal": ("ZM=F", "Soybean meal (CBOT, $/short ton)", 1),
    "rbob": ("RB=F", "Gasoline RBOB (NYMEX front month, $/gal)", 4), "heatoil": ("HO=F", "Heating oil ULSD (NYMEX front month, $/gal)", 4), "aluminium": ("ALI=F", "Aluminium (COMEX front month, $/t)", 1),
    "steelhrc": ("HRC=F", "Steel HRC (COMEX front month, $/short ton)", 0), "ironore": ("TIO=F", "Iron ore 62% (front month, $/t)", 2), "oats": ("ZO=F", "Oats (CBOT front month, ¢/bu)", 2),
    "spx": ("^GSPC", "S&P 500", 2), "ixic": ("^IXIC", "Nasdaq Composite", 2), "dji": ("^DJI", "Dow Jones Industrial Average", 2), "rut": ("^RUT", "Russell 2000", 2),
}
UST = {"3M": "3 Mo", "1Y": "1 Yr", "2Y": "2 Yr", "5Y": "5 Yr", "10Y": "10 Yr", "20Y": "20 Yr", "30Y": "30 Yr"}   # US Treasury daily par yield curve CSV columns
FRED = {"fed_hi": "DFEDTARU", "fed_lo": "DFEDTARL"}
CENTS = {"corn", "soybeans", "wheat"}   # Yahoo quotes CBOT grains in cents/bu; the desk shows $/bu
VALET = {"ca2y": "BD.CDN.2YR.DQ.YLD", "ca10y": "BD.CDN.10YR.DQ.YLD", "boc": "V39079"}


def get(url):
    last = None
    for _ in range(3):
        try:
            r = UDC.requests.get(url, headers=UDC.UA, timeout=60) if hasattr(UDC, "requests") else None
            if r is None:
                return UDC.get(url).text
            r.raise_for_status(); return r.text
        except Exception as e:
            last = e
    raise last


def treasury(start_year):
    """US Treasury daily par yield curve, one CSV per year (the same source the desk's curve uses)"""
    out = {k: [] for k in UST}
    for yr in range(start_year, datetime.now(timezone.utc).year + 1):
        t = get("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
                f"{yr}/all?type=daily_treasury_yield_curve&field_tdr_date_value={yr}&page&_format=csv")
        for r in csv.DictReader(io.StringIO(t)):
            d = datetime.strptime(r["Date"], "%m/%d/%Y").date().isoformat()
            for k, c in UST.items():
                try:
                    out[k].append([d, round(float(r[c]), 4)])
                except (KeyError, TypeError, ValueError):
                    pass
    return {k: sorted(v) for k, v in out.items()}


def effr(start):
    """NY Fed effective fed funds rate (fallback when FRED is unreachable)"""
    j = json.loads(get(f"https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate={start}&endDate={datetime.now(timezone.utc).date().isoformat()}"))
    return sorted([o["effectiveDate"], float(o["percentRate"])] for o in j.get("refRates", []) if o.get("percentRate") is not None)


def fx_redate(d):
    """Yahoo stamps currency (=X) daily bars one trading day late: a finished bar dated D holds the price at the start of D in
    London, i.e. the previous New York evening, and the newest bar is unfinished (live). Checked against the Bank of Canada
    daily rate: CAD=X moves dated D match BoC moves dated D-1 (correlation 0.94), not D (-0.11). Each finished bar moves to
    the previous weekday (currencies trade on US holidays) and the unfinished newest bar is left out."""
    out = []
    for a, v in d[:-1]:
        t = datetime.strptime(a, "%Y-%m-%d").date() - timedelta(days=1)
        while t.weekday() >= 5:
            t -= timedelta(days=1)
        out.append([t.isoformat(), v])
    return [r for i, r in enumerate(out) if i + 1 == len(out) or out[i + 1][0] != r[0]]


def yahoo(sym, opens=False, period=None):
    h = PC.ticker_daily(UDC.yf(), sym, period=period or f"{YEARS}y")
    c = h["Close"].dropna()
    out = [[d.strftime("%Y-%m-%d"), round(float(v), 6)] for d, v in c.items() if float(v) == float(v)]
    if not opens:
        return out
    o = h["Open"]
    return out, {d.strftime("%Y-%m-%d"): float(o[d]) for d in c.index if d in o.index and float(o[d]) == float(o[d]) and float(o[d]) > 0}


def no_bad_prints(d, lim=0.06):
    """Drop a close that sits more than 6 % away from both its neighbours: an old bad print, not a move that lasted."""
    return [r for i, r in enumerate(d) if not (0 < i < len(d) - 1 and abs(r[1] / d[i - 1][1] - 1) > lim and abs(r[1] / d[i + 1][1] - 1) > lim)]


def dxycad(since="2005-01-01"):
    """The dollar index and USD/CAD, daily closes on the days both have, as far back as 2005 (owner, Dec 23 2026: the Desk's
    dollar pop-up shows their link over 10 days to 20 years). A small file of its own, read only when the pop-up opens."""
    a = no_bad_prints([r for r in yahoo("DX-Y.NYB", period="max") if r[0] >= since and r[1] > 0])
    b = dict(no_bad_prints([r for r in fx_redate(yahoo("CAD=X", period="max")) if r[0] >= since and r[1] > 0]))
    rows = [(d, v, b[d]) for d, v in a if d in b]
    if len(rows) < 1200:
        raise ValueError(f"only {len(rows)} common days")
    return {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "src": "Yahoo Finance daily closes (DX-Y.NYB, CAD=X re-dated to the New York close)",
            "d": [r[0] for r in rows], "dxy": [round(r[1], 3) for r in rows], "usdcad": [round(r[2], 5) for r in rows]}


def back_adjust(sym, cont, opens):
    """Remove the continuous series' contract-roll gaps (owner, Dec 19 2026, BUG-005): the same CBOT roll rule and ratio
    back-adjustment as the expected ranges (scripts/ranges.py roll_days / roll_adjust). Every close before a roll day is
    scaled by that day's open over the previous close, so a roll never shows as a price move; the latest closes are
    unchanged. Returns (closes, number of rolls removed)."""
    import numpy as np
    import ranges as R
    if sym not in R.ROLL_CYCLE or len(cont) < 3:
        return cont, 0
    dates = [d for d, _ in cont]
    C = np.array([v for _, v in cont], dtype=float)
    O = np.array([opens.get(d, v) for d, v in cont], dtype=float)
    _, _, _, C2, rolls = R.roll_adjust(sym, dates, O, O.copy(), O.copy(), C)
    return [[d, round(float(v), 6)] for d, v in zip(dates, C2)], len(rolls)


GRAIN_EX = {"corn": "CBT", "soybeans": "CBT", "wheat": "CBT"}


def front_contract(k, sym):
    """The contract the desk prices: the grain tiles' front (data.json roll), else the month Yahoo's continuous points to."""
    if k in GRAIN_EX:
        try:
            D = json.load(open(os.path.join(ROOT, "data.json"), encoding="utf-8"))["DATA"]
            c = D["grains"][k]["roll"][0]["contract"]
            if c:
                return c + "." + GRAIN_EX[k]
        except Exception:
            pass
    try:
        return UDC.yf().Ticker(sym).info.get("underlyingSymbol")
    except Exception:
        return None


def roll_correct(k, sym, cont):
    """Futures without roll jumps (owner, Nov 29 2026): the actual contract's own closes for as far back as it trades; only
    before its first close is the continuous series spliced in, ratio-joined at that date and marked (Yahoo keeps no expired
    months, so older rolls cannot be removed). Returns (closes, contract, spliced_before)."""
    con = front_contract(k, sym)
    if not con:
        return cont, None, None
    c = yahoo(con)
    if len(c) < 60:
        return cont, None, None
    first = c[0][0]
    C = dict(cont)
    j = next((d for d, _ in cont if d >= first and C.get(d)), None)
    if not j:
        return c, con, None
    ratio = dict(c)[j] / C[j] if j in dict(c) else 1.0
    head = [[d, round(v * ratio, 6)] for d, v in cont if d < first]
    return head + c, con, (first if head else None)


def fred(sid, start):
    """Daily FRED closes: the FRED API v2 snapshot (fred.json) or the graph CSV, via ud_common (the CSV refuses runners
    since Dec 18 2026)."""
    return [[d, round(v, 4)] for d, v in UDC._fred_fetch(sid, start)]

def valet(sid, start):
    j = json.loads(get(f"https://www.bankofcanada.ca/valet/observations/{sid}/json?start_date={start}"))
    out = []
    for o in j.get("observations", []):
        v = (o.get(sid) or {}).get("v")
        try:
            out.append([o["d"], round(float(v), 4)])
        except (TypeError, ValueError):
            pass
    return out


def diff(a, b, mult=1.0, nd=2):   # a − b on common dates
    B = dict(b)
    return [[d, round((v - B[d]) * mult, nd)] for d, v in a if d in B]


def main():
    start = (datetime.now(timezone.utc) - timedelta(days=365 * YEARS + 10)).strftime("%Y-%m-%d")
    S, errs = {}, {}
    for k, (sym, name, dec) in YAHOO.items():
        try:
            d, con, cut, nroll = None, None, None, 0
            if sym.endswith("=F"):
                d, op = yahoo(sym, opens=True)
                d, nroll = back_adjust(sym, d, op)
                d, con, cut = roll_correct(k, sym, d)
            else:
                d = yahoo(sym)
                if sym.endswith("=X"):
                    d = fx_redate(d)
            if k in CENTS:
                d = [[a, round(v / 100, 6)] for a, v in d]
            S[k] = {"name": name, "src": f"Yahoo Finance {con or sym} daily close" + ("; re-dated to the New York close (Yahoo stamps currency bars a day late)" if sym.endswith("=X") else "") + (f"; before {cut}: {sym} continuous front month, back-adjusted at each contract roll ({nroll} rolls) and ratio-joined" if cut and nroll else f"; before {cut}: {sym} continuous front month, ratio-joined, not roll-adjusted" if cut else ""),
                    "dec": dec, "unit": "", "d": d}
            if sym.endswith("=X"):
                S[k]["redated"] = 1
            if con:
                S[k]["contract"] = con.split(".")[0]
            if cut:
                S[k]["spliced_before"] = cut
                if nroll:
                    S[k]["roll_adjusted"] = nroll
        except Exception as e:
            errs[k] = f"{type(e).__name__}: {e}"[:160]
    try:
        for k, d in treasury(int(start[:4])).items():
            if d:
                S["ust" + k] = {"name": "US Treasury " + k + " par yield (%)", "src": "U.S. Treasury daily par yield curve", "dec": 3, "unit": "%", "d": d}
    except Exception as e:
        errs["ust"] = f"{type(e).__name__}: {e}"[:160]
    try:
        S["fed_hi"] = {"name": "Fed funds target, upper bound (%)", "src": "FRED DFEDTARU", "dec": 2, "unit": "%", "d": fred(FRED["fed_hi"], start)}
    except Exception as e:
        errs["fed_hi"] = f"{type(e).__name__}: {e}"[:160]
        try:
            S["fed_hi"] = {"name": "Fed funds effective rate (%)", "src": "New York Fed EFFR (FRED unreachable)", "dec": 2, "unit": "%", "d": effr(start)}
        except Exception as e2:
            errs["effr"] = f"{type(e2).__name__}: {e2}"[:160]
    for k, sid in VALET.items():
        try:
            S[k] = {"name": {"ca2y": "Government of Canada 2Y benchmark yield (%)", "ca10y": "Government of Canada 10Y benchmark yield (%)", "boc": "Bank of Canada policy rate (%)"}[k],
                    "src": f"Bank of Canada Valet {sid}", "dec": 3 if k != "boc" else 2, "unit": "%", "d": valet(sid, start)}
        except Exception as e:
            errs[k] = f"{type(e).__name__}: {e}"[:160]
    # derived
    if "ust2Y" in S and "ust10Y" in S:
        S["s2s10s"] = {"name": "US 2s10s curve (10Y − 2Y, bp)", "src": "U.S. Treasury 10Y − 2Y", "dec": 1, "unit": "bp", "d": diff(S["ust10Y"]["d"], S["ust2Y"]["d"], 100, 1)}
    if "ust2Y" in S and "ca2y" in S:
        S["usca2y"] = {"name": "US − Canada 2Y yield gap (bp)", "src": "U.S. Treasury 2Y − BoC 2Y", "dec": 1, "unit": "bp", "d": diff(S["ust2Y"]["d"], S["ca2y"]["d"], 100, 1)}
    if "ust10Y" in S and "ca10y" in S:
        S["usca10y"] = {"name": "US − Canada 10Y yield gap (bp)", "src": "U.S. Treasury 10Y − BoC 10Y", "dec": 1, "unit": "bp", "d": diff(S["ust10Y"]["d"], S["ca10y"]["d"], 100, 1)}
    if "brent" in S and "wti" in S:
        S["brentwti"] = {"name": "Brent − WTI spread ($/bbl)", "src": "Yahoo BZ=F − CL=F", "dec": 2, "unit": "$", "d": diff(S["brent"]["d"], S["wti"]["d"], 1, 2)}
    if "copper" in S and "gold" in S:
        S["cugold"] = {"name": "Copper/gold ratio (×1000)", "src": "Yahoo HG=F ÷ GC=F", "dec": 3, "unit": "", "d": [[d, round(v / g * 1000, 4)] for (d, v), g in ((x, dict(S["gold"]["d"]).get(x[0])) for x in S["copper"]["d"]) if g]}
    # grain relationships (owner, Nov 26 2026): board crush, wheat–corn spread, soy/corn ratio — all from the same daily closes
    if all(k in S for k in ("soymeal", "soyoil", "soybeans")):
        M, O = dict(S["soymeal"]["d"]), dict(S["soyoil"]["d"])
        S["crush"] = {"name": "Soybean board crush ($/bu) = meal×0.022 + oil×0.11 − beans", "src": "Yahoo ZM=F, ZL=F, ZS=F daily closes", "dec": 2, "unit": "$",
                      "d": [[d, round(M[d] * 0.022 + O[d] * 0.11 - v, 4)] for d, v in S["soybeans"]["d"] if d in M and d in O]}
    if "wheat" in S and "corn" in S:
        S["wheatcorn"] = {"name": "Wheat − corn spread ($/bu)", "src": "Yahoo ZW=F − ZC=F", "dec": 4, "unit": "$", "d": diff(S["wheat"]["d"], S["corn"]["d"], 1, 4)}
    if "soybeans" in S and "corn" in S:
        Cn = dict(S["corn"]["d"])
        S["soycorn"] = {"name": "Soybean / corn price ratio", "src": "Yahoo ZS=F ÷ ZC=F", "dec": 3, "unit": "", "d": [[d, round(v / Cn[d], 4)] for d, v in S["soybeans"]["d"] if Cn.get(d)]}
    for k, v in S.items():
        print(f"{k:10s} {len(v['d']):5d} pts  {v['d'][0][0] if v['d'] else '-'} → {v['d'][-1][0] if v['d'] else '-'}")
    for k, e in errs.items():
        print(f"! {k}: {e}")
    if not S:
        raise SystemExit("nothing fetched")
    body = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "years": YEARS, "series": S, "errors": errs}
    try:
        long = dxycad(); print(f"dxycad     {len(long['d']):5d} days {long['d'][0]} → {long['d'][-1]}")
    except Exception as e:
        long = None; print(f"! dxycad: {type(e).__name__}: {e}"[:200])   # the file already published stays
    if "--dry-run" in sys.argv:
        return
    publish(body, long)
    print("published history.json to the history branch")


def publish(body, long=None):
    DF.put("history", {"history.json": body, **({"dxycad.json": long} if long else {})}, body["updated_at"])


if __name__ == "__main__":
    main()
