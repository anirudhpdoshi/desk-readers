#!/usr/bin/env python3
"""Who reports next: the right-hand panel of the Earnings page (owner, Dec 24 2026: "an earnings panel which will show earnings in the next 7 days with
the timer and time of when they are going to be released, and also in the next 14 days").

Dates and Street estimates: Finnhub's earnings calendar (free plan; the key travels in a header, never in the address) joined with the FMP calendar the
desk already reads. Usual release time: the middle of the filing times of the company's last four earnings releases (SEC 8-K, item 2.02), so every time
shown is the company's own habit and is marked as approximate on the page. The free calendars often disagree by a day, or name a market holiday: then the
date nearest to the company's own release a year ago (364 days on) is used, and the row is marked `est`. Nothing here is typed in by hand.

ahead(prev, fmp_rows, now, key, get) -> {"fetched_at", "from", "to", "rows": [{symbol, name, date, time, at, epsEstimated, revenueEstimated, ...}], "times": cache}
"""
import json, re, statistics, time, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
FINN = "https://finnhub.io/api/v1/calendar/earnings?from={0}&to={1}"
TICK = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBS = "https://data.sec.gov/submissions/CIK{0:010d}.json"
DAYS, MIN_REV, PER_DAY, LOOKUPS, KEEP_DAYS = 45, 250e6, 30, 160, 21
HOUR = {"bmo": "bmo", "amc": "amc", "dmh": "dmh"}


def _get(url, headers, timeout=25):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def nice(name):
    """A filed name the way people write it: no legal ending, no capitals throughout."""
    n = re.sub(r"\s*(/[A-Za-z]{2,3}/?|\\[A-Za-z]{2,3}\\|\([A-Za-z]{2}\))\s*$", "", str(name or "")).strip()
    for _ in range(2):
        n = re.sub(r"[,&\s]+$", "", re.sub(r",?\s+(Inc|Incorporated|Corp|Corporation|Company|Companies|Co|Ltd|Limited|PLC|N\.?V|S\.?A|Holdings?|Group)\.?$", "", n, flags=re.I))
    if n.isupper():
        n = " ".join(w if any(c.isdigit() for c in w) or len(w) <= 3 and w.isalpha() and w not in ("AIR", "THE", "NEW", "GAS", "OIL", "AND", "OF", "FOR") else w.lower() if w in ("AND", "OF", "FOR") else w.capitalize() for w in n.split())
    return n


def usual(stamps):
    """'HH:MM' New York time: the middle of the last filing times, to 5 minutes; None under two, or when they are more than four hours apart."""
    m = []
    for s in stamps[:4]:
        t = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(NY)
        m.append(t.hour * 60 + t.minute)
    if len(m) < 2 or max(m) - min(m) > 240:
        return None
    v = int(5 * round(statistics.median_low(m) / 5))
    return f"{v // 60:02d}:{v % 60:02d}"


def release_stamps(sub):
    """filing times of the results releases, newest first. An operating update filed the same way shortly before the results (Tesla's deliveries, two days after
    the quarter) is not one: it comes out at another hour"""
    r = (sub.get("filings") or {}).get("recent") or {}
    A = [a for f, i, a in zip(r.get("form") or [], r.get("items") or [], r.get("acceptanceDateTime") or []) if f == "8-K" and "2.02" in str(i).split(",")]
    at = [datetime.fromisoformat(a.replace("Z", "+00:00")) for a in A]
    return [a for k, a in enumerate(A) if not k or (at[k - 1] - at[k]).days >= 45]


def year_ago(stamps, on):
    """The date this quarter's release would fall on if the company kept last year's day of the week: its release of a year ago plus 364 days."""
    for s in stamps:
        d = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(NY).date() + timedelta(days=364)
        if abs((d - on).days) <= 25:
            return d
    return None


def holiday(d):
    """Days without a US session on which nobody reports: weekends and the exchange's fixed January and February closures."""
    if d.weekday() > 4 or (d.month, d.day) in ((1, 1), (7, 4), (12, 25), (6, 19)):
        return True
    nth = (d.day - 1) // 7 + 1
    return d.weekday() == 0 and ((d.month in (1, 2) and nth == 3) or (d.month == 9 and nth == 1) or (d.month == 5 and d.day > 24)) or (d.month == 11 and d.weekday() == 3 and nth == 4)


def settle(r, C, today):
    """The date shown: the calendars' own when they agree on a working day, else the candidate nearest to the company's habit; `est` marks the second case."""
    day = lambda s: datetime.strptime(s, "%Y-%m-%d").date()
    A = sorted({day(x) for x in (r["date"], r.get("alt")) if x}); W = [d for d in A if not holiday(d)]
    if len(A) == 1 and W:
        return
    h = year_ago(C.get("last") or [], A[0])
    pick = min(W, key=lambda d: abs((d - h).days)) if W and h else W[-1] if W else h
    if pick and not holiday(pick) and pick >= today:
        r["date"], r["est"] = pick.isoformat(), True
    r.pop("alt", None)


def rows_finnhub(j):
    out = []
    for x in (j or {}).get("earningsCalendar") or []:
        if x.get("symbol") and x.get("date"):
            out.append({"symbol": x["symbol"].replace(".", "-") if x["symbol"].count(".") == 1 and len(x["symbol"].split(".")[1]) == 1 else x["symbol"], "date": x["date"], "time": HOUR.get(x.get("hour")), "epsEstimated": x.get("epsEstimate"), "revenueEstimated": x.get("revenueEstimate"),
                        "epsActual": x.get("epsActual"), "revenueActual": x.get("revenueActual"), "q": x.get("quarter"), "fy": x.get("year")})
    return out


def join(finn, fmp, listed, d0, d1):
    """One row a company: Finnhub's date first, the FMP date when Finnhub has none. A date the two disagree on is kept as `alt`."""
    F = {}
    for r in sorted(finn, key=lambda r: r["date"]):
        if d0 <= r["date"] <= d1 and r["symbol"] in listed and r["symbol"] not in F:
            F[r["symbol"]] = dict(r)
    for r in sorted(fmp or [], key=lambda r: r.get("date") or ""):
        s = r.get("symbol")
        if not s or not (d0 <= (r.get("date") or "") <= d1) or r.get("epsActual") is not None and r["date"] != d0:
            continue
        x = F.get(s)
        if x is None:
            F[s] = {k: r.get(k) for k in ("symbol", "date", "time", "epsEstimated", "revenueEstimated", "epsActual", "revenueActual")}; F[s]["known"] = True
        else:
            x["known"] = True
            if r["date"] != x["date"]:
                x["alt"] = r["date"]
            for k in ("epsEstimated", "revenueEstimated"):
                if x.get(k) is None:
                    x[k] = r.get(k)
    by = {}
    for r in F.values():
        if r.get("known") or (r.get("revenueEstimated") or 0) >= MIN_REV:
            by.setdefault(r["date"], []).append(r)
    out = []
    for d in sorted(by):
        L = sorted(by[d], key=lambda r: -(r.get("revenueEstimated") or 0))
        out += L[:PER_DAY] + [r for r in L[PER_DAY:] if r.get("known")]
    return out


def ahead(prev, fmp_rows, now, key, contact, get=_get, sleep=time.sleep):
    prev = prev or {}
    ua = {"User-Agent": "AGRITrade desk " + (contact or "")}
    d0 = now.astimezone(NY).date()
    a, b = d0.isoformat(), (d0 + timedelta(days=DAYS)).isoformat()
    err, finn = [], []
    T = json.loads(get(TICK, ua)); i = {f: k for k, f in enumerate(T["fields"])}
    listed = {r[i["ticker"]]: (r[i["cik"]], r[i["name"]]) for r in T["data"] if r[i["exchange"]] in ("NYSE", "Nasdaq", "CBOE")}
    if key:
        for k in range(0, DAYS, 15):   # a wide window is cut short by the source, so it is read in pieces
            f, t = d0 + timedelta(days=k), d0 + timedelta(days=min(DAYS, k + 14))
            try:
                finn += rows_finnhub(json.loads(get(FINN.format(f, t), {"X-Finnhub-Token": key, "User-Agent": "AGRITrade-desk/1.0"})))
            except Exception as e:
                err.append("calendar: " + type(e).__name__)
            sleep(1.1)
    rows = join(finn, fmp_rows, listed, a, b)
    if finn == [] and prev.get("rows") and not fmp_rows:
        return dict(prev, errors=err or ["no calendar"])
    C, n = dict(prev.get("times") or {}), 0
    for r in rows:
        s = r["symbol"]; c = C.get(s)
        if s not in listed:
            continue
        r["name"] = nice(listed[s][1])
        old = not c or (now - datetime.fromisoformat(c["on"]).replace(tzinfo=timezone.utc)).days >= KEEP_DAYS
        if old and n < LOOKUPS:
            n += 1
            try:
                st = release_stamps(json.loads(get(SUBS.format(int(listed[s][0])), ua)))[:5]; C[s] = {"at": usual(st), "n": len(st), "last": st, "on": now.strftime("%Y-%m-%dT%H:%M:%S")}
            except Exception as e:
                err.append(f"{s}: {type(e).__name__}")
            sleep(0.15)
        c = C.get(s) or {}
        if c.get("at"):   # the habit, from filed releases, beats a calendar's guess at before or after the session
            r["at"] = c["at"]; r["time"] = "bmo" if int(c["at"][:2]) < 12 else "amc"
        settle(r, c, d0)
        r["_f"] = c.get("n") == 0 and not r.get("known")   # files no US earnings releases: a foreign company in its own currency
    rows = sorted([r for r in rows if not r.pop("_f", False)], key=lambda r: (r["date"], -(r.get("revenueEstimated") or 0)))
    keep = {r["symbol"] for r in rows}
    return {"fetched_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "from": a, "to": b, "rows": [{k: v for k, v in r.items() if v is not None} for r in rows],
            "times": {s: v for s, v in C.items() if s in keep}, "src": "Finnhub and FMP calendars; usual time from SEC filings", **({"errors": err[:8]} if err else {})}


if __name__ == "__main__":
    import os, sys
    J = ahead({}, json.load(open(sys.argv[1]))["calendar"]["rows"] if len(sys.argv) > 1 else [], datetime.now(timezone.utc), os.environ.get("FINNHUB_API_KEY", "").strip(), os.environ.get("SEC_CONTACT", ""))
    print(json.dumps(J, indent=None)[:200000])
