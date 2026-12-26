"""When every US release comes out, from the agencies' own calendars (Dec 24 2026).

The desk's release calendar was typed in for 2026 and ended on Dec 23: from January the fast lane would not have known when CPI, payrolls, PCE,
GDP or retail sales were due. Now:
  · BEA (GDP, PCE, income and spending, trade): its public release_dates.json, read once a day
  · Census (retail sales, durable goods, factory orders, housing starts and permits, new home sales): its calendar page, read once a day
  · BLS (CPI, payrolls, PPI, job openings, import prices, employment cost): bls.gov turns the servers away, so its published 2027 schedule is
    kept here (bls.gov/schedule/2027/home.htm, read Dec 24 2026)
  · Fed G.17 industrial production: the 2027 dates printed in the release itself
The weekly public calendar (ud_macro.pmi_calendar) still adds this week's exact times for everything. gaps() names any release without a next date,
so the desk says so weeks ahead instead of missing it."""
import html
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TOR = ZoneInfo("America/Toronto")
_y = lambda t, s: [f"2027-{x}T{t}" for x in s.split()]
JOBS = _y("08:30", "01-08 02-05 03-05 04-02 05-07 06-04 07-02 08-06 09-03 10-08 11-05 12-03")
CPI = _y("08:30", "01-13 02-11 03-10 04-13 05-12 06-10 07-14 08-11 09-14 10-14 11-10 12-10")
PPI = _y("08:30", "01-14 02-12 03-12 04-14 05-13 06-11 07-15 08-10 09-10 10-15 11-12 12-15")
JOLTS = _y("10:00", "01-05 02-02 03-09 03-30 05-04 06-02 06-29 08-03 08-31 10-05 11-02 12-01")
IMPORT = _y("08:30", "01-15 02-17 03-17 04-16 05-14 06-16 07-16 08-13 09-17 10-19 11-16 12-16")
ECI = _y("08:30", "01-29 04-30 07-30 10-29")
G17 = _y("09:15", "01-15 02-17 03-15 04-15 05-17 06-16 07-16 08-17 09-16 10-18 11-17 12-16")
BLS_URL, G17_URL = "https://www.bls.gov/schedule/2027/home.htm", "https://www.federalreserve.gov/releases/g17/release_dates.htm"
FIXED = {**{k: (JOBS, BLS_URL) for k in ("us_nfp", "us_ur", "us_ahe", "us_u6", "us_prime", "us_hours", "us_udur")}, **{k: (CPI, BLS_URL) for k in ("us_cpi", "us_core_cpi", "us_cpi3")},
         **{k: (PPI, BLS_URL) for k in ("us_ppi", "us_core_ppi")}, **{k: (JOLTS, BLS_URL) for k in ("us_jolts", "us_quits")}, "us_import": (IMPORT, BLS_URL), "us_eci": (ECI, BLS_URL), "us_indpro": (G17, G17_URL)}
# decisions, from the banks' own notices (the Fed revised its 2027 schedule on Nov 12 2026: Oct 26-27 is a strategy meeting without a decision)
FIXED["us_policy"] = (["2027-" + d + "T14:00" for d in "01-27 03-17 04-28 06-09 07-28 09-15 11-17".split()], "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm")
FIXED["ca_policy"] = (["2027-" + d + "T09:45" for d in "01-27 03-03 04-28 06-02 07-21 09-08 10-27 12-08".split()], "https://www.bankofcanada.ca/2026/07/bank-canada-publishes-2027-schedule-policy-interest-rate-announcements-other-major-publications/")
# Statistics Canada's published 2027 dates, 8:30 am (release-diffusion/2027-eng.pdf, read Dec 24 2026: the site turns the servers away)
SC27 = "https://www150.statcan.gc.ca/n1/release-diffusion/2027-eng.pdf"
_sc = {("ca_cpi", "ca_trim", "ca_median"): "01-18 02-16 03-15 04-19 05-17 06-21 07-19 08-16 09-20 10-18 11-15 12-20", ("ca_emp", "ca_ur", "ca_wage"): "01-08 02-05 03-12 04-09 05-07 06-04 07-09 08-06 09-10 10-08 11-05 12-03",
       ("ca_gdp",): "01-29 03-01 03-31 04-30 05-28 06-30 07-30 08-31 09-29 10-29 11-30 12-23", ("ca_gdpq",): "03-01 05-28 08-31 11-30", ("ca_retail", "ca_retail_ex", "ca_retail_core"): "01-22 02-19 03-19 04-23 05-21 06-18 07-23 08-20 09-23 10-22 11-19 12-22",
       ("ca_trade",): "01-07 02-04 03-09 04-06 05-05 06-09 07-07 08-05 09-08 10-06 11-04 12-07", ("ca_mfg",): "01-15 02-12 03-15 04-14 05-14 06-15 07-15 08-13 09-14 10-15 11-16 12-14", ("ca_whl",): "01-14 02-15 03-16 04-14 05-14 06-16 07-16 08-17 09-16 10-19 11-16 12-17",
       ("ca_permits",): "01-15 02-11 03-11 04-13 05-18 06-11 07-12 08-12 09-14 10-14 11-12 12-13", ("ca_ippi",): "01-21 02-18 03-18 04-22 05-20 06-24 07-21 08-19 09-24 10-21 11-18 12-21", ("ca_vac",): "01-28 02-25 03-31 04-29 05-27 06-24 07-29 08-26 09-29 10-28 11-25 12-23"}
FIXED.update({k: (_y("08:30", s_), SC27) for ks, s_ in _sc.items() for k in ks})
BEA_URL = "https://apps.bea.gov/API/signup/release_dates.json"
BEA = {"Gross Domestic Product": ("us_gdp", "us_gdpdef"), "Personal Income and Outlays": ("us_core_pce", "us_pce", "us_pce3", "us_pinc", "us_pspend", "us_saving"), "U.S. International Trade in Goods and Services": ("us_trade",)}
CENSUS_URL = "https://www.census.gov/economic-indicators/calendar-listview.html"
CENSUS = [(r"Advance Monthly (Sales|Retail)", ("us_retail", "us_core_retail")), (r"Advance Report (on|for) (Durable|Manufacturers)|Durable Goods", ("us_durable", "us_core_dur")),
          (r"^Manufacturers.? Shipments,? Inventories", ("us_factory",)), (r"New Residential Construction", ("us_starts", "us_permits")), (r"New Residential Sales", ("us_nhs",))]


def parse_bea(j):
    out = {}
    for name, keys in BEA.items():
        L = sorted({datetime.fromisoformat(t).astimezone(TOR).strftime("%Y-%m-%dT%H:%M") for t in (j.get(name) or {}).get("release_dates") or []})
        for k in keys if L else ():
            out[k] = L
    return out


def parse_census(page):
    out = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        c = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x))).strip() for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        if len(c) < 3:
            continue
        m, t = re.search(r"([A-Z][a-z]+ \d{1,2}, 20\d\d)", c[1]), re.search(r"(\d{1,2}):(\d\d)\s*([AP])M", c[2], re.I)
        if not m or not t:
            continue
        d = datetime.strptime(m[1], "%B %d, %Y"); h = int(t[1]) % 12 + (12 if t[3].upper() == "P" else 0)
        for rx, keys in CENSUS:
            if re.search(rx, c[0]):
                for k in keys:
                    out.setdefault(k, set()).add(f"{d:%Y-%m-%d}T{h:02d}:{t[2]}")
                break
    return {k: sorted(v) for k, v in out.items()}


def keep(dates, now):
    """every date to come, and the last four that have passed"""
    L, n = sorted(set(dates)), now.astimezone(TOR).strftime("%Y-%m-%dT%H:%M")
    return [d for d in L if d < n][-4:] + [d for d in L if d >= n]


def federal(y):
    """US federal holidays of a year as observed"""
    nth = lambda m, wd, n: date(y, m, 1) + timedelta(days=(wd - date(y, m, 1).weekday()) % 7 + 7 * (n - 1))
    may = date(y, 5, 31)
    L = [date(y, 1, 1), nth(1, 0, 3), nth(2, 0, 3), may - timedelta(days=may.weekday()), date(y, 6, 19), date(y, 7, 4), nth(9, 0, 1), nth(10, 0, 2), date(y, 11, 11), nth(11, 3, 4), date(y, 12, 25)]
    return {d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d for d in L}


def claims(cal, now):
    """weekly jobless claims: Thursday 8:30, Wednesday when that Thursday is a federal holiday, and whatever day the weekly calendar gives
    (Dec 23 2026: moved up although Dec 24 is not on the list of holidays; the desk looked for it a day late)"""
    t = now.astimezone(TOR).date()
    mon, moved, L = t - timedelta(days=t.weekday()), {}, []
    for x in (cal.get("us_claims") or {}).get("given") or []:
        d = date.fromisoformat(x[:10])
        moved[d - timedelta(days=d.weekday())] = x
    for i in range(-2, 9):
        m = mon + timedelta(days=7 * i)
        d = m + timedelta(days=3)
        L.append(moved.get(m) or ((d - timedelta(days=1) if d in federal(d.year) else d).isoformat() + "T08:30"))
    for k in ("us_claims", "us_cclaims"):
        cal[k] = {"dates": keep(L, now), "src": "https://www.dol.gov/ui/data.pdf", **({"given": sorted(moved.values())[-6:]} if k == "us_claims" and moved else {})}


def merge(cal, key, dates, src, now):
    """the agency's calendar replaces what the desk had for the days it covers; other dates stay"""
    if not dates:
        return
    c = cal.setdefault(key, {"dates": [], "src": src})
    lo = dates[0][:10]
    c["dates"] = keep([d for d in c.get("dates") or [] if d[:10] < lo or d[:10] in {x[:10] for x in dates}] + [d for d in dates if d[:10] not in {x[:10] for x in c.get("dates") or []}], now)
    c["src"] = src


# their next date arrives with the weekly calendar (ud_macro.FF_MAP), a few days ahead: a gap only when that has been silent for 45 days
WEEKLY = {"ca_ippi", "ca_ivey", "ca_mfg", "ca_nhpi", "ca_permits", "ca_starts", "ca_whl", "us_adp", "us_factory", "us_phil", "us_umich"}


def gaps(cal, now, days=50):
    """monthly US and Canadian releases without a next date inside `days`"""
    n, end = (now.astimezone(TOR) + timedelta(days=x) for x in (0, days))
    a, b = n.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")
    QUARTER = {"ca_gdpq", "us_eci", "ca_fiscal", "us_policy", "ca_policy"}   # further apart than the window
    back = (now.astimezone(TOR) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M")
    return sorted(k for k, c in cal.items() if not c.get("rule") and k not in QUARTER and not any((back if k in WEEKLY else a) <= d <= b for d in c.get("dates") or []))


def update(D, now, get, day=None):
    """once a day: read BEA and Census, add the fixed 2027 schedules. get(url) -> response"""
    meta, cal = D["meta"], D.setdefault("release_cal", {})
    for k, (L, src) in FIXED.items():
        old = [d for d in (cal.get(k) or {}).get("dates") or [] if d < "2027-01-01"]
        cal[k] = {**(cal.get(k) or {}), "dates": keep(old + L, now), "src": src}
    claims(cal, now)
    today = now.astimezone(TOR).date().isoformat()
    if meta.get("rel_cal_day") == today:
        meta["cal_gap"] = gaps(cal, now)
        return meta["cal_gap"]
    n = 0
    for name, url, read in (("BEA", BEA_URL, lambda r: parse_bea(r.json())), ("Census", CENSUS_URL, lambda r: parse_census(r.text))):
        try:
            got = read(get(url))
            for k, L in got.items():
                merge(cal, k, L, url, now)
            n += bool(got)
            print(f"  release calendar: {name} gives dates for {len(got)} series")
        except Exception as e:
            print(f"  release calendar: {name} not read ({type(e).__name__}); the dates already held stay")
    if n == 2:
        meta["rel_cal_day"] = today
    g = gaps(cal, now)
    if g:
        print("::warning title=release calendar::no next date for " + ", ".join(g))
    meta["cal_gap"] = g
    return g
