"""Who reports next (scripts/earn_ahead.py): dates, usual times and names, with no network."""
import json, os, sys
from datetime import date, datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import earn_ahead as E

n = 0
def ok(c, what):
    global n
    n += 1
    if not c:
        sys.exit("FAIL " + what)

ok(E.nice("DELTA AIR LINES, INC.") == "Delta Air Lines", "capitals and legal ending")
ok(E.nice("US BANCORP \\DE\\") == "US Bancorp" and E.nice("BANK OF AMERICA CORP /DE/") == "Bank of America", "state suffix")
ok(E.usual(["2026-10-13T10:45:03.000Z", "2026-07-14T10:46:00.000Z", "2026-04-14T10:44:00.000Z", "2026-01-13T11:45:00.000Z"]) == "06:45", "usual time in New York, summer and winter")
ok(E.usual(["2026-10-13T10:45:03.000Z"]) is None, "one release is no habit")
ok(E.usual(["2026-10-13T10:45:00.000Z", "2026-07-14T20:05:00.000Z"]) is None, "before the open once and after the close once: no usual time")
ok(E.holiday(date(2027, 1, 18)) and E.holiday(date(2027, 2, 15)) and E.holiday(date(2026, 11, 26)) and not E.holiday(date(2027, 1, 19)), "exchange holidays")
S = {"filings": {"recent": {"form": ["8-K", "8-K", "10-Q", "8-K"], "items": ["2.02,9.01", "5.02", "", "2.02"], "acceptanceDateTime": ["2026-10-29T20:30:00.000Z", "2026-10-01T20:30:00.000Z", "x", "2026-07-30T20:30:00.000Z"]}}}
ok(len(E.release_stamps(S)) == 2, "only earnings releases count")
D = {"filings": {"recent": {"form": ["8-K"] * 4, "items": ["2.02,9.01"] * 4, "acceptanceDateTime": ["2026-10-21T20:41:00.000Z", "2026-10-02T13:05:00.000Z", "2026-07-22T20:10:00.000Z", "2026-07-02T13:05:00.000Z"]}}}
ok(E.usual(E.release_stamps(D)) in ("16:10", "16:40"), "deliveries filed before the results do not blur the usual time")
L = ["2026-10-29T20:30:00.000Z", "2026-07-30T20:30:00.000Z", "2026-04-30T20:30:00.000Z", "2026-01-29T21:30:00.000Z"]
r = {"date": "2027-01-27", "alt": "2027-02-04"}; E.settle(r, {"last": L}, date(2026, 12, 24))
ok(r["date"] == "2027-01-27" and r["est"] and "alt" not in r, "two dates: the one nearest to last year's habit, marked as estimated")
r = {"date": "2027-01-18"}; E.settle(r, {"last": ["2026-01-20T21:00:00.000Z"]}, date(2026, 12, 24))
ok(r["date"] == "2027-01-19" and r["est"], "a market holiday gives way to the habit")
r = {"date": "2027-01-14"}; E.settle(r, {"last": L}, date(2026, 12, 24)); ok(r == {"date": "2027-01-14"}, "one working day is left alone")

CALLS = []
def get(url, h, timeout=25):
    CALLS.append((url, h))
    if "company_tickers" in url:
        return json.dumps({"fields": ["cik", "name", "ticker", "exchange"], "data": [[1, "BIG CO", "BIG", "NYSE"], [2, "Small Inc.", "SML", "Nasdaq"], [3, "FOREIGN PLC", "FRN", "NYSE"], [4, "OTC THING", "OTC", "OTC"]]})
    if "submissions" in url:
        return json.dumps(S if "0000000001" in url or "0000000002" in url else {"filings": {"recent": {"form": ["6-K"], "items": [""], "acceptanceDateTime": ["x"]}}})
    return json.dumps({"earningsCalendar": [{"symbol": "BIG", "date": "2027-01-14", "hour": "bmo", "epsEstimate": 1.5, "revenueEstimate": 5e9}, {"symbol": "FRN", "date": "2027-01-14", "revenueEstimate": 9e12},
                                            {"symbol": "OTC", "date": "2027-01-14", "revenueEstimate": 9e9}, {"symbol": "SML", "date": "2027-01-14", "revenueEstimate": 1e6}]})
now = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)
J = E.ahead({}, [], now, "SECRET", "a@b.c", get=get, sleep=lambda s: None)
ok([r["symbol"] for r in J["rows"]] == ["BIG"], "listed, large enough, and files its results in the US")
ok(J["rows"][0]["at"] == "16:30" and J["rows"][0]["time"] == "amc" and J["rows"][0]["name"] == "BIG", "habit beats the calendar's guess")
ok(all("SECRET" not in u for u, h in CALLS) and "SECRET" not in json.dumps(J), "the key is never in an address or in the output")
k = len(CALLS); E.ahead(J, [], now, "SECRET", "a@b.c", get=get, sleep=lambda s: None)
ok(sum("0000000001" in u for u, h in CALLS[k:]) == 0, "a known habit is not looked up again")
def bad(url, h, timeout=25):
    if "finnhub" in url: raise OSError("down")
    return get(url, h)
J2 = E.ahead(J, [], now, "SECRET", "a@b.c", get=bad, sleep=lambda s: None)
ok(J2["rows"] == J["rows"] and J2["errors"], "source down: the last list stays")
print(f"earnings ahead: {n} checks passed")
