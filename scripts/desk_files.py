#!/usr/bin/env python3
"""The desk's data files for the jobs that make them (owner, Dec 25 2026: "so that nobody can copy us": market data no longer sits on GitHub).
The home of every file is the private store on Cloudflare (worker/agritrade-desk.js). A job reads what it saved last time from there and saves there;
it proves itself with the identity GitHub signs for that one run, so there is no key (desk_store.py).

  prev = desk_files.get("breakouts", "breakouts.json", {})         what was saved last time; {} when it was never saved
  desk_files.put("breakouts", {"breakouts.json": body})            save; open pages have it within a second
  python scripts/desk_files.py --pull data.json ...                at the start of a job that works on files in this folder
  python scripts/desk_files.py --save data.json ...                at its end. If another job has saved the same file meanwhile, both changes are kept
                                                                   (json_merge3.py)
Files only the jobs need (a memory of what was seen, samples) are kept apart, under _<name>: no page can ask for them.

Outside a GitHub job nothing is read or saved, unless DESK_DIR names a folder that stands in for the store (tests, a try on a laptop)."""
import json, os, sys, threading, time
from pathlib import Path

import requests
sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_store as S

ROOT = Path(__file__).resolve().parent.parent
BASE = Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "desk-base"          # the copies this run started from
SEEN = {}                                                                    # (branch, file) -> version this run read


class StoreDown(SystemExit):
    """the store does not answer. A job that went on with an empty memory would publish wrong first-seen times, so it stops; the next run is minutes away"""


def signed():
    return bool(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"))


def where(branch, name):
    """(folder, file) in the store"""
    if branch.startswith("_"):
        return branch, name
    if "/" in name or (branch, name) in S.JOBS_ONLY:
        return "_" + branch, (name.split("scripts/data/")[-1] if branch == "main" else name).replace("/", "-")
    return branch, name


def fetch(branch, name, day=None, tries=4):
    """the file's bytes, None when the store has no such file; StoreDown when it does not answer"""
    b, f = where(branch, name); why = ""
    for i in range(tries):
        try:
            r = requests.get(f"{S.URL}/in/get/{b}/{f}", headers={"Authorization": "Bearer " + S.token(), **({"x-day": day} if day else {})}, timeout=30)
            if r.status_code == 404:
                return None
            if r.ok:
                if S.version(r.content) != r.headers.get("x-version"):
                    raise requests.RequestException("cut short")
                SEEN[(branch, name)] = r.headers["x-version"]
                return r.content
            why = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            why = type(e).__name__
        time.sleep(2 * (i + 1))
    raise StoreDown(f"the private store does not answer ({why}): {branch}/{name}")


def raw(branch, name):
    if signed():
        return fetch(branch, name)
    d = os.environ.get("DESK_DIR"); p = d and Path(d, *where(branch, name))
    return p.read_bytes() if p and p.exists() else None


def get(branch, name, default=None):
    d = raw(branch, name)
    return default if d is None else json.loads(d)


def maybe(branch, name, default=None):
    """a file of another job that is nice to have: no answer is no reason to stop"""
    try:
        return get(branch, name, default)
    except (StoreDown, Exception):   # noqa: BLE001
        return default


def encode(v):
    return v if isinstance(v, bytes) else (v if isinstance(v, str) else json.dumps(v, separators=(",", ":"), ensure_ascii=False)).encode("utf-8")


LOCK = threading.Lock()


def put(branch, files, note="", beside=False):
    """save {file: content}. beside=True: next to the job (the price loop must not wait); the content is fixed now"""
    F, at = {n: encode(v) for n, v in files.items()}, S.now()
    for n, v in F.items():
        json.loads(v)                                                       # a broken file is never saved
    if beside:
        threading.Thread(target=_put, args=(branch, F, at, False), daemon=False).start(); return True
    return _put(branch, F, at, True)


def _put(branch, F, at, stop):
    if not signed():
        d = os.environ.get("DESK_DIR")
        for n, v in F.items() if d else ():
            p = Path(d, *where(branch, n)); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(v)
        if not d:
            print(f"not a desk job: {branch} not saved")
        return bool(d)
    with LOCK:
        bad = [n for n, v in F.items() if not S.put(*where(branch, n), v, at, tries=4)]
    if bad and stop:
        raise SystemExit(f"{branch}: not saved in the private store: {', '.join(bad)}")      # the job shows red, and the self-repair starts it again
    return not bad


# ---- files that a job works on in this folder (data.json and its like)
def pull(names):
    """bring them here as the store has them, and remember this copy: it is what the changes are measured against"""
    BASE.mkdir(parents=True, exist_ok=True); n = 0
    for f in names:
        d = fetch("main", f)
        if d is None:                                                       # never saved: the copy in this folder, if any, is the first one
            print(f"::warning title=desk files::{f} is not in the store"); (BASE / f.replace("/", "-")).unlink(missing_ok=True); continue
        (ROOT / f).parent.mkdir(parents=True, exist_ok=True); (ROOT / f).write_bytes(d); (BASE / f.replace("/", "-")).write_bytes(d); n += 1
    print(f"{n} files from the private store")


def boot(raw_data):
    """boot.js: what the page starts with"""
    doc = json.loads(raw_data)
    if not isinstance(doc.get("DATA"), dict) or "NEWS" not in doc:
        raise SystemExit("data.json without DATA or NEWS: not saved")
    return "".join(f"var {n}={json.dumps(doc[n], ensure_ascii=False, separators=(',', ':'))};\n" for n in ("DATA", "NEWS")).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").encode()


def swap(branch, f, v, base):
    """save only if the store still has the copy with version `base`: True, or the version it has now"""
    b, n = where(branch, f); why = ""
    for i in range(4):
        try:
            r = requests.put(f"{S.URL}/in/{b}/{n}", data=S.packed(v), headers={"Authorization": "Bearer " + S.token(), "x-version": S.version(v), "x-at": str(S.now()), "x-base": base, "content-type": "application/octet-stream"}, timeout=30)
            if r.status_code == 409:
                return r.json()["conflict"]
            if r.ok:
                return True
            why = f"HTTP {r.status_code}"
            if r.status_code < 500:
                break
        except requests.RequestException as e:
            why = type(e).__name__
        time.sleep(2 * (i + 1))
    raise StoreDown(f"{f}: not saved ({why})")


def save(names):
    """save what this job changed. Returns the files that were"""
    import json_merge3 as J
    done = []
    for f in names:
        p, bp = ROOT / f, BASE / f.replace("/", "-")
        if not p.exists():
            continue
        mine, base = p.read_bytes(), bp.read_bytes() if bp.exists() else None
        if mine == base:
            continue
        json.loads(mine); first, out = base, mine
        for i in range(6):
            got = swap("main", f, out, S.version(base) if base is not None else "none")
            if got is True:
                break
            theirs = fetch("main", f)                                       # another job saved in between: keep both changes
            m = J.merge(json.loads(first) if first is not None else {}, json.loads(theirs), json.loads(mine))
            out, base = (json.dumps(m, indent=1, ensure_ascii=False) + "\n" if mine[:2] == b"{\n" else json.dumps(m, separators=(",", ":"), ensure_ascii=False)).encode(), theirs
            print(f"merged with a change another job saved in {f}")
        else:
            raise SystemExit(f"{f}: other jobs kept saving first; not saved")
        p.write_bytes(out); bp.parent.mkdir(parents=True, exist_ok=True); bp.write_bytes(out); done.append(f)
        if f == "data.json" and not S.put("main", "boot.js", boot(out), S.now(), tries=4):
            print("::warning title=desk files::boot.js not saved")
    print("saved: " + (", ".join(done) or "nothing changed"))
    return done


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--pull"]:
        pull(a[1:])
    elif a[:1] == ["--save"]:
        save(a[1:])
    else:
        sys.exit(__doc__)
