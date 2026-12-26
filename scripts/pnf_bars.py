#!/usr/bin/env python3
"""Prices for the point and figure charts (owner, Dec 26 2026: "add this point and figure chart to indices and individual commodities under US market ... historical data
also, like for last 3 years or maybe 10 years") -> one file a market on the `pnf` branch, read only when that chart is opened.

  pf_<id>.json    d = daily closes for ten years, h = one-hour closes for up to two years, m = 5-minute closes for up to 60 days (what Yahoo keeps)
  pfo_<id>.json   the at-the-money call and put of the nearest monthly expiry (S&P 500, Nasdaq 100, Dow through DIA options), last trades only: a bar without a
                  trade is left out, because repeating an old price would draw moves that never happened
Futures: the contract the desk prices, for as long as it has traded; before that the nearest contract with every contract change taken out (history.py), so a
change of contract never looks like a move. Times are minutes since 1970 (UTC). The page draws boxes from these closes; nothing here is estimated.
Grain options come from Interactive Brokers through Claude's tasks (opt_bars.py), because no free feed carries them.

  python scripts/pnf_bars.py [--full] [--dry-run] [--only corn,spx]      --full also reads the daily and one-hour closes (once a day, after the close)"""
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402
import history as H       # noqa: E402
import ud_common as UDC   # noqa: E402

YEARS = 10
# id: (Yahoo symbol, name, decimals, group, unit)
M = {"spx": ("^GSPC", "S&P 500", 2, "ix", ""), "ndx": ("^NDX", "Nasdaq 100", 2, "ix", ""), "dji": ("^DJI", "Dow Jones", 2, "ix", ""), "rut": ("^RUT", "Russell 2000", 2, "ix", ""),
     "corn": ("ZC=F", "Corn", 4, "cm", "$/bu"), "soybeans": ("ZS=F", "Soybeans", 4, "cm", "$/bu"), "wheat": ("ZW=F", "Wheat", 4, "cm", "$/bu"),
     "soymeal": ("ZM=F", "Soybean meal", 1, "cm", "$/t"), "soyoil": ("ZL=F", "Soybean oil", 2, "cm", "¢/lb"), "wti": ("CL=F", "WTI crude", 2, "cm", "$/bbl"),
     "brent": ("BZ=F", "Brent crude", 2, "cm", "$/bbl"), "natgas": ("NG=F", "Natural gas", 3, "cm", "$/MMBtu"), "gold": ("GC=F", "Gold", 1, "cm", "$/oz"),
     "silver": ("SI=F", "Silver", 3, "cm", "$/oz"), "copper": ("HG=F", "Copper", 4, "cm", "$/lb"), "platinum": ("PL=F", "Platinum", 1, "cm", "$/oz"), "palladium": ("PA=F", "Palladium", 1, "cm", "$/oz")}
OPT = {"spx": ("^SPX", 25, 1), "ndx": ("^NDX", 100, 1), "dji": ("DIA", 5, 100)}      # chain, strike step worth reading, scale to index points
KEEP = 3                                                                              # strikes kept: the one at the money now and the two before it
SPAN = {"m": ("60d", "5m"), "h": ("730d", "1h")}


def mins(ts):
    return int(ts.timestamp() // 60)


def bars(sym, period, interval, div=1.0, traded=False):
    """[[minute, close]] of a symbol; with traded=True [[minute, close, volume]] of the bars in which it really traded"""
    h = UDC.yf().Ticker(sym).history(period=period, interval=interval, auto_adjust=False)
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


def daily(k, sym):
    H.YEARS = YEARS
    cont, op = H.yahoo(sym, opens=True); cont, n = H.back_adjust(sym, cont, op)
    if sym.endswith("=F"):
        rows, con, spliced = H.roll_correct(k, sym, cont)
    else:
        rows, con, spliced = cont, None, None
    return rows, con, spliced, n


def market(k, full, prev):
    sym, name, dec, grp, unit = M[k]; div = 100.0 if k in H.CENTS else 1.0; out = dict(prev or {})
    out.update(id=k, name=name, dec=dec, grp=grp, unit=unit)
    if full or not out.get("d"):
        rows, con, spliced, n = daily(k, sym)
        base = date(1970, 1, 1); rows = [[(date.fromisoformat(d) - base).days, round(v / div, 6)] for d, v in H.no_bad_prints(rows)]
        if len(rows) < 250:
            raise ValueError(f"only {len(rows)} days")
        out.update(d=pack(rows), contract=(con or "").split(".")[0], spliced=spliced, rolls=n)
    own = next((s for s in ([H.front_contract(k, sym)] if sym.endswith("=F") else []) if s), None) or sym
    for x in ("m", "h") if full or not out.get("h") else ("m",):
        per, iv = SPAN[x]; new = bars(own, per if full or not out.get(x) else "5d", iv, div); same = (prev or {}).get("contract") == out.get("contract")
        rows = merge(unpack(out.get(x)) if same else [], new, {"m": 90 * 1440, "h": 760 * 1440}[x])
        if len(rows) < 20:
            raise ValueError(f"only {len(rows)} bars of {iv}")
        out[x] = pack(rows)
    return out


def monthly(days, today):
    """the nearest monthly expiry (third Friday, or the day before when that Friday is a holiday) at least five days away"""
    for d in sorted(days):
        x = date.fromisoformat(d); f = date(x.year, x.month, 1); third = f + timedelta(days=(4 - f.weekday()) % 7 + 14)
        if x in (third, third - timedelta(days=1)) and (x - today).days >= 5:
            return d
    return None


def options(k, spot, full, prev, today):
    und, step, scale = OPT[k]; T = UDC.yf().Ticker(und); exp = monthly(T.options, today)
    if not exp:
        raise ValueError("no monthly expiry listed")
    ch = T.option_chain(exp); side = {}
    for s, df in (("c", ch.calls), ("p", ch.puts)):
        for r in df.itertuples():
            v = float(getattr(r, "volume", 0) or 0); v = v if v == v else 0
            side.setdefault(float(r.strike), {}).setdefault(s, []).append((v, r.contractSymbol))
    good = [x for x, q in side.items() if len(q) == 2 and abs(x / step - round(x / step)) < 1e-9]
    if not good:
        raise ValueError("no strike with a call and a put")
    px = spot if scale == 1 else float(T.fast_info["lastPrice"]); atm = min(good, key=lambda x: abs(x - px))
    old = [s for s in (prev or {}).get("strikes") or [] if s.get("expires") == exp and s["k"] != atm * scale][:KEEP - 1]
    was = next((s for s in (prev or {}).get("strikes") or [] if s.get("expires") == exp and s["k"] == atm * scale), {})
    row = {"k": atm * scale, "expires": exp, "chain": datetime.fromisoformat(exp).strftime("%b-%y"), "contract": und.strip("^")}
    for s in ("c", "p"):
        sym = max(side[atm][s])[1]; w = was.get(s) or {}; row[s] = {}
        for x, per, iv, keep in (("m", "60d", "5m", 90), ("h", "730d", "1h", 760), ("d", "2y", "1d", 760)):
            if full or not w.get(x) or x == "m":
                row[s][x] = merge(w.get(x), bars(sym, per if full or not w.get(x) else "5d", iv, traded=True), keep * 1440)
            else:
                row[s][x] = w[x]
    return {"id": k, "unit": "$", "dec": 2, "src": "Yahoo Finance, delayed about 15 minutes" + (" (DIA options, strike × 100)" if scale != 1 else ""), "atm": row["k"], "strikes": [row] + old}


def main():
    a = sys.argv[1:]; full, dry = "--full" in a, "--dry-run" in a; only = a[a.index("--only") + 1].split(",") if "--only" in a else list(M)
    now = datetime.now(timezone.utc); stamp = now.isoformat(timespec="seconds"); out, err = {}, {}
    for k in only:
        try:
            r = market(k, full, DF.get("pnf", f"pf_{k}.json", {}) or {}); r["updated_at"] = stamp; out[f"pf_{k}.json"] = r
            print(f"{k:10s} {r.get('contract') or M[k][0]:9s} d {len(r['d']['t'])}  h {len(r['h']['t'])}  m {len(r['m']['t'])}  last {r['m']['c'][-1]}")
        except Exception as e:
            err[k] = f"{type(e).__name__}: {e}"[:160]; print("!", k, err[k]); continue
        if k in OPT:
            try:
                o = options(k, r["m"]["c"][-1], full, DF.get("pnf", f"pfo_{k}.json", {}) or {}, now.date()); o["updated_at"] = stamp; out[f"pfo_{k}.json"] = o; s = o["strikes"][0]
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
