"""Release lane: a published number on the desk within seconds (owner, Dec 24 2026: "when data is released the app takes some time to
update and sometimes it is delayed by even an hour ... see where gaps live and close them").

What was measured on the last release of all 49 series: Canada CPI 7 h late, US CPI 46 min, GDP and factory orders 45, payrolls, JOLTS,
ADP and ISM services 15, retail 12. The numbers were public at the second; the desk was waiting, for three reasons this file removes:
  1. the fast lane read releases after quotes, wires, alerts and prediction markets, one after the other -> this lane is its own thread;
  2. most US series were read from FRED, which re-posts them minutes to hours later -> each agency is asked directly;
  3. nothing was shown until the official file had been read -> the newswire's first print is shown at once, checked against the desk's
     own previous value, and replaced by the official number the moment it is read.

A second wire (investingLive) covers what the first one missed, for two days back; claims are watched on Wednesday and Thursday.

Order for every release:  newswire first print  ->  the agency itself (BLS, BEA, Census, Fed, Statistics Canada, BoC)  ->  FRED history.
A number is only accepted if it is the next period, inside the series' sanity range, and (wire) if the wire's "Previous" matches what the
desk holds. Keys are sent in headers or request bodies wherever the provider allows it, and never printed."""
import copy, html, io, re, threading, time
from datetime import datetime, timedelta, timezone

import requests
import ud_common as C
import ud_macro as M
import wires as WR
from ud_common import TOR, UA, iso

_N = r"(-?[\d.,]+)\s*([%kKmMbB]?)"
ACT = re.compile(r"^(?:FinancialJuice:\s*)?(.+?)\s+Actual\s+" + _N + r"\s*\(Forecast\s*(?:" + _N + r"|-)?\s*,\s*Previous\s*(?:" + _N + r"|-)?\s*(?:,?\s*Revis(?:ed|ion)\s*" + _N + r")?")
# macro key -> how the wire words it. Anything with a qualifier that changes the measure (MoM where the desk shows y/y, ex-autos, ...) does not match.
WIRE = [(k, re.compile("^" + p + "$", re.I)) for k, p in (
    ("us_cpi", r"US CPI YoY"), ("us_core_cpi", r"US Core CPI YoY"), ("us_pce", r"US PCE(?: Price Index| Prices)? YoY"), ("us_core_pce", r"US Core PCE(?: Price Index| Prices)? YoY"),
    ("us_nfp", r"US Non-?\s?Farm Payrolls(?: Change)?"), ("us_ur", r"US Unemployment Rate"), ("us_ahe", r"US Average Hourly Earnings YoY|US Average Earnings YoY"),
    ("us_claims", r"US Initial Jobless Claims"), ("us_cclaims", r"US (?:Continued|Continuing)(?: Jobless)? Claims"), ("us_retail", r"US Retail Sales (?:Advance )?MoM(?: Advance)?"),
    ("us_gdp", r"US GDP(?: Annualized| Growth Rate)?(?: QoQ)?(?: Annualized| SAAR)?(?: (?:Advance|Adv|Flash|Prelim|Preliminary|2nd|Second|3rd|Third|Final|Revised)(?: Estimate| Release| Reading)?)?"),
    ("us_umich", r"US (?:University of Michigan|UoM|U\.? ?Mich|Michigan)(?: Consumer)? Sentiment(?: Index)?(?: (?:Prelim|Preliminary|Final))?"),
    ("us_jolts", r"US JOLTS(?: Job)? Openings"), ("us_adp", r"US ADP (?:National Employment|Non-?\s?Farm Employment Change|Employment Change|Payrolls?)"),
    ("us_factory", r"US Factory Orders(?: MoM)?"), ("us_durable", r"US Durable Goods(?: Orders)?(?: MoM)?(?: Prelim)?"), ("us_indpro", r"US Industrial Production MoM"),
    ("us_ppi", r"US PPI (?:Final Demand )?YoY"), ("us_pinc", r"US Personal Income(?: MoM)?"), ("us_pspend", r"US (?:Personal Spending|Personal Consumption|Consumer Spending)(?: MoM)?"),
    ("us_import", r"US Import Prices? (?:Index )?YoY"), ("us_phil", r"US (?:Philadelphia|Philly) Fed (?:Manufacturing|Business|Business Outlook)(?: Index| Survey)?"),
    ("us_starts", r"US Housing Starts(?: Number)?"), ("us_permits", r"US Building Permits(?: Number)?(?: Prelim)?"), ("us_nhs", r"US New Home Sales(?: Units?| Number)?"),
    ("us_ism", r"US ISM Manufacturing PMI"), ("us_ism_svc", r"US ISM (?:Services|Non-?Manufacturing)(?: PMI)?"),
    ("ca_cpi", r"Canad(?:a|ian) CPI(?: Inflation)? YoY"), ("ca_trim", r"Canad(?:a|ian) (?:CPI Trim|Trimmed Mean CPI|Trimmed CPI) YoY"), ("ca_median", r"Canad(?:a|ian) (?:CPI Median|Median CPI) YoY"),
    ("ca_emp", r"Canad(?:a|ian) Employment Change"), ("ca_ur", r"Canad(?:a|ian) Unemployment Rate"), ("ca_gdp", r"Canad(?:a|ian) GDP MoM"), ("ca_gdpq", r"Canad(?:a|ian) GDP (?:Annualized QoQ|QoQ Annualized|Annualized)"),
    ("ca_whl", r"Canad(?:a|ian) Wholesale (?:Sales|Trade) MoM"), ("ca_starts", r"Canad(?:a|ian) Housing Starts"), ("ca_ivey", r"Canad(?:a|ian) Ivey (?:PMI|Purchasing Managers Index)(?: SA)?"))]
SAME_PERIOD = {"us_gdp": r"(?i)2nd|second|3rd|third|final|prelim|revised", "us_umich": r"(?i)final"}   # a later estimate of the period already shown
TOL = {"us_nfp": 90, "us_adp": 60, "ca_emp": 40, "us_claims": 12, "us_cclaims": 60, "us_jolts": 350, "us_starts": 90, "us_permits": 90, "us_nhs": 90, "ca_starts": 25, "us_ism": .8, "us_ism_svc": .8, "us_phil": 3, "us_umich": 2.5, "ca_ivey": 4, "us_gdp": 1.2, "ca_gdpq": 1.2}


def num(v, u, key):
    """the wire's number in the desk's own unit: claims, payrolls, openings and housing are shown in thousands"""
    x = float(v.replace(",", ""))
    mul = {"k": 1, "m": 1000, "b": 1e6}.get((u or "").lower())
    unit = next((m[6] for m in M.MACRO if m[0] == key), "")
    if unit == "K":
        return x * mul if mul else (x / 1000 if abs(x) >= 20000 else x)
    return x


def parse_wire(title):
    """{key, value, fc, prev, rev, label} for a headline the desk has a series for, else None"""
    m = ACT.match(re.sub(r"\s+", " ", title).strip())
    if not m:
        return None
    lab = m.group(1).strip()
    for key, rx in WIRE:
        if rx.match(lab):
            g = m.groups()
            f = lambda i: num(g[i], g[i + 1], key) if g[i] else None
            return {"key": key, "value": f(1), "fc": f(3), "prev": f(5), "rev": f(7), "label": lab}
    return None


# ---- a second wire (Dec 24 2026: jobless claims came out a day early on Dec 23, FRED still had not posted them 19 hours later and the first
# wire keeps only about eleven hours of headlines). investingLive's news feed carries each US and Canadian result in its title and keeps two days.
ALT_URL = "https://investinglive.com/feed/news/"
ALT = re.compile(r"^(US|U\.S\.|Canada|Canadian)\s+(.+?)\s+([+\-−]?\d[\d.,]*)\s*([%KMB]?)\s*((?:y/y|m/m|q/q)?)\s*,?\s+vs\.?\s+([+\-−]?\d[\d.,]*)\s*([%KMB]?)\s*(?:y/y|m/m|q/q)?\s*(expected|estimates?|est|exp|forecast|consensus)\b", re.I)
ALT_KEY = [(c, k, re.compile("^(?:" + p + ")$")) for c, k, p in (   # label without month names and brackets, plus the measure when the title states one
    ("us", "us_claims", r"initial jobless claims"), ("us", "us_nhs", r"new home sales"), ("us", "us_durable", r"durable goods(?: orders)?(?: m/m)?"), ("us", "us_core_pce", r"core pce(?: price index| prices)? y/y"),
    ("us", "us_pce", r"pce(?: price index| prices)? y/y"), ("us", "us_cpi", r"cpi y/y"), ("us", "us_core_cpi", r"core cpi y/y"), ("us", "us_ppi", r"ppi(?: final demand)? y/y"), ("us", "us_nfp", r"non-?farm payrolls|jobs report"),
    ("us", "us_ur", r"unemployment rate"), ("us", "us_retail", r"(?:advance )?retail sales(?: m/m)?"), ("us", "us_indpro", r"industrial production(?: m/m)?"), ("us", "us_factory", r"factory orders(?: m/m)?"),
    ("us", "us_starts", r"housing starts"), ("us", "us_permits", r"building permits"), ("us", "us_jolts", r"jolts(?: job)? openings"), ("us", "us_adp", r"adp(?: employment)?(?: change| report)?"),
    ("us", "us_ism", r"ism manufacturing(?: pmi| index)?"), ("us", "us_ism_svc", r"ism (?:services|non-manufacturing)(?: pmi| index)?"), ("us", "us_phil", r"(?:philadelphia|philly) fed(?: manufacturing| business)?(?: index| survey)?"),
    ("ca", "ca_gdp", r"gdp(?: m/m)?"), ("ca", "ca_cpi", r"cpi y/y"), ("ca", "ca_emp", r"employment change|jobs"), ("ca", "ca_ur", r"unemployment rate"), ("ca", "ca_whl", r"wholesale (?:sales|trade)(?: m/m)?"),
    ("ca", "ca_starts", r"housing starts"), ("ca", "ca_ivey", r"ivey pmi"))]


def alt_period(mon, at):
    """the last month of that name before the release"""
    y = at.year if mon <= at.month else at.year - 1
    return f"{y}-{mon:02d}-01"


def parse_alt(title, body, at):
    """[{key, value, fc, prev, rev, label, d}] from one title of the second wire; d = the month it names (None for weekly claims)"""
    t = re.sub(r"\s+", " ", title.replace("−", "-")).strip()
    m = ALT.match(t)
    if not m or re.search(r"\bQ[1-4]\b|flash|advance estimate", m[2], re.I):
        return []
    c = "ca" if m[1][0].lower() == "c" else "us"
    lab = re.sub(r"\([^)]*\)", " ", m[2].lower())
    mon = re.search(r"\b" + _MON + r"\b", m[2], re.I)
    lab = re.sub(r"\b(?:for the month of|for|in|final|preliminary|prelim)\b|\b" + _MON + r"\b", " ", lab)
    lab = re.sub(r"\s+", " ", lab + " " + m[5].lower()).strip()
    lab = re.sub(r"^(.*?) (y/y|m/m) \2$", r"\1 \2", lab)
    key = next((k for cc, k, rx in ALT_KEY if cc == c and rx.match(lab)), None)
    if not key or (not mon and key != "us_claims"):
        return []
    unit = next((x[6] for x in M.MACRO if x[0] == key), "")
    if (unit == "%") != (m[4] == "%"):
        return []
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&nbsp;", " ", body or ""))
    pr = re.search(r"(?:^|[ .])Prior(?: month)?(?: was)? ([+\-]?\d[\d.,]*?)\s*([%KMB]?)(?=[ .)]|$)(?: ?\(revised to ([+\-]?\d[\d.,]*?)\s*([%KMB]?)\))?", text) if key != "us_claims" else None
    out = [{"key": key, "value": num(m[3], m[4], key), "fc": num(m[6], m[7], key), "prev": None, "rev": num(pr[3], pr[4], key) if pr and pr[3] else None,
            "label": m[2], "d": alt_period(MNUM[mon[1].lower()], at) if mon else None, "by": "investingLive newswire"}]
    if key == "us_claims":   # the same report: continuing claims, one week behind, with the revised previous week
        x = re.search(r"Continuing claims: ([\d.]+)M\.?(?: Prior(?: revised to)? ([\d.]+)M)?", text)
        if x:
            out.append({"key": "us_cclaims", "value": float(x[1]) * 1000, "fc": None, "prev": None, "rev": float(x[2]) * 1000 if x[2] else None, "label": "Continuing claims", "d": None, "by": "investingLive newswire"})
    return out


def nxt(d, fq):
    y, m = int(d[:4]), int(d[5:7])
    if fq == "W":
        return (datetime.fromisoformat(d[:10]) + timedelta(days=7)).date().isoformat()
    m += 3 if fq == "Q" else 1
    return f"{y + (m - 1) // 12:04d}-{(m - 1) % 12 + 1:02d}-01"


def plausible(d, fq, today):
    """has the period that starts at d really been reported by now"""
    t = datetime.fromisoformat(d[:10]).date()
    if fq == "W":
        return today >= t + timedelta(days=3)
    if fq == "Q":
        return today >= t + timedelta(days=95)
    return today >= t + timedelta(days=9)


def claims_week(key, d, at):
    """can a report published at `at` be about the week that ended on d: initial claims come 3 to 7 days after it, continuing claims 10 to 14"""
    if key not in ("us_claims", "us_cclaims"):
        return True
    gap = (at.astimezone(TOR).date() - datetime.fromisoformat(d[:10]).date()).days
    return 3 <= gap <= 7 if key == "us_claims" else 10 <= gap <= 14


def first_print(item, w, at, now):
    """the desk's macro item with the wire's number on it, or (None, why)"""
    key, fq = item["key"], item.get("freq") or "M"
    same = key in SAME_PERIOD and re.search(SAME_PERIOD[key], w["label"])
    d = item["obs_date"] if same else nxt(item["obs_date"], fq)
    if not same and not plausible(d, fq, now.astimezone(TOR).date()):
        return None, "the desk already holds this period"
    # the official number came with this headline, or after it: the live job starts anew every half hour and reads the day's headlines again (Dec 31 2026)
    seen = item.get("seen_at")
    if not same and (not claims_week(key, d, at) or (seen and at < datetime.fromisoformat(seen) + timedelta(hours=20))):
        return None, "already held, or another period"
    dated = "d" in w   # the second wire names its period instead of repeating the previous value
    if dated:
        if w["d"] is not None and w["d"][:7] != d[:7]:
            return None, "already held, or another period"
    ref = w["prev"] if w["prev"] is not None else w["rev"]
    if ref is None and not dated:
        return None, "no previous value to check against"
    tol = TOL.get(key, 0.35)
    if ref is not None and not dated and min(abs(ref - item["value"]), abs((w["rev"] if w["rev"] is not None else ref) - item["value"])) > tol:
        return None, f"previous {ref} does not match the desk's {item['value']}"
    if abs(w["value"] - item["value"]) > max(tol * 6, abs(item["value"]) * 1.5, 3):
        return None, f"jump from {item['value']} to {w['value']} is not believable"
    m, n = copy.deepcopy(item), item["dec"] + 1
    v = round(w["value"], n)
    if same:
        if v == item["value"]:
            return None, "unchanged revision"
        m["value"], m["chg"] = v, round(v - m["prior"], n)
        for k in ("history", "hist24"):
            if m.get(k):
                m[k][-1] = [m[k][-1][0], v]
    else:
        m["prior"] = round(w["rev"], n) if w["rev"] is not None else item["value"]
        m["value"], m["chg"], m["period"], m["obs_date"] = v, round(v - m["prior"], n), M._label(d, fq), d
        for k, keep in (("history", 12), ("hist24", 24)):
            if m.get(k):
                m[k] = (m[k] + [[m["period"], v]])[-keep:]
        if m.get("long") and fq != "D":
            m["long"] = m["long"] + [[d[:10], v]]
        for k in ("mm", "gap", "rev"):
            m.pop(k, None)
    m["seen_at"], m["wire"], m["src"] = iso(at), True, w.get("by", "FinancialJuice newswire") + ", first print; the official figure replaces it"
    m["landed"] = iso(now)   # when it reached the desk; seen_at is when it was published, so a number found late is not announced as breaking
    if w["fc"] is not None:
        m["fc"] = w["fc"]
    return m, "ok"


# ------------------------------------------------------------------ the agencies themselves
MNUM = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}
_MON = "(" + "|".join(MNUM) + ")"
_PCT = r"([+\-−–]?\d+\.\d+)%"
CENSUS = "https://www.census.gov/"
# release -> (pdf published at the release second, desk keys)
CENSUS_PDF = {"marts": "retail/marts/www/marts_current.pdf", "dur": "manufacturing/m3/adv/pdf/durgd.pdf", "m3": "manufacturing/m3/prel/pdf/s-i-o.pdf",
              "nrc": "construction/nrc/pdf/newresconst.pdf", "nrs": "construction/nrs/pdf/newressales.pdf"}
CENSUS_KEYS = {"us_retail": "marts", "us_durable": "dur", "us_factory": "m3", "us_starts": "nrc", "us_permits": "nrc", "us_nhs": "nrs"}


def _mdate(mon, year):
    return f"{int(year)}-{MNUM[mon.lower()]:02d}-01"


def _f(x):
    return float(x.replace(",", "").replace("−", "-").replace("–", "-").replace("+", ""))


def parse_census(kind, text):
    """{key: (period, value, change % on the month or None, revised previous value)} from page 1 of the release"""
    t, out = re.sub(r"\s+", " ", text), {}
    if kind in ("dur", "m3", "marts"):
        head = {"dur": r"DURABLE GOODS\s*[–-]\s*NEW ORDERS", "m3": r"MANUFACTURED GOODS\s*[–-]\s*NEW ORDERS", "marts": r"ADVANCE MONTHLY SALES"}[kind]
        m = re.search(head + r"\s+" + _MON + r"\s+(\d{4})\s+\$([\d.,]+) billion\s+" + _PCT + r"[*°]*\s+" + _MON + r"\s+\d{4}\s+\(revised\)\s+\$([\d.,]+) billion", t, re.I)
        if m:
            out[{"dur": "us_durable", "m3": "us_factory", "marts": "us_retail"}[kind]] = (_mdate(m[1], m[2]), _f(m[3]) * 1000, _f(m[4]), _f(m[6]) * 1000)
    elif kind == "nrc":
        m = re.search(r"NEW RESIDENTIAL CONSTRUCTION\s+" + _MON + r"\s+(\d{4})\s+Building Permits:\s*([\d,]+)\s+Housing Starts:\s*([\d,]+)", t, re.I)
        if m:
            d = _mdate(m[1], m[2])
            rp = re.search(r"revised \w+ rate of ([\d,]+)", t)
            rs = re.search(r"revised \w+ estimate of ([\d,]+)", t)
            out["us_permits"] = (d, _f(m[3]) / 1000, None, _f(rp[1]) / 1000 if rp else None)
            out["us_starts"] = (d, _f(m[4]) / 1000, None, _f(rs[1]) / 1000 if rs else None)
    elif kind == "nrs":
        m = re.search(r"NEW RESIDENTIAL SALES\s+" + _MON + r"\s+(\d{4})\s+New Houses Sold\d?:\s*([\d,]+)", t, re.I)
        if m:
            r = re.search(r"(?:below|above|from) the (?:revised )?\w+ \d{4} (?:rate|estimate) of ([\d,]+)", t)
            out["us_nhs"] = (_mdate(m[1], m[2]), _f(m[3]) / 1000, None, _f(r[1]) / 1000 if r else None)
    return out


def census(kind):
    from pypdf import PdfReader
    r = requests.get(CENSUS + CENSUS_PDF[kind], headers={**UA, "Cache-Control": "no-cache"}, timeout=20)
    r.raise_for_status()
    return parse_census(kind, PdfReader(io.BytesIO(r.content)).pages[0].extract_text())


G17 = re.compile(r"Industrial production \(IP\) (.{3,90}?) in " + _MON, re.I)


def parse_g17(text, now):
    """(period, m/m %) from the Federal Reserve's first sentence"""
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    m = G17.search(t)
    if not m:
        return None
    s, mon = m[1].lower(), MNUM[m[2].lower()]
    y = now.astimezone(TOR).year - (1 if mon > now.astimezone(TOR).month else 0)
    p = re.search(r"(\d+(?:\.\d+)?) percent", s)
    v = 0.0 if re.search(r"unchanged|flat|little changed", s) and not p else (float(p[1]) if p else None)
    if v is None:
        return None
    return f"{y}-{mon:02d}-01", -v if re.search(r"down|declin|decreas|fell|drop|slip|edged down|contract", s) else v


BLS = {"us_jolts": "JTS000000000000000JOL", "us_import": "EIUIR", **M.BLS_SRC}
BLS_AT = (4, 20, 40, 65, 95, 130, 180, 260, 420, 700, 1200, 2400)   # seconds after the release: 12 of the 25 calls BLS allows a day
FRED_REL = {"us_claims": 180, "us_cclaims": 180, "us_adp": 194, "us_phil": 351, "us_indpro": 13, "us_retail": 9, "us_durable": 95, "us_factory": 95, "us_starts": 27, "us_permits": 27, "us_nhs": 97}


class Lane(threading.Thread):
    """runs beside the fast lane. get() -> the desk's data; land(macro_list, note) publishes at once"""

    def __init__(self, get, land, log=print):
        super().__init__(daemon=True, name="release-lane")
        self.get, self.land, self.log = get, land, log
        self.over, self.done, self.bls_n, self.stop, self.last = {}, {}, {}, threading.Event(), {}
        self.seen_text, self.blocks = None, {}
        self.lat = []   # how late each number was, for System health

    def take(self, D, live):
        """a new run goes on where the last one stopped: numbers from a news wire that no official copy has replaced yet stay on the page, with their
        arrival time (the wire's own feed forgets them within a day)"""
        L = (((live or {}).get("rel") or {}).get("macro") or {}).get("set", {}).get("macro") or []
        have, n = {m["key"]: m for m in D.get("macro") or []}, 0
        for o in L:
            m = have.get(o.get("key"))
            if m and o.get("wire") and o.get("seen_at") and claims_week(o["key"], o["obs_date"], datetime.fromisoformat(o["seen_at"])) and (o["obs_date"] > m["obs_date"] or (o["obs_date"] == m["obs_date"] and o["value"] != m["value"] and datetime.fromisoformat(o["seen_at"]) > datetime.fromisoformat(m.get("seen_at") or "2000-01-01T00:00:00+00:00"))):
                self.over[o["key"]] = o
                n += 1
        self.lat = list((live or {}).get("rel_lat") or [])[-40:]
        return n

    # ---- what is due
    def due(self, D, now):
        """[(scheduled time, key)] of releases in the last 3 h whose new number is not on the desk yet"""
        seen, out = {m["key"]: m for m in D.get("macro", [])}, []
        for k, v in (D.get("release_cal") or {}).items():
            ts = [datetime.fromisoformat(x).replace(tzinfo=TOR) for x in v.get("dates", [])]
            wk = now.astimezone(TOR).date() - timedelta(days=now.astimezone(TOR).weekday())
            if k in ("us_claims", "us_cclaims") and ((seen.get(k) or {}).get("wire") or ((seen.get(k) or {}).get("seen_at") or "")[:10] < wk.isoformat()):   # weekly claims: Thursday 8:30, moved to Wednesday around holidays, so both days are watched until the number is in
                ts += [t for t in C._release_times(D, "macro") if t.weekday() in (2, 3) and (t.hour, t.minute) == (8, 30)]
                ts += [datetime.combine(now.astimezone(TOR).date(), datetime.min.time(), TOR).replace(hour=8, minute=30)] if now.astimezone(TOR).weekday() in (2, 3) else []
            for t in ts:
                it = seen.get(k)
                if it and now - timedelta(hours=3) <= t <= now and not self.is_in(it, t):
                    out.append((t, k))
        return sorted(set(out))

    @staticmethod
    def is_in(it, t):
        s = it.get("seen_at")
        return bool(s) and datetime.fromisoformat(s) >= t and not it.get("wire")

    def next_in(self, D, now):
        """seconds to the next scheduled release today (None = none)"""
        best = None
        for v in (D.get("release_cal") or {}).values():
            for x in v.get("dates", []):
                s = (datetime.fromisoformat(x).replace(tzinfo=TOR) - now).total_seconds()
                if 0 < s and (best is None or s < best):
                    best = s
        t = now.astimezone(TOR)
        if t.weekday() in (2, 3):
            s = (t.replace(hour=8, minute=30, second=0, microsecond=0) - t).total_seconds()
            if s > 0 and (best is None or s < best):
                best = s
        return best

    # ---- reading
    def wire(self, D, now, ask=False):
        text = WR.FJ.read(lane=True) if ask else WR.FJ.text
        if not text or text is self.seen_text:
            return False
        self.seen_text = text
        items, hit = {m["key"]: m for m in D.get("macro", [])}, False
        for b in re.findall(r"<item>(.*?)</item>", text, re.S):
            t = re.search(r"<title>(.*?)</title>", b, re.S)
            p = re.search(r"<pubDate>(.*?)</pubDate>", b)
            if not t or "Actual" not in t[1]:
                continue
            title = re.sub(r"<!\[CDATA\[|\]\]>", "", t[1]).strip()
            if title in self.done:
                continue
            w = parse_wire(title)
            if not w or w["key"] not in items:
                self.done[title] = "no series"
                continue
            try:
                at = datetime.strptime(p[1].strip().replace("GMT", "+0000"), "%a, %d %b %Y %H:%M:%S %z")
            except Exception:
                at = now
            if now - at > timedelta(hours=20):
                self.done[title] = "old"
                continue
            m, why = first_print(items[w["key"]], w, at, now)
            self.done[title] = why
            if m:
                self.over[w["key"]] = m
                hit = True
                self.note(w["key"], at, now, "wire")
            elif "already" not in why and "unchanged" not in why:
                self.log(f"[release lane] wire not used: {title[:110]} — {why}")
        return hit

    def alt(self, D, now, get=None):
        """the second wire: whatever the desk still lacks from the last two days"""
        r = (get or (lambda u: requests.get(u, headers=UA, timeout=15)))(ALT_URL)
        items, hit = {m["key"]: m for m in D.get("macro", [])}, False
        for b in re.findall(r"<item>(.*?)</item>", r.text, re.S):
            t, p = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", b, re.S), re.search(r"<pubDate>(.*?)</pubDate>", b)
            if not t or not p or "alt|" + t[1] in self.done:
                continue
            try:
                at = datetime.strptime(p[1].strip().replace("GMT", "+0000"), "%a, %d %b %Y %H:%M:%S %z")
            except ValueError:
                continue
            body = (re.search(r"<description>(.*?)</description>", b, re.S) or [0, ""])[1]
            for w in parse_alt(html.unescape(t[1]).strip(), html.unescape(body), at):
                it = items.get(w["key"])
                if not it or now - at > timedelta(hours=60) or (self.over.get(w["key"]) or {}).get("obs_date", "") > it["obs_date"]:
                    continue
                m, why = first_print(it, w, at, now)
                if m:
                    self.over[w["key"]] = m
                    hit = True
                    self.note(w["key"], at, now, "second wire")
                elif "already" not in why:
                    self.done["alt|" + t[1]] = why
                    self.log(f"[release lane] second wire not used: {t[1][:110]} — {why}")
        return hit

    def note(self, key, t, now, how):
        s = round((now - t).total_seconds())
        self.lat = (self.lat + [{"key": key, "at": iso(t), "landed": iso(now), "secs": max(0, s), "by": how}])[-40:]
        self.log(f"::notice title=release::{key} on the desk {max(0, s)} s after {t.astimezone(TOR):%H:%M:%S} ET ({how})")

    def turn(self, name, age, plan):
        """is it this source's turn: plan = [(until age, seconds between tries)]"""
        gap = next((g for lim, g in plan if age <= lim), plan[-1][1])
        if time.time() - self.last.get(name, 0) < gap:
            return False
        self.last[name] = time.time()
        return True

    def official(self, D, due, now):
        """newer observations straight from the agencies: {key: (source label, [(date, raw value)])}"""
        keys, age, out = {k for _, k in due}, min((now - t).total_seconds() for t, _ in due), {}
        have = {m["key"]: m["obs_date"] for m in D.get("macro", [])}
        want = keys & set(BLS)
        day = now.date().isoformat()
        n = self.bls_n.get(day, 0)
        if want and n < 20 and age >= BLS_AT[min(self.bls_n.get((day, min(t for t, k in due if k in want).isoformat()), 0), len(BLS_AT) - 1)] and self.turn("bls", age, [(9e9, 12)]):
            slot = (day, min(t for t, k in due if k in want).isoformat())
            if self.bls_n.get(slot, 0) < len(BLS_AT):
                self.bls_n[slot] = self.bls_n.get(slot, 0) + 1
                self.bls_n[day] = n + 1
                try:
                    got = M._bls_batch(sorted({BLS[k] for k in want}))
                    for k in want:
                        x = [(d, v) for d, v in got.get(BLS[k], []) if d > have[k]]
                        if x:
                            out[k] = ("BLS (release)", x)
                except Exception as e:
                    self.log(f"[release lane] BLS: {e}")
        for kind in {CENSUS_KEYS[k] for k in keys if k in CENSUS_KEYS}:
            if self.turn("census " + kind, age, [(180, 6), (900, 20), (9e9, 90)]):
                try:
                    for k, (d, v, pc, rv) in census(kind).items():
                        if k in keys and d > have[k]:
                            prev = rv or (v / (1 + pc / 100) if pc is not None else None)
                            out[k] = ("Census Bureau (release)", ([(have[k], prev)] if prev else []) + [(d, v)], pc)
                except Exception as e:
                    self.log(f"[release lane] Census {kind}: {type(e).__name__}")
        if "us_indpro" in keys and self.turn("g17", age, [(180, 6), (900, 20), (9e9, 90)]):
            try:
                g = parse_g17(requests.get("https://www.federalreserve.gov/releases/g17/current/default.htm", headers=UA, timeout=15).text, now)
                if g and g[0] > have["us_indpro"]:
                    out["us_indpro"] = ("Federal Reserve G.17 (release)", [(g[0], None)], g[1])
            except Exception as e:
                self.log(f"[release lane] G.17: {type(e).__name__}")
        rel = {FRED_REL[k] for k in keys if k in FRED_REL and k not in out}
        if rel and self.fred_key() and self.turn("fred", age, [(600, 25), (3600, 60), (9e9, 180)]):
            import fred_v2 as FV
            for rid in rel:
                try:
                    ids = {k: next(m[4] for m in M.MACRO if m[0] == k) for k in keys if FRED_REL.get(k) == rid}
                    got = FV.fetch_release(rid, set(ids.values()), self.fred_key())
                    got = got[0] if isinstance(got, tuple) else got
                    for k, sid in ids.items():
                        ob = got.get(sid) or []
                        ob = ob.get("d") if isinstance(ob, dict) else ob
                        x = [(d, float(v)) for d, v in ob if d > have[k]]
                        if x:
                            out[k] = (f"FRED {sid}", x)
                except Exception as e:
                    self.log(f"[release lane] FRED release {rid}: {type(e).__name__}")
        return out

    @staticmethod
    def fred_key():
        import os
        return os.environ.get("FRED_API_KEY", "").strip()

    def land_official(self, D, got, due, now):
        """run the desk's own macro block on the new observations, so every derived figure is computed exactly as always"""
        D2 = {k: copy.deepcopy(D.get(k)) for k in ("macro", "macro_cons", "release_cal", "macro_extra")}
        D2["meta"] = {"asof": {}, **{k: copy.deepcopy(v) for k, v in D["meta"].items() if k in ("macro_checked", "bls_fast_at")}}
        old = {m["key"]: m for m in D2["macro"]}
        M.macro(D2, {}, only=set(got), direct=got)
        new = [k for k in got if next((m for m in D2["macro"] if m["key"] == k), old[k])["obs_date"] > old[k]["obs_date"]]
        if not new:
            return False
        fresh = {m["key"]: m for m in D2["macro"] if m["key"] in new}
        for k in new:
            t = next((t for t, kk in due if kk == k), now)
            fresh[k]["seen_at"] = (self.over.get(k) or {}).get("seen_at") or iso(now)
            fresh[k]["landed"] = (self.over.get(k) or {}).get("landed") or iso(now)
            if self.over.get(k, {}).get("fc") is not None:
                fresh[k]["fc"] = self.over[k]["fc"]
            self.over.pop(k, None)
            self.note(k, t, now, "official")
        D["macro"] = [fresh.get(m["key"], m) for m in D["macro"]]
        return True

    def view(self, D):
        """what the page gets: the official list, with a first print on top only while it is ahead of the official number"""
        out = []
        for m in D["macro"]:
            o = self.over.get(m["key"])
            if o and (o["obs_date"] > m["obs_date"] or (o["obs_date"] == m["obs_date"] and o["value"] != m["value"] and datetime.fromisoformat(o["seen_at"]) > datetime.fromisoformat(m.get("seen_at") or "2000-01-01T00:00:00+00:00"))):
                out.append(o)
            else:
                self.over.pop(m["key"], None) if o else None
                out.append(m)
        return out

    def once(self, now=None):
        """one pass; returns the seconds to wait before the next"""
        now = now or datetime.now(timezone.utc)
        D = self.get()
        due = self.due(D, now)
        hit = False
        age = min(((now - t).total_seconds() for t, _ in due), default=None)
        n = self.next_in(D, now)
        WR.FJ.hold = time.time() + n if n is not None and n < 600 else None
        try:   # one read 8 s after the release, then once a minute while it is awaited; at other times whatever the wire refresh has read
            hit = self.wire(D, now, ask=age is not None and age >= 8 and (n is None or n > 62))
        except Exception as e:
            self.log(f"[release lane] wire: {type(e).__name__}")
        try:   # the second wire: from a minute after a release while it is awaited, and four times an hour for anything both the first wire and the agency missed
            if self.turn("alt", age if age is not None and age >= 60 else 9e9, [(1800, 45), (10800, 150), (9e9, 900)]):
                hit = self.alt(D, now) or hit
        except Exception as e:
            self.log(f"[release lane] second wire: {type(e).__name__}")
        if hit:   # the first print goes out before anything slower is asked
            self.land(self.view(D), "wire")
        if due:
            got = self.official(D, due, now)
            rest = {k for _, k in due} - set(got) - set(CENSUS_KEYS) - set(BLS) - {"us_indpro", "us_claims", "us_cclaims", "us_adp", "us_phil"}
            ok = False
            try:
                ok = bool(got) and self.land_official(D, got, due, now)
            except Exception as e:
                self.log(f"[release lane] official: {type(e).__name__} {str(e)[:120]}")
            if rest and self.turn("rest", age, [(180, 8), (900, 25), (9e9, 90)]):   # BEA, Statistics Canada, BoC, ISM, Ivey, Michigan: the block's own readers
                try:
                    ok = self.land_official(D, {k: None for k in rest}, due, now) or ok
                except Exception as e:
                    self.log(f"[release lane] {sorted(rest)}: {type(e).__name__} {str(e)[:120]}")
            if ok:
                self.land(self.view(D), "official")
        for name, (busy, fn) in self.blocks.items():   # CFTC, export sales, WASDE: the desk's own readers, asked every few seconds instead of once a loop
            a = busy()
            if a is not None and self.turn("block " + name, a, [(180, 10), (900, 25), (9e9, 60)]):
                try:
                    fn()
                except Exception as e:
                    self.log(f"[release lane] {name}: {type(e).__name__} {str(e)[:120]}")
                due = due or [1]
                age = a if age is None else min(age, a)
        if due:
            return 2 if age < 180 else 6 if age < 900 else 20
        return max(1.0, min(25.0, n - 1)) if n is not None else 25.0

    def run(self):
        while not self.stop.is_set():
            try:
                w = self.once()
            except Exception as e:
                self.log(f"[release lane] {type(e).__name__} {str(e)[:160]}")
                w = 15
            self.stop.wait(w)


def newer(a, b):
    """the better of two copies of one macro item: later period first; for the same period official beats the wire, then the later sighting"""
    if a["obs_date"] != b["obs_date"]:
        return a if a["obs_date"] > b["obs_date"] else b
    if bool(a.get("wire")) != bool(b.get("wire")):
        return b if a.get("wire") else a
    return a


def adopt(D, live):
    """a slower job starts from what the fast lane already published, so it can never put an older number back"""
    L = (((live or {}).get("rel") or {}).get("macro") or {}).get("set", {}).get("macro") or []
    by, n = {m["key"]: m for m in L}, 0
    for i, m in enumerate(D.get("macro") or []):
        o = by.get(m["key"])
        if o and not o.get("wire") and o["obs_date"] > m["obs_date"]:
            D["macro"][i] = o
            n += 1
    return n
