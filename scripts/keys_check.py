#!/usr/bin/env python3
"""Does each key of this project work? One small question to each supplier; prints the name and "works", "not set" or what the supplier answered, never the key.
By hand only (keys-check.yml), after a key was entered or changed. Costs one call each of the FMP, Massive, Finnhub and Alpha Vantage allowance.

  python scripts/keys_check.py"""
import os
import sys

import requests

UA = {"User-Agent": "agritrade-desk/1.0 (+https://github.com/anirudhpdoshi/desk-readers)"}


def tests(k):
    """name -> (address, headers, parameters, what a good answer holds)"""
    return {
        "SEC_CONTACT": ("https://data.sec.gov/submissions/CIK0000320193.json", {"User-Agent": "AGRITrade desk " + k}, {}, lambda r: "@" in k and r.json().get("cik")),
        "FAS_API_KEY": ("https://api.fas.usda.gov/api/esr/commodities", {"X-Api-Key": k}, {}, lambda r: len(r.json()) > 5),
        "CONGRESS_API_KEY": ("https://api.congress.gov/v3/bill", {"X-Api-Key": k}, {"format": "json", "limit": 1}, lambda r: r.json().get("bills")),
        "FRED_API_KEY": ("https://api.stlouisfed.org/fred/v2/release/observations", {"Authorization": "Bearer " + k}, {"release_id": 10, "limit": 5, "format": "json"}, lambda r: r.json()),
        "BEA_API_KEY": ("https://apps.bea.gov/api/data", {}, {"UserID": k, "method": "GetParameterList", "datasetname": "NIPA", "ResultFormat": "JSON"}, lambda r: "Parameter" in r.text and "Error" not in r.text[:400]),
        "FMP": ("https://financialmodelingprep.com/stable/quote", {"apikey": k}, {"symbol": "AAPL"}, lambda r: r.json()[0]["price"] > 0),
        "MASSIVE_API_KEY": ("https://api.massive.com/v2/aggs/ticker/AAPL/prev", {"Authorization": "Bearer " + k}, {}, lambda r: r.json().get("results")),
        "ALPHA_VANTAGE": ("https://www.alphavantage.co/query", {}, {"function": "CURRENCY_EXCHANGE_RATE", "from_currency": "USD", "to_currency": "CAD", "apikey": k}, lambda r: "Exchange Rate" in r.text),
        "FINNHUB_API_KEY": ("https://finnhub.io/api/v1/quote", {"X-Finnhub-Token": k}, {"symbol": "AAPL"}, lambda r: r.json().get("c", 0) > 0),
    }


def check(name, key, get=requests.get):
    if not key:
        return "not set"
    if key != key.strip() or "\n" in key or key.strip("\"'") != key:
        note = " (entered with a space, a line break or quotation marks around it)"
    else:
        note = ""
    url, head, par, good = tests(key.strip())[name]
    try:
        r = get(url, headers={**UA, **head}, params=par, timeout=25)
        if r.status_code != 200:
            return f"refused, HTTP {r.status_code}{note}"
        return ("works" if good(r) else "no usable answer") + note
    except Exception as e:                      # the message of an error can hold the address, and with it a key: only its kind is shown
        return f"no answer ({type(e).__name__}){note}"


def main():
    out = {n: check(n, os.environ.get(n, "")) for n in tests("")}
    for n, v in out.items():
        print(f"{'OK ' if v == 'works' else '-- '}{n}: {v}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(f"- {n}: {v}" for n, v in out.items()) + "\n")
    return 0 if all(v == "works" for v in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
