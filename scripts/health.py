"""System health monitor — publishes health.json to the `health` branch every 15 minutes.

Two panels, each with its own calculation (a green deploy never turns API health green, a 200 from a provider never
turns a stale snapshot green):

  1. Live data & API health   — independent probes of every upstream provider (status, latency, rate-limit headers),
                                 the data job's own block results, and per-feed freshness against a session-aware SLA.
  2. Scheduler & automation   — every workflow's runs in the last 24 h matched against the intended clock
                                 (scheduler.yml rules): ran / missed / late / failed / duplicate, duration, last and
                                 next run; plus the 8:23 AM options snapshot, release-triggered refreshes and the clock
                                 itself.

Reads only public artifacts and the GitHub Actions run list (GITHUB_TOKEN, actions: read). No provider keys are used
or needed: probes hit public endpoints only. Optional HEALTH_ALERT_WEBHOOK (e.g. an ntfy.sh topic URL) gets one
message when a check turns red and one when it recovers; the URL is never printed.
"""
import json, os, sys, time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live

import requests

import clock as CK   # what is due when: the clock's own list
import mkt_hours as MH

UTC, TOR, CT = timezone.utc, ZoneInfo("America/Toronto"), ZoneInfo("America/Chicago")
NOW = datetime.now(UTC)
REPO = os.environ.get("GITHUB_REPOSITORY", "anirudhpdoshi/desk-readers")
UA = {"User-Agent": "agritrade-desk-health/1.0 (+https://github.com/anirudhpdoshi/desk-readers)"}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HIST_N = 7 * 96   # 7 days of 15-minute checks


def iso(d):
    return d.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def P(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=TOR)
    except ValueError:
        return None


def artifact(branch, path):
    """a published file as it is now; None when it cannot be read (that is what this job reports)"""
    return DF.maybe(branch, path)


# ------------------------------------------------------------------ market sessions (for "is stale" vs "market closed")
def fx_open(t):
    return MH.fx(t)   # weekends, Christmas and New Year's Day


def energy_due(t):
    """CME energy hours with holidays and early closes; an hour after each opening before the price can be late"""
    return MH.open_for(MH.fut, t, 60)


def live_due(t):
    """live.json must be fresh while FX trades, except on Sunday evening before the first live-feed run after the 5 pm ET
    open has had time to start (the scheduler starts it at Sun 22:20 UTC: 17:20 EST / 18:20 EDT). Before Dec 2026 the feed
    was due from 17:00 ET and health went red every Sunday until the first run."""
    if not fx_open(t):
        return False
    e = t.astimezone(TOR)
    if e.weekday() != 6:
        return True
    op = e.replace(hour=17, minute=0, second=0, microsecond=0).astimezone(UTC)
    first = next(iter(_slots("live-feed.yml", op, op + timedelta(hours=3))), None)
    return first is not None and t >= first + timedelta(minutes=8)


def cbot_day(t):
    c = t.astimezone(CT)
    return MH.grain(t) and 8.5 <= c.hour + c.minute / 60 < 13.35


def _prev_wd(d):
    """d, or the last CBOT trading day before it"""
    while not MH.grain_day(d):
        d -= timedelta(days=1)
    return d


def last_settle_day():
    """Date of the newest CBOT settlement that should exist now. CBOT settles ~13:15 CT, but the daily bar the desk reads is
    posted around 16:00 CT (17:00 ET — Dec 11 2026 landed at the 17:00 ET refresh), so it is due from 16:30 CT; holidays from market-hours.js."""
    c = NOW.astimezone(CT)
    d = c.date() if (MH.grain_day(c.date()) and c.hour + c.minute / 60 >= 16.5) else _prev_wd(c.date() - timedelta(days=1))
    return _prev_wd(d)


def last_oi_day():
    """The 8:23 AM ET snapshot should carry today's date from 8:45 ET on weekdays, else the previous weekday's."""
    e = NOW.astimezone(TOR)
    return e.date() if (MH.grain_day(e.date()) and (e.hour, e.minute) >= (8, 45)) else _prev_wd(e.date() - timedelta(days=1))


def weekday_et(t):
    return t.astimezone(TOR).weekday() < 5


def desk_hours(t):
    """the 15-minute desk job runs 7 am to 6 pm Toronto on weekdays; outside that an older file is not late"""
    e = t.astimezone(TOR)
    return not CK.rest(e.date()) and 7.5 <= e.hour + e.minute / 60 < 18.25


def us_session(t, ses):
    """New York regular hours, a quarter of an hour in, on trading days (holidays and 1 PM closes from the page's own calendar)"""
    x = t.astimezone(TOR); m = x.hour * 60 + x.minute; d = x.strftime("%Y-%m-%d")
    return weekday_et(t) and d not in (ses.get("holidays") or {}) and 585 <= m < ((ses.get("early") or {}).get(d) or 960)


def india_open(t):
    """NSE cash session, 9:15 to 15:30 IST on its trading days, after the first half hour"""
    e = t.astimezone(timezone(timedelta(hours=5, minutes=30)))
    return CK.nse_day(e.date()) and 9.75 <= e.hour + e.minute / 60 < 15.5


def earn_hours(t):
    e = t.astimezone(TOR)
    return CK.us_day(e.date()) and 10 <= e.hour < 17


# ------------------------------------------------------------------ panel 1: providers
PROBES = [   # (id, provider, delay class, used for, method, url, body)
    ("yahoo", "Yahoo Finance", "Delayed / reference", "FX, grain futures, energy, world markets", "GET", "https://query1.finance.yahoo.com/v8/finance/chart/CAD=X?range=1d&interval=1d", None),
    ("fred", "FRED (St. Louis Fed)", "Re-post of official data", "US macro history, rates, credit", "GET", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF&cosd=" + (NOW - timedelta(days=7)).date().isoformat(), None),
    ("valet", "Bank of Canada Valet", "Official", "Canadian rates, CPI-trim/median, USD/CAD fix", "GET", "https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json?recent=1", None),
    ("statcan", "Statistics Canada WDS", "Official", "Canadian jobs, GDP, CPI, trade, crops", "POST", "https://www150.statcan.gc.ca/t1/wds/rest/getSeriesInfoFromVector", [{"vectorId": 2062815}]),
    ("bea", "BEA API", "Official", "US GDP, PCE, income (release fast lane)", "GET", "https://apps.bea.gov/api/data?method=GETDATASETLIST&ResultFormat=JSON", None),
    ("nyfed", "New York Fed markets API", "Official", "Fed funds effective rate", "GET", "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json", None),
    ("treasury", "US Treasury FiscalData", "Official", "Deficit, debt wall", "GET", "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/mts/mts_table_1?page[size]=1", None),
    ("cftc", "CFTC Socrata", "Official (weekly)", "Commitments of Traders", "GET", "https://publicreporting.cftc.gov/resource/72hh-3qpy.json?$limit=1", None),
    ("ffcal", "Weekly economic calendar feed", "Calendar / consensus", "Release times and forecasts", "GET", "https://nfs.faireconomy.media/ff_calendar_thisweek.json", None),
    ("secworker", "Desk SEC data service (Cloudflare)", "Official filings", "Company research cards", "GET", "https://agritrade-sec.anirudh-p-doshi.workers.dev/health", None),
    ("watch", "Every-minute checks (Cloudflare)", "Desk service", "Headlines, central banks, statistics offices, government pages", "GET", "https://agritrade-desk.anirudh-p-doshi.workers.dev/health", None),
    ("deskstore", "Private data store (Cloudflare)", "Desk service", "Every page of the desk on Cloudflare", "GET", "https://agritrade-desk.anirudh-p-doshi.workers.dev/health", None),
]
NOT_PROBED = [   # keyed or tightly rate-limited: judged from the data job's results instead of spending quota on a probe
    ("bls", "BLS public API", "Official", "Payrolls, CPI, PPI release fast lane", "Keyless limit is 25 calls a day: not probed, judged from the release fast lane."),
    ("usda", "USDA FAS / ESR", "Official (weekly)", "Export sales, WASDE", "Needs the FAS key: judged from the export-sales and WASDE blocks."),
    ("fmp", "Financial Modeling Prep", "Delayed", "US earnings calendar and profiles", "Needs the FMP key: judged from earnings.json (usage and endpoint status)."),
    ("ibkr", "Interactive Brokers (8:23 AM run)", "Daily snapshot", "Grain options chains / OI", "Runs as a scheduled Claude task outside GitHub: judged from the options snapshot time."),
]


def watch_state(j):
    """the every-minute checks from the desk service's own count: (ok, what is wrong). Two silent sources of 17 are normal, a stopped timer is not"""
    w = (j or {}).get("watch") or {}
    if w.get("age_s") is None or w["age_s"] > 240:
        return False, "the last check was " + ("never" if w.get("age_s") is None else f"{round(w['age_s'] / 60)} min ago")
    if w.get("orders") is False:
        return False, "the check of the open orders is failing"
    return (True, None) if w.get("ok", 0) >= w.get("of", 0) - 3 else (False, f"only {w.get('ok')} of {w.get('of')} sources answered in the last half hour")


def probe(p):
    pid, name, delay, used, method, url, body = p
    hdr = dict(UA)
    if pid == "secworker":
        hdr["Origin"] = "https://anirudhpdoshi.github.io"
    t0 = time.monotonic()
    try:
        r = requests.request(method, url, headers=hdr, json=body, timeout=20)
        ms = round((time.monotonic() - t0) * 1000)
        rl = {k: r.headers.get(k) for k in ("X-RateLimit-Remaining", "X-RateLimit-Limit", "Retry-After") if r.headers.get(k)}
        ok = r.status_code < 400
        if pid == "watch" and ok:
            good, why = watch_state(r.json())
            if not good:
                return {"id": pid, "name": name, "delay": delay, "used_for": used, "status": r.status_code, "ms": ms, "ok": False, "error": why, "rate_limit": None}
        return {"id": pid, "name": name, "delay": delay, "used_for": used, "status": r.status_code, "ms": ms, "ok": ok,
                "error": None if ok else (f"HTTP {r.status_code} — StatCan's security check blocks cloud servers (since Nov 17, 2026); not a desk fault"
                                          if r.status_code == 403 and "curit" in r.text[:400] else f"HTTP {r.status_code}"), "rate_limit": rl or None}
    except Exception as e:
        return {"id": pid, "name": name, "delay": delay, "used_for": used, "status": None, "ms": round((time.monotonic() - t0) * 1000),
                "ok": False, "error": type(e).__name__}


# feed freshness: (id, label, provider, delay class, when it must be fresh, max age minutes, timestamp getter)
def feeds(A):
    D = (A.get("data") or {}).get("DATA") or {}
    asof = (D.get("meta") or {}).get("asof") or {}
    L, W, B, PO, I, E = (A.get(k) or {} for k in ("live", "world", "briefing", "policy", "intel", "earnings"))
    meta = D.get("meta") or {}
    # a figure is as fresh as its newest route: the fast lane carries quotes the 15-minute file does not have yet, and the exchange's
    # own settlements (Massive, 2:39 pm ET) replace Yahoo's daily bars when those lag (Dec 24 2026: both were reported stale wrongly)
    la = L.get("asof") or {}
    asof = {**asof, **{k: v for k, v in la.items() if v and (not asof.get(k) or P(v) > P(asof[k]))}}
    so = asof.get("settles_official")
    if so and (not asof.get("grains_settle") or so[:10] > asof["grains_settle"][:10]):
        asof["grains_settle"] = so[:10] + "T14:20:00" + so[-6:]
    return [
        ("live", "Live price feed (live.json)", "Yahoo Finance", "Delayed / reference", live_due, 5, L.get("updated_at")),
        ("fx_spot", "USD/CAD spot (desk copy)", "Yahoo Finance", "Delayed / reference", fx_open, 20, asof.get("fx_spot")),
        ("grains_quote", "Grain futures quotes", "Yahoo Finance (CBOT)", "Delayed ~10 min", cbot_day, 30, asof.get("grains_quote")),
        ("grains_settle", "Grain settlements", "Yahoo Finance (CBOT)", "End of day", lambda t: True, "settle", asof.get("grains_settle")),
        ("options", "Grain options / OI (runs 8:23, due 8:45 AM)", "Interactive Brokers", "Daily snapshot", lambda t: True, "oi", asof.get("options")),
        ("macro", "US & Canada macro", "FRED / BLS / BEA / StatCan / BoC", "Official release", desk_hours, 60 * 3, meta.get("macro_checked")),
        ("evcal", "Events calendar", "Fed / BoC / USDA / StatCan", "Official calendars", desk_hours, 60 * 8, (D.get("evcal") or {}).get("checked") or meta.get("updated_at")),
        ("energy", "Energy (WTI, Brent, WCS)", "Yahoo Finance", "Delayed", energy_due, 60, asof.get("energy")),
        ("data", "Desk data (data.json)", "All blocks", "Mixed", desk_hours, 45, meta.get("updated_at")),
        ("world", "World markets", "Yahoo Finance", "Delayed", fx_open, 40, W.get("updated_at")),
        ("briefing", "Briefing", "News wires / RSS", "As published", lambda t: CK.busy(t) and CK.busy(t - timedelta(hours=1)), 60, B.get("updated_at")),
        ("policy", "Policy intelligence", "Central-bank sites", "As published", lambda t: CK.policy_on(t) and CK.policy_on(t - timedelta(minutes=40)), 40, PO.get("updated_at")),
        ("intel", "Global intelligence", "News / agencies", "As published", lambda t: not CK.rest(t.astimezone(TOR).date()) and 11 <= t.astimezone(UTC).hour <= 23, 90, I.get("updated_at")),
        ("gov", "Government desk (budgets, laws, orders)", "Finance Canada, Treasury, Congress, Parliament", "Official", lambda t: not CK.rest(t.astimezone(TOR).date()) and 7 <= t.astimezone(TOR).hour < 23, 50, (A.get("gov") or {}).get("asof")),
        ("gov_sources", "Government sources and releases", "Finance Canada, Treasury, Congress, Parliament", "Official", lambda t: True, "content", gov_content(A)),
        ("earnings", "US earnings", "Financial Modeling Prep", "Delayed", earn_hours, 60 * 4, E.get("updated_at")),
        ("breakouts", "Breakouts scanner", "Yahoo Finance / desk quotes", "Delayed", lambda t: CK.us_day(t.astimezone(TOR).date()) and 8.4 <= t.astimezone(TOR).hour + t.astimezone(TOR).minute / 60 < 18, 25, (A.get("breakouts") or {}).get("updated_at")),
        ("aidebt", "AI debt filings", "SEC EDGAR", "Official filings", lambda t: MH.federal(t.astimezone(TOR).date()) and 6.7 <= t.astimezone(TOR).hour + t.astimezone(TOR).minute / 60 < 22, 45, (A.get("aidebt") or {}).get("updated_at")),
        ("usx", "US Markets (indices, sectors)", "Yahoo Finance", "Delayed", lambda t: us_session(t, (A.get("usx") or {}).get("session") or {}), 25, (A.get("usx") or {}).get("updated_at")),
        ("pnf", "Point and figure prices", "Yahoo Finance", "Delayed", lambda t: us_session(t - timedelta(minutes=45), (A.get("usx") or {}).get("session") or {}), 75, (A.get("pnf") or {}).get("updated_at")),
        ("gex", "Dealer gamma (index options)", "Yahoo Finance option chains", "Delayed", lambda t: us_session(t - timedelta(minutes=15), (A.get("usx") or {}).get("session") or {}), 50, (A.get("gex") or {}).get("updated_at")),
        ("india", "India Markets", "NSE / Yahoo Finance", "Delayed", india_open, 45, (A.get("india") or {}).get("updated_at")),
        ("ranges_closes", "Range engine — last closes per market", "Yahoo + India feed", "End of day", lambda t: True, "content", ranges_content(A)),
        ("india_eod", "India option chains (NSE / BSE end of day)", "NSE / BSE bhavcopy", "End of day", lambda t: True, "content", india_eod_content(A)),
        ("india_deriv", "India derivatives page", "NSE / BSE bhavcopy", "End of day", lambda t: True, "content", india_deriv_content(A)),
        ("policy_statements", "Central-bank decision statements captured", "Central-bank sites", "Within 30 min of a decision", lambda t: True, "content", policy_content(A)),
        ("scheduler", "Scheduler clock (starts every refresh)", "GitHub Actions", "Always running", lambda t: True, "content", scheduler_content()),
    ]


def gov_content(A, now=None):
    """Owner, Dec 25 2026: a budget figure came out and nobody was told. Red when a report with a fixed time has not come, or when an
    official source has not been readable for six hours (a refused request now and then is normal and stays quiet); at weekends and on holidays, when the reader itself looks
    only every three hours and offices are closed, a day (Dec 26 2026: Congress.gov was down over Christmas night and the desk called itself broken)."""
    G = A.get("gov") or {}
    if not G.get("src"):
        return (False, None, "gov.json missing")
    now = now or datetime.now(timezone.utc)
    limit = timedelta(hours=24 if CK.rest(now.astimezone(TOR).date()) else 6)
    late = [c["n"] + " is late" for c in G.get("cover") or [] if c.get("late")]
    dead = [k + " not readable" for k, s in G["src"].items() if not s.get("ok") and (not s.get("at") or now - P(s["at"]) > limit)]
    return (not late and not dead, G.get("asof"), "; ".join(late + dead))


def ranges_content(A):
    """Owner, Dec 7 2026 (NIFTY stuck on Dec 4): content check, not file age — ranges.py lists every market whose last
    close is behind the session that should be in."""
    R = A.get("ranges") or {}
    if not R.get("inst"):
        return (False, None, "ranges.json missing")
    lag = R.get("lagging") or []
    return (not lag, R.get("updated_at"), "; ".join(f"{x['key']} has {x['have']}, expected {x['expected']}" for x in lag))


def scheduler_content():
    """Owner, Dec 11 2026: the clock died for 5 h and nothing refreshed. Red unless a Scheduler (keepalive) run is going now."""
    down = os.environ.get("CLOCK_DOWN", "").strip()
    if down:   # started by the watchdog that just restarted the clock: report the outage even though a new clock is queued
        return (False, None, f"clock was down {down} min — restarted by the watchdog; refreshes resume within minutes")
    try:
        R = gh("/actions/workflows/scheduler.yml/runs?per_page=10").get("workflow_runs") or []
    except Exception as e:
        return (False, None, "run list unavailable (" + type(e).__name__ + ")")
    act = [r for r in R if r.get("status") in ("in_progress", "queued", "waiting", "pending")]
    if act:
        return (True, act[0].get("run_started_at") or act[0].get("created_at"), "")
    last = R[0] if R else {}
    return (False, last.get("updated_at"), "no clock running — last run " + str(last.get("conclusion")) + " at " + str(last.get("updated_at")))


def policy_content(A):
    """Owner, Dec 9 2026 (BoC print out, transcript intelligence not updated): every decision in the policy calendar must have
    its statement captured within 30 min; policy_intel.py lists the misses (and banks whose sites refuse automated reads)."""
    P = A.get("policy") or {}
    if not P.get("status"):
        return (False, None, "policy.json missing")
    miss = [f"{b.upper()} {m['date']} statement not captured ({m['why']})" for b, s in P["status"].items() for m in s.get("missing") or []]
    return (not miss, P.get("updated_at"), "; ".join(miss))


def india_eod_content(A):
    """The option chains must be for the latest NSE session once its files are due (~8:30 PM IST = 15:00 UTC)."""
    I, E = A.get("india") or {}, A.get("india_eod") or {}
    n = next((x for x in I.get("indices", []) if x.get("id") == "nifty50"), None)
    spot = ((E.get("chains") or {}).get("NIFTY") or {}).get("spot")
    if not n or spot is None:
        return (False, E.get("updated_at"), "India chain or India feed missing")
    sd = n.get("session_date")
    due = datetime.fromisoformat(sd + "T15:00:00+00:00") if sd else None
    if n.get("quality") != "EOD" or not due or NOW < due + timedelta(hours=1):
        return (True, E.get("updated_at"), "")
    ok = abs(float(spot) - float(n.get("last") or 0)) < 0.6
    return (ok, E.get("updated_at"), "" if ok else f"chains are not for the {sd} session (chain spot {spot}, official close {n.get('last')})")


def india_deriv_content(A):
    """The derivatives page is made from the exchange files and must show the same day, half an hour after they arrived at the latest (it stood still for
    five days in December 2026 and nothing said so)."""
    E, V = A.get("india_eod") or {}, A.get("india_deriv") or {}
    if not E.get("day") or not E.get("updated_at"):
        return (True, V.get("updated_at"), "")
    late = (V.get("eod_day") or "") < E["day"] and NOW > datetime.fromisoformat(E["updated_at"].replace("Z", "+00:00")) + timedelta(hours=1)
    return (not late, V.get("updated_at"), f"shows {V.get('eod_day')}, the exchange files are of {E['day']}" if late else "")


def stopped(runs):
    """the last two finished runs both failed: one failure is often a passing fault of GitHub's, two are not"""
    done = [r.get("conclusion") for r in runs if r.get("status") == "completed" and r.get("conclusion") not in ("cancelled", "skipped")][:2]
    return len(done) == 2 and all(c != "success" for c in done)


def publishing():
    """Dec 25 2026: the desk's publishing job failed for 50 minutes on a test that read refreshed data, and nothing said so"""
    out = []
    for wf, label in (("desk-cloudflare.yml", "Publishing the desk"),):
        try:
            if stopped(gh(f"/actions/workflows/{wf}/runs?per_page=8").get("workflow_runs") or []):
                out.append({"wf": wf, "label": label, "status": "red", "failed": True})
        except Exception as e:
            print(f"publishing: run list for {wf} unavailable ({type(e).__name__})")
    return out


def panel_api(A, prev):
    pr = [probe(p) for p in PROBES]
    D = (A.get("data") or {}).get("DATA") or {}
    meta = D.get("meta") or {}
    lr, errs = meta.get("last_run") or {}, meta.get("last_errors") or {}
    blocks = {"ok": lr.get("ok"), "failed": lr.get("failed") or [], "at": lr.get("at"), "errors": {k: str(v)[:160] for k, v in errs.items()} if isinstance(errs, dict) else {}}
    F = []
    for fid, label, prov, delay, active, mx, ts in feeds(A):
        t = P(ts)
        age = round((NOW - t).total_seconds() / 60) if t else None
        on = bool(active(NOW))
        if mx == "content":   # judged on what the file holds, not on its age
            ok, at, note = ts
            F.append({"id": fid, "label": label + (" — " + note if note else ""), "provider": prov, "delay": delay, "asof": at, "age_min": round((NOW - P(at)).total_seconds() / 60) if P(at) else None,
                      "market_open": True, "status": "ok" if ok else ("stale" if at else "missing"), "fallback": not ok and bool(at)})
            continue
        if mx in ("settle", "oi"):   # due by date, not by age: the last session's settlement / today's 8:23 snapshot
            due = last_settle_day() if mx == "settle" else last_oi_day()
            st = "missing" if t is None else "ok" if t.astimezone(TOR).date() >= due else "stale"
            F.append({"id": fid, "label": label, "provider": prov, "delay": delay, "asof": ts, "age_min": age, "due": due.isoformat(),
                      "market_open": True, "status": st, "fallback": st == "stale" and t is not None})
            continue
        st = "missing" if t is None else ("ok" if age <= mx else "stale") if on else "closed"
        if st == "closed" and t is not None and age > mx * 4 + 60 * 72:   # even closed, a weekend gap this long is wrong
            st = "stale"
        fallback = st == "stale" and t is not None   # the page keeps showing the last good value, labelled with its age
        F.append({"id": fid, "label": label, "provider": prov, "delay": delay, "asof": ts, "age_min": age, "max_min": mx,
                  "market_open": on, "status": st, "fallback": fallback})
    E = A.get("earnings") or {}
    quota = []
    rem = (E.get("usage") or {})
    if rem:
        quota.append({"provider": "Financial Modeling Prep", "used": rem.get("calls_today") or rem.get("used"), "limit": rem.get("limit") or rem.get("daily_limit"), "note": "earnings.json usage"})
    if meta.get("bls_fast_at"):
        quota.append({"provider": "BLS (keyless, 25/day)", "used": None, "limit": 25, "note": "last fast-lane call " + meta["bls_fast_at"]})
    for p in pr:
        if p.get("rate_limit"):
            quota.append({"provider": p["name"], "used": None, "limit": p["rate_limit"].get("X-RateLimit-Limit"), "remaining": p["rate_limit"].get("X-RateLimit-Remaining"), "note": "response headers"})
    up = [p for p in pr if p["ok"]]
    act = [f for f in F if f["status"] != "closed"]
    stale = [f for f in F if f["status"] in ("stale", "missing")]
    lat = sorted(p["ms"] for p in up)
    score = {"providers_up": len(up), "providers": len(pr), "success_rate": round(100 * len(up) / max(1, len(pr)), 1),
             "median_ms": lat[len(lat) // 2] if lat else None, "stale": len(stale), "feeds_active": len(act), "blocks_failed": len(blocks["failed"])}
    worst = "red" if (len(pr) - len(up) >= 3 or any(f["id"] in ("live", "fx_spot", "grains_quote", "options", "ranges_closes", "india_eod", "policy_statements", "scheduler") and f["status"] in ("stale", "missing") for f in F)) \
        else "amber" if (len(up) < len(pr) or stale or blocks["failed"]) else "green"
    # provider uptime over the stored history (7 days of checks)
    hist = [h for h in (prev.get("history") or []) if h.get("api")]
    upt = {}
    for p in pr:
        seen = [h["api"].get("up", {}).get(p["id"]) for h in hist if p["id"] in h["api"].get("up", {})] + [p["ok"]]
        upt[p["id"]] = round(100 * sum(1 for x in seen if x) / len(seen), 1)
    for p in pr:
        p["uptime_7d"] = upt[p["id"]]
    return {"status": worst, "score": score, "providers": pr, "not_probed": [dict(zip(("id", "name", "delay", "used_for", "how"), x)) for x in NOT_PROBED],
            "feeds": F, "blocks": blocks, "quota": quota}


# ------------------------------------------------------------------ panel 2: scheduler
def _slots(wf, t0, t1):
    """Intended dispatch times (UTC) for a workflow between t0 and t1: the clock's own list, holidays included."""
    return CK.slots(wf, t0, t1)


JOBS = [   # (workflow file, label, cadence text, tolerance minutes)
    ("live-feed.yml", "60-second live refresh", "loops ~33 min, restarted every 30 min while currencies trade", 8),
    ("refresh-data.yml", "15-minute desk data refresh", "every 15 min 11:00–22:45 UTC on working days + evening sweep", 8),
    ("world-markets.yml", "World markets", "every 15 min while markets trade", 8),
    ("policy-intel.yml", "Fed & central-bank policy", "every 15 min on working days", 8),
    ("briefing.yml", "Briefing", "every 30 min 5 AM–10 PM, else every 3 hours", 10),
    ("intel.yml", "Global intelligence", "every 30 min 10:20–22:50 UTC on working days, else hourly; weekends every 2 hours", 10),
    ("global-grains.yml", "Global grains", "7:20 AM and 12:20 PM ET on working days", 15),
    ("us-earnings.yml", "US earnings", ":17 at 14/16/18/20 UTC on US trading days", 15),
]


def gh(path):
    tok = os.environ.get("GITHUB_TOKEN", "")
    r = requests.get("https://api.github.com/repos/" + REPO + path, headers={**UA, "Accept": "application/vnd.github+json", **({"Authorization": "Bearer " + tok} if tok else {})}, timeout=25)
    r.raise_for_status()
    return r.json()


def runs_of(wf, since):
    out, page = [], 1
    while page <= 4:
        j = gh(f"/actions/workflows/{wf}/runs?per_page=100&page={page}&created=>={since.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        rs = j.get("workflow_runs") or []
        out += rs
        if len(rs) < 100:
            break
        page += 1
    return out


ART = {"refresh-data.yml": ("main", "data.json"), "world-markets.yml": ("world", "world.json"), "policy-intel.yml": ("policyintel", "policy.json"),
       "briefing.yml": ("briefing", "briefing.json"), "intel.yml": ("intel", "intel.json"), "global-grains.yml": ("ggrain", "gg.json"),
       "us-earnings.yml": ("earnings", "earnings.json")}   # live-feed publishes every ~60 s: measured by live.json age instead


def landed_times(wf, since):
    """Commit times of the job's published artifact (when the data actually landed), oldest first."""
    if wf not in ART:
        return None
    br, path = ART[wf]
    try:
        j = gh(f"/commits?sha={br}&path={path}&per_page=100&since={since.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        return sorted(P(c["commit"]["committer"]["date"]) for c in j)
    except Exception:
        return None


def timeline(S, starts, tol, L, n=10, keep=True):
    """Last n intended slots: expected time, actual start, finish, duration, result and when the data landed (US-08)."""
    out = []
    for s in S[-n:]:
        m = [(t, r) for t, r in starts if timedelta(minutes=-2) <= t - s <= timedelta(minutes=tol)]
        row = {"slot": iso(s)}
        if not m:
            row["result"] = "missed"
            out.append(row)
            continue
        t, r = m[0]
        st_ = P(r.get("run_started_at")) or t
        fin = P(r["updated_at"]) if r.get("status") == "completed" else None
        row.update(start=iso(st_), finish=iso(fin) if fin else None, dur_s=round((fin - st_).total_seconds()) if fin else None,
                   result=(r.get("conclusion") or r.get("status") or "?"), url=r.get("html_url"), start_lag_s=round((st_ - s).total_seconds()))
        if L is not None and fin:
            ld = [c for c in L if st_ - timedelta(seconds=30) <= c <= fin + timedelta(minutes=3)]
            row["landed"] = iso(ld[-1]) if ld else (None if keep else "n/a")
            row["landed_lag_s"] = round((ld[-1] - s).total_seconds()) if ld else None
        out.append(row)
    return out[::-1]


def clock_since():
    """when this project got its clock: a job due before that was not missed (the readers moved to their own project on Dec 25 2026)"""
    try:
        return P(gh("/actions/workflows/scheduler.yml")["created_at"]) + timedelta(minutes=10)
    except Exception:
        return NOW - timedelta(days=3650)


def panel_sched(A):
    t0, t1 = NOW - timedelta(hours=24), NOW - timedelta(minutes=3)
    born = clock_since()
    jobs, tot = [], {"expected": 0, "ran": 0, "ok": 0, "failed": 0, "missed": 0, "late": 0, "dup": 0}
    for wf, label, cad, tol in JOBS:
        try:
            R = runs_of(wf, t0 - timedelta(minutes=30))
        except Exception as e:
            jobs.append({"wf": wf, "label": label, "cadence": cad, "error": "run list unavailable (" + type(e).__name__ + ")"})
            continue
        R = sorted(R, key=lambda r: r["created_at"])
        S = [s for s in _slots(wf, t0, t1) if s >= born]
        starts = [(P(r["created_at"]), r) for r in R]
        used, missed, late, dup = set(), [], 0, 0
        for s in S:
            m = [(t, r) for t, r in starts if timedelta(minutes=-2) <= t - s <= timedelta(minutes=tol)]
            if not m:
                missed.append(iso(s))
                continue
            if len(m) > 1:
                dup += len(m) - 1
            t, r = m[0]
            used.add(r["id"])
            if t - s > timedelta(minutes=5):
                late += 1
        done = [r for _, r in starts if r.get("status") == "completed" and P(r["created_at"]) >= t0]
        ok = [r for r in done if r.get("conclusion") == "success" or (wf == "live-feed.yml" and r.get("conclusion") == "cancelled")]   # live loops end by hand-over
        bad = [r for r in done if r.get("conclusion") in ("failure", "timed_out", "startup_failure")]
        durs = sorted(round((P(r["updated_at"]) - P(r.get("run_started_at") or r["created_at"])).total_seconds()) for r in ok)
        extra = {}
        if wf == "live-feed.yml":   # the 60-second cadence itself: age of live.json now
            lu = P((A.get("live") or {}).get("updated_at"))
            extra = {"live_age_s": round((NOW - lu).total_seconds()) if lu else None}
            if fx_open(NOW) and (not lu or NOW - lu > timedelta(minutes=5)):
                bad = bad + [{"created_at": iso(NOW), "html_url": None}]
        last = R[-1] if R else None
        nxt = _slots(wf, NOW, NOW + timedelta(days=2))
        L = landed_times(wf, t0 - timedelta(minutes=30))
        keep = not (L is not None and len(L) <= 1 and len(ok) > 2)   # branch is force-pushed as one commit: only the latest landing is known
        TL = timeline(S, starts, tol, L, keep=keep)
        if not keep:
            extra["history_kept"] = False
        extra["timeline"] = TL
        if L is not None:
            extra["published_24h"] = len([c for c in L if c >= t0]) if keep else None
            extra["last_published"] = iso(L[-1]) if L else None
            okr = [x for x in TL if x.get("result") == "success"]
            extra["no_new_data"] = len([x for x in okr if x.get("landed") is None])
        st = "red" if (bad and bad[-1] is (done[-1] if done else None)) or (S and len(missed) > max(1, len(S) // 5)) else "amber" if (missed or bad or late > len(S) // 4) else "green"
        if not S and not R:
            st = "idle"
        jobs.append({"wf": wf, "label": label, "cadence": cad, "status": st, "expected": len(S), "ran": len([r for _, r in starts if P(r["created_at"]) >= t0]),
                     "succeeded": len(ok), "failed": len(bad), "missed": len(missed), "missed_at": missed[-5:], "late": late, "duplicates": dup,
                     "median_s": durs[len(durs) // 2] if durs else None,
                     "last": {"at": last["created_at"], "status": last.get("status"), "conclusion": last.get("conclusion"), "url": last.get("html_url")} if last else None,
                     "next": iso(nxt[0]) if nxt else None,
                     "last_failure": {"at": bad[-1]["created_at"], "url": bad[-1].get("html_url")} if bad else None, **extra})
        for k, v in (("expected", len(S)), ("ran", len(done)), ("ok", len(ok)), ("failed", len(bad)), ("missed", len(missed)), ("late", late), ("dup", dup)):
            tot[k] += v
    # the clock itself: exactly one scheduler loop in progress
    clock = {"label": "Scheduler clock (scheduler.yml)"}
    try:
        R = runs_of("scheduler.yml", NOW - timedelta(hours=8))
        live_ = [r for r in R if r.get("status") in ("in_progress", "queued")]
        clock.update(running=len(live_), started=live_[0]["created_at"] if live_ else None,
                     last_handover=max((r["created_at"] for r in R), default=None),
                     status="green" if len(live_) == 1 else "red" if not live_ else "amber")
    except Exception as e:
        clock.update(status="amber", error=type(e).__name__)
    # special checks
    D = (A.get("data") or {}).get("DATA") or {}
    meta, asof = D.get("meta") or {}, (D.get("meta") or {}).get("asof") or {}
    special = []
    et = NOW.astimezone(TOR)
    o = P(asof.get("options"))
    due823 = MH.grain_day(et.date()) and (et.hour, et.minute) >= (8, 45)      # no snapshot on a day without CBOT grains (it was red all Christmas Day)
    special.append({"id": "oi823", "label": "Options / OI snapshot (runs 7:47, due 8:45 AM ET)", "at": asof.get("options"),
                    "status": "green" if (o and o.astimezone(TOR).date() == et.date()) else ("red" if due823 else "idle"),
                    "note": "today's snapshot is on the desk" if (o and o.astimezone(TOR).date() == et.date()) else ("not on the desk yet for today" if due823 else "next run 7:47 AM ET on the next trading day")})
    mc = P(meta.get("model_checked"))
    special.append({"id": "model", "label": "Daily model recomputation", "at": meta.get("model_checked"),
                    "status": "green" if mc and NOW - mc < timedelta(hours=26) else "amber", "note": ""})
    gap = meta.get("cal_gap") or []     # a monthly release with no next date would be read late: say it weeks ahead
    special.append({"id": "relcal", "label": "Release calendar, next 50 days", "at": meta.get("rel_cal_day"), "status": "amber" if gap else "green",
                    "note": "no next date yet for " + ", ".join(gap[:8]) if gap else "every monthly US and Canadian release has its next date"})
    # release-triggered refresh: scheduled release → value on the desk (last 7 days)
    rel = []
    seen = {m["key"]: m for m in D.get("macro", [])}
    for m in ((((A.get("live") or {}).get("rel") or {}).get("macro") or {}).get("set") or {}).get("macro") or []:   # what the page shows: the fast lane's number while it is ahead of the full file
        if m.get("key") in seen and (m.get("obs_date") or "") > (seen[m["key"]].get("obs_date") or ""):
            seen[m["key"]] = m
    for k, v in (D.get("release_cal") or {}).items():
        for s_ in v.get("dates") or []:
            t = P(s_)
            if not t or not (NOW - timedelta(days=7) <= t <= NOW) or k not in seen:
                continue
            sa = P(seen[k].get("landed") or seen[k].get("seen_at"))
            lag = round((sa - t).total_seconds() / 60) if sa and sa >= t - timedelta(minutes=5) else None
            if sa and any(t < P(x) <= sa for x in v["dates"] if P(x)):
                continue      # this arrival belongs to a later release of the same series
            if lag is None and not sa:
                continue      # a series added to the desk after this release: there is no arrival time to judge
            # second and third estimates of GDP often repeat the first: no new number to see, so the re-read after the release is what counts
            if lag is None and k in ("us_gdp", "us_gdpdef") and t.month not in (1, 4, 7, 10):
                mcq = P(meta.get("macro_checked"))
                rel.append({"key": k, "name": seen[k].get("name"), "group": seen[k].get("group"), "scheduled": s_, "on_desk": meta.get("macro_checked"), "lag_min": None, "note": "estimate unchanged",
                            "status": "green" if mcq and mcq > t else "idle" if NOW - t < timedelta(hours=3) else "red"})
                continue
            rel.append({"key": k, "name": seen[k].get("name"), "group": seen[k].get("group"), "scheduled": s_, "on_desk": seen[k].get("landed") or seen[k].get("seen_at") if lag is not None else None, "lag_min": lag,
                        "status": "green" if lag is not None and lag <= 20 else "amber" if lag is not None and lag <= 90 else "red" if lag is not None or NOW - t > timedelta(hours=3) else "idle"})
    rel.sort(key=lambda r: r["scheduled"], reverse=True)
    special.append({"id": "release", "label": "Release-triggered refresh (last 7 days)", "status": "red" if any(r["status"] == "red" and not r["on_desk"] for r in rel) else "amber" if any(r["status"] in ("red", "amber") and NOW - P(r["scheduled"]) < timedelta(hours=36) for r in rel) else "green" if rel else "idle",   # red = still missing; a number that came late and is in stays in the list below
                    "note": f"{sum(1 for r in rel if r['status'] == 'green')} of {len(rel)} releases on the desk within 20 min"})
    st = "red" if clock.get("status") == "red" or any(j.get("status") == "red" for j in jobs) or any(s["status"] == "red" for s in special) \
        else "amber" if any(j.get("status") == "amber" for j in jobs) or clock.get("status") == "amber" or any(s["status"] == "amber" for s in special) else "green"
    return {"status": st, "totals": tot, "jobs": jobs, "clock": clock, "special": special, "releases": rel[:20], "window_h": 24}


# ------------------------------------------------------------------ publish + alerts
def alerts(cur, prev):
    """One message when a panel or a critical item turns red, one when it recovers."""
    url = os.environ.get("HEALTH_ALERT_WEBHOOK", "").strip()
    def reds(h):
        out = set()
        for pn in ("api", "scheduler"):
            p = h.get(pn) or {}
            if p.get("status") == "red":
                out.add(pn)
        for f in (h.get("api") or {}).get("feeds", []):
            if f.get("status") in ("stale", "missing"):
                out.add("feed:" + f["id"])
        for j in (h.get("scheduler") or {}).get("jobs", []):
            if j.get("status") == "red":
                out.add("job:" + j["wf"])
        return out
    a, b = reds(cur), reds(prev or {})
    new, fixed = sorted(a - b), sorted(b - a)
    cur["alerts"] = {"webhook": "configured" if url else "not configured", "red_now": sorted(a), "raised": new, "cleared": fixed}
    if not url or not (new or fixed):
        return
    text = "AGRITrade system health\n" + ("\n".join("RED: " + x for x in new)) + ("\n" if new and fixed else "") + ("\n".join("Recovered: " + x for x in fixed))
    try:
        requests.post(url, data=text.encode("utf-8"), headers={"Title": "AGRITrade health", "Content-Type": "text/plain; charset=utf-8"}, timeout=15)
        cur["alerts"]["delivery"] = "sent"
    except Exception as e:
        cur["alerts"]["delivery"] = "failed: " + type(e).__name__


def main():
    dry = "--dry-run" in sys.argv
    A = {"data": artifact("main", "data.json"), "live": artifact("live", "live.json"), "world": artifact("world", "world.json"),
         "briefing": artifact("briefing", "briefing.json"), "policy": artifact("policyintel", "policy.json"),
         "intel": artifact("intel", "intel.json"), "gov": artifact("gov", "gov.json"), "earnings": artifact("earnings", "earnings.json"), "breakouts": artifact("breakouts", "breakouts.json"), "aidebt": artifact("aidebt", "aidebt_live.json"),
         "ranges": artifact("main", "ranges.json"), "india": artifact("india", "india.json"), "usx": artifact("usx", "usx.json"), "gex": artifact("gex", "gex.json"), "pnf": artifact("pnf", "pf_spx.json"), "india_eod": artifact("indiaeod", "india_eod.json"), "india_deriv": artifact("indiaeod", "india_deriv.json")}
    prev = artifact("health", "health.json") or {}
    api = panel_api(A, prev)
    try:
        sch = panel_sched(A)
    except Exception as e:
        sch = {"status": "amber", "error": "scheduler check failed: " + type(e).__name__, "jobs": [], "special": [], "totals": {}}
    cur = {"updated_at": iso(NOW), "api": api, "scheduler": sch}
    # repair: every failing feed or job is an incident; the job behind it is started again (scripts/heal.py)
    import heal
    bad = heal.failing(api["feeds"], (sch.get("jobs") or []) + publishing(), sch.get("releases") or [], NOW)
    running = heal.running_now(gh, sorted({w for _, _, w in bad.values() if w}))
    cur["incidents"], start = heal.step(prev.get("incidents"), bad, running, NOW)
    tok = os.environ.get("GITHUB_TOKEN", "")
    for wf in start:
        ok = False if dry or not tok else heal.dispatch(requests, REPO, tok, wf, {"force": "macro"} if wf == "refresh-data.yml" and any(k.startswith("release:") for k in bad) else None)
        print(f"heal: {'started' if ok else 'could not start' if not dry else 'would start'} {wf}")
    alerts(cur, prev)
    tot = sch.get("totals") or {}
    point = {"t": iso(NOW), "api": {"status": api["status"], "rate": api["score"]["success_rate"], "ms": api["score"]["median_ms"], "stale": api["score"]["stale"],
                                    "up": {p["id"]: p["ok"] for p in api["providers"]}},
             "sch": {"status": sch["status"], "ok": tot.get("ok"), "expected": tot.get("expected"), "missed": tot.get("missed"), "failed": tot.get("failed")}}
    H0 = prev.get("history") or []   # the check runs every 5 min; the 7-day history keeps one point per 15
    cur["history"] = (H0 if H0 and P(H0[-1].get("t")) and NOW - P(H0[-1]["t"]) < timedelta(minutes=13) else H0 + [point])[-HIST_N:]
    print(f"health: api {api['status']} ({api['score']['providers_up']}/{api['score']['providers']} up, {api['score']['stale']} stale) · scheduler {sch['status']} "
          f"({tot.get('ok')}/{tot.get('expected')} ok, {tot.get('missed')} missed, {tot.get('failed')} failed)")
    for x in [("clock", sch.get("clock") or {})] + [(j.get("wf"), j) for j in sch.get("jobs") or []] + [(s["id"], s) for s in sch.get("special") or []]:
        if x[1].get("status") == "red":
            print("  red:", x[0], x[1].get("note") or "")
    if dry:
        json.dump(cur, open(os.path.join(ROOT, "health.dry.json"), "w"), indent=1)
        return
    DF.put("health", {"health.json": cur}, cur["updated_at"])


if __name__ == "__main__":
    main()
