"""When each market is open, from market-hours.js, the app's one calendar (holidays, early closes, evening sessions).

The server's health check knew weekends but not holidays: on Christmas Eve 2026 energy futures stopped at 1:45 PM ET and the desk
showed "1 fixing" for the rest of the day, trying to repair prices that were not late (owner, Dec 24 2026).
Every function takes an aware datetime and mirrors the function of the same name in market-hours.js; tests/unit/test_mkt_hours.py
runs both over two years and compares them."""
import functools
import re
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SRC = Path(__file__).resolve().parent.parent / "market-hours.js"


@functools.lru_cache(maxsize=1)
def table():
    """{"2026-12-24": {"us": 780, "grain": 785, "fut": {"e": 825}}, ...}"""
    out = {}
    for line in SRC.read_text(encoding="utf-8").splitlines():
        m = re.match(r'\s*"(\d{4}-\d{2}-\d{2})":\s*\{ n: "[^"]*",?(.*)\}\s*,?\s*$', line)
        if not m:
            continue
        r = {}
        for k, v in re.findall(r"\b(us|bond|grain|fut|fx):\s*(X|N|\d+|\{[^}]*\})", m.group(2)):
            r[k] = v if v in ("X", "N") else {a: int(b) for a, b in re.findall(r"([he]):\s*(\d+)", v)} if v[0] == "{" else int(v)
        out[m.group(1)] = r
    if not out:
        raise RuntimeError("no holidays found in market-hours.js")
    return out


def rule(kind, d):
    return table().get(d.isoformat(), {}).get(kind)


def _et(t):
    e = t.astimezone(NY)
    return e.date(), e.weekday(), e.hour * 60 + e.minute


def _eve(d):
    return d.weekday() in (6, 0, 1, 2, 3)


def fx(t):
    d, wd, m = _et(t)
    if wd == 5 or (wd == 4 and m >= 1020) or (wd == 6 and m < 1020) or rule("fx", d) == "X":
        return False
    return not (m >= 1020 and rule("fx", d + timedelta(days=1)) == "X")


def _fut_eve(d):
    f, n = rule("fut", d), rule("fut", d + timedelta(days=1))
    return _eve(d) and f != "X" and not (isinstance(f, dict) and f.get("e")) and n != "X"


def fut(t):
    """energy, metals and currency futures"""
    d, wd, m = _et(t)
    if m >= 1080:
        return _fut_eve(d)
    f = rule("fut", d)
    if m >= 1020 or wd > 4 or f == "X" or not _fut_eve(d - timedelta(days=1)):
        return False
    return not (isinstance(f, dict) and any(f.get(k) and m >= f[k] for k in "he"))


def grain(t):
    d, wd, m = _et(t)
    g = rule("grain", d)
    ev = lambda x: _eve(x) and rule("grain", x) != "X" and not isinstance(rule("grain", x + timedelta(days=1)), str)
    if wd > 4 and not (wd == 6 and m >= 1200):
        return False
    if m >= 1200:
        return ev(d)
    if g in ("X", "N"):
        return False
    if m < 525:
        return ev(d - timedelta(days=1))
    return 570 <= m < (g if isinstance(g, int) else 860)


def us(t):
    d, wd, m = _et(t)
    r = rule("us", d)
    return wd < 5 and r != "X" and 570 <= m < (r if isinstance(r, int) else 960)


def grain_day(d: date):
    """a date with a CBOT grain settlement"""
    return d.weekday() < 5 and rule("grain", d) not in ("X", "N")


def open_for(f, t, minutes):
    """open now and already open that many minutes ago: a feed gets that long after an opening before it can be late"""
    return f(t) and f(t - timedelta(minutes=minutes))


def good_friday(y):
    a, b, c = y % 19, y // 100, y % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    n = h + k - 7 * m + 114
    return date(y, n // 31, n % 31 + 1) - timedelta(days=2)


def federal(d: date):
    """a working day of the US government: the bond market's holidays, except Good Friday when Washington works"""
    return d.weekday() < 5 and (rule("bond", d) != "X" or d == good_friday(d.year))
