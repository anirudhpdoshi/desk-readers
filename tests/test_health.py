"""Health monitor logic (no network): scheduler slot rules and session clocks."""
import os, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import health as H
n = 0
def ok(c, m):
    global n
    assert c, m
    n += 1
U = timezone.utc
mon = datetime(2026, 11, 9, 0, 0, tzinfo=U)            # Monday
S = H._slots("refresh-data.yml", mon, mon + timedelta(days=1) - timedelta(minutes=1))
ok(len(S) == 48 and S[0].hour == 11 and S[-1].strftime("%H:%M") == "22:45", "refresh-data: 48 quarter-hours 11:00-22:45 UTC on a weekday")
sat = datetime(2026, 11, 7, 0, 0, tzinfo=U)
ok(len(H._slots("refresh-data.yml", sat, sat + timedelta(days=1) - timedelta(minutes=1))) == 1, "Saturday: only the 00:30 evening sweep")
ok(len(H._slots("briefing.yml", sat + timedelta(hours=5), sat + timedelta(hours=29) - timedelta(minutes=1))) == 8, "briefing on a Saturday: every three hours")
ok(len(H._slots("briefing.yml", mon + timedelta(hours=10), mon + timedelta(hours=27) - timedelta(minutes=1))) == 34, "briefing on a working day: every half hour")
ok(len(H._slots("policy-intel.yml", sat + timedelta(hours=5), sat + timedelta(hours=29) - timedelta(minutes=1))) == 0, "policy intel off on Saturday")
ok(not H.fx_open(datetime(2026, 11, 7, 15, 0, tzinfo=U)) and H.fx_open(datetime(2026, 11, 9, 15, 0, tzinfo=U)), "FX closed Saturday, open Monday")
ok(H.cbot_day(datetime(2026, 11, 9, 16, 0, tzinfo=U)) and not H.cbot_day(datetime(2026, 11, 9, 20, 0, tzinfo=U)), "CBOT day session 8:30-13:20 CT")
print(f"{n}/{n} passed")


def _us_markets_watch():
    """US Markets is expected fresh through the New York session only (owner, Dec 24 2026: it had stopped at the last close with nobody told)."""
    from datetime import datetime, timezone
    ses = {"holidays": {"2026-12-25": "Christmas Day"}, "early": {"2026-12-24": 780}}
    U = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)
    assert H.us_session(U(23, 15, 0), ses) and not H.us_session(U(23, 14, 35), ses), "from a quarter of an hour after the open"
    assert H.us_session(U(24, 17, 0), ses) and not H.us_session(U(24, 18, 30), ses), "Christmas Eve closes at 1 PM"
    assert not H.us_session(U(25, 16, 0), ses) and not H.us_session(U(26, 16, 0), ses), "holiday and weekend"
    a = U(23, 14, 0); assert len(H._slots("us-markets.yml", a, a + timedelta(hours=9))) > 80, "every five minutes through the session, by the desk's own clock"
    b = U(25, 5, 0); assert not H._slots("us-markets.yml", b, b + timedelta(hours=24)), "never on Christmas Day"


_us_markets_watch()
