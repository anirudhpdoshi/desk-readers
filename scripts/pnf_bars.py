#!/usr/bin/env python3
"""Prices for the point and figure charts (owner, Dec 26 2026: "add this point and figure chart to indices and individual commodities under US market ... historical data
also, like for last 3 years or maybe 10 years") -> one file a market on the `pnf` branch, read only when that chart is opened.

  pf_<id>.json    d = daily closes for ten years, h = one-hour closes for up to two years, m = 5-minute closes for up to 60 days (what Yahoo keeps)
  ha_<id>.json, ha5_<id>.json    candles for the Heiken Ashi charts (ha_bars.py), out of the same readings
  pfo_<id>.json   the at-the-money call and put of the nearest monthly expiry of the index's own ETF (SPY, QQQ, DIA; the monthly SPX and NDX contracts
                  hardly trade between the big blocks), with each day's open interest. Last trades only: a bar without a
                  trade is left out, because repeating an old price would draw moves that never happened
Futures: the contract the desk prices, for as long as it has traded; before that the nearest contract with every contract change taken out (history.py), so a
change of contract never looks like a move. Times are minutes since 1970 (UTC). The page draws boxes from these closes; nothing here is estimated.
Grain options come from Interactive Brokers through Claude's tasks (opt_bars.py), because no free feed carries them.

  python scripts/pnf_bars.py [--full] [--dry-run] [--only corn,spx | --only in]      `in` = the Indian indexes, read on NSE's own days (without --only they are left out);
  --full also reads the daily and one-hour closes (once a day, after the close)"""
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402
import ha_bars as HA      # noqa: E402
import history as H       # noqa: E402
import ranges as R        # noqa: E402
import ud_common as UDC   # noqa: E402

YEARS = 10
# id: (Yahoo symbol, name, decimals, group, unit)
M = {"spx": ("^GSPC", "S&P 500", 2, "ix", ""), "ndx": ("^NDX", "Nasdaq 100", 2, "ix", ""), "dji": ("^DJI", "Dow Jones", 2, "ix", ""), "rut": ("^RUT", "Russell 2000", 2, "ix", ""),
     "nifty": ("^NSEI", "Nifty 50", 2, "in", ""), "banknifty": ("^NSEBANK", "Bank Nifty", 2, "in", ""),
     "corn": ("ZC=F", "Corn", 4, "cm", "$/bu"), "soybeans": ("ZS=F", "Soybeans", 4, "cm", "$/bu"), "wheat": ("ZW=F", "Wheat", 4, "cm", "$/bu"),
     "soymeal": ("ZM=F", "Soybean meal", 1, "cm", "$/t"), "soyoil": ("ZL=F", "Soybean oil", 2, "cm", "¢/lb"), "wti": ("CL=F", "WTI crude", 2, "cm", "$/bbl"),
     "brent": ("BZ=F", "Brent crude", 2, "cm", "$/bbl"), "natgas": ("NG=F", "Natural gas", 3, "cm", "$/MMBtu"), "gold": ("GC=F", "Gold", 1, "cm", "$/oz"),
     "silver": ("SI=F", "Silver", 3, "cm", "$/oz"), "copper": ("HG=F", "Copper", 4, "cm", "$/lb"), "platinum": ("PL=F", "Platinum", 1, "cm", "$/oz"), "palladium": ("PA=F", "Palladium", 1, "cm", "$/oz")}
OPT = {"spx": ("SPY", 5), "ndx": ("QQQ", 5), "dji": ("DIA", 5)}      # the ETF, the strike step in which most of its trading sits
NEAR, OLD, SOON = 3, 2, 21      # strikes read: the three nearest to the price, and two that were; the next expiry is collected from 21 days before the current one ends
ROWS = (("m", "1mo", "5m", 35), ("h", "1mo", "1h", 760), ("d", "2y", "1d", 760))      # what is read of an option, and how many days of it stay (Yahoo refuses 60 days and 730 days for contracts listed long ago)
SPAN = {"m": ("60d", "5m"), "h": ("730d", "1h")}


def mins(ts):
    return int(ts.timestamp() // 60)


_READ = {}


def frame(sym, period, interval):
    """one reading of Yahoo, shared by the two kinds of chart"""
    k = (sym, period, interval)
    if k not in _READ:
        _READ[k] = UDC.yf().Ticker(sym).history(period=period, interval=interval, auto_adjust=False)
    return _READ[k]


def bars(sym, period, interval, div=1.0, traded=False):
    """[[minute, close]] of a symbol; with traded=True [[minute, close, volume]] of the bars in which it really traded"""
    h = frame(sym, period, interval)
    out = []
    for t, r in h.iterrows():
        c, v = float(r["Close"]), float(r.get("Volume") or 0)
        if c == c and c > 0 and (not traded or v > 0):
            out.append([mins(t), round(c / div, 6)] + ([int(v)] if traded else []))
    return out


def merge(old, new, keep):
    """the newer reading wins; `keep` minutes of history stay"""
    d = {r[0]: r for r in old or []}; d.update({r[0]: r for r in new}); k = sorted(d)
    return [d[x] for x in k if x >= k[-1] - keep] if k else []


def pack(rows):
    """two short lists instead of a pair a bar: the first minute, then the steps"""
    t, last = [], 0
    for r in rows:
        t.append(r[0] - last); last = r[0]
    return {"t": t, "c": [r[1] for r in rows]}


def unpack(p):
    out, t = [], 0
    for s, c in zip((p or {}).get("t") or [], (p or {}).get("c") or []):
        t += s; out.append([t, c])
    return out


def trade_day(minute):
    """the CBOT session a bar belongs to: the evening session (from 8 PM in New York) is the next day's"""
    return (datetime.fromtimestamp(minute * 60, timezone.utc).astimezone(H.PC.NY) + timedelta(hours=4)).date().isoformat()


def hourly(k, own, sym, div, fac):
    """one-hour closes as far back as Yahoo gives them: the contract itself, else the nearest contract with its changes taken out like the daily closes"""
    for per in ("730d", "1y", "6mo") if own != sym else ("730d",):
        try:
            r = bars(own, per, "1h", div)
        except Exception:
            r = []
        if len(r) >= 300:
            return r, own
    if own == sym:
        raise ValueError("no one-hour bars")
    r = bars(sym, "730d", "1h", div); days = sorted(fac); last = days[-1]
    return [[t, round(c * fac.get(trade_day(t), 1.0 if trade_day(t) >= last else fac[max([d for d in days if d <= trade_day(t)] or [days[0]])]), 6)] for t, c in r], sym


def daily(k, sym):
    H.YEARS = YEARS
    raw, op = H.yahoo(sym, opens=True); cont, n = H.back_adjust(sym, raw, op); R = dict(raw); fac = {d: v / R[d] for d, v in cont if R.get(d)}
    if sym.endswith("=F"):
        rows, con, spliced = H.roll_correct(k, sym, cont)
    else:
        rows, con, spliced = cont, None, None
    return rows, con, spliced, n, fac


_OWN = {}


def own_contract(k):
    """the contract the desk prices, asked once a run"""
    if k not in _OWN:
        _OWN[k] = next((s for s in ([H.front_contract(k, M[k][0])] if M[k][0].endswith("=F") else []) if s), None) or M[k][0]
    return _OWN[k]


def market(k, full, prev):
    sym, name, dec, grp, unit = M[k]; div = 100.0 if k in H.CENTS else 1.0; out = dict(prev or {})
    out.update(id=k, name=name, dec=dec, grp=grp, unit=unit)
    if full or not out.get("d"):
        rows, con, spliced, n, fac = daily(k, sym)
        base = date(1970, 1, 1); rows = [[(date.fromisoformat(d) - base).days, round(v / div, 6)] for d, v in H.no_bad_prints(rows)]
        if len(rows) < 250:
            raise ValueError(f"only {len(rows)} days")
        out.update(d=pack(rows), contract=(con or "").split(".")[0], spliced=spliced, rolls=n)
    own = own_contract(k)
    same = (prev or {}).get("contract") == out.get("contract")
    for x in ("m", "h") if full or not out.get("h") else ("m",):
        per, iv = SPAN[x]
        if x == "h":
            if not full and out.get("d"):
                fac = daily(k, sym)[4]
            new, out["hsrc"] = hourly(k, own, sym, div, fac)
        else:
            new = bars(own, per if full or not out.get(x) else "5d", iv, div)
        rows = merge(unpack(out.get(x)) if same else [], new, {"m": 90 * 1440, "h": 760 * 1440}[x])
        if len(rows) < 20:
            raise ValueError(f"only {len(rows)} bars of {iv}")
        out[x] = pack(rows)
    return out


def candle_files(k, full, prev, prev5, own):
    """(two-hour and daily candles, 5-minute candles) of one market, out of the readings market() has just made where they are the same"""
    sym, name, dec, grp, unit = M[k]; div = 100.0 if k in H.CENTS else 1.0; fut = sym.endswith("=F"); base = date(1970, 1, 1); own = own or sym
    day = (lambda t: (datetime.fromtimestamp(t * 60, timezone.utc).astimezone(HA.NY) + timedelta(hours=4 if k in HA.CBOT else 6)).date().isoformat()) if fut else (lambda t: datetime.fromtimestamp(t * 60, timezone.utc).astimezone(HA.IST if grp == "in" else HA.NY).date().isoformat())
    head = {"id": k, "name": name, "dec": dec, "grp": grp, "unit": unit, "contract": own.split(".")[0] if own != sym else ""}; same = (prev or {}).get("contract") == head["contract"]
    m = HA.candles(frame(own, "60d" if (own, "60d", "5m") in _READ else "5d", "5m"), div); out = dict(prev or {}); out.update(head); H5 = HA.two_hours(HA.last_days(m, 5, day), k, grp)
    if full or not out.get("d") or not same:
        on = lambda n: (base + timedelta(days=n)).isoformat(); iso = lambda r: on(r[0])
        z = HA.IST if grp == "in" else HA.NY
        def days(s):
            return [[(datetime.fromtimestamp(r[0] * 60, timezone.utc).astimezone(z).date() - base).days] + r[1:] for r in HA.candles(daily_frame(s), div)]
        raw = cont = days(sym); rolls = None
        if sym in R.ROLL_CYCLE and len(raw) > 2:
            import numpy as np
            o, h, l, c, L = R.roll_adjust(sym, [iso(r) for r in raw], *[np.array([r[i] for r in raw], dtype=float) for i in range(1, 5)]); rolls = len(L)
            cont = [[r[0], float(o[i]), float(h[i]), float(l[i]), float(c[i]), r[5]] for i, r in enumerate(raw)]
        elif k in ("wti", "brent", "natgas"):
            cont, rolls = HA.energy_adjust(k, raw, on)
        its = days(own) if own != sym else []; since = HA.taken_over([[iso(r), r[5]] for r in its], [[iso(r), r[5]] for r in raw]); D, since = HA.join(cont, its, since, on)
        A = {iso(r): r[4] for r in cont}; T = {iso(r): r[4] for r in its}; lift = next((T[d] / A[d] for d in sorted(A) if since and d >= since and d in T), 1.0)      # from the nearest contract's level to the desk's own contract
        good = {r[0] for r in H.no_bad_prints([[r[0], r[4]] for r in D])}; D = [r for r in D if r[0] in good]
        hc = HA.candles(frame(sym, "730d", "1h"), div); moved = 0
        if fut:
            W = {iso(r): r[4] for r in raw}; F, moved = HA.hour_factors(k, W, {d: A[d] / W[d] for d in A if W.get(d)}, hc, day); known = sorted(F)
            near = lambda d: F.get(d) or F[max([x for x in known if x <= d] or known[:1])]
            hc = [[r[0]] + [x * near(day(r[0])) * lift for x in r[1:5]] + [r[5]] for r in hc]
        new, want = [], sum(1 for r in hc if since and day(r[0]) >= since)
        for per in ("730d", "1y", "6mo", "3mo", "1mo") if since else ():      # Yahoo gives next to nothing for a long period of some contracts
            try:
                x = [r for r in HA.candles(frame(own, per, "1h"), div) if day(r[0]) >= since]
            except Exception:
                x = []
            new = x if len(x) > len(new) else new
            if len(new) >= 0.7 * want:
                break
        mine = bool(since) and len(new) >= 0.7 * want      # too little of its own: the nearest contract stays, at the desk's level
        rows = HA.merge([r for r in hc if day(r[0]) < since], new) if mine else hc
        D = HA.real_from(HA.mend(D, rows, lambda t: (date.fromisoformat(day(t)) - base).days)); off = HA.apart(D, rows, on, day)
        print("    " + f"contract changes: days {rolls}, hours {moved}; own hours {'yes' if mine else 'no'}; days whose close is not in the hours: {len(off)} {off[-3:]}")
        if len(D) < 250 or len(rows) < 1000:
            raise ValueError(f"only {len(D)} daily candles, {len(rows)} hours")
        out.update(d=HA.pack(D, dec), h=HA.pack(HA.merge(HA.two_hours(rows, k, grp), H5, HA.KEEP_H * 1440), dec), since=since, rolls=rolls)
    else:
        out["h"] = HA.pack(HA.merge(HA.unpack(out["h"], dec), H5, HA.KEEP_H * 1440), dec)
    five = HA.last_days(HA.merge(HA.unpack((prev5 or {}).get("m"), dec) if same else [], m), HA.DAYS5, day)
    return out, dict(head, m=HA.pack([r[:6] for r in five], dec))


def daily_frame(s):
    k = (s, "10y", "1d")
    if k not in _READ:
        _READ[k] = H.PC.ticker_daily(UDC.yf(), s, period=f"{YEARS}y")
    return _READ[k]


def monthly(days, today):
    """the nearest monthly expiry (third Friday, or the day before when that Friday is a holiday) at least five days away"""
    for d in sorted(days):
        x = date.fromisoformat(d); f = date(x.year, x.month, 1); third = f + timedelta(days=(4 - f.weekday()) % 7 + 14)
        if x in (third, third - timedelta(days=1)) and (x - today).days >= 5:
            return d
    return None


def hourly_of(h, m):
    """the one-hour line of an option: the closes read as such, and for every hour with 5-minute trades the last of them (Yahoo has no hourly line of most options)"""
    d = {r[0] // 60: r for r in h or []}; g = {}
    for t, p, v in m or []:
        q = g.get(t // 60); g[t // 60] = [q[0] if q else t, p, (q[2] if q else 0) + v]
    d.update(g); return [d[x] for x in sorted(d)]


def strikes(etf, step, exp, px, S, prev, seed, full, today, old=0, read=None):
    """the strikes nearest to the price (and `old` that were), each with its call and put: 5 minutes, hours, days and open interest"""
    read = read or bars; good = sorted((x for x, q in S.items() if len(q) == 2 and abs(x / step - round(x / step)) < 1e-9), key=lambda x: abs(x - px))
    if not good:
        raise ValueError("no strike with a call and a put")
    P = [s for s in prev if s.get("expires") == exp and s.get("contract") == etf]; near = good[:NEAR]; out = []
    for k in near + [s["k"] for s in P if s["k"] not in near and s["k"] in good][:old]:
        was = next((s for s in P if s["k"] == k), {}); base = next((s for s in seed if s["k"] == k and s["expires"] == exp and s["contract"] == etf), {})
        row = {"k": k, "expires": exp, "chain": datetime.fromisoformat(exp).strftime("%b-%y"), "contract": etf}
        for s in ("c", "p"):
            w, b = was.get(s) or {}, base.get(s) or {}; row[s] = {}
            for x, per, iv, keep in ROWS:
                have = merge(b.get(x), w.get(x) or [], keep * 1440); row[s][x] = merge(have, read(S[k][s][0], per if full or not have else "5d", iv, traded=True), keep * 1440) if full or not w.get(x) or x == "m" else have
            row[s]["h"] = hourly_of(row[s]["h"], row[s]["m"])
        # open interest: the exchange's figure for the session before; it changes once a day, before the open
        q = [r for r in was.get("oi") or [] if r[0] != today.isoformat()]; row["oi"] = (q + [[today.isoformat(), S[k]["c"][1], S[k]["p"][1]]])[-60:] if today.weekday() < 5 and S[k]["c"][1] + S[k]["p"][1] else q
        out.append(row)
    return out


def options(k, full, prev, today):
    etf, step = OPT[k]; T = UDC.yf().Ticker(etf); days = list(T.options); exp = monthly(days, today); px = float(T.fast_info["lastPrice"])
    if not exp:
        raise ValueError("no monthly expiry listed")
    def chain(e):
        ch = T.option_chain(e); S = {}
        for s, df in (("c", ch.calls), ("p", ch.puts)):
            for r in df.itertuples():
                oi = getattr(r, "openInterest", 0); S.setdefault(float(r.strike), {})[s] = (r.contractSymbol, int(oi) if oi == oi and oi else 0)
        return S
    P, seed = (prev or {}).get("strikes") or [], (DF.get("main", "opt-seed.json", {}) or {}).get("strikes") or []      # the seed: the past read once from Interactive Brokers (scripts/opt_bars.py seed)
    out = strikes(etf, step, exp, px, chain(exp), P, seed, full, today, OLD); end = date.fromisoformat(exp)
    if (end - today).days <= SOON:      # the next monthly expiry starts to collect its own past, so its charts are not empty on the first day
        nxt = monthly(days, end)
        if nxt:
            out += strikes(etf, step, nxt, px, chain(nxt), P, seed, full, today)
    return {"id": k, "unit": "$", "dec": 2, "src": "Yahoo Finance, " + etf + " options, delayed about 15 minutes" + ("; 5-minute and hourly trades before Dec 24, 2026 from Interactive Brokers" if any(s["contract"] == etf and s["expires"] == exp for s in seed) else ""), "atm": out[0]["k"], "px": round(px, 2), "strikes": out}


def main():
    a = sys.argv[1:]; full, dry = "--full" in a, "--dry-run" in a; only = a[a.index("--only") + 1].split(",") if "--only" in a else [k for k in M if M[k][3] != "in"]; only = [k for k in M if M[k][3] == "in"] if only == ["in"] else only
    now = datetime.now(timezone.utc); stamp = now.isoformat(timespec="seconds"); out, err = {}, {}
    for k in only:
        try:
            r = market(k, full, DF.get("pnf", f"pf_{k}.json", {}) or {}); r["updated_at"] = stamp; out[f"pf_{k}.json"] = r
            print(f"{k:10s} {r.get('contract') or M[k][0]:9s} d {len(r['d']['t'])}  h {len(r['h']['t'])}  m {len(r['m']['t'])}  last {r['m']['c'][-1]}")
        except Exception as e:
            err[k] = f"{type(e).__name__}: {e}"[:160]; print("!", k, err[k]); continue
        try:
            a, b = candle_files(k, full, DF.get("pnf", f"ha_{k}.json", {}) or {}, DF.get("pnf", f"ha5_{k}.json", {}) or {}, own_contract(k)); a["updated_at"] = b["updated_at"] = stamp; out[f"ha_{k}.json"], out[f"ha5_{k}.json"] = a, b
            print(f"  candles  days {len(a['d']['t'])}  two hours {len(a['h']['t'])}  5 min {len(b['m']['t'])}" + (f"  own contract since {a['since']}" if a.get("since") else ""))
        except Exception as e:
            err[k + " candles"] = f"{type(e).__name__}: {e}"[:160]; print("!", k, "candles", err[k + " candles"])
        if k in OPT:
            try:
                o = options(k, full, DF.get("pnf", f"pfo_{k}.json", {}) or {}, now.date()); o["updated_at"] = stamp; out[f"pfo_{k}.json"] = o; s = o["strikes"][0]
                print(f"  options  {s['chain']} {s['k']:g}  " + "  ".join(f"{x} {'call' if x == 'c' else 'put'}: {len(s[x]['m'])}/{len(s[x]['h'])}/{len(s[x]['d'])} traded bars" for x in "cp"))
            except Exception as e:
                err[k + " options"] = f"{type(e).__name__}: {e}"[:160]; print("!", k, "options", err[k + " options"])
    if not out:
        raise SystemExit("nothing fetched")
    if not dry:
        DF.put("pnf", out, stamp); print("published", len(out), "files")
    if len(err) > len(only) // 3:
        raise SystemExit(f"{len(err)} of {len(only)} failed")


if __name__ == "__main__":
    main()
