#!/usr/bin/env python3
"""AI Debt watcher (owner, Dec 24 2026: "AI Debt needs more focus and real time"): new borrowing by the AI builders, read from SEC filings within
minutes, without anyone typing it in.

Every run it reads each company's filing list (data.sec.gov/submissions). A filing that can carry debt (pricing sheets, prospectus supplements,
8-K items 1.01 and 2.03, 6-K) is opened once; the notes or loans it names are taken from its own words by fixed patterns: rate, year due, amount.
Nothing is estimated. When a filing is about debt but the terms cannot be read, it is listed as exactly that, with its link. The launch, the
pricing and the closing of one deal are one entry. After each 10-Q or 10-K the balance-sheet debt and cash are read again from the company's XBRL
facts, always with the date they stand at.  -> aidebt_live.json on the `aidebt` branch.   Run: python scripts/aidebt_watch.py [--dry-run]"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live
import desknet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# name as on the page, ticker, CIK (all checked against sec.gov/files/company_tickers.json, Dec 24 2026), group
CO = [("Alphabet (Google)", "GOOGL", 1652044, "hyper"), ("Amazon", "AMZN", 1018724, "hyper"), ("Meta Platforms", "META", 1326801, "hyper"), ("Microsoft", "MSFT", 789019, "hyper"), ("Oracle", "ORCL", 1341439, "hyper"),
      ("SpaceX", "SPCX", 1181412, "lab"), ("Anthropic", "", 2130357, "lab"), ("CoreWeave", "CRWV", 1769628, "cloud"), ("Nebius", "NBIS", 1513845, "cloud"), ("Crusoe", "", 1924674, "cloud"), ("Lambda", "", 1954966, "cloud"), ("Nscale", "", 2110365, "cloud"),
      ("Hut 8", "HUT", 1964789, "site"), ("TeraWulf", "WULF", 1083301, "site"), ("Applied Digital", "APLD", 1144879, "site"), ("Cipher Digital", "CIFR", 1819989, "site"), ("IREN", "IREN", 1878848, "site"), ("Core Scientific", "CORZ", 1839341, "site"), ("Galaxy Digital", "GLXY", 1859392, "site"),
      ("NVIDIA", "NVDA", 1045810, "chip"), ("Broadcom", "AVGO", 1730168, "chip"), ("AMD", "AMD", 2488, "chip"), ("Micron", "MU", 723125, "chip"), ("Intel", "INTC", 50863, "chip"), ("Dell", "DELL", 1571996, "chip"), ("Super Micro", "SMCI", 1375365, "chip")]
FORMS = re.compile(r"^(FWP|424B[25]|8-K(/A)?|6-K)$")        # 424B3 and B7 are resales by holders, not new money
DEBT = re.compile(r"\bnotes? due\b|senior (secured |unsecured )?notes|convertible notes|term loan|credit (agreement|facility)|indenture|delayed draw|commercial paper|loan agreement|debentures|asset-backed", re.I)
KEEP_D, FIRST_D = 400, 120
_M = {"billion": 1e9, "million": 1e6, "": 1.0}


def text(raw):
    raw = re.sub(r"(?is)<(script|style|ix:header).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)</(p|div|tr|li|h\d)>|<br\s*/?>", "\n", raw)
    t = html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw)).replace("\u00a0", " ").replace("\u2019", "'")
    return re.sub(r"[ \t\r\f]+", " ", re.sub(r"\s*\n\s*", "\n", t))


CUR = {"$": "USD", "US$": "USD", "C$": "CAD", "A$": "AUD", "€": "EUR", "£": "GBP", "¥": "JPY"}


def money(n, unit):
    try:
        v = float(n.replace(",", "").rstrip(".")) * _M[(unit or "").strip().lower()]
    except (ValueError, KeyError):
        return None
    return v if v >= 1e6 else None                     # below a million it is a denomination or a fee, never a deal


NOTE = re.compile(r"(\d{1,2}(?:\.\d{1,4})?)\s?%\s+((?:[A-Za-z][\w\-']*,?\s+){0,7}?(?:Notes|Debentures|Bonds))(?:,? Series \w+)?,?\s+(?:due|maturing)\s+(?:in\s+)?(?:[A-Z][a-z]+\s+(?:\d{1,2},\s+)?)?(20\d\d)", re.I)
_C = r"(US\$|C\$|A\$|\$|€|£|¥)"
AMT = re.compile(_C + r"\s?([\d,]+(?:\.\d+)?)\s*(billion|million)?", re.I)
PRIN = re.compile(_C + r"\s?([\d,]+(?:\.\d+)?)\s*(billion|million)?\s+(?:in\s+)?(?:an?\s+)?(?:aggregate\s+|initial\s+|combined\s+|total\s+)*principal\s+amount", re.I)
LOAN = re.compile(r"((?:senior |secured |unsecured |delayed draw |delayed-draw |term |revolving |bridge |asset-based |syndicated |\d+-day |364-day |five-year |three-year )*(?:term loan|loan|credit)\s+(?:facility|facilities|agreement|commitments?))", re.I)


def notes(t):
    """{(rate, year): (currency, amount) or None} for every series of notes the text names; an amount only when the text ties the two together"""
    out = {}
    for m in NOTE.finditer(t):
        r, y = float(m[1]), int(m[3])
        if not 0 <= r <= 20:
            continue
        k, a = (r, y), None
        before = t[max(0, m.start() - 170):m.start()]
        p = list(PRIN.finditer(before))
        if p and not re.search(r"%|\bdue\b", before[p[-1].end():]):                      # "$1.25 billion aggregate principal amount of 4.50% Notes due 2031"
            a = (CUR[p[-1][1].upper()], money(p[-1][2], p[-1][3]))
        else:
            z = re.search(_C + r"\s?([\d,]{9,}|[\d.,]+\s*(?:billion|million))\s*$", before, re.I)   # cover page: "$1,250,000,000 4.50% Notes due 2031"
            if z:
                g = re.match(r"([\d.,]+)\s*(billion|million)?", z[2], re.I)
                a = (CUR[z[1].upper()], money(g[1], g[2]))
        if a and a[1] is None:
            a = None
        if out.get(k) is None:
            out[k] = a
    return out


def sheet(t):
    """the amounts row of a pricing sheet, "Principal Amount: 2031 Notes: €1,750,000,000 2033 Notes: €1,250,000,000 ...", up to the next label"""
    m = re.search(r"Principal\s+Amount(?:\s+Offered)?\s*:(.{0,1400}?)(?=Public Offering|Price to|Maturity|Coupon|Interest Rate|Trade Date|Settlement|Denominat|Ranking|Ratings|Gross|Net Proceeds|$)", t, re.I | re.S)
    return [(CUR[c.upper()], v) for c, a, u in AMT.findall(m[1]) if (v := money(a, u))] if m else []


BAD = re.compile(r"market capitali[sz]ation|not (?:be )?less than|liquidity|net proceeds|at least \$|repurchase|purchase price of|lease payments", re.I)


def filed_words(t, item=r"2\.03|1\.01"):
    """the first sentences under the item of an 8-K that says what was agreed"""
    L = [m.end() for m in re.finditer(r"item\s+(?:" + item + r")\.?", t[:60000], re.I)]
    for e in reversed(L):
        x = re.sub(r"\s+", " ", t[e:e + 1500])
        x = re.sub(r"^(?:[\s.:|–-]|Entry into (?:a )?(?:Material )?Definitive Agreement|Entry into a Material Definitive Agreement|Creation of a Direct Financial Obligation or an Obligation under an Off-Balance Sheet Arrangement of a Registrant)+", "", x, flags=re.I)
        if len(x) > 80 and not re.search(r"incorporated (?:herein )?by reference|set forth (?:in|under)|forward-looking", x[:220], re.I):
            return x[:300].rsplit(" ", 1)[0]
    return ""


def terms(t, form, items=""):
    """what a filing says it borrows: {kind, what, n, rates, due, cur, amount, text} or None when it is not about new debt"""
    ek = form.startswith("8-K") or form == "6-K"
    other = {"kind": "other", "what": "", "n": 0, "rates": [], "due": [], "cur": "USD", "amount": None, "text": filed_words(t)} if ek and "2.03" in items else None
    if not DEBT.search(t[:400000]):
        return other
    N = notes(t[:250000] if form == "FWP" or ek else t[:9000])                                 # a prospectus names old notes too: only its cover counts
    if ek:
        near, ln = {k: v for k, v in N.items() if v}, None
        for s in re.split(r"(?<=[.;])\s+(?=[A-Z(])", t[:60000]):
            m = LOAN.search(s)
            if len(s) > 1800 or not m or BAD.search(s) or not re.search(r"enter(ed|s|ing) into|provid(es|ed|ing) for|borrow|commitment|upsiz|increase", s, re.I):
                continue
            A = [(CUR[c.upper()], x) for c, a, u in AMT.findall(s) if (x := money(a, u)) and x >= 2e7]
            if A:
                b = max(A, key=lambda z: z[1])
                w = bool(re.search(r"principal amount|commitments? (?:of|in)|in an amount|facility (?:of|in)", s, re.I))
                if ln is None or (w, b[1]) > (ln[0], ln[1][1]):
                    ln = (w, b, m[1], s)
        if near:
            N = near
        elif ln:
            y = re.search(r"matur\w+[^.]{0,80}?(20[2-6]\d)", t[:60000], re.I)
            r = re.search(r"SOFR[^.%]{0,60}?(\d{1,2}(?:\.\d+)?)\s?%", t[:60000], re.I)
            return {"kind": "loan", "what": re.sub(r"\s+", " ", ln[2]).strip().lower(), "n": 1, "rates": [], "spread": float(r[1]) if r and float(r[1]) < 15 else None, "due": [int(y[1])] if y else [], "cur": ln[1][0], "amount": round(ln[1][1] / 1e9, 3), "text": re.sub(r"^.*?(?=\b(?:The|On|Pursuant|Under|In)\b [A-Z\w])", "", re.sub(r"\s+", " ", ln[3]).strip())[:300].rsplit(" ", 1)[0]}
        else:
            return other
    if not N:
        return other
    A = [v for v in N.values() if v]
    if len(A) != len(N):
        S = sheet(t)
        A = S if len(S) == len(N) else []
    one = len({c for c, _ in A}) == 1
    names = " ".join(m[2] for m in list(NOTE.finditer(t[:250000]))[:12]).lower()
    what = "convertible notes" if "convertible" in names or re.search(r"convertible senior notes", t[:8000], re.I) else "secured notes" if "secured" in names and "unsecured" not in names else "notes"
    return {"kind": "notes", "what": what, "n": len(N), "rates": sorted({r for r, _ in N}), "due": sorted({y for _, y in N}), "cur": A[0][0] if one else "USD", "amount": round(sum(v for _, v in A) / 1e9, 3) if one else None, "text": ""}


STAGE = {"424B5": 1, "FWP": 2, "424B2": 2, "8-K": 3, "8-K/A": 3, "6-K": 3}
WORD = {1: "offered", 2: "priced", 3: "signed"}


def same_deal(a, b):
    """one deal across its filings: same company, three weeks, and the same notes or the same amount"""
    if a["co"] != b["co"] or a["kind"] != b["kind"] or abs((datetime.fromisoformat(a["t"]) - datetime.fromisoformat(b["t"])).total_seconds()) > (45 if a["kind"] == "loan" else 21) * 86400:      # drawings on a new facility are reported for weeks
        return False
    if a["kind"] == "notes" and b["kind"] == "notes":
        x, y = set(map(tuple, zip(a["rates"], a["rates"]))), set(map(tuple, zip(b["rates"], b["rates"])))
        return bool(x & y) and bool(set(a["due"]) & set(b["due"]))
    return a["kind"] == b["kind"] and a["amount"] is not None and a["amount"] == b["amount"]


def add(deals, d):
    for o in deals:
        if same_deal(o, d):
            o["files"] = [f for f in o["files"] if f["u"] != d["files"][0]["u"]] + d["files"]
            o["files"].sort(key=lambda f: f["t"])
            if d["stage"] >= o["stage"]:                                                       # the later paper has the final terms; a missing amount never wipes a known one
                for k in ("kind", "what", "n", "rates", "due", "cur", "text", "spread", "stage"):
                    if k in d and (d[k] or k == "stage"):
                        o[k] = d[k]
            o["amount"] = d["amount"] if d["amount"] is not None and (d["stage"] >= o["stage"] or o["amount"] is None) else o["amount"]
            o["t"], o["first"] = max(o["t"], d["t"]), min(o.get("first") or o["t"], d["t"])
            return o
    deals.append({**d, "first": d["t"]})
    return deals[-1]


# ---------------------------------------------------------------- balance sheet
def facts(j):
    """total debt and cash from XBRL, each with its date. Debt: the newest of the ways companies report it; on a tie the most complete one"""
    U = (j.get("facts") or {}).get("us-gaap") or {}

    def at(tag):
        L = [x for x in ((U.get(tag) or {}).get("units") or {}).get("USD") or [] if not x.get("start")]
        return {x["end"]: x["val"] / 1e9 for x in sorted(L, key=lambda x: x.get("filed") or "")}
    N, C, D, P, S = (at(t) for t in ("LongTermDebtNoncurrent", "LongTermDebtCurrent", "DebtCurrent", "CommercialPaper", "ShortTermBorrowings"))
    ways = {"long-term plus current": {e: v + (D.get(e) if D.get(e) is not None else (C.get(e) or 0) + max(P.get(e) or 0, S.get(e) or 0)) for e, v in N.items()}, "total reported": at("DebtLongtermAndShorttermCombinedAmount"), "long-term, with the part due": at("LongTermDebt"),
            "with leases": {e: v + (D.get(e) or 0) for e, v in at("LongTermDebtAndCapitalLeaseObligations").items()}, "notes": {e: v + (at("NotesPayableCurrent").get(e) or 0) for e, v in (at("LongTermNotesPayable") or at("NotesPayable")).items()},
            "convertible notes": at("ConvertibleLongTermNotesPayable") or at("ConvertibleDebtNoncurrent")}
    best = None
    for w, s in ways.items():
        if s:
            e = max(s)
            if best is None or e > best[0] or (e == best[0] and s[e] > best[1]):
                best = (e, s[e], w, s)
    cash = at("CashAndCashEquivalentsAtCarryingValue")
    out = {}
    if best and best[1] > 0:
        out.update(debt=round(best[1], 3), debt_at=best[0], how=best[2], hist=[[e, round(v, 3)] for e, v in sorted(best[3].items())][-10:])
    if cash:
        e = max(cash)
        out.update(cash=round(cash[e], 3), cash_at=e)
    return out


# ---------------------------------------------------------------- run
class Sec:
    def __init__(self):
        self.s, self.t = requests.Session(), 0.0
        self.s.headers.update(desknet.sec_ua())

    def get(self, u):
        time.sleep(max(0, 0.13 - (time.time() - self.t)))                                      # SEC asks for at most 10 a second
        self.t = time.time()
        r = self.s.get(u, timeout=30)
        r.raise_for_status()
        return r


def scan(sec, prev, now, limit=70):
    deals, seen, fig, errs, opened = list(prev.get("deals") or []), dict(prev.get("seen") or {}), dict(prev.get("fig") or {}), {}, 0
    lo = (now - timedelta(days=KEEP_D)).date().isoformat()
    for name, tick, cik, group in CO:
        try:
            F = sec.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()["filings"]["recent"]
        except Exception as e:
            errs[name] = type(e).__name__
            continue
        since, rep = (now - timedelta(days=FIRST_D)).date().isoformat(), None
        for i in range(len(F["form"])):
            form, acc = F["form"][i], F["accessionNumber"][i]
            if rep is None and form in ("10-Q", "10-K", "10-Q/A", "10-K/A", "20-F"):
                rep = acc
            if F["filingDate"][i] < since or not FORMS.match(form) or acc in seen or opened >= limit:
                continue
            it = F["items"][i] or ""
            if form.startswith("8-K") and not re.search(r"1\.01|2\.03|8\.01", it):
                seen[acc] = F["filingDate"][i]
                continue
            u = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{F['primaryDocument'][i]}"
            if "filingfees" in u:
                seen[acc] = F["filingDate"][i]
                continue
            opened += 1
            try:
                x = terms(text(sec.get(u).text), form, it)
            except Exception as e:
                errs[name] = type(e).__name__
                continue
            seen[acc] = F["filingDate"][i]
            if not x or (x["kind"] == "notes" and max(x["due"]) <= int(F["filingDate"][i][:4])):       # notes falling due this year are the ones being repaid
                continue
            t = F["acceptanceDateTime"][i]
            t = (datetime.fromisoformat(t.replace("Z", "+00:00"))).astimezone(timezone.utc).isoformat()
            add(deals, {"co": name, "tk": tick, "g": group, "t": t, "stage": STAGE[form], **x, "files": [{"f": form, "t": t, "u": u}]})
        if rep and (fig.get(name) or {}).get("acc") != rep:
            try:
                f = facts(sec.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json").json())
                if f:
                    fig[name] = {**f, "acc": rep}
            except Exception as e:
                errs[name + " figures"] = type(e).__name__
    deals = sorted((d for d in deals if d["t"][:10] >= lo), key=lambda d: d["t"], reverse=True)
    for d in deals:
        d["word"] = WORD[d["stage"]]
        d["id"] = d["co"] + "|" + d["first"][:16]
    seen = {k: v for k, v in seen.items() if v >= (now - timedelta(days=FIRST_D + 10)).date().isoformat()}
    return {"deals": deals, "seen": seen, "fig": fig, "errors": errs, "companies": [[n, t, g] for n, t, _, g in CO], "opened": opened}


def publish(body):
    DF.put("aidebt", {"aidebt_live.json": body}, body["updated_at"])


def main():
    now = datetime.now(timezone.utc)
    if not desknet.sec_contact():
        sys.exit("SEC_CONTACT is not set: sec.gov refuses requests without a contact")
    prev = DF.get("aidebt", "aidebt_live.json", {})
    body = {"updated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"), "source": "SEC EDGAR filings and XBRL company facts", **scan(Sec(), prev, now)}
    print(f"  {body['opened']} filings opened, {len(body['deals'])} deals held, figures for {len(body['fig'])} companies, errors {body['errors']}")
    if "--dry-run" in sys.argv:
        return body
    if len(body["errors"]) > len(CO) * 0.6:
        sys.exit("SEC did not answer for most companies; not publishing")
    same = all(json.dumps(body[k], sort_keys=True) == json.dumps(prev.get(k), sort_keys=True) for k in ("deals", "fig"))
    if same and prev.get("updated_at") and now - datetime.fromisoformat(prev["updated_at"].replace("Z", "+00:00")) < timedelta(minutes=28):
        print("  nothing new; published less than half an hour ago")
        return body
    publish(body)


if __name__ == "__main__":
    main()
