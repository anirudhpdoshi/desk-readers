#!/usr/bin/env python3
"""The desk's clock: which reader is due in which minute. One list for the clock itself (scheduler.yml) and for System health, which must not call a job
late that was never due (health.py _slots).

Owner, Dec 25 2026: "on a holiday, they obviously should not be trying … see to it that they are correctly synced to only request when there is an update."
So every rule asks the desk's own market calendar first (market-hours.js, through mkt_hours.py):
  - a price is read while its market trades, and once or twice after its close
  - a statistics office, SEC or USDA page is read on the days that office works
  - on a day when every market is shut (Christmas, New Year's Day) and at weekends only news and government pages are looked at, a few times a day.
    What is new on them in between is found by the every-minute checks on Cloudflare (worker/watch.js), which ring for the reader
Release minutes come from the release calendar and are added by scheduler.yml.

  python scripts/clock.py 2026-12-28T14:32 [--wasde]      prints one job a line: workflow file and its inputs
  python scripts/clock.py --day 2026-12-25                how often each job runs on a day"""
import ast
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mkt_hours as MH   # noqa: E402

UTC = timezone.utc
NSEH = set(re.findall(r'"(\d{4}-\d\d-\d\d)"', re.search(r"var NSEH = \{(.*?)\};", MH.SRC.read_text(encoding="utf-8"), re.S).group(1)))
BANKS = [datetime.fromisoformat(f"{d}T{h}").replace(tzinfo=ZoneInfo("Europe/Berlin" if z == "Europe/Frankfurt" else z)) for _, d, h, z, *_ in ast.literal_eval(re.search(
    r"^CALENDAR = (\[.*?^\])", (Path(__file__).resolve().parent / "policy_intel.py").read_text(encoding="utf-8"), re.S | re.M).group(1)) if h]      # read as text: that file needs packages the clock does not have
TOP6 = ((2, 15, 3, 10), (5, 15, 6, 10), (8, 15, 9, 10), (11, 25, 12, 12))      # when the six Canadian banks report


def shut(d):
    """every market this desk follows is closed all day (Christmas, New Year's Day)"""
    return all(MH.rule(k, d) == "X" for k in ("us", "fut", "fx"))


def rest(d):
    return d.weekday() > 4 or shut(d)


def us_day(d):
    return d.weekday() < 5 and MH.rule("us", d) != "X"


def nse_day(d):
    return d.weekday() < 5 and d.isoformat() not in NSEH


def trading(t, after=0):
    """any of futures, currencies, grains or US shares trades now, or did `after` minutes ago"""
    return any(f(x) for f in (MH.fut, MH.fx, MH.grain, MH.us) for x in ((t, t - timedelta(minutes=after)) if after else (t,)))


def busy(t):
    """a working day, 5 AM to 10 PM in Toronto"""
    e = t.astimezone(MH.NY)
    return not rest(e.date()) and 5 <= e.hour < 22


def policy_on(t):
    """central banks: working days round the clock (Tokyo and Sydney decide in our night), from Sunday 5 PM"""
    e = t.astimezone(MH.NY)
    return not rest(e.date()) or (e.weekday() == 6 and e.hour >= 17)


def bank_minute(t):
    """the minutes after a central bank's announced hour (decision, minutes, summary) in which its site is read: a paper is up within seconds, and until Dec 29
    2026 it waited for the next quarter hour (the Fed's of Nov 18 reached the desk at 2:04 PM). The dates are policy_intel.py's own calendar"""
    t = t.astimezone(UTC)
    return any((t - x).total_seconds() // 60 in (1, 3, 7, 12) for x in BANKS if timedelta(0) <= t - x < timedelta(minutes=25))


def due(t, wasde=False):
    """[(workflow file, {input: value})] for the minute t"""
    t = t.astimezone(UTC).replace(second=0, microsecond=0)
    m, h, dow = t.minute, t.hour, t.isoweekday()                       # UTC, 1 = Monday
    e = t.astimezone(MH.NY); d, th, td = e.date(), e.hour, e.isoweekday(); hm, tm = f"{th:02d}:{m:02d}", th * 60 + m
    u = t.strftime("%H:%M")
    out, us, off, fed, yest = [], us_day(d), rest(d), MH.federal(d), d - timedelta(days=1)
    add = lambda wf, on, **k: out.append((wf, k)) if on else None

    # the desk's own data file: grains, currencies, yields, statistics
    add("refresh-data.yml", ((m % 15 == 0 and dow <= 5 and 11 <= h <= 22) and (not shut(d) or (h in (12, 22) and m == 0))) or (m == 30 and h == 0 and 2 <= dow <= 6 and not shut(d)))
    add("grain-settle.yml", MH.grain_day(d) and hm in ("14:32", "14:47", "15:05", "15:35"))
    add("fred-sync.yml", m == 45 and ((dow <= 5 and fed and h >= 11 and h % 2 == 1) or (dow == 6 and h == 14)))
    # prices: while the markets trade and once after they close
    add("world-markets.yml", (m % 5 == 4 and (MH.fx(t) or MH.fx(t - timedelta(minutes=45)))) or (m == 4 and dow <= 5 and shut(d) and (d.month, d.day) != (1, 1) and h < 8))      # Christmas: Tokyo and Shanghai trade
    add("breakouts.yml", m % 5 == 2 and ((us and 8 <= th < 18) or MH.fut(t) or MH.fx(t)))
    end = MH.rule("us", d); end = end if isinstance(end, int) else 960
    add("us-markets.yml", us and ((9 <= th <= 16 and m % 5 == 3 and tm <= end + 60) or hm == "17:13"))
    add("gex.yml", us and 14 <= h <= 21 and m % 15 == 10)
    add("ixchain.yml", us and 14 <= h <= 21 and m % 10 == 7)
    add("svol.yml", us and (h, m) in ((19, 35), (22, 40)))
    add("mcap-refresh.yml", us and ((14 <= h <= 20 and m % 15 == 0 and (h, m) != (14, 0)) or (h, m) in ((21, 25), (23, 5))))
    add("indices-refresh.yml", us and (h, m) == (21, 15))
    add("metals-refresh.yml", fed and (h, m) == (21, 35))
    add("ranges.yml", ((h, m) == (22, 10) and not off) or ((h, m) == (10, 50) and nse_day(t.date())))
    add("history.yml", ((h, m) == (22, 20) and not off) or ((h, m) == (13, 20) and not rest(yest)))
    add("cues.yml", (m % 30 == 25 or (m % 15 == 10 and 13 <= h <= 20)) and ((dow <= 5 and 10 <= h <= 23) or (dow == 7 and h >= 22)) and trading(t, 60))
    add("pnf-bars.yml", us and m % 15 == 13 and "09:43" <= hm <= "16:13")                       # point and figure: 5-minute closes; the page adds the last price itself
    add("pnf-bars.yml", us and hm == "17:43", full="true")                                      # and once a day the daily and one-hour closes
    add("pnf-bars.yml", th % 2 == 0 and (th >= 20 or th <= 8) and m == 13 and MH.fut(t), only="cm")      # at night the commodities, once after each two-hour candle (Heiken Ashi)
    # India, by its own exchange's days
    add("india.yml", nse_day(t.date()) and ((m % 5 == 4 and "03:49" <= u <= "10:04") or (h in (10, 11) and m == 12)))
    add("pnf-bars.yml", nse_day(t.date()) and m % 15 == 13 and "03:58" <= u <= "10:13", only="in")      # Nifty and Bank Nifty: thirteen minutes after a two-hour candle closes (11:15 AM, 1:15 and 3:15 PM in Mumbai)
    add("pnf-bars.yml", nse_day(t.date()) and (h, m) == (10, 43), only="in", full="true")
    add("india-eod.yml", (nse_day(t.date()) and (h, m) == (16, 35)) or ((h, m) == (3, 5) and nse_day(t.date() - timedelta(days=1))))
    add("india-deriv.yml", (nse_day(t.date()) and (h, m) == (16, 41)) or ((h, m) == (3, 11) and nse_day(t.date() - timedelta(days=1))))      # six minutes after the exchange files. It used to wait for the end of that job, but GitHub sends no such signal for a job the scheduler started: Derivatives stood at Dec 24 for five days (found Dec 29 2026)
    add("india-flows.yml", (h, m) == (2, 50) and nse_day(t.date() - timedelta(days=1)))      # these three are the last looks; the day's reports are hunted for from the minute they can be there (HUNT below)
    # companies and filings
    add("us-earnings.yml", us and dow <= 5 and m == 17 and h in (14, 16, 18, 20))
    add("us-earnings.yml", us and m % 15 == 3 and ((dow <= 5 and (12 <= h <= 14 or h >= 21)) or (h == 0 and 2 <= dow <= 6)), calendar_only="true")
    add("aidebt-watch.yml", fed and 6 <= th < 22 and m % 5 == 4)
    add("top6-watch.yml", not off and 9 <= h <= 14 and m % 5 == 3 and any((a, b) <= (d.month, d.day) <= (x, y) for a, b, x, y in TOP6))
    # weekly and monthly reports, by Toronto time
    add("cftc-more.yml", fed and (hm in ("15:31", "15:36", "15:45") or (td == 5 and hm in ("16:00", "18:45")) or (td == 1 and hm == "07:15")))
    add("crop.yml", fed and (hm == "09:05" or (td <= 2 and hm in ("16:01", "16:03", "16:05", "16:07", "16:10", "16:12", "16:15", "16:18", "16:30", "16:45", "17:00", "17:05", "17:35", "18:05"))))
    add("global-grains.yml", not off and (hm in ("07:20", "12:20") or (wasde and hm in ("12:02", "12:06"))))
    # news, central banks, governments
    add("live-feed.yml", m % 30 == 20 and (MH.fx(t) or (us and 9 <= th < 20)))
    add("policy-intel.yml", (m % 15 == 4 and policy_on(t)) or bank_minute(t))
    add("intel.yml", (m % 30 == 20 and 10 <= h <= 22 or m == 50) if not off else (m == 50 and h % 2 == 0))
    add("briefing.yml", (m % 30 == 7) if busy(t) else (m == 7 and th % 3 == 0))
    add("gov.yml", not off and "13:57" <= hm <= "14:27" and 6 <= d.day <= 16 and m % 5 == 2 and m % 30 != 12)      # the monthly Treasury statement, 2 PM on the eighth working day
    add("gov.yml", (m % 30 == 12) if not off and 6 <= th <= 22 else (m == 12 and th % 3 == 0))
    add("health.yml", m % 5 == 0 if trading(t, 30) or busy(t) else m % 30 == 0)
    return out


# Reports that come once a day at no fixed minute (owner, Dec 29 2026: "this new setup will make it not wait but fix everything almost real time"). They used to be
# looked for at fixed times: on Dec 29 NSE's files were not there at 9:20 AM ET and the next look was at 11:35, and NSDL's report, out in the afternoon in Mumbai, would
# have waited until 9:50 PM ET. Now the clock looks from the first minute they can be there, every few minutes, and stops as soon as the day is in (hunt.py asks the
# store, not the exchange). UTC: workflow -> first look, last look, minutes between
HUNT = {"india-eod.yml": ("12:33", "17:53", 10), "india-deriv.yml": ("12:36", "17:56", 10), "india-flows.yml": ("10:20", "18:20", 20)}


def hunts(t):
    """[(workflow, the session it is for)] to be looked for in the minute t, unless it is already in"""
    t = t.astimezone(UTC).replace(second=0, microsecond=0); u, n = t.strftime("%H:%M"), t.hour * 60 + t.minute
    return [(w, t.date().isoformat()) for w, (a, b, k) in HUNT.items() if nse_day(t.date()) and a <= u <= b and (n - int(a[:2]) * 60 - int(a[3:])) % k == 0]


# a job whose rhythm was changed: since when the list above is true for it. System health looks 24 hours back, and called World markets "missed" 96 times on
# Dec 29 2026, minutes after its rounds went from fifteen minutes to five. Add a line here with every change of rhythm
SINCE = {"world-markets.yml": datetime(2026, 12, 29, 18, 30, tzinfo=UTC)}


def slots(wf, t0, t1):
    """the minutes in which a workflow is due between two times"""
    out, t = [], t0.astimezone(UTC).replace(second=0, microsecond=0)
    while t <= t1:
        if t >= SINCE.get(wf, t) and any(w == wf and not k for w, k in due(t)):
            out.append(t)
        t += timedelta(minutes=1)
    return out


def main(a):
    if a[:1] == ["--day"]:
        from collections import Counter
        t = datetime.fromisoformat(a[1] + "T00:00").replace(tzinfo=MH.NY); c = Counter(w for i in range(1440) for w, _ in due(t + timedelta(minutes=i)))
        print(sum(c.values()), "runs", dict(sorted(c.items(), key=lambda x: -x[1]))); return
    for wf, k in due(datetime.fromisoformat(a[0]).replace(tzinfo=UTC), "--wasde" in a):
        print(wf, *(f"-f {x}={y}" for x, y in k.items()))


if __name__ == "__main__":
    main(sys.argv[1:])
