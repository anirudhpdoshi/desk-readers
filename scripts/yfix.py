"""Yahoo's library with one repair for all readers.

Since Dec 30 2026 Yahoo sends nothing for US futures (CBOT, NYMEX, COMEX, CME) when a request spans seven days or less, at every interval; longer requests are
answered (reported publicly on Dec 31: yfinance issue 3208). The desk's commodity charts stood at Dec 30, energy and grain quotes in the fast lane at 11:05 AM.
Here such a request is asked over a month (one-minute bars: eight days, Yahoo's limit) and cut back to the days wanted. The short request is still tried first, once in
a run: when Yahoo has repaired it, the longer way is no longer used."""
import re

FUT = re.compile(r"(=F|\.(CBT|NYM|CMX|CME))$", re.I)
SHORT = {"1d": 1, "2d": 2, "3d": 3, "4d": 4, "5d": 5, "6d": 6, "7d": 7}
STATE = {"long": False}


def cut(h, days):
    """the bars of the last `days` dates"""
    if h is None or not len(h):
        return h
    D = [x.date() for x in h.index]; keep = set(sorted(set(D))[-days:])
    return h[[d in keep for d in D]]


def patch(yf):
    from yfinance import base
    B = base.TickerBase
    if getattr(B, "_desk", False):
        return yf
    plain = B.history

    def history(self, *a, **k):
        p = k.get("period", a[0] if a else None); iv = k.get("interval", a[1] if len(a) > 1 else "1d")
        if len(a) > 2 or p not in SHORT or k.get("start") or k.get("end") or not FUT.search(str(self.ticker)):
            return plain(self, *a, **k)
        if not STATE["long"]:
            try:
                h = plain(self, *a, **k)
            except Exception:
                h = None      # the download of many symbols raises instead of sending an empty table
            if h is not None and len(h):
                return h
        h = plain(self, **{**{x: v for x, v in k.items() if x not in ("period", "interval")}, "period": "8d" if iv == "1m" else "1mo", "interval": iv})
        if h is not None and len(h):
            if not STATE["long"]:
                print("  Yahoo: no futures in short requests, asked over a longer time")
            STATE["long"] = True
            try:      # "the close before the chart" is now a month old: it must never be taken for yesterday's
                self._price_history._history_metadata.pop("chartPreviousClose", None)
            except Exception:
                pass
        return cut(h, SHORT[p])

    B.history, B._desk = history, True
    return yf


import yfinance as yf  # noqa: E402

patch(yf)
