#!/usr/bin/env python3
"""FRED observations through the official FRED API, version 2 (owner, Dec 19 2026).

Why: since Dec 18 2026 22:15 UTC FRED's public graph CSV (fred.stlouisfed.org/graph/fredgraph.csv) answers every request
from GitHub's runners with an Akamai "Access Denied" (HTTP 403), which stopped US states, 32 US macro series, the macro
parts, the trade / fiscal extensions and the FX model. The official API host still answers (api.stlouisfed.org).

How (owner's choice: the key never goes in a URL): FRED API v2 takes the key only as an HTTP header
(`Authorization: Bearer <FRED_API_KEY>`) and returns every series of one release per call, paged with `next_cursor`.
This script downloads the releases that hold the desk's series (the registry below), keeps only those series from
`START` on, and publishes them as fred.json on the `fred` branch. The other scripts read that file first
(ud_common._fred_fetch) and fall back to the graph CSV, so nothing else needs the key.

Run:  python scripts/fred_v2.py [--releases 10,50] [--dry-run]
Needs the repository secret FRED_API_KEY (from fredaccount.stlouisfed.org). Without it the script says so and exits 0.
The key is read from the environment only, sent only in the Authorization header, and never printed or written.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_files as DF   # noqa: E402 - where the desk's data files live

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
API = "https://api.stlouisfed.org/fred/v2/release/observations"
BRANCH, FILE = "fred", "fred.json"
START = "2014-01-01"          # oldest date any desk view asks for (history.py reads 5 years; macro ~2 years)
UA = {"User-Agent": "agritrade-desk/1.0 (+https://github.com/anirudhpdoshi/desk-readers)"}

# release ids, checked against FRED's release pages (ALFRED release?rid=…) where marked ✓
R = {
    "cpi": 10, "empsit": 50, "ppi": 46, "gdp": 53, "pio": 54, "h15": 18, "claims": 180, "jolts": 192, "adp": 194,
    "retail": 9, "ip": 13, "g19": 14, "h8": 22, "starts": 27, "newhome": 97, "umich": 91, "m3": 95, "mtis": 25,
    "trade": 51, "h10": 17, "fomc": 101, "states": 112,
    "mxp": 188,        # ✓ U.S. Import and Export Price Indexes
    "philly": 351,     # ✓ Manufacturing Business Outlook Survey
    "sofr_avg": 483,   # ✓ SOFR Averages and Index Data
    "nfci": 221,       # ✓ Chicago Fed National Financial Conditions Index
    "spreads": 304,    # ✓ Interest Rate Spreads (BAA10Y, T5YIE)
    "mts": 363,        # ✓ Monthly Treasury Statement
    "ice": 209,
    "debt": 80,        # ✓ Treasury Bulletin (GFDEBTN)
    "mortgage": 190, "homeprices": 199, "ehs": 291, "eci": 11, "empire": 321,   # ✓ read Dec 24 2026
    "budget": 81,      # ✓ Fiscal Year Budget Data (FYFR, FYFSD, FYONET)
}
SERIES = {
    "cpi": "CPIAUCSL CPILFESL",
    "empsit": "PAYEMS UNRATE CES0500000003 AWHMAN UEMPMEAN U1RATE U2RATE U4RATE U5RATE U6RATE LNS11300060 MANEMP USCONS USEHS USFIRE USGOVT "
              "USINFO USLAH USMINE USPBS USSERV USTPU",
    "ppi": "PPIFIS PPIFES PPIFDC PPIFDG PPIFDS",
    "gdp": "A191RL1Q225SBEA A191RI1Q225SBEA GDP A006RY2Q224SBEA A019RY2Q224SBEA A822RY2Q224SBEA DPCERY2Q224SBEA",
    "pio": "PCE PCEPI PCEPILFE PSAVERT PI PCEDG PCEND PCES PCTR PIROA A041RC1 A048RC1 A576RC1 DFXARG3M086SBEA DGDSRG3M086SBEA "
           "DNRGRG3M086SBEA DSERRG3M086SBEA",
    "h15": "DGS1MO DGS3MO DGS6MO DGS1 DGS2 DGS3 DGS5 DGS7 DGS10 DGS20 DGS30 DTB3 DFII10",
    "claims": "ICSA CCSA", "jolts": "JTSJOL JTSHIL JTSLDL JTSQUL JTSQUR JTSTSL", "adp": "ADPMNUSNERSA",
    "retail": "RSAFS RSFSXMV RSBMGESD RSCCAS RSEAS RSFHFS RSFSDP RSGASS RSGCS RSGMS RSHPCS RSMSR RSMVPD RSNSR RSSGHBMS",
    "ip": "INDPRO IPBUSEQ IPCONGD IPMAN IPMAT IPMINE IPUTIL", "g19": "TOTALSL", "h8": "BUSLOANS",
    "starts": "HOUST PERMIT HOUST1F HOUST5F HOUSTMW HOUSTNE HOUSTS HOUSTW PERMIT1 PERMIT5 PERMITMW PERMITNE PERMITS PERMITW",
    "newhome": "HSN1F", "umich": "UMCSENT MICH", "m3": "AMTMNO DGORDER NEWORDER ADXTNO AMNMNO A36SNO", "mtis": "ISRATIO",
    "trade": "BOPGSTB BOPGTB BOPSTB BOPTEXP BOPTIMP", "h10": "DTWEXBGS", "fomc": "DFEDTARU DFEDTARL",
    "mxp": "IR IR10000 IREXFUELS", "philly": "GACDFSA066MSFRBPHI", "sofr_avg": "SOFR90DAYAVG", "nfci": "NFCI",
    "spreads": "BAA10Y T5YIE T5YIFR", "mts": "MTSDS133FMS MTSO133FMS MTSR133FMS", "ice": "BAMLH0A0HYM2", "debt": "GFDEBTN",
    "budget": "FYFR FYFSD FYONET", "mortgage": "MORTGAGE30US", "homeprices": "CSUSHPISA", "ehs": "EXHOSLUSM495S", "eci": "ECIALLCIV", "empire": "GACDISA066MSFRBNY",
}
# regional-Fed measures read from the public graph file only: their release numbers are not confirmed. When that file refuses, the desk
# keeps the last reading with its month (they are context rows, not release-day numbers).
CSV_ONLY = {"PCETRIM12M159SFRBDAL", "MEDCPIM159SFRBCLE", "CORESTICKM159SFRBATL", "FRBATLWGT3MMAUMHWGO", "SAHMREALTIME", "GDPNOW"}
STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI "
          "SC SD TN TX UT VT VA WA WV WI WY").split()
STATE_CODES = ["NA", "UR", "NRMN", "CONS", "MFG", "TRAD", "INFO", "FIRE", "PBSV", "EDUH", "LEIH", "SRVO", "GOVT"]
SERIES["states"] = " ".join(s + c for s in STATES for c in STATE_CODES)


def registry():
    """{series_id: release key} for every series the desk reads from FRED."""
    return {sid: k for k, v in SERIES.items() for sid in v.split()}


def _num(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def fetch_release(rid, want, key, session=None, start=START, limit=500000, max_pages=40):
    """{series_id: [[date, value], …]} for the wanted series of one release (all pages), observations from `start` on.
    The key travels only in the Authorization header."""
    s = session or requests.Session()
    hdr = {**UA, "Authorization": f"Bearer {key}"}
    params = {"release_id": rid, "format": "json", "limit": limit}
    out, pages = {}, 0
    while True:
        for i in range(3):
            r = s.get(API, params=params, headers=hdr, timeout=180)
            if r.status_code in (429, 500, 502, 503, 504) and i < 2:
                time.sleep(10 * (i + 1)); continue
            break
        if r.status_code != 200:
            raise RuntimeError(f"release {rid}: HTTP {r.status_code} {r.text[:120]!r}")   # body is FRED's error text, never the key
        j = r.json()
        for se in j.get("series") or []:
            sid = se.get("series_id")
            if sid in want:
                obs = [[o["date"], v] for o in se.get("observations") or [] if o.get("date", "") >= start and (v := _num(o.get("value"))) is not None]
                if obs:
                    out.setdefault(sid, {})
                    out[sid].update({d: v for d, v in obs})
        pages += 1
        if str(j.get("has_more")).lower() != "true" or not j.get("next_cursor") or pages >= max_pages:
            break
        params = {"release_id": rid, "format": "json", "limit": limit, "next_cursor": j["next_cursor"]}
    return {k: sorted(v.items()) for k, v in out.items()}, pages


def load_prev():
    return DF.get(BRANCH, FILE, {})


def publish(body):
    DF.put(BRANCH, {FILE: body}, body["updated_at"])


def main():
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        print("FRED_API_KEY is not set: add it as a repository secret (fredaccount.stlouisfed.org → API Keys). Nothing to do.")
        return 0
    args = sys.argv[1:]
    only = None
    if "--releases" in args:
        only = {int(x) for x in args[args.index("--releases") + 1].split(",") if x}
    reg = registry()
    prev = load_prev()
    S = dict(prev.get("series") or {})
    meta = dict(prev.get("releases") or {})
    sess, errs, t0, tried = requests.Session(), {}, time.monotonic(), 0
    by_rel = {}
    for sid, k in reg.items():
        by_rel.setdefault(k, set()).add(sid)
    for k, want in sorted(by_rel.items(), key=lambda x: R[x[0]]):
        rid = R[k]
        if only and rid not in only:
            continue
        t = time.monotonic()
        tried += 1
        try:
            got, pages = fetch_release(rid, want, key, sess)
        except Exception as e:
            errs[k] = f"{type(e).__name__}: {str(e)[:160]}"
            print(f"  release {rid:>4} {k:9} FAILED {errs[k]}")
            continue
        for sid, obs in got.items():
            S[sid] = {"r": rid, "d": obs}
        missing = sorted(want - set(got))
        meta[str(rid)] = {"key": k, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "series": len(got), "pages": pages,
                          "missing": missing[:40]}
        print(f"  release {rid:>4} {k:9} {len(got)}/{len(want)} series, {pages} page(s), {time.monotonic() - t:.0f} s"
              + (f"; not in this release: {missing[:12]}" + (" …" if len(missing) > 12 else "") if missing else ""))
    body = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "src": "FRED API v2 (St. Louis Fed), release observations",
            "start": START, "releases": meta, "errors": errs, "series": S}
    print(f"fred: {len(S)} series held, {len(errs)} release error(s), {time.monotonic() - t0:.0f} s")
    if "--dry-run" in args:
        return 0
    if len(S) == 0:
        print("nothing fetched — not publishing"); return 1
    if tried and len(errs) >= tried:
        # every release failed (e.g. a revoked key): re-publishing the old series under a fresh updated_at would make
        # readers' max-age checks treat stale data as new, and the job would stay green (Dec 22 2026)
        print(f"all {tried} release(s) failed — not publishing; the copy on {BRANCH} keeps its own updated_at"); return 1
    publish(body)
    print("published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
