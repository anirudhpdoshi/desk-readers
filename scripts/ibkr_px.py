"""Exchange option prices and futures settlements read from Interactive Brokers by the desk's scheduled runs.

Owner, Dec 21 2026 (lifts the Dec 18 rule for these fields only): IBKR feeds the option LTP while the market is open and the
option settlements after the close; IBKR also gives the futures settlement the same evening instead of the 7 a.m. re-read.
Read-only, labelled IBKR. The scheduled runs collect the numbers with the read-only connector and pass them here as JSON;
this script checks them and writes data.json, so every run applies the same rules.

  python scripts/ibkr_px.py options  --grain corn --leg near --kind ltp    --file /tmp/px.json   # {"c": {"4.45": 15.75}, "p": {...}} cents/bu
  python scripts/ibkr_px.py options  --grain corn --leg near --kind settle --date 2026-12-21 --file /tmp/px.json
  python scripts/ibkr_px.py futures  --grain corn --date 2026-12-21 --file /tmp/fut.json    # {"ZCH27": 4.4825, ...} $/bu
  python scripts/ibkr_px.py build-options --ids ids.json --snap snap.json --kind ltp --out px.json   # snapshot -> prices
  python scripts/ibkr_px.py build-futures --ids fids.json --snap fsnap.json --out fut.json
  python scripts/ibkr_px.py settle-date        # the session a settlement read now belongs to, or "skip"

DATA.grains.<g>.<leg>.px = {"src": "IBKR", "ltp": {"asof", "c", "p"}, "settle": {"date", "asof", "c", "p"}} (cents/bu, keyed
by strike as in rows). Futures: DATA.grains.<g>.settle_official = {"date", "px", "src": "IBKR CBOT settlement …"}.
"""
import argparse
import functools
import json
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TOR = ZoneInfo("America/Toronto")
ROOT = Path(__file__).resolve().parent.parent
CENTS_PER_DOLLAR = 100.0      # IBKR's snapshot quotes CBOT grain futures in cents/bu; settle_official and the curve are $/bu


class Kept(Exception):
    """Nothing written: a same-day exchange settlement is already in data.json and is left as it is."""


def _now():
    return datetime.now(TOR)


@functools.lru_cache(maxsize=1)
def grain_rules():
    """CBOT grain holiday rules from market-hours.js, the app's one calendar: {"YYYY-MM-DD": "X" | "N" | early-close ET minute}.
    X = no trading that trade date, N = no day session (the evening session reopens), a number = early close."""
    src = (ROOT / "market-hours.js").read_text()
    out = {}
    for line in src.splitlines():
        m = re.match(r'\s*"(\d{4}-\d{2}-\d{2})":\s*\{(.*)\}\s*,?\s*$', line)
        g = m and re.search(r"\bgrain:\s*(X|N|\d+)", m.group(2))
        if g:
            out[m.group(1)] = g.group(1) if g.group(1) in ("X", "N") else int(g.group(1))
    if not out:
        raise RuntimeError("no CBOT grain holidays found in market-hours.js: refusing to date settlements without a calendar")
    return out


def _rule(d):
    return grain_rules().get(d.isoformat())


def _covered(d):
    last = max(grain_rules())
    if d.isoformat()[:4] > last[:4]:
        raise RuntimeError(f"market-hours.js lists CBOT grain holidays only to {last}: add {d.year} before reading settlements")


def trade_date(d):
    """A CBOT grain trade date with a settlement: a weekday that is not closed (X) and not a no-day-session holiday (N)."""
    return d.weekday() < 5 and _rule(d) not in ("X", "N")


def reopens(d):
    """True when the overnight session opens at 8 p.m. ET on calendar day d (same rule as market-hours.js gEve):
    Sunday–Thursday, d itself not closed, and the next day a trading day; an early close keeps its evening session (grains traded
    from 8 p.m. ET on Dec 23 2026, the night before the Christmas Eve close at 1:05 p.m.)."""
    return d.weekday() in (6, 0, 1, 2, 3) and _rule(d) != "X" and _rule(d + timedelta(days=1)) not in ("X", "N")


def _clean_side(side, strikes):
    """{strike: cents} -> {strike-key: cents}; drops non-positive, non-numeric and strikes not in the chain."""
    out, bad = {}, []
    for k, v in (side or {}).items():
        try:
            K, px = float(k), float(v)
        except (TypeError, ValueError):
            bad.append(k); continue
        key = next((s for s in strikes if abs(s - K) < 1e-9), None)
        if key is None or not (0 < px < 1000):          # an option on grain futures is quoted 0.125-~300 cents
            bad.append(k); continue
        out[_key(key)] = round(px, 4)
    return out, bad


def _iso(d):
    try:
        return date.fromisoformat(str(d)).isoformat()
    except ValueError:
        raise ValueError(f"date must be YYYY-MM-DD, got {d!r}") from None


def _key(K):
    return repr(float(K)).rstrip("0").rstrip(".") if "." in repr(float(K)) else repr(float(K))


def set_options(D, grain, leg, kind, prices, date=None, now=None):
    """Writes one chain's IBKR option prices. Returns the list of rejected strikes. kind = 'ltp' or 'settle'."""
    if kind not in ("ltp", "settle"):
        raise ValueError("kind must be ltp or settle")
    ch = D["grains"][grain][leg]
    strikes = [float(r[0]) for r in ch.get("rows") or []]
    now = now or _now()
    c, bc = _clean_side(prices.get("c"), strikes)
    p, bp = _clean_side(prices.get("p"), strikes)
    if not c and not p:
        raise ValueError(f"{grain} {leg}: no usable prices")
    rec = {"asof": now.isoformat(timespec="seconds"), "c": c, "p": p}
    px = ch.get("px") if isinstance(ch.get("px"), dict) else {}
    if kind == "settle":
        if not date:
            raise ValueError("settle needs --date (the session the settlement belongs to)")
        date = _iso(date)
        held = (px.get("settle") or {}).get("date")
        if held and held > date:
            raise ValueError(f"{grain} {leg}: option settlement already holds a later date {held}")
        rec = {"date": date, **rec}
    px["src"] = "IBKR"
    px[kind] = rec
    ch["px"] = px
    return bc + bp


def set_futures(D, grain, date, prices, now=None):
    """IBKR CBOT settlement for each curve contract -> settle_official. A contract more than 3% from the stored settle/close is
    left out (returned). Never replaces an official settlement of a later date."""
    g = D["grains"][grain]
    now = now or _now()
    date = _iso(date)
    O = g.get("settle_official") or {}
    if O.get("date") and O["date"] > date:
        raise ValueError(f"{grain}: settle_official already holds a later date {O['date']}")
    if O.get("date") == date and str(O.get("src", "")).startswith("CBOT settlement via Massive"):
        raise Kept(f"{grain}: the exchange settlement for {date} is already in ({O['src']}); left as it is")
    ref = {c.get("contract"): c.get("settle") for c in g.get("curve") or []}
    px, bad = {}, []
    for code, v in (prices or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            bad.append(code); continue
        r = ref.get(code)
        if not r or v <= 0 or abs(v / float(r) - 1) > 0.03:
            bad.append(code); continue
        px[code] = round(v, 4)
    if not px:
        raise ValueError(f"{grain}: no futures settlement passed the checks")
    g["settle_official"] = {"date": date, "px": px, "src": f"IBKR CBOT settlement, read {now.strftime('%b %d %Y %-I:%M %p')} ET"}
    return bad


def _num(x):
    if isinstance(x, dict):
        x = x.get("price")
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def session_start(now=None):
    """Start of the current (or, when closed, the latest) CBOT grain session: the 8:00 p.m. ET overnight open, or the 9:30 a.m.
    day open on a trade date that had no overnight session (e.g. Christmas Eve). Weekends and holidays follow market-hours.js."""
    now = now or _now()
    for i in range(15):
        d = now.date() - timedelta(days=i)
        s = datetime.combine(d, time(20, 0), tzinfo=TOR)
        if reopens(d) and s <= now:
            return s
        s = datetime.combine(d, time(9, 30), tzinfo=TOR)
        if trade_date(d) and not reopens(d - timedelta(days=1)) and s <= now:
            return s
    raise RuntimeError(f"no CBOT grain session found in the 15 days before {now.isoformat()}")


def pick(rec, kind, since_ts):
    """One IBKR snapshot record -> price, or None.
    ltp:    'last' with a trade time inside the current session (a flagged close is the PRIOR session's settlement, not a trade);
    settle: 'prior-close' once the overnight session has opened, else a flagged close ('last' with is_close) read after 8 p.m."""
    rec = rec or {}
    L = rec.get("last") or {}
    if kind == "ltp":
        ts = L.get("ts")
        if isinstance(ts, (int, float)) and ts > 1e11:     # milliseconds
            ts /= 1000
        if L.get("is_close") or not ts or ts < since_ts:
            return None
        return _num(L)
    pc = rec.get("prior-close")
    v = _num(pc.get("priorClose", pc.get("price")) if isinstance(pc, dict) else pc)   # IBKR: {"prior-close": {"priorClose": x}}
    if v is None and L.get("is_close"):
        v = _num(L)
    return v


def settle_session(now=None):
    """The session whose settlement IBKR shows as prior close, or None. Only once tonight's overnight session has opened
    (8 p.m. ET, an evening market-hours.js marks as a reopen): the latest trade date on or before today (Mon–Thu -> today;
    Sunday -> Friday, or Thursday after Good Friday; the evening of a Monday holiday -> Friday). Before 8 p.m., Friday or
    Saturday evening, and on a holiday eve with no reopen, IBKR's prior close is still the PREVIOUS session, so nothing may
    be written as today's."""
    now = now or _now()
    if now.hour < 20:
        return None
    _covered(now.date())
    if not reopens(now.date()):
        return None
    d = now.date()
    while not trade_date(d):
        d -= timedelta(days=1)
    return d.isoformat()


def build_options(ids, snap, kind, now=None):
    """ids: [{"k": "4.45", "c": "<call id@CBOT>", "p": "<put id@CBOT>"}], snap: merged get_price_snapshot result -> {"c":{}, "p":{}}."""
    if kind not in ("ltp", "settle"):
        raise ValueError("kind must be ltp or settle")
    if kind == "settle" and not settle_session(now):
        raise ValueError("settlements are read only after the 8 p.m. ET reopen, Sunday–Thursday")
    since = session_start(now).timestamp()
    out = {"c": {}, "p": {}}
    for r in ids:
        for side in "cp":
            v = pick(snap.get(r.get(side)), kind, since)
            if v is not None:
                out[side][str(r["k"])] = round(v, 4)
    return out


def build_futures(ids, snap, now=None):
    """ids: {"ZCH27": "<id@CBOT>", ...} -> {"ZCH27": settle $/bu} (settlements only). IBKR quotes the futures in cents/bu."""
    if not settle_session(now):
        raise ValueError("settlements are read only after the 8 p.m. ET reopen, Sunday–Thursday")
    out = {}
    for code, cid in ids.items():
        v = pick(snap.get(cid), "settle", 0)
        if v is not None:
            out[code] = round(v / CENTS_PER_DOLLAR, 4)
    return out


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument("what", choices=["options", "futures", "build-options", "build-futures", "settle-date"])
    a.add_argument("--grain", choices=["corn", "wheat", "soybeans"])
    a.add_argument("--ids")
    a.add_argument("--snap")
    a.add_argument("--out")
    a.add_argument("--leg", choices=["near", "far"])
    a.add_argument("--kind", choices=["ltp", "settle"])
    a.add_argument("--date")
    a.add_argument("--file")
    a.add_argument("--data", default=str(ROOT / "data.json"))
    o = a.parse_args(argv)
    if o.what == "settle-date":
        try:
            print(settle_session() or "skip")
        except RuntimeError as e:
            sys.exit(f"settle-date: {e}")
        return
    if o.what == "build-options" and not o.kind:
        sys.exit("build-options needs --kind ltp or settle")
    if o.what.startswith("build-"):
        ids, snap = json.loads(Path(o.ids).read_text()), json.loads(Path(o.snap).read_text())
        res = build_options(ids, snap, o.kind) if o.what == "build-options" else build_futures(ids, snap)
        Path(o.out).write_text(json.dumps(res))
        n = sum(len(v) for v in res.values()) if o.what == "build-options" else len(res)
        print(f"{o.what} {o.kind or 'settle'}: {n} prices -> {o.out}")
        return
    if not (o.grain and o.file):
        sys.exit("--grain and --file are required")
    doc = json.loads(Path(o.data).read_text())
    prices = json.loads(Path(o.file).read_text())
    if o.what == "options":
        if not (o.leg and o.kind):
            sys.exit("options needs --leg and --kind")
        bad = set_options(doc["DATA"], o.grain, o.leg, o.kind, prices, o.date)
    else:
        if not o.date:
            sys.exit("futures needs --date")
        try:
            bad = set_futures(doc["DATA"], o.grain, o.date, prices)
        except Kept as e:
            print(f"futures {e}: kept, data.json unchanged")
            return
    Path(o.data).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    what = " ".join(x for x in (o.what, o.grain, o.leg, o.kind) if x)
    print(f"{what}: written" + (f"; left out {bad}" if bad else ""))


if __name__ == "__main__":
    main()
