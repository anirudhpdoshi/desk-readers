#!/usr/bin/env python3
"""The line to the desk's private store on Cloudflare (worker/agritrade-desk.js). Owner, Dec 25 2026: "move to cloudflare". Jobs do not use this
file directly: they read and save through desk_files.py.

No key is involved: the job proves itself with the identity token GitHub signs for this one run (OIDC); a workflow needs
`permissions: id-token: write`."""
import gzip, hashlib, os, time

import requests

URL, AUD = os.environ.get("DESK_STORE_URL", "https://agritrade-desk.anirudh-p-doshi.workers.dev"), "agritrade-desk"
JOBS_ONLY = {("live", "pred_state.json"), ("gov", "state.json"), ("fred", "fred.json")}      # notes the jobs keep for themselves; no page reads them
TOKEN, SENT = {"t": 0, "v": ""}, {}


def token():
    """GitHub's signed statement of which job this is; good for a few minutes, so it is asked for again when it is 4 minutes old"""
    u, k = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not u or not k:
        return ""
    if time.time() - TOKEN["t"] > 240:
        r = requests.get(u + "&audience=" + AUD, headers={"Authorization": "bearer " + k}, timeout=10); r.raise_for_status()
        v = r.json()["value"]
        print("::add-mask::" + v, flush=True)
        TOKEN.update(t=time.time(), v=v)
    return TOKEN["v"]


def version(b):
    return hashlib.sha256(b).hexdigest()[:16]


def now():
    return int(time.time() * 1000)


def packed(raw):
    return gzip.compress(raw, 6, mtime=0)


def put(branch, name, raw, at=None, tries=2):
    """send one file if this job has not sent the same content before; True when the store has it. at: the moment this copy was known to be
    the published one. The store keeps a newer copy it already has (Dec 25 2026: the publishing job sent the data.json it had checked out
    a minute earlier over the one a data job had just handed in)"""
    v, key = version(raw), (branch, name)
    if SENT.get(key) == v:
        return True
    body = packed(raw)
    for i in range(tries):
        try:
            r = requests.put(f"{URL}/in/{branch}/{name}", data=body, headers={"Authorization": "Bearer " + token(), "x-version": v, "x-at": str(at or now()), "content-type": "application/octet-stream"}, timeout=20)
            if r.ok:
                SENT[key] = v
                return True
            if r.status_code < 500:
                break
        except requests.RequestException:
            r = None
        time.sleep(1 + i)
    print(f"::warning title=desk store::{branch}/{name} not accepted ({getattr(r, 'status_code', 'no answer')})")
    return False


def have():
    r = requests.get(URL + "/in/have", headers={"Authorization": "Bearer " + token()}, timeout=20); r.raise_for_status()
    return r.json()
