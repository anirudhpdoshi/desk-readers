"""Second quote source: CNBC's public quote service (no key, nothing private sent). Owner, Dec 24 2026: BCOMIN on the Desk; bond yields
and data as real time as possible.

Why it is needed: Yahoo sends no exchange futures between midnight ET and the early morning (all contracts stopped at 11:55 pm on Dec 23,
while the markets traded), has no Bloomberg commodity indexes, and its Treasury yields stop at 3 pm. This service has all three:
  BCOMIN / BCOMPR / BCOM   Bloomberg commodity indexes, as they are calculated
  US and Canadian yields   every maturity the desk shows, live in trading hours
  futures                  ~10 minutes behind, all night

Rule: Yahoo stays first. A value from here is used only when it is newer by more than 4 minutes, is for the SAME contract month, and is
within a believable distance of what the desk holds. The day change is always measured from the desk's own prior close."""
import re
from datetime import datetime, timedelta, timezone

import requests
from zoneinfo import ZoneInfo

URL = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"}
ET = ZoneInfo("America/New_York")
MC = {"Jan": "F", "Feb": "G", "Mar": "H", "Apr": "J", "May": "K", "Jun": "M", "Jul": "N", "Aug": "Q", "Sep": "U", "Oct": "V", "Nov": "X", "Dec": "Z"}
US_T = {"1M": "US1M", "2M": "US2M", "3M": "US3M", "4M": "US4M", "6M": "US6M", "1Y": "US1Y", "2Y": "US2Y", "3Y": "US3Y", "5Y": "US5Y", "7Y": "US7Y", "10Y": "US10Y", "20Y": "US20Y", "30Y": "US30Y"}
CA_T = {"1M": "CA1M-CA", "3M": "CA3M-CA", "6M": "CA6M-CA", "1Y": "CA1Y-CA", "2Y": "CA2Y-CA", "3Y": "CA3Y-CA", "5Y": "CA5Y-CA", "10Y": "CA10Y-CA", "20Y": "CA20Y-CA", "30Y": "CA30Y-CA"}
BCOM = {"bcomin": ".BCOMIN", "bcompr": ".BCOMPR", "bcom": ".BCOM"}
# world id -> root of the futures (the month is matched) or one symbol; limit = the largest gap to the desk's value that is believable, %
FUT = {"es": "@SP", "nq": "@ND", "ym": "@DJ", "rty": "@TFS", "gold": "@GC", "silver": "@SI", "platinum": "@PL", "palladium": "@PA", "copper": "@HG", "wti": "@CL", "brent": "@LCO", "natgas": "@NG",
       "rbob": "@RB", "heatoil": "@HO", "corn": "@C", "soy": "@S", "wheat": "@W", "soymeal": "@SM", "soyoil": "@BO", "oats": "@O", "steelhrc": "@HRC"}
ONE = {"dxy": ".DXY", "eurusd": "EUR=", "usdjpy": "JPY=", "gbpusd": "GBP=", "usdcad": "CAD=", "usdchf": "CHF=", "usdsek": "SEK=", "n225": ".N225", "hsi": ".HSI", "nifty": ".NSEI", "ftse": ".FTSE", "dax": ".GDAXI"}
WIDE = {"natgas": 12, "dxy": 2, "eurusd": 2, "usdjpy": 2, "gbpusd": 2, "usdcad": 2, "usdchf": 2, "usdsek": 2}


def num(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").replace("−", "-"))
    except (TypeError, ValueError):
        return None


def parse(j):
    """{symbol: {last, prev, open, high, low, ts, month, live, y_hi, y_lo, name}}; a quote without a price or a time is left out"""
    out = {}
    for x in ((j or {}).get("FormattedQuoteResult") or {}).get("FormattedQuote") or []:
        v, t = num(x.get("last")), x.get("last_time") or ""
        if x.get("code") != 0 or v is None or not t:
            continue
        day = bool(re.fullmatch(r"\d{4}-\d\d-\d\d", t))      # after the close and on holidays only the day is sent: that day's close (BCOMIN was gone from the Desk on Christmas Day)
        if day and x.get("symbol") not in BCOM.values():        # prices and yields have their own closes on the desk
            continue
        try:
            ts = datetime.strptime(t + " 17:00", "%Y-%m-%d %H:%M").replace(tzinfo=ET) if day else datetime.strptime(t, "%Y-%m-%dT%H:%M:%S.%f%z")
        except ValueError:
            continue
        m = re.search(r"\((\w{3})'(\d{2})\)", x.get("name") or "")
        out[x["symbol"]] = {"last": v, "prev": num(x.get("previous_day_closing")), "open": num(x.get("open")), "high": num(x.get("high")), "low": num(x.get("low")), "ts": ts, "live": x.get("realTime") == "true", "day": day,
                            "month": MC.get(m[1], "?") + m[2] if m else None, "y_hi": num(x.get("yrhiprice")), "y_lo": num(x.get("yrloprice")), "name": x.get("name")}
    return out


SNAPNOW = {}     # the latest set, refreshed by fill_live every loop


def read(symbols, get=None):
    out, L = {}, list(dict.fromkeys(symbols))
    for i in range(0, len(L), 40):
        r = (get or requests.get)(URL, params={"symbols": "|".join(L[i:i + 40]), "requestMethod": "itv", "noform": "1", "partnerId": "2", "fund": "1", "exthrs": "1", "output": "json", "events": "1"}, headers=UA, timeout=12)
        r.raise_for_status()
        out.update(parse(r.json()))
    return out


def pick(Q, root, month):
    """the quote of one contract month (H27) among the first few of a futures root, else None"""
    return next((q for n in range(1, 8) if (q := Q.get(f"{root}.{n}")) and q["month"] == month), None)


def month_of(code):
    """SIH27.CMX -> H27"""
    m = re.search(r"([FGHJKMNQUVXZ]\d{2})(?:\.\w+)?$", str(code or ""))
    return m[1] if m else None


def better(q, last, ts, now, lim=8.0, gap=4):
    """use q instead of (last, ts)? Never a quote of a day without a trade: the service then sends an opening price of 0 and the last price as its own
    previous close (Christmas Day 2026: Brent stood on the Desk at 0.00 %, "12:00 AM", instead of its last trade of Christmas Eve)"""
    return bool(q) and not q.get("day") and q.get("open") != 0 and q["ts"] <= now + timedelta(minutes=2) and q["ts"] > ts + timedelta(minutes=gap) and last and abs(q["last"] / last - 1) * 100 <= lim


def symbols_world(recs):
    S = [s for k, s in ONE.items() if k in recs]
    for k, r in FUT.items():
        if k in recs:
            S += [f"{r}.{n}" for n in (1, 2, 3)]
    return S + list(US_T.values()) + [CA_T["2Y"], CA_T["5Y"], CA_T["10Y"], CA_T["30Y"]]


def fill_world(recs, now, Q=None):
    """later quotes on the world records; returns the ids that were moved on"""
    Q, done = Q if Q is not None else read(symbols_world(recs)), []
    for k, r in recs.items():
        if not r or r.get("last") is None:
            continue
        if k in FUT:
            q = pick(Q, FUT[k], month_of(r.get("prev_src")))
        elif k in ONE:
            q = Q.get(ONE[k])
        else:
            continue
        ts = datetime.fromisoformat(r["ts"])
        if not better(q, r["last"], ts, now, WIDE.get(k, 8.0)):
            continue
        day = q["ts"].astimezone(ET).date().isoformat()
        if r.get("session_date") and day > r["session_date"] and q["prev"] and (k in FUT or k == "dxy" or k in WIDE):
            # past midnight New York: a new day on the desk, so the day's move starts from the settlement just made, not from the day before
            r.update(prev_close=q["prev"], prev_date=r["session_date"], session_date=day, open=q["open"], high=q["high"], low=q["low"])
        r["last"] = q["last"]
        r["high"] = max(x for x in (r.get("high"), q["last"]) if x is not None)
        r["low"] = min(x for x in (r.get("low"), q["last"]) if x is not None)
        if r.get("prev_close"):
            r["chg"], r["pct"] = q["last"] - r["prev_close"], (q["last"] / r["prev_close"] - 1) * 100
        if r.get("open"):
            r["pct_open"] = (q["last"] / r["open"] - 1) * 100
        r["ts"] = q["ts"].astimezone(timezone.utc).isoformat()
        r["provider"] = "CNBC (Yahoo sends no later price)"
        r.pop("day_only", None)
        if isinstance(r.get("bars"), list):
            r["bars"] = (r["bars"] + [[int(q["ts"].timestamp()), q["last"]]])[-60:]
        done.append(k)
    for k, s in {"us2y": US_T["2Y"], "us5y": US_T["5Y"], "us10y": US_T["10Y"], "us30y": US_T["30Y"], "ca2y": CA_T["2Y"], "ca10y": CA_T["10Y"]}.items():
        r, q = recs.get(k), Q.get(s)
        day = q["ts"].astimezone(ET).date().isoformat() if q else ""
        offd = r.get("official_date") or ("" if r.get("official_close") is not None else r.get("session_date") or "") if r else ""      # the day of the official close on file
        if r and q and q["prev"] and day > offd and q["ts"] > datetime.fromisoformat(r["ts"]) + timedelta(minutes=4) and abs(q["last"] - r["last"]) <= 0.6:
            off = r.get("official_close", r["last"])
            d = q["last"] - q["prev"]
            r.update(last=q["last"], prev_close=q["prev"], chg=d, chg_bp=round(d * 100, 1), open=q["open"], high=q["high"], low=q["low"], ts=q["ts"].astimezone(timezone.utc).isoformat(),
                     session_date=day, provider="CNBC live yield", note=f"live yield · change vs the previous close · last official close {off:.3f}%", official_close=off)
            done.append(k)
    for k, a, b in (("usca2y", "us2y", "ca2y"), ("usca10y", "us10y", "ca10y")):
        r, x, y = recs.get(k), recs.get(a), recs.get(b)
        if r and x and y and (a in done or b in done):
            v, p = (x["last"] - y["last"]) * 100, (x["prev_close"] - y["prev_close"]) * 100 if x.get("prev_close") and y.get("prev_close") else r["prev_close"]
            r.update(last=v, prev_close=p, chg=v - p, chg_bp=round(v - p, 1), ts=max(x["ts"], y["ts"]), provider="live US yield minus Canadian yield")
            done.append(k)
    return done


# what a headline did to prices (owner, Dec 24 2026, Feed): one small set of quotes, stored with every headline when it arrives and
# again 30 minutes later, always from this one source and the same contract month, so the move is never two sources compared
SNAP = {"corn": "@C.1", "soybeans": "@S.1", "wheat": "@W.1", "wti": "@CL.1", "natgas": "@NG.1", "gold": "@GC.1", "silver": "@SI.1", "copper": "@HG.1", "es": "@SP.1", "usdcad": "CAD=", "dxy": ".DXY", "us10y": "US10Y", "us2y": "US2Y", "ca2y": "CA2Y-CA"}


def snapshot(Q, now, fresh=25):
    """{market: [last, contract month]} for the quotes of the last `fresh` minutes: a shut market has no reaction"""
    return {k: [q["last"], q.get("month") or ""] for k, s in SNAP.items() if (q := Q.get(s)) and q.get("last") and (now - q["ts"]).total_seconds() < fresh * 60}


def stamp(items, book, snap, now):
    """prices at the time of each headline (p0) and about 30 minutes later (p1). book: id -> {t, p0, p1}, kept two days.
    A headline first seen more than 6 minutes after its own time gets no p0: its reaction is not known."""
    for x in items:
        b = book.get(x["id"])
        try:
            t = datetime.fromisoformat(x["t"])
        except Exception:
            continue
        age = (now - t).total_seconds() / 60
        if b is None and snap and -2 <= age <= 6:
            b = book[x["id"]] = {"t": x["t"], "p0": snap}
        if b and "p1" not in b and snap and 30 <= age <= 45:
            b["p1"] = snap
        if b:
            x["p0"] = b["p0"]
            if "p1" in b:
                x["p1"] = b["p1"]
    for k in [k for k, b in book.items() if (now - datetime.fromisoformat(b["t"])).total_seconds() > 172800]:
        book.pop(k)
    return items


def label(ts, tor):
    return ts.astimezone(tor).strftime("%-I:%M%p").lower() + " ET"


def fill_live(D, now, tor, iso, Q=None):
    """grains, crude, the dollar index and both yield curves of the fast lane"""
    roots = {"corn": "@C", "soybeans": "@S", "wheat": "@W"}
    if Q is None:
        Q = read([f"{r}.{n}" for r in roots.values() for n in (1, 2, 3, 4, 5)] + ["@CL.1", "@CL.2", "@LCO.1", "@LCO.2", ".DXY"] + list(SNAP.values()) + list(US_T.values()) + list(CA_T.values()) + list(BCOM.values()))
    done, A, fx = [], D["meta"]["asof"], D["fx"]
    SNAPNOW.clear()
    SNAPNOW.update(snapshot(Q, now))
    for g, root in roots.items():
        G = D["grains"].get(g) or {}
        for c, o in (G.get("quotes") or {}).items():
            q = pick(Q, root, month_of(c))
            if o.get("ts") and o.get("px") and better(q and {**q, "last": q["last"] / 100}, o["px"], datetime.fromisoformat(o["ts"]), now):
                o.update(px=round(q["last"] / 100, 4), ts=iso(q["ts"]), label=label(q["ts"], tor), src=f"CNBC {c} (delayed)")
                o.pop("stale", None)
                done.append(c)
        f, front = G.get("fan") or {}, ((G.get("roll") or [{}])[0]).get("contract")
        o = (G.get("quotes") or {}).get(front) or {}
        if front in done and f.get("intraday"):
            f["intraday"], f["intraday_ts"], f["intraday_src"] = [o["px"], o["label"]], o["ts"], front + " via CNBC"
            A["grains_quote"] = max(A.get("grains_quote") or "", o["ts"])
    # crude: the month Yahoo quotes is not named in this block, so the one closest to the desk's price is taken, and only within 1.5%
    ets = datetime.fromisoformat(A["energy"]) if A.get("energy") else None
    for e in fx.get("energy") or []:
        S = {"WTI Crude": ("@CL.1", "@CL.2"), "Brent Crude": ("@LCO.1", "@LCO.2")}.get(e.get("name"))
        prev = e["last"] - e["chg"] if e.get("last") is not None and e.get("chg") is not None else None
        # on a new day the desk's old price is compared with the close in between, not with today's price: on Dec 31 2026 crude rose 6% and stood at the day before's price
        far = lambda q: abs(((q["prev"] or q["last"]) if ets and q["ts"].astimezone(ET).date() > ets.astimezone(ET).date() else q["last"]) / e["last"] - 1)
        L = [Q[s] for s in S or () if s in Q and e.get("last") and far(Q[s]) < 0.06]
        q = min(L, key=far) if L else None
        new_day = bool(q and ets and q["ts"].astimezone(ET).date() > ets.astimezone(ET).date())
        same = q and prev and q["prev"] and (abs(q["prev"] / prev - 1) < 0.0015 or (new_day and far(q) < 0.025))   # same contract = same prior close
        if new_day and same:
            prev = q["prev"]
        if same and ets and better(q, q["prev"] if new_day else e["last"], ets, now, 12 if new_day else 6):
            e.update(last=round(q["last"], 2), chg=round(q["last"] - prev, 2), pct=round((q["last"] / prev - 1) * 100, 2), delay="CNBC, ~10-min delay")
            done.append(e["name"])
            A["energy"] = max(A["energy"], iso(q["ts"]))
    q, x = Q.get(".DXY"), fx.get("fxcross") or {}
    if q and x.get("dxy") and A.get("crosses") and better(q, x["dxy"], datetime.fromisoformat(A["crosses"]), now, 2) and q["prev"]:
        x.update(dxy=round(q["last"], 3), dxy_chg=round((q["last"] / q["prev"] - 1) * 100, 3))
        A["crosses"] = iso(q["ts"])
        done.append("dxy")
    done += yields(D, Q, now, tor, iso)
    b = {k: {"v": q["last"], "prev": q["prev"], "hi": q["high"], "lo": q["low"], "yhi": q["y_hi"], "ylo": q["y_lo"], "ts": iso(q["ts"]), **({"day": 1} if q.get("day") else {})} for k, s in BCOM.items() if (q := Q.get(s)) and q["prev"]}
    if b:
        D["bcom"] = {**b, "src": "Bloomberg commodity indexes via CNBC"}
    return done


def yields(D, Q, now, tor, iso):
    """live yields for every maturity: the change is measured from the same source's previous close, so it is a true move"""
    fx, A, done = D["fx"], D["meta"]["asof"], []
    T, R = fx.get("treasury") or {}, {r["t"]: r for r in fx.get("rates") or []}
    newest = None
    for cc, codes, box, off in (("us", US_T, "yields_live", lambda t: T.get(t)), ("ca", CA_T, "yields_live_ca", lambda t: (R.get(t) or {}).get("ca"))):
        out = dict(fx.get(box) or {})
        for t, s in codes.items():
            q, o = Q.get(s), off(t)
            if not q or q["prev"] is None or now - q["ts"] > timedelta(hours=30) or (o is not None and abs(q["last"] - o) > 0.6):
                continue
            old = out.get(t)
            if old and not old.get("stale") and old.get("method") == "index" and not str(old.get("src", "")).startswith("CNBC") and datetime.fromisoformat(old["ts"]) > q["ts"] + timedelta(minutes=4):
                continue
            moved = abs(q["last"] - q["prev"]) > 1e-9 or q["ts"].astimezone(tor).date() == now.astimezone(tor).date()
            d = q["last"] - q["prev"] if moved or o is None else q["last"] - o   # after the close "previous" is already today's: measure from the last official close
            out[t] = {"y": round(q["last"], 3), "ts": iso(q["ts"]), "label": label(q["ts"], tor), "close": q["prev"] if moved else o, "close_date": None, "basis": "previous close, same source" if moved else "last official close",
                      "chg_bp": round(d * 100, 1), "src": "CNBC live yield" if q["live"] else "CNBC yield (delayed)", "method": "index"}
            done.append(cc + t)
            newest = max(newest or q["ts"], q["ts"])
        fx[box] = out
    if newest:
        A["yields_live"] = max(A.get("yields_live") or "", iso(newest))
    return done
