"""The desk's calendar beyond the monthly numbers (owner, Dec 24 2026): who speaks and when, every crop and trade report, the
Canadian releases the macro board does not chart, and the day export sales really comes out.

Sources, each read every two hours and kept when a read fails:
  fed      federalreserve.gov/json/calendar.json: speeches and testimony of the Board (time, place, topic), Beige Book, loan officer
           survey, consumer credit, financial accounts
  boc      bankofcanada.ca upcoming events feed: speeches of the Governor and deputies, Business Outlook Survey, loan officer survey
  nass     nass.usda.gov release calendar (all of this year and next): crop production, stocks, acreage, crush, livestock
  statcan  the published 2027 dates (statcan.gc.ca release-diffusion/2027-eng.pdf, read Dec 24 2026) and the two-week list of The Daily
  exports  USDA's rule for its weekly export sales, corrected by the day the report really landed (Dec 24 2026 came out on Dec 23); its
           holiday notices sit behind a government sign-in, so a holiday week says "to be confirmed"
Speeches of the regional Fed presidents and of other central banks come with the weekly public calendar (ud_fx.calendar -> evcal.intl).
A time nobody has announced stays empty. Times are ET.
"""
import html as HTML
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import india_cal as IC
import rel_cal as RC
import ud_common as UDC
from ud_common import get, iso

TOR = ZoneInfo("America/Toronto")
MONTHS = {m: i + 1 for i, m in enumerate("January February March April May June July August September October November December".split())}
BACK, AHEAD = 8, 120
FED_URL, BOC_URL = "https://www.federalreserve.gov/json/calendar.json", "https://www.bankofcanada.ca/content_type/upcoming-events/feed/"
NASS_URL, SC_URL = "https://www.nass.usda.gov/data-and-statistics/calendar/release-calendar.ics", "https://www150.statcan.gc.ca/n1/dai-quo/cal2-eng.htm"
SC_PDF = "https://www150.statcan.gc.ca/n1/release-diffusion/2027-eng.pdf"


def _txt(s):
    s = HTML.unescape(HTML.unescape(str(s or "")))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


def _hm(s):
    m = re.match(r"\s*(\d{1,2}):(\d\d)\s*([ap])\.?m", str(s or ""), re.I)
    return "%02d:%s" % (int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0), m[2]) if m else None


def _person(s):
    """'Vice Chair for Supervision Michelle W. Bowman' -> (role, name)"""
    m = re.match(r"((?:Vice )?Chair(?:man|woman)?(?: for Supervision)?|Governor|President(?: and CEO)?)\s+(.+)", s.strip())
    return (m[1], re.sub(r"\s+[A-Z]\.\s+", " ", m[2]).strip()) if m else ("", s.strip())


# ------------------------------------------------------------------ Federal Reserve Board
FED_STAT = [(r"Beige Book", "Beige Book: the 12 Fed districts on the economy", "M"), (r"Senior Loan Officer", "Senior Loan Officer survey: US bank lending standards", "M"),
            (r"^G\.19", "US consumer credit (G.19)", "L"), (r"^Z\.1", "US financial accounts: household wealth and debt (Z.1)", "M"), (r"^H\.4\.1", "Fed balance sheet (H.4.1)", "L")]


def fed(J, lo, hi):
    out = []
    for e in J.get("events") or []:
        try:
            y, m = (int(x) for x in str(e.get("month", "")).split("-"))
            days = [int(x) for x in re.findall(r"\d+", str(e.get("days", "")))]
        except ValueError:
            continue
        title, kind, h = _txt(e.get("title")), e.get("type") or "", _hm(e.get("time"))
        base = None
        if kind in ("Speeches", "Testimony"):
            what, _, who = title.partition(" - ")
            role, name = _person(who or what)
            topic, at = _txt(e.get("description")), re.sub(r"^At (the )?|^Before (the )?", "", _txt(e.get("location")))
            base = {"cc": "us", "k": "speech", "i": "H" if kind == "Testimony" or re.match(r"Chair", role) else "M", "org": "Federal Reserve", "who": name, "role": ("Fed " + role) if role else "Federal Reserve",
                    "l": ("Testimony" if kind == "Testimony" else what or "Speech"), "topic": topic, "at": at, "u": e.get("live") if str(e.get("live", "")).startswith("https://") else "https://www.federalreserve.gov/newsevents/calendar.htm"}
        else:
            for rx, lab, imp in FED_STAT:
                if re.search(rx, title):
                    base = {"cc": "us", "k": "cbpub", "i": imp, "org": "Federal Reserve", "l": lab, "u": "https://www.federalreserve.gov/newsevents/calendar.htm"}
                    break
        if not base:
            continue
        for d in days:
            try:
                iso_ = date(y, m, d).isoformat()
            except ValueError:
                continue
            if lo <= iso_ <= hi:
                out.append({"d": iso_, "h": h, **base})
    return out


# ------------------------------------------------------------------ Bank of Canada
def boc(xml, lo, hi):
    out = []
    for it in re.findall(r"(?s)<item[ >].*?</item>", xml):
        g = lambda t: _txt((re.search(rf"(?s)<{t}>(.*?)</{t}>", it) or [None, ""])[1])
        d, title, desc = g("cb:occurrenceDate"), g("title"), g("description")
        if not (lo <= d <= hi) or re.search(r"holiday", desc, re.I) or re.search(r"Interest Rate Announcement|Summary of Deliberations", title, re.I):
            continue   # decisions and deliberations are already in the central-bank calendar
        m = re.match(r"(\d{1,2}):(\d\d) \(ET\)\s*(.*)", desc)
        h, rest = ("%02d:%s" % (int(m[1]), m[2]), m[3]) if m else (None, desc)
        u = g("link") if g("link").startswith("https://www.bankofcanada.ca/") else "https://www.bankofcanada.ca/press/upcoming-events/"
        s = re.match(r"(Speech|Remarks|Panel|Lecture|Fireside chat|Opening statement|Appearance|Testimony|Press conference|Media availability)[^:]*:\s*(.+)", title, re.I)
        if s:
            name, _, role = s[2].partition(",")
            top = re.search(r"^\s*(?:Senior Deputy|Deputy)", role) is None and re.search(r"Governor", role)
            out.append({"d": d, "h": h, "cc": "ca", "k": "speech", "i": "H" if top or re.match(r"Senior|Opening|Testimony|Appearance", role + s[1], re.I) else "M", "org": "Bank of Canada", "who": name.strip(),
                        "role": "Bank of Canada " + (role.strip() or "official"), "l": s[1], "topic": "", "at": rest, "u": u})
        else:
            lab = re.sub(r"^(Release|Publication):\s*", "", title)
            imp = "H" if re.search(r"Business Outlook|Monetary Policy Report", lab) else "M" if re.search(r"Financial (Stability|System)|Loan Officer|Expectations", lab) else "L"
            out.append({"d": d, "h": h, "cc": "ca", "k": "cbpub", "i": imp, "org": "Bank of Canada", "l": "Bank of Canada: " + lab, "u": u})
    return out


# ------------------------------------------------------------------ USDA NASS
NASS = [(r"^Crop Production Annual", "Crop Production, annual summary", "H"), (r"^Crop Production$", "Crop Production", "H"), (r"^Grain Stocks", "Grain Stocks (quarterly)", "H"), (r"^Prospective Plantings", "Prospective Plantings", "H"),
        (r"^Acreage", "Acreage", "H"), (r"^Small Grains", "Small Grains annual summary", "H"), (r"^Winter Wheat", "Winter Wheat and Canola Seedings", "H"), (r"^Crop Progress", "Crop Progress", "M"),
        (r"^Fats (and|&) Oils", "Fats and Oils: monthly soybean crush and oil stocks", "M"), (r"^Grain Crushings", "Grain Crushings: corn used for ethanol", "M"), (r"^Cattle on Feed", "Cattle on Feed", "M"),
        (r"^Hogs and Pigs", "Quarterly Hogs and Pigs", "M"), (r"^Cattle$", "Cattle inventory", "M"), (r"^Cold Storage$", "Cold Storage", "L"), (r"^Agricultural Prices$", "Agricultural Prices", "L"), (r"^Land Values", "Land Values", "L")]


def nass(ics, lo, hi):
    out = []
    for ev in re.findall(r"(?s)BEGIN:VEVENT(.*?)END:VEVENT", re.sub(r"\r?\n[ \t]", "", ics)):
        s, t = re.search(r"SUMMARY[^:]*:(.*)", ev), re.search(r"DTSTART([^:]*):(\d{8})(?:T(\d{4})\d\d(Z?))?", ev)
        if not s or not t:
            continue
        name = _txt(s[1].replace("\\,", ","))
        hit = next(((lab, imp) for rx, lab, imp in NASS if re.search(rx, name)), None)
        if not hit:
            continue
        d, h = datetime.strptime(t[2], "%Y%m%d"), None
        if t[3]:
            x = datetime.strptime(t[2] + t[3], "%Y%m%d%H%M")
            x = x.replace(tzinfo=timezone.utc).astimezone(TOR) if t[4] else x
            d, h = x, x.strftime("%H:%M")
        iso_ = d.strftime("%Y-%m-%d")
        if lo <= iso_ <= hi and not (hit[0] == "Crop Production" and iso_ in UDC.WASDE_DATES):   # the WASDE row already says so
            out.append({"d": iso_, "h": h, "cc": "us", "k": "usda", "i": hit[1], "org": "USDA NASS", "l": "USDA " + hit[0], "u": "https://www.nass.usda.gov/Publications/Calendar/"})
    return out


# ------------------------------------------------------------------ Statistics Canada
_y = lambda s: ["2027-" + x for x in s.split()]
SC = [("Labour productivity and unit labour cost", "M", _y("03-04 06-07 09-07 12-08")), ("Balance of international payments", "M", _y("02-26 05-27 08-30 11-29")),
      ("National balance sheet: household debt to income", "M", _y("03-12 06-10 09-13 12-14")), ("International transactions in securities", "L", _y("01-18 02-17 03-16 04-16 05-17 06-17 07-16 08-17 09-16 10-18 11-17 12-17")),
      ("Investment in building construction", "L", _y("01-22 02-18 03-18 04-20 05-25 06-22 07-19 08-19 09-21 10-21 11-19 12-20")), ("Farm income", "M", _y("05-26 11-29")),
      ("Quarterly financial statistics for enterprises", "L", _y("02-25 05-25 08-24 11-24"))]
SC_CROP = [("Stocks of principal field crops", _y("02-05 05-07 09-09")), ("Principal field crop areas (seeding intentions)", _y("03-04")), ("Principal field crop areas (seeded)", _y("06-29")),
           ("Model-based principal field crop estimates", _y("09-17")), ("Production of principal field crops", _y("12-06"))]
# from the two-week list of The Daily: what a grain and Canada desk reads; the macro board's own releases are left out
SC_WANT = [(r"^Oilseed crushing|^Crushing statistics|grain deliveries", "ca", "M"), (r"^(Stocks|Production) of principal field crops|field crop", "ca", "H"), (r"^Wholesale trade: (Early|Advance)", "macro", "L"),
           (r"^Monthly Survey of Manufacturing: (Early|Advance)", "macro", "L"), (r"^Labour productivity", "macro", "M"), (r"^Refined petroleum products|^Energy statistics|^Natural gas supply", "energy", "L"),
           (r"^Railway carloadings", "ca", "L"), (r"^Farm (income|product price)|^Livestock|^Hogs|^Cattle", "ca", "M"), (r"^National balance sheet", "macro", "M"), (r"^Canada's balance of international", "macro", "M"),
           (r"^Food services", "macro", "L"), (r"^Employment Insurance, ", "macro", "L"), (r"^Canada's population|^Population estimates", "macro", "M")]


def statcan_fixed(lo, hi):
    row = lambda d, l, i, k: {"d": d, "h": "08:30", "cc": "ca", "k": k, "i": i, "org": "Statistics Canada", "l": l, "u": "https://www150.statcan.gc.ca/n1/dai-quo/cal2-eng.htm"}
    return [row(d, l, i, "macro") for l, i, L in SC for d in L if lo <= d <= hi] + [row(d, l, "H", "ca") for l, L in SC_CROP for d in L if lo <= d <= hi]


def statcan_daily(page, lo, hi):
    """'December 24 Energy statistics, October 2026 (Cameron Ford, 343-291-6599 ) Wholesale trade: Advance indicator, …'"""
    t = _txt(page)
    a = re.search(r"Upcoming releases ([A-Z][a-z]+) \d{1,2}(?:, (\d{4}))? to (?:[A-Z][a-z]+ )?\d{1,2}, (\d{4})", t)
    end = t.find("Produced by Statistics Canada")
    if not a or end < 0:
        raise ValueError("The Daily's list has a new layout")
    y, m0, out = int(a[2] or a[3]), MONTHS[a[1]], []
    for m in re.finditer(r"(?:^|[ .)])(%s) (\d{1,2}) (?=[A-Z(])(.*?)(?=[ )](?:%s) \d{1,2} [A-Z(]|$)" % ("|".join(MONTHS), "|".join(MONTHS)), t[a.end():end]):
        d = date(y + (1 if MONTHS[m[1]] < m0 else 0), MONTHS[m[1]], int(m[2])).isoformat()
        if not lo <= d <= hi:
            continue
        for item in re.split(r"\([^()]*\d{3}-\d{3}-\d{4}[^()]*\)", m[3]):
            item = re.sub(r"^\W*(\(lockup\)\s*)?", "", item).strip(" .")
            hit = next(((k, i) for rx, k, i in SC_WANT if re.search(rx, item)), None)
            if hit and len(item) < 140:
                out.append({"d": d, "h": "08:30", "cc": "ca", "k": hit[0], "i": hit[1], "org": "Statistics Canada", "l": item, "u": SC_URL})
    return out


# ------------------------------------------------------------------ USDA export sales: the day it comes out
def _bday(d, step=1):
    while d.weekday() > 4 or d in RC.federal(d.year) or d in RC.federal(d.year + 1):
        d += timedelta(days=step)
    return d


def esr_rule(thu):
    """USDA's own rule: Thursday 8:30; Friday when the Friday or Monday before it was a national holiday; never on a holiday."""
    H = RC.federal(thu.year) | RC.federal(thu.year + 1) | RC.federal(thu.year - 1)
    d = thu + timedelta(days=1) if (thu - timedelta(days=6)) in H or (thu - timedelta(days=3)) in H else thu
    return _bday(d)


ESR_KNOWN = {"2026-12-17": "2026-12-23"}   # week ending -> the day USDA published it, where the rule is wrong (federal offices closed Dec 24 2026)


def exports_days(now, notice, weeks=17):
    """[{we, d, src}] for the weeks around now: the day it landed wins ('seen'), else the rule ('rule' = regular Thursday, 'holiday' = a holiday
    in that week or the one before: the day may move and is not confirmed)"""
    t, out = now.astimezone(TOR).date(), []
    thu = t - timedelta(days=(t.weekday() - 3) % 7 + 14)
    for i in range(weeks + 3):
        r = thu + timedelta(days=7 * i)
        we = (r - timedelta(days=7)).isoformat()
        d = notice.get(we) or esr_rule(r).isoformat()
        H = RC.federal(r.year) | RC.federal(r.year + 1)
        out.append({"we": we, "d": d, "src": "seen" if we in notice else "holiday" if d != r.isoformat() or r + timedelta(days=1) in H else "rule"})
    return out


# ------------------------------------------------------------------ the block
def evcal(D, N):
    meta, C = D["meta"], D.setdefault("evcal", {})
    last = C.get("checked")
    if last and UDC.NOW - datetime.fromisoformat(last) < timedelta(hours=2):
        print("  checked <2h ago - skipping")
        return False
    today = UDC.NOW.astimezone(TOR).date()
    lo, hi = (today - timedelta(days=BACK)).isoformat(), (today + timedelta(days=AHEAD)).isoformat()
    old, src, ev = C.get("ev") or [], C.setdefault("src", {}), []
    for sid, name, url, read in (("fed", "Federal Reserve Board calendar", FED_URL, lambda: fed(__import__("json").loads(get(FED_URL).content.decode("utf-8-sig")), lo, hi)),
                                 ("boc", "Bank of Canada upcoming events", BOC_URL, lambda: boc(get(BOC_URL).text, lo, hi)),
                                 ("nass", "USDA NASS release calendar", NASS_URL, lambda: nass(get(NASS_URL).text, lo, hi)),
                                 ("statcan", "Statistics Canada, The Daily", SC_URL, lambda: statcan_daily(get(SC_URL).text, lo, hi))):
        try:
            rows = read()
            if not rows and sid in ("nass", "fed"):
                raise ValueError("empty")
            src[sid] = {"name": name, "url": url, "at": iso(UDC.NOW), "n": len(rows)}
        except Exception as e:
            rows = [{k: v for k, v in x.items() if k != "s"} for x in old if x.get("s") == sid and lo <= x["d"] <= hi]
            src.setdefault(sid, {"name": name, "url": url})["err"] = type(e).__name__
            print(f"  {name}: not read ({type(e).__name__}); {len(rows)} stored rows kept")
        ev += [{**x, "s": sid} for x in rows]
    seen = {(x["d"], re.split(r"[,:(]", x["l"])[0].lower()) for x in ev if x["s"] == "statcan"}
    ev += [{**x, "s": "scfixed"} for x in statcan_fixed(lo, hi) if (x["d"], re.split(r"[,:(]", x["l"])[0].lower()) not in seen]
    ev += [{"d": d, "h": None, "cc": "in", "k": "macro", "i": "H" if re.search(r"CPI|GDP|RBI", w) else "M", "org": "MOSPI / RBI", "l": re.sub(r"^India ", "", w), "u": "https://www.mospi.gov.in/" if "MOSPI" in w else "https://www.rbi.org.in/", "s": "india"}
           for d, w in IC.EVENTS if lo <= d <= hi]   # the ministry gives dates only
    seen_ = {k: v for k, v in (C.get("esr_seen") or {}).items() if k >= (today - timedelta(days=60)).isoformat()}
    seen_.update({k: v for k, v in ESR_KNOWN.items() if k >= (today - timedelta(days=60)).isoformat()})
    L = meta.get("exports_landed") or {}   # the week and the moment it first reached the desk (ud_grains.exports)
    came = (datetime.fromisoformat(L["at"]) - timedelta(hours=8, minutes=25)).date().isoformat() if L.get("at") else ""   # it is published at 8:30 am: a landing before that belongs to the day before
    if L.get("we") and L["we"] not in seen_ and L["we"] < came <= today.isoformat():
        seen_[L["we"]] = came
    C["esr_seen"], C["exports"] = seen_, exports_days(UDC.NOW, seen_)
    ev = list({(x["d"], x["h"], x["cc"], x["l"], x.get("who")): x for x in reversed(ev)}.values())   # a report listed twice is one row
    C["ev"] = sorted(({k: v for k, v in x.items() if v not in ("", None) or k == "h"} for x in ev), key=lambda x: (x["d"], x["h"] or "99", x["l"]))
    C["checked"] = iso(UDC.NOW)
    meta.setdefault("asof", {})["evcal"] = iso(UDC.NOW)
    print(f"  calendar: {len(C['ev'])} dated events, {sum(1 for x in C['ev'] if x['k'] == 'speech')} speeches; export sales next {next((x['d'] for x in C['exports'] if x['d'] >= today.isoformat()), None)}")
    return True
