"""Government desk: budgets, laws, orders and dated decisions of Canada and the United States -> gov.json on the `gov` branch.

Owner, Dec 25 2026: "There was a fiscal number announced on Thursday which was not covered ... any bill passed, any release by Canada and
USA must be traced." What was wrong until then: the Fiscal Monitor has no published date, so it had no alert and arrived three hours late; the list of
bills in Congress covered one day of edits and missed the Farm Bill; presidential orders and Finance Canada's news were not read at all.

Every source is official and needs no key except Congress.gov (sent as a header, never printed):
  Canada         Finance Canada's Fiscal Monitor and news, LEGISinfo
  United States  Treasury Fiscal Data, Congress.gov, White House signings and orders, Federal Register, budget office (CBO) list, Treasury refunding page
Dated decisions no official list carries yet (a tariff announced for a date) are in data/gov_watch.json with their source; the job looks for the
signed order itself. Around a release this job stays on and asks every 25 seconds. Ranking and wording are on the page (gov-read.js)."""
import datetime as dt
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live
import fiscal as F  # noqa: E402
import legislation as L  # noqa: E402
import mkt_hours as MH  # noqa: E402
from desknet import redact  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOR, UTC = ZoneInfo("America/Toronto"), dt.timezone.utc
BRANCH = "gov"
UA = F.UA
WH = "https://www.whitehouse.gov/news/feed/"
WHA = "https://www.whitehouse.gov/presidential-actions/feed/"
FR = "https://www.federalregister.gov/api/v1/documents.json"
RUNG = set(re.findall(r"[a-z]+", os.environ.get("GOV_NOW", "")))   # sources with something new (worker/watch.js rings, scheduler.yml passes it on)
FIN = "https://api.io.canada.ca/io-server/gc/news/en/v2"
CBO = "https://www.cbo.gov/publications/all/rss.xml"
REFUND = "https://home.treasury.gov/policy-issues/financing-the-government/quarterly-refunding/most-recent-quarterly-refunding-documents"

# ------------------------------------------------------------------ what a title is about
_TAR = r"\btariffs?\b|(?<!active )(?<!of )\bdut(?:y|ies)\b|surtax|countermeasure|adjusting imports|from importation|trade remed|section (?:232|301|338)|anti-?dumping|remission"
CEREMONY = re.compile(r"memorial|commemorat|medal\b|post office|postal service|convey(?:ance)?\b|land exchange|land transfer|reversion|heritage|cemetery|pardon|renam|monument|"
                      r"\b(?:day|week|month),? 20\d\d|remembrance|thanksgiving|christmas|presidential message", re.I)
RULES = [(k, re.compile(p, re.I)) for k, p in (
    ("cusma", r"\bcusma\b|\busmca\b|united states-mexico-canada|united mexican states, and canada"),
    ("china", r"(?=.*\b(?:china|chinese|prc)\b)(?=.*(?:tariff|trade|dut(?:y|ies)|export control|soy|purchase))"),
    ("farm", r"farm bill|farm, food|\be-?15\b|ethanol|bio-?fuel|renewable fuel|biodiesel|crop insurance|\bgrains?\b|\bcorn\b|soybean|\bwheat\b|commodity credit corp"),
    ("catrade", r"(?=.*\bcanad)(?=.*(?:" + _TAR + r"))(?=.*(?:united states|u\.s\.|\bamerican?\b|products of canada|canadian products|discriminat))"),
    ("fund", r"continuing appropriations|continuing resolution|agriculture[^.]{0,80}appropriations|consolidated appropriations|lapse in appropriations|government shutdown"),
    ("fiscal", r"debt (?:limit|ceiling)|borrowing authority|budget reconciliation|concurrent resolution on the budget"),
    ("spend", r"\bbudget 20\d\d|budget implementation|appropriation act|economic (?:statement|update)|supplementary estimates"),
    ("logistics", r"\brail(?:way|ways|road|roads)?\b(?!.{0,20}retirement)|\bseaway\b|longshore|\bports?\b(?! of entry)|work stoppage|\bfreight\b|jones act|shipping act|water resources development|inland waterway|locks and dams"),
    ("fert", r"fertili[sz]er|potash|\burea\b|ammonia|phosphate|glyphosate|pesticide"),
    ("energy", r"\bcrude\b|petroleum|pipeline|oil sands|natural gas|\blng\b"),
    ("rates", r"federal reserve act|bank of canada act|federal reserve reform"),
    ("tariff", _TAR),
    ("ag", r"\bfarmers?\b|agricultur(?:al|e)\b(?<!secretary of agriculture)|soil health|\bcrops?\b|livestock"))]


def topic(title, more=""):
    """the first rule that fits; ceremonies and land swaps are never about a market"""
    if CEREMONY.search(title or ""):
        return "other"
    t = re.sub(r"\s+", " ", f"{title or ''} {more or ''}")
    return next((k for k, rx in RULES if rx.search(t)), "other")


def code(s):
    """'H.R. 11270' -> HR11270, 'C-31' -> C31"""
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def plain(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<!\[CDATA\[|\]\]>", "", s or "")))).strip()


def title_case(s):
    """the White House prints orders in capitals"""
    if s.upper() != s:
        return s
    small = {"of", "the", "and", "to", "for", "in", "into", "from", "on", "with", "by", "a", "an"}
    w = [x if re.search(r"\.", x) else x.lower() if x.lower() in small and i else x.capitalize() for i, x in enumerate(s.split())]
    return " ".join(w)


def key(t):
    return " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))[:90]


def rss(text):
    out = []
    for x in re.findall(r"(?s)<item>(.*?)</item>", text):
        g = lambda k: (re.search(rf"(?s)<{k}[^>]*>(.*?)</{k}>", x) or [0, ""])[1]
        try:
            at = dt.datetime.strptime(g("pubDate").strip().replace("GMT", "+0000"), "%a, %d %b %Y %H:%M:%S %z").astimezone(UTC)
        except ValueError:
            continue
        out.append({"t": plain(g("title")), "u": plain(g("link")), "at": at.isoformat(timespec="seconds"), "x": plain(g("description") + " " + g("content:encoded"))[:6000], "o": plain(g("source"))})
    return out


# ------------------------------------------------------------------ United States
_CODE = re.compile(r"\b(H\.\s?R\.|S\.|H\.\s?J\.\s?Res\.|S\.\s?J\.\s?Res\.)\s?(\d{1,5})")
_BP = {"HR": "house-bill", "S": "senate-bill", "HJRES": "house-joint-resolution", "SJRES": "senate-joint-resolution"}


def signed(posts, known=None):
    """{'HR11270': (date, title, url)} from 'Congressional Bill H.R. 11270 Signed into Law'. known: signings read before, or recorded with their
    source in gov_watch.json; a source that does not answer never turns a law back into a bill."""
    out = {k: tuple(v) for k, v in (known or {}).items()}
    for p in posts:
        if not re.search(r"Congressional Bills? .*Signed into Law", p["t"], re.I):
            continue
        d = dt.datetime.fromisoformat(p["at"]).astimezone(TOR).date().isoformat()
        for m in _CODE.finditer(p["t"] + " ; " + p["x"]):
            c = code(m[1] + m[2])
            name = re.match(r",? the [\u201c\"]([^\[\u201d\"]+?),?[\u201d\"]", (p["t"] + " ; " + p["x"])[m.end():])   # a name the feed cut short is not used
            if c not in out or (name and not out[c][1]):
                out[c] = (d, name[1] if name else (out.get(c) or (0, ""))[1], p["u"], f"{m[1]} {m[2]}")
    return out


def us_laws(moved, sig, names, today, days=21):
    """bills that passed, went to the president or became law"""
    out, had = [], set()
    for b in L.us_bills(moved, today, days):
        c = code(b["code"])
        a = b["action"].lower()
        law = re.search(r"public law no:? ?([\d-]+)", b["action"], re.I)
        if c in sig or law or b["law"]:
            continue
        st = 1 if re.search(r"presented to (?:the )?president|passed|agreed to in|cleared", a) else 0
        if not st and not re.search(r"cloture|veto|vote|reported|calendar", a):
            continue
        sx = "Waits for the president" if "presented to" in a or "cleared" in a else "Vetoed" if re.search(r"\bvetoed\b", a) else ("Passed the " + ("Senate" if "senate" in a else "House")) if st else "Out of committee"
        out.append({"id": "us-" + c.lower(), "cc": "us", "k": "bill", "code": b["code"], "t": b["title"], "tp": topic(b["title"]), "st": st, "sx": sx, "at": b["date"], "u": b["url"]})
        had.add(c)
    for b in moved:
        m = re.search(r"Became Public Law No:? ?([\d-]+)", ((b.get("latestAction") or {}).get("text") or ""))
        if m:
            c = code(f"{b.get('type')}{b.get('number')}")
            d = (sig.get(c) or (b["latestAction"]["actionDate"],))[0]
            if (today - dt.date.fromisoformat(d)).days <= 45 and c not in had:
                had.add(c)
                out.append(law_row(c, b.get("title") or "", d, f"https://www.congress.gov/bill/{L.ordinal(int(b['congress']))}-congress/{L.BILL_PATH.get(b.get('type'), 'house-bill')}/{b['number']}", m[1], us_code(c)))
    for c, (d, name, u, lab) in sig.items():
        if c not in had and (today - dt.date.fromisoformat(d)).days <= 45:
            out.append(law_row(c, name or lab, d, u, None, lab))
    for x in out:
        x.update({k: v for k, v in (names.get(code(x["code"])) or {}).items() if not k.startswith("signed")})
        x["name"] = code(x["code"]) in names
    return out


def us_code(c):
    m = re.match(r"([A-Z]+)(\d+)", c)
    return {"HR": "H.R.", "S": "S.", "HJRES": "H.J.Res.", "SJRES": "S.J.Res."}.get(m[1], m[1]) + " " + m[2]


def law_row(c, title, d, u, no, lab):
    return {"id": "us-" + c.lower(), "cc": "us", "k": "law", "code": lab, "t": title, "tp": topic(title), "st": 3, "sx": "Law" + (f", number {no}" if no else ""), "at": d, "law": d, "u": u}


def orders(posts, docs, today, days=60):
    """signed orders and proclamations: the White House has them first, the Federal Register is the official text a few days later"""
    out = {}
    for p in posts:
        if "/presidential-actions/" not in p["u"]:
            continue
        d = dt.datetime.fromisoformat(p["at"]).astimezone(TOR).date()
        if (today - d).days <= days:
            t = title_case(p["t"])
            out[key(t)] = {"id": "us-o-" + key(t).replace(" ", "-")[:48], "cc": "us", "k": "order", "t": t, "tp": topic(t), "st": 3, "sx": "Signed", "at": p["at"], "u": p["u"]}
    for x in docs:
        d = x.get("signing_date") or x.get("publication_date")
        if not d or (today - dt.date.fromisoformat(d)).days > days:
            continue
        t, had = title_case(x["title"]), out.get(key(x["title"]))
        out[key(t)] = {"id": (had or {}).get("id") or "us-o-" + key(t).replace(" ", "-")[:48], "cc": "us", "k": "order", "t": t, "tp": topic(t), "st": 3, "sx": "Signed", "at": (had or {}).get("at") or d, "u": x["html_url"], "fr": x.get("publication_date")}
    return sorted(out.values(), key=lambda x: x["at"], reverse=True)


_LONG = r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (20\d\d)"


def day_in(s):
    m = re.search(_LONG, s or "")
    return f"{m[3]}-{F.MONTHS.index(m[1]) + 1:02d}-{int(m[2]):02d}" if m else None


def notices(docs, today):
    """the trade office's notices with a date still ahead, on the desk's topics only"""
    out = []
    for x in docs:
        tp, d = topic(x["title"]), day_in(x.get("dates"))
        if tp in ("cusma", "catrade", "farm", "china") and d and d >= today.isoformat():
            out.append({"id": "us-n-" + key(x["title"]).replace(" ", "-")[:48], "cc": "us", "k": "notice", "t": x["title"], "tp": tp, "st": 0, "sx": "Open for comment", "at": x["publication_date"], "d": d, "u": x["html_url"]})
    return out


# ------------------------------------------------------------------ Canada
def ca_laws(rows, names, now, days=45):
    """government bills before Parliament that touch a desk topic, and every bill that passed or became law lately"""
    out = []
    ok = lambda v: v[:10] if v and not v.startswith("0001") else None
    for b in rows:
        g = lambda k: ok(b.get(k))
        title, long_ = b.get("ShortTitle") or b.get("LongTitle") or "", b.get("LongTitle") or ""
        ass, h3, s3 = g("ReceivedRoyalAssentDateTime"), g("PassedHouseThirdReadingDateTime"), g("PassedSenateThirdReadingDateTime")
        last = max([d for d in (ass, h3, s3, g("PassedHouseSecondReadingDateTime"), g("PassedSenateSecondReadingDateTime"), g("PassedHouseFirstReadingDateTime"), g("PassedSenateFirstReadingDateTime"),
                                g("LatestCompletedBillStageDateTime")) if d], default=None)
        if not last:
            continue
        age, tp = (now.date() - dt.date.fromisoformat(last)).days, topic(title, long_ if len(long_) < 260 else "")
        gov = "government bill" in (b.get("BillDocumentTypeName") or "").lower()
        if not ((ass and age <= days) or (not ass and age <= 21 and (h3 or s3)) or (not ass and gov and tp not in ("other", "tariff") and age <= 240)):
            continue
        c = b.get("NumberCode") or ""
        st, sx = (3, "Law") if ass else (1, "Passed both houses, waits for royal assent") if h3 and s3 else (1, "Passed the House, now in the Senate") if h3 else (1, "Passed the Senate, now in the House") if s3 else (0, "Tabled, " + ("second reading done" if g("PassedHouseSecondReadingDateTime") or g("PassedSenateSecondReadingDateTime") else "first reading"))
        x = {"id": "ca-" + code(c).lower(), "cc": "ca", "k": "law" if ass else "bill", "code": c, "t": title, "tp": tp, "st": st, "sx": sx, "at": last, "gov": gov,
             "u": f"https://www.parl.ca/legisinfo/en/bill/{b.get('ParliamentNumber')}-{b.get('SessionNumber')}/{c.lower()}"}
        if ass:
            x["law"] = ass
        x.update(names.get(code(c)) or {})
        x["name"] = code(c) in names
        out.append(x)
    return sorted(out, key=lambda x: x["at"], reverse=True)


def finance(entries, today, days=30):
    """Finance Canada's announcements on tariffs, borrowing and the budget"""
    out = []
    for e in entries:
        t, d = plain(e["title"]), e["publishedDate"]
        tp = topic(t, "united states" if re.search(r"countermeasure", t, re.I) else "")
        if tp == "other" or (today - dt.date.fromisoformat(d[:10])).days > days or re.search(r"\bconsult|highlights?\b|legislation passes|legislation to implement|implement Budget", t, re.I):
            continue
        out.append({"id": "ca-f-" + key(t).replace(" ", "-")[:48], "cc": "ca", "k": "order", "t": t, "tp": tp, "st": 0, "sx": "Announced", "at": d, "u": e["link"]})
    return out


def budget_day(entries):
    """(last budget or spring update, next one if Finance Canada has named the day)"""
    last = nxt = None
    for e in sorted(entries, key=lambda e: e["publishedDate"]):
        t = plain(e["title"]).replace("\u200e", "").replace("\u202f", " ")
        if re.search(r"\b(?:releases|tables|presents)\b.*(?:budget 20\d\d|economic (?:update|statement))", t, re.I):
            last, nxt = e["publishedDate"], None
        m = re.search(r"\bto (?:release|table|present)\b.*(?:budget|economic (?:update|statement)).*\bon\b\s*(" + "|".join(F.MONTHS) + r") ?(\d{1,2})", t, re.I)
        if m:
            y, mo = int(e["publishedDate"][:4]), F.MONTHS.index(m[1].capitalize()) + 1
            nxt = f"{y + (1 if mo < int(e['publishedDate'][5:7]) else 0)}-{mo:02d}-{int(m[2]):02d}"
    return last, nxt


# ------------------------------------------------------------------ dates
def bday(d):
    """a US federal business day"""
    return MH.federal(d)


def shut(d):
    """weekend or a holiday in either country, Good Friday included"""
    h = MH.table().get(d.isoformat()) or {}
    return d.weekday() > 4 or "X" in (h.get("bond"), h.get("us")) or d.strftime("%m-%d") in ("12-25", "12-28", "01-01")


def nth_bday(y, m, n):
    d, k = dt.date(y, m, 1), 0
    while True:
        k += bday(d)
        if k == n:
            return d
        d += dt.timedelta(days=1)


def fm_day(ym):
    """Finance Canada names no day. The last four issues came on the last Friday of the second month after, a day earlier on a holiday."""
    y, m = (int(x) for x in F.nxt(ym[:5] + "05" if ym[5:7] == "04" else ym, 3).split("-"))   # April and May are one report, in late July
    d = dt.date(y, m, 1) - dt.timedelta(days=1)
    while d.weekday() != 4:
        d -= dt.timedelta(days=1)
    while shut(d):
        d -= dt.timedelta(days=1)
    return d


def mts_at(ym):
    y, m = (int(x) for x in F.nxt(ym, 1).split("-"))
    return dt.datetime.combine(nth_bday(y, m, 8), dt.time(14, 0), TOR)


def first_wed(now):
    for k in range(0, 13):
        y, m = now.year + (now.month - 1 + k) // 12, (now.month - 1 + k) % 12 + 1
        if m in (2, 5, 8, 11):
            d = dt.date(y, m, 1)
            d += dt.timedelta(days=(2 - d.weekday()) % 7)
            if d >= now.date():
                return d


def window(rel, now):
    """is a release due about now? -> 'fm', 'mts' or None"""
    t = now.astimezone(TOR)
    fm, mts = rel.get("ca-fm"), rel.get("us-mts")
    if fm and t.weekday() < 5 and 9 <= t.hour < 18:
        d = fm_day(F.nxt(fm["month"]))
        if d - dt.timedelta(days=3) <= t.date() <= d + dt.timedelta(days=12):
            return "fm"
    if mts:
        a = mts_at(F.nxt(mts["month"]))
        if a - dt.timedelta(minutes=4) <= t <= a + dt.timedelta(hours=4):
            return "mts"
    return None


# ------------------------------------------------------------------ watch list
def watch(seed, orders_, news, now):
    out = []
    today = now.astimezone(TOR).date().isoformat()
    for w in seed["items"]:
        x = {k: v for k, v in w.items() if k not in ("order", "since", "news", "news_rx")}
        x["k"], x["checked"] = "watch", seed["checked"]
        x["at"] = w.get("ann") or seed["checked"]
        if w.get("order"):
            hit = next((o for o in orders_ if o["at"][:10] >= w["since"] and re.search(w["order"], o["t"], re.I)), None)
            if hit:
                x.update(st=3 if x["d"] <= today else 2, sx="Order signed", signed=hit["at"], at=hit["at"], src=[["The order", hit["u"]]] + x["src"])
            else:
                x["sx"] = "Announced, no order signed" if x["d"] >= today else "The date passed, no order found"
        elif w["st"] == 3 and w.get("ends"):
            x["sx"] = "In force, ends" if x["d"] >= today else "Ended, or extended: not confirmed yet"
        elif x["d"] < today:
            x["st"], x["sx"] = 1, "Closed"
        x["news"] = news.get(w["id"]) or []
        out.append(x)
    return out


# small sites re-date old stories, so only outlets that report these files themselves
PRESS = re.compile(r"^(?:the )?(?:reuters|associated press|ap news|ap$|bloomberg|cbc|ctv|global news|globe and mail|financial post|national post|toronto star|bnn|canadian press|citynews|la presse|wall street journal|wsj|financial times|"
                   r"cnbc|politico|hill$|axios|new york times|washington post|cbs|nbc|abc news|npr|pbs|fox business|roll call|marketwatch|barron|yahoo finance|economist|"
                   r"agweb|dtn|farm progress|successful farming|western producer|real ?agriculture|brownfield|agri-pulse|farmtario|manitoba co-operator|feedstuffs|farm futures)", re.I)


def headlines(seed, get, now, days=14):
    from urllib.parse import quote_plus
    out = {}
    for w in seed["items"]:
        L_ = [h for h in rss(get("https://news.google.com/rss/search?q=" + quote_plus(w["news"] + f" when:{days}d") + "&hl=en-CA&gl=CA&ceid=CA:en").text) if re.search(w["news_rx"], h["t"], re.I) and PRESS.search(h["o"])]
        L_.sort(key=lambda h: h["at"], reverse=True)
        out[w["id"]] = [[re.sub(r" - " + re.escape(h["o"]) + "$", "", h["t"]) if h["o"] else h["t"], h["o"], h["at"], h["u"]] for h in L_[:2]]
    return out


# ------------------------------------------------------------------ the releases themselves
def fm_release(o, at, seen):
    return {"id": "ca-fm", "cc": "ca", "month": o["month"], "at": at, "seen": seen, "u": F.fm_url(o["month"]), "o": o}


def mts_release(o, at, seen):
    return {"id": "us-mts", "cc": "us", "month": o["month"], "at": at, "seen": seen, "u": F.MTS_PAGE, "o": {"month": o["month"], "m": dict(list(o["m"].items())[-26:])}}


def reaction(bars, at, now):
    """USD/CAD at the release and an hour later, from the desk's own 5-minute path"""
    t0 = dt.datetime.fromisoformat(at)
    P = sorted((dt.datetime.fromisoformat(t), v) for t, v in bars or [])
    a = [p for p in P if t0 - dt.timedelta(minutes=12) <= p[0] <= t0]
    b = [p for p in P if t0 + dt.timedelta(minutes=55) <= p[0] <= t0 + dt.timedelta(minutes=70)]
    if not a or now < t0 + dt.timedelta(minutes=60) or not b:
        return None
    return [a[-1][1], b[0][1]]


def cover(rel, st, now, fin_last, fin_next):
    """every government release with its expected time, when it last came and when the desk had it"""
    t, today = now.astimezone(TOR), now.astimezone(TOR).date()
    ok = lambda k: st.get(k, {}).get("ok")
    iso = lambda d, h=11: dt.datetime.combine(d, dt.time(h, 0), TOR).isoformat()
    fm, mts = rel.get("ca-fm"), rel.get("us-mts")
    out = []
    if fm:
        d = fm_day(F.nxt(fm["month"]))
        out.append({"id": "ca-fm", "cc": "ca", "n": "Fiscal Monitor", "by": "Finance Canada", "next": iso(d), "est": True, "last": fm["at"], "seen": fm["seen"], "late": today > d + dt.timedelta(days=5), "u": fm["u"], "src": ["fm"]})
    if mts:
        a = mts_at(F.nxt(mts["month"]))
        out.append({"id": "us-mts", "cc": "us", "n": "Monthly Treasury Statement", "by": "US Treasury", "next": a.isoformat(), "last": mts["at"], "seen": mts["seen"], "late": now > a + dt.timedelta(minutes=15), "u": mts["u"], "src": ["mts"]})
    c = st.get("cbo", {})
    y, m = t.year, t.month
    d = nth_bday(y, m, 6)
    if d < today or (c.get("last") or "")[:7] == f"{y}-{m:02d}":
        y, m = (int(x) for x in F.nxt(f"{y}-{m:02d}").split("-"))
        d = nth_bday(y, m, 6)
    out.append({"id": "us-cbo", "cc": "us", "n": "Monthly budget review", "by": "US budget office (CBO)", "next": iso(d, 14), "est": True, "last": c.get("last"), "u": c.get("u"), "src": ["cbo"]})
    r = st.get("refund", {})
    out.append({"id": "us-refund", "cc": "us", "n": "Quarterly borrowing plan", "by": "US Treasury", "next": iso(first_wed(t), 8), "est": True, "last": r.get("last"), "u": REFUND, "src": ["refund"]})
    out.append({"id": "ca-budget", "cc": "ca", "n": "Federal budget and spring update", "by": "Finance Canada", "next": iso(dt.date.fromisoformat(fin_next), 16) if fin_next else None, "last": fin_last, "u": "https://www.canada.ca/en/department-finance/news.html", "src": ["finance"]})
    for i, cc, n, by, src, u in (("us-bills", "us", "Bills and laws in Congress", "Congress.gov and White House", ["congress", "wh"], "https://www.congress.gov/"),
                                 ("us-orders", "us", "Presidential orders and tariffs", "White House, then Federal Register", ["wh", "fr"], "https://www.federalregister.gov/presidential-documents"),
                                 ("us-ustr", "us", "Trade office notices", "Federal Register", ["ustr"], "https://www.federalregister.gov/agencies/trade-representative-office-of-united-states"),
                                 ("ca-bills", "ca", "Bills and laws in Parliament", "LEGISinfo", ["legisinfo"], "https://www.parl.ca/legisinfo/en/overview"),
                                 ("ca-news", "ca", "Tariff and finance announcements", "Finance Canada", ["finance"], "https://www.canada.ca/en/department-finance/news.html")):
        out.append({"id": i, "cc": cc, "n": n, "by": by, "always": True, "last": max([st.get(s, {}).get("last") or "" for s in src]) or None, "u": u, "src": src})
    for x in out:
        x["read"] = min([st.get(s, {}).get("at") or "" for s in x["src"]]) or None
        x["down"] = [s for s in x["src"] if not ok(s)]
    return out


# ------------------------------------------------------------------ run
class Run:
    def __init__(self, prev, now, get=None, congress=None):
        self.prev, self.now, self.st = prev or {}, now, {k: dict(v) for k, v in ((prev or {}).get("src") or {}).items()}
        self.get = get or (lambda u, **p: self._get(u, **p))
        self.congress = congress
        self.keep = dict((prev or {}).get("keep") or {})
        self.rel = dict((prev or {}).get("rel") or {})

    @staticmethod
    def _get(u, **p):
        r = requests.get(u, headers=UA, params=p or None, timeout=30)
        r.raise_for_status()
        return r

    def part(self, name, every, fn):
        """run one source if its turn has come, or at once when the every-minute checks on Cloudflare saw something new there; a failure keeps what was read before and is named on the page"""
        s, now = self.st.setdefault(name, {}), self.now
        if name not in RUNG and s.get("ok") and s.get("at") and (now - dt.datetime.fromisoformat(s["at"])).total_seconds() < every * 60 - 90:
            return False
        try:
            v = fn()
            self.keep[name], last = v if isinstance(v, tuple) else (v, None)
            s.update(ok=True, at=now.isoformat(timespec="seconds"), err=None)
            if last:
                s["last"] = last
            return True
        except Exception as e:   # noqa: BLE001 - one source never stops the others
            s.update(ok=False, err=redact(f"{type(e).__name__}: {e}")[:160], tried=now.isoformat(timespec="seconds"))
            print("[gov]", name, s["err"])
            return False

    # -- sources
    def wh(self):
        L_, errs = {}, []
        for u, p in [(WHA, {}), (WH, {})] + ([] if self.keep.get("wh") else [(WH, {"paged": 2}), (WH, {"paged": 3})]):
            for wait in (0, 4, 10):   # the site refuses a request now and then
                time.sleep(wait if self.slow else 0)
                try:
                    L_.update({x["u"]: x for x in rss(self.get(u, **p).text)})
                    break
                except Exception as e:   # noqa: BLE001
                    err = e
                    if getattr(getattr(e, "response", None), "status_code", 0) == 429:   # "too many requests": wait for the next turn
                        errs.append(err)
                        break
            else:
                errs.append(err)
        if len(errs) > 1 or (errs and not L_):
            raise errs[0]
        for p in self.keep.get("wh") or []:   # the feed forgets within days
            L_.setdefault(p["u"], p)
        cut = (self.now - dt.timedelta(days=60)).isoformat()
        P = sorted((p for p in L_.values() if p["at"] >= cut and ("/presidential-actions/" in p["u"] or re.search(r"Signed into Law", p["t"], re.I))), key=lambda p: p["at"], reverse=True)
        for p in P:
            p["x"] = p["x"][:1500] if re.search(r"Signed into Law", p["t"], re.I) else ""
        return P, P[0]["at"] if P else None

    def fr(self):
        f = "&".join("fields[]=" + x for x in ("title", "signing_date", "publication_date", "html_url"))
        R = self.get(f"{FR}?conditions[type][]=PRESDOCU&order=newest&per_page=60&{f}").json()["results"]
        return R, R[0]["publication_date"] if R else None

    def ustr(self):
        f = "&".join("fields[]=" + x for x in ("title", "publication_date", "dates", "html_url"))
        a = "conditions[agencies][]=trade-representative-office-of-united-states&order=newest"
        R = self.get(f"{FR}?{a}&per_page=40&{f}").json()["results"]
        have = {x["html_url"] for x in R}
        R += [x for x in self.get(f"{FR}?{a}&conditions[term]=%22United+Mexican+States%22&per_page=5&{f}").json()["results"] if x["html_url"] not in have]
        return R, R[0]["publication_date"] if R else None

    def cong(self):
        M = L.us_moved(self.now, 21, self.congress)
        today = self.now.astimezone(TOR).date()
        want = re.compile(L.SIGNIFICANT)
        R = [{k: b.get(k) for k in ("congress", "type", "number", "title", "latestAction", "originChamber")} for b in M
             if want.search(((b.get("latestAction") or {}).get("text") or "").lower()) and ((b.get("latestAction") or {}).get("actionDate") or "") >= (today - dt.timedelta(days=45)).isoformat()]
        return R, max([b["latestAction"]["actionDate"] for b in R], default=None)

    def legisinfo(self):
        rows = self.get("https://www.parl.ca/legisinfo/en/bills/json").json()
        R = ca_laws(rows, {}, self.now)
        return [dict(b, LongTitle=(b.get("LongTitle") or "")[:400]) for b in rows if any(code(b.get("NumberCode")) == code(x["code"]) for x in R)], R[0]["at"] if R else None

    def fin(self):
        E = self.get(FIN, dept="departmentfinance", type="newsreleases", sort="publishedDate", orderBy="desc", pick="60", format="json").json()["feed"]["entry"]
        E = [{k: e[k] for k in ("title", "link", "publishedDate")} for e in E]
        return E, E[0]["publishedDate"] if E else None

    def cbo(self):
        R = [x for x in rss(self.get(CBO).text) if re.match(r"Monthly Budget Review", x["t"])]
        if R:
            self.st["cbo"]["u"] = R[0]["u"]
        return [], R[0]["at"] if R else self.st["cbo"].get("last")

    def refund(self):
        t = plain(re.sub(r"(?is)<(script|style).*?</\1>", " ", self.get(REFUND).text))
        D = [d for d in (day_in(m[0]) for m in re.finditer(_LONG, t)) if d and d <= self.now.date().isoformat()]
        if not D:
            raise ValueError("no date on the refunding page")
        return [], max(D)

    # -- releases
    def fm(self):
        """the newest issue; its first sighting is its time on the desk"""
        have = self.rel.get("ca-fm")
        o = F.fetch_fm(F.nxt(have["month"])) if have else F.latest_fm(self.now)
        if o and (not have or o["month"] > have["month"]):
            t = self.now.isoformat(timespec="seconds")
            self.rel["ca-fm"] = fm_release(o, t if have or not o["issued"] else o["issued"] + "T11:00:00-05:00", t if have else None)
            f = (self.first or {}).get("ca-fm") or {}
            if not have and f.get("month") == o["month"]:   # Dec 24 2026, measured by hand before this job existed
                self.rel["ca-fm"].update({k: f[k] for k in ("at", "seen", "px")})
            return [], self.rel["ca-fm"]["at"]
        return [], (have or {}).get("at")

    def mts(self):
        have, o = self.rel.get("us-mts"), F.fetch_mts()
        if o and (not have or o["month"] > have["month"]):
            t, due = self.now.isoformat(timespec="seconds"), mts_at(o["month"])
            self.rel["us-mts"] = mts_release(o, due.isoformat() if self.now >= due else t, t if have else None)
            return [], self.rel["us-mts"]["at"]
        if o and o["month"] == have["month"]:   # the same report read again: the Treasury's corrections replace what is stored, its first sighting stays
            have["o"] = mts_release(o, have["at"], have["seen"])["o"]
        return [], (have or {}).get("at")

    def react(self, live):
        for r in self.rel.values():
            if not r.get("px") and self.now - dt.datetime.fromisoformat(r["at"]) < dt.timedelta(hours=14):
                p = reaction((live() or {}).get("fx", {}).get("intraday"), r["at"], self.now)
                if p:
                    r["px"] = p

    first, slow = None, True

    def build(self, seed, live=lambda: None):
        now, self.first = self.now, seed.get("first")
        self.part("fm", 5, self.fm)
        self.part("mts", 15, self.mts)
        self.part("wh", 10, self.wh)
        self.part("finance", 5, self.fin)
        self.part("fr", 15, self.fr)
        self.part("ustr", 30, self.ustr)
        self.part("legisinfo", 15, self.legisinfo)
        self.part("congress", 30, self.cong)
        self.part("cbo", 30, self.cbo)
        self.part("refund", 60, self.refund)
        self.part("news", 30, lambda: headlines(seed, self.get, now))
        self.react(live)
        return self.body(seed)

    def body(self, seed):
        now, K, today = self.now, self.keep, self.now.astimezone(TOR).date()
        names = seed["names"]
        O = orders(K.get("wh") or [], K.get("fr") or [], today)
        W = watch(seed, O, K.get("news") or {}, now)
        K["signed"] = {k: list(v) for k, v in signed(K.get("wh") or [], {**{c: (n["signed"], n["t"], n["signed_src"], us_code(c)) for c, n in names.items() if n.get("signed")}, **(K.get("signed") or {})}).items() if v[0] >= (today - dt.timedelta(days=90)).isoformat()}
        A = us_laws(K.get("congress") or [], K["signed"], names, today) + ca_laws(K.get("legisinfo") or [], names, now) + O + finance(K.get("finance") or [], today)
        dup = {w["src"][0][1] for w in W} | {(w["tp"], w.get("d")) for w in W}
        A += [n for n in notices(K.get("ustr") or [], today) if n["u"] not in dup and (n["tp"], n["d"]) not in dup]
        seen = {x["id"]: x["seen"] for x in self.prev.get("items") or []}
        first = not self.prev.get("items")
        gone = {c for w in seed["items"] for c in w.get("same", [])}   # the law behind a dated decision is shown once, as the decision
        cut = (today - dt.timedelta(days=14)).isoformat()
        items = W + [x for x in A if x["tp"] != "other" and code(x.get("code")) not in gone]
        rest = [[x["cc"], x["k"], x.get("code") or "", x["t"][:140], x["sx"], x["at"][:10], x["u"]] for x in A if x["tp"] == "other" and x["at"][:10] >= cut and (x["st"] >= 1 or x["k"] == "order")]
        for x in items:
            x["seen"] = seen.get(x["id"]) or (x["at"] if first else now.isoformat(timespec="seconds"))
        last, nxt_ = budget_day(K.get("finance") or [])
        return {"v": 1, "asof": now.isoformat(timespec="seconds"), "checked": seed["checked"], "items": items, "rest": sorted(rest, key=lambda r: r[5], reverse=True), "rel": self.rel, "cover": cover(self.rel, self.st, now, last or self.keep.get("budget_last"), nxt_),
                "src": self.st, "keep": {**K, "budget_last": last or self.keep.get("budget_last")}}





def page(body):
    """what the page needs; the raw lists stay in a second file for the next run"""
    b = {k: v for k, v in body.items() if k != "keep"}
    b["src"] = {k: {a: s.get(a) for a in ("ok", "at", "last") if s.get(a) is not None} for k, s in body["src"].items()}
    return b


def publish(body):
    DF.put(BRANCH, {"gov.json": page(body), "state.json": {k: body[k] for k in ("keep", "src")}}, body["asof"])


def read_prev():
    p = DF.get(BRANCH, "gov.json")
    return {**p, **DF.get(BRANCH, "state.json", {})} if p else None


def live():
    return DF.maybe("live", "live.json")




def main():
    t0 = time.time()
    seed = json.loads((ROOT / "scripts/data/gov_watch.json").read_text(encoding="utf-8"))
    prev = read_prev()
    now = lambda: dt.datetime.now(UTC)
    r = Run(prev, now())
    b = r.build(seed, live)
    publish(b)
    print("gov:", len(b["items"]), "items;", {k: ("ok" if s.get("ok") else s.get("err")) for k, s in b["src"].items()})
    while time.time() - t0 < 255:   # a release is due about now: ask again every 25 seconds until the next run takes over
        w = window(r.rel, now())
        if not w:
            break
        time.sleep(25)
        r.now, before = now(), json.dumps({k: v["month"] for k, v in r.rel.items()})
        try:
            r.fm() if w == "fm" else r.mts()
        except Exception as e:   # noqa: BLE001
            print("[gov] watch:", redact(str(e))[:120])
            continue
        if json.dumps({k: v["month"] for k, v in r.rel.items()}) != before:
            publish(r.body(seed))
            print("::notice title=release::", w, "on the desk", now().isoformat(timespec="seconds"))
            break


if __name__ == "__main__":
    main()
