"""Government budgets from the official monthly reports (owner, Dec 25 2026: "there was a fiscal number announced on Thursday ... not covered by the desk").

Canada: Finance Canada's Fiscal Monitor. Its tables hold every month of this and last fiscal year, the running total, last year's final result and
the plan for this year, so nothing here is typed in. April and May come out as one report; the monthly table gives both.
United States: the Treasury's Monthly Treasury Statement (Fiscal Data, table 1)."""
import html as _h
import re

import requests

UA = {"User-Agent": "Mozilla/5.0 (desk; +https://github.com/anirudhpdoshi/desk-readers)"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
FM = "https://www.canada.ca/en/department-finance/services/publications/fiscal-monitor/{y}/{m:02d}.html"
MTS = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/mts/mts_table_1?sort=-record_date,src_line_nbr"
       "&page[size]=40&fields=record_date,src_line_nbr,classification_desc,current_month_gross_rcpt_amt,current_month_gross_outly_amt,current_month_dfct_sur_amt")
MTS_PAGE = "https://fiscaldata.treasury.gov/datasets/monthly-treasury-statement/summary-of-receipts-and-outlays-of-the-u-s-government"


def _n(x):
    """'(7,711)' -> -7.711 (C$ billion); blank -> None"""
    s = x.replace("\u2212", "-").replace("\u2013", "-").replace(",", "").replace("$", "").strip()
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s) / 1000
    except ValueError:
        return None
    return round(-v if neg else v, 3)


def tables(page):
    out = []
    for t in re.findall(r"(?is)<table.*?</table>", page):
        rows = []
        for r in re.findall(r"(?is)<tr.*?</tr>", t):
            c = [re.sub(r"\s+", " ", _h.unescape(re.sub(r"<[^>]+>", " ", x))).strip() for x in re.findall(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>", r)]
            if c:
                rows.append(c)
        out.append(rows)
    return out


def parse_fm(page):
    """{fy, prev_fy, month, issued, cur[], prev[], plan, final, ytd{}, mon{}} in C$ billion, or None when the page is not a monthly issue"""
    T = tables(page)
    m1 = next((t for t in T if t and t[0][0] == "Month" and len(t) >= 13 and re.match(r"20\d\d[-\u2011\u2012\u2013]\d\d", t[0][1])), None)
    if not m1:
        return None
    norm = lambda s: re.sub(r"[\u2010-\u2013]", "-", s)[:7]
    pf, fy = norm(m1[0][1]), norm(m1[0][2])
    by = {r[0].split(" ")[0]: r for r in m1[1:] if len(r) >= 3}
    order = MONTHS[3:] + MONTHS[:3]
    prev = [_n(by[m][1]) if m in by else None for m in order]
    cur = [_n(by[m][2]) if m in by else None for m in order]
    while cur and cur[-1] is None:
        cur.pop()
    if not cur or None in cur:
        return None
    k, y0 = len(cur), int(fy[:4])
    o = {"fy": fy, "prev_fy": pf, "month": f"{y0 + (1 if k > 9 else 0)}-{(k + 2) % 12 + 1:02d}", "cur": cur, "prev": prev, "plan": None, "final": None, "ytd": {}, "mon": {}}
    for t in T:
        for r in t:
            if re.match(r"(?i)actual/projected annual budgetary balance", r[0]) and len(r) >= 3:
                o["final"], o["plan"] = _n(r[1]), _n(r[2])
        if any(r[0].lower().startswith("budgetary balance (deficit") for r in t) and len(t[1]) >= 5:
            for r in t:
                lab, v = r[0].lower(), [_n(x) for x in r[1:]]
                key = ("rev" if lab.startswith("revenues") else "prog" if lab.startswith("program expenses") else "debt" if lab.startswith("public debt charges")
                       else "act" if lab.startswith("net actuarial") else "bal" if lab.startswith("budgetary balance (deficit") else None)
                if key and len(v) >= 4 and key not in o["ytd"]:
                    a = abs if key in ("prog", "debt") else (lambda x: x)
                    o["mon"][key], o["ytd"][key] = [a(v[0]), a(v[1])], [a(v[2]), a(v[3])]
    s = re.search(r'dcterms\.issued"[^>]*content="(\d{4}-\d\d-\d\d)"', page)
    o["issued"] = s.group(1) if s else None
    b = o["ytd"].get("bal")
    if b and abs(sum(cur) - b[1]) > 0.06:   # the months must add up to the total the report itself prints
        raise ValueError(f"Fiscal Monitor {o['month']}: months add to {sum(cur):.2f}, the report says {b[1]:.2f}")
    return o


def months(o):
    """{'2026-10': -0.471, ...} from a parsed issue: both fiscal years, last year as restated"""
    out, y0 = {}, int(o["fy"][:4])
    for off, L in ((-1, o["prev"]), (0, o["cur"])):
        for i, v in enumerate(L):
            if v is not None:
                out[f"{y0 + off + (1 if i > 8 else 0)}-{(i + 3) % 12 + 1:02d}"] = v
    return out


def fm_url(ym):
    return FM.format(y=int(ym[:4]), m=int(ym[5:7]))


def nxt(ym, k=1):
    y, m = int(ym[:4]), int(ym[5:7]) - 1 + k
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def fetch_fm(ym, get=requests.get):
    """the issue for that month, or None while it is not published"""
    r = get(fm_url(ym), headers={**UA, "Cache-Control": "no-cache"}, timeout=25)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    o = parse_fm(r.text)
    return o if o and o["month"] >= ym else None


def latest_fm(now, get=requests.get):
    ym = f"{now.year}-{now.month:02d}"
    for back in range(1, 5):   # normally two months behind; the April and May report is three
        o = fetch_fm(nxt(ym, -back), get)
        if o:
            return o
    raise RuntimeError("no Fiscal Monitor found for the last four months")


def parse_mts(rows):
    """{month, m: {'2026-11': [receipts, outlays, balance]}} in US$ billion, from the newest report only. A report prints last fiscal year's twelve
    months, then this year's, each block under its own 'FY 2027' line and closed by a year-to-date total that the months must add up to."""
    if not rows:
        return None
    rd = max(r["record_date"] for r in rows)
    out, fy, run, checked = {}, None, 0.0, 0
    for r in [r for r in rows if r["record_date"] == rd]:
        name = (r["classification_desc"] or "").strip()
        h = re.match(r"FY (20\d\d)$", name)
        if h:
            fy, run = int(h[1]), 0.0
            continue
        if fy is None:
            continue
        if name == "Year-to-Date":
            t = -float(r["current_month_dfct_sur_amt"]) / 1e9
            if abs(t - run) > 0.5:
                raise ValueError(f"Treasury statement {rd}: FY {fy} months add to {run:.1f}, the report says {t:.1f}")
            checked += 1
        elif name in MONTHS:
            mi = MONTHS.index(name) + 1
            a, b = float(r["current_month_gross_rcpt_amt"]) / 1e9, float(r["current_month_gross_outly_amt"]) / 1e9
            out[f"{fy - 1 if mi >= 10 else fy}-{mi:02d}"] = [round(a, 3), round(b, 3), round(a - b, 3)]
            run += a - b
    if checked < 2 or max(out) != rd[:7]:
        raise ValueError(f"Treasury statement {rd}: {checked} of 2 yearly totals found, last month {max(out, default='none')}")
    return {"month": max(out), "m": dict(sorted(out.items()))}


def fetch_mts(get=requests.get):
    r = get(MTS, headers=UA, timeout=25)
    r.raise_for_status()
    return parse_mts(r.json().get("data") or [])
