"""Self-repair for the desk's feeds (owner, Dec 24 2026: "whenever any of the tabs or any of the values start to fail, the app
immediately notifies and is working towards a resolution").

health.py decides what is wrong; this module decides what to do about it and keeps the record:
  * every failing feed or job is one incident, opened when first seen and closed when the check is good again;
  * the job that writes that feed is started again at once, then after 10, 20 and 40 minutes if it is still failing;
  * after the 4th try the incident is marked "needs a person" and stays on the app until the feed is back;
  * nothing is restarted twice at the same time, and a job that is running now is left to finish.
The page shows the open incidents (self-check.js) and System health lists the last 60. No values are touched here."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# which workflow writes each feed that health.py checks
FIX = {"evcal": "refresh-data.yml", "live": "live-feed.yml", "fx_spot": "live-feed.yml", "grains_quote": "live-feed.yml", "energy": "live-feed.yml", "data": "refresh-data.yml", "macro": "refresh-data.yml",
       "grains_settle": "refresh-data.yml", "world": "world-markets.yml", "briefing": "briefing.yml", "policy": "policy-intel.yml", "policy_statements": "policy-intel.yml", "intel": "intel.yml", "gov": "gov.yml", "gov_sources": "gov.yml",
       "ranges_closes": "ranges.yml", "india_eod": "india-eod.yml", "india_deriv": "india-deriv.yml", "breakouts": "breakouts.yml", "aidebt": "aidebt-watch.yml", "india": "india.yml", "usx": "us-markets.yml", "gex": "gex.yml", "pnf": "pnf-bars.yml", "scheduler": "scheduler.yml"}   # earnings has no entry: its data key is metered, so that job is only watched
WAIT = [0, 10, 20, 40]          # minutes after the previous try
KEEP, KEEP_DAYS = 60, 14


def _t(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def _iso(d):
    return d.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def failing(feeds, jobs, releases=(), now=None):
    """{id: (name, what is wrong, workflow or None)} from health.py's own results"""
    out = {}
    for f in feeds:
        if f.get("status") in ("stale", "missing"):
            age = f.get("age_min")
            old = "missing" if f["status"] == "missing" else (f"last update {age} min ago" if age is not None and age < 120 else f"last update {round(age / 60)} h ago" if age is not None else "out of date")
            out["feed:" + f["id"]] = (f.get("label", f["id"]).split(" — ")[0], old, FIX.get(f["id"]))
    for j in jobs:
        if j.get("status") == "red":
            wf = j.get("wf")
            out["job:" + str(wf)] = (j.get("label") or wf, "job failed" if j.get("failed") else "job did not run", wf)
    for r in releases:   # an economic number that should be in: the refresh is started again until it is
        t = _et(r.get("scheduled"))
        if t and now and not r.get("on_desk") and timedelta(minutes=15) <= now - t <= timedelta(hours=30):
            who = {"us": "US ", "ca": "Canada "}.get(r.get("group"), "")
            out["release:" + r["key"]] = (who + str(r.get("name") or r["key"]), f"due {t.strftime('%-I:%M %p')} ET, not in yet", "refresh-data.yml")
    return out


def _et(s):
    if not s:
        return None
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=ZoneInfo("America/Toronto"))


def step(prev, bad, running, now):
    """One pass. prev: incidents already on record; bad: failing(); running: workflows with a run going now.
    Returns (incidents, workflows to start). Pure, unit-tested."""
    inc, start = [dict(i, tries=list(i.get("tries") or [])) for i in (prev or [])], []
    live = {i["id"]: i for i in inc if not i.get("fixed_at")}
    for k, i in live.items():
        if k not in bad:
            i["fixed_at"] = _iso(now); i["state"] = "fixed"; i["minutes"] = round((now - _t(i["since"])).total_seconds() / 60)
    for k, (name, what, wf) in bad.items():
        i = live.get(k)
        if not i:
            i = {"id": k, "name": name, "since": _iso(now), "tries": [], "wf": wf}; inc.append(i)
        i["what"], i["wf"] = what, wf
        n = len(i["tries"])
        if not wf:
            i["state"] = "watching"; continue
        if n >= len(WAIT):
            i["state"] = "needs a person"; continue
        i["state"] = "fixing"
        if wf in running or wf in start:
            i["note"] = "its job is running now"; continue
        if n and now - _t(i["tries"][-1]) < timedelta(minutes=WAIT[n]):
            continue
        i["tries"].append(_iso(now)); i.pop("note", None); start.append(wf)
    cut = now - timedelta(days=KEEP_DAYS)
    inc = [i for i in inc if not i.get("fixed_at") or _t(i["fixed_at"]) >= cut]
    inc.sort(key=lambda i: (bool(i.get("fixed_at")), -_t(i["since"]).timestamp()))
    return inc[:KEEP], start


def running_now(gh, wfs):
    out = set()
    for wf in wfs:
        try:
            R = gh(f"/actions/workflows/{wf}/runs?per_page=5").get("workflow_runs") or []
            if any(r.get("status") in ("in_progress", "queued", "waiting", "pending") for r in R):
                out.add(wf)
        except Exception as e:
            print(f"heal: run list for {wf} unavailable ({type(e).__name__})")
    return out


def dispatch(requests, repo, token, wf, inputs=None):
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/dispatches", json={"ref": "main", **({"inputs": inputs} if inputs else {})}, timeout=25,
                      headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token})
    return r.status_code in (200, 201, 204)
