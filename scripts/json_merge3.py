#!/usr/bin/env python3
"""Three-way merge of a JSON data file, for two refresh runs that saved the same file at the same time.

Usage: json_merge3.py BASE THEIRS MINE > merged
  BASE   the file both runs started from
  THEIRS the copy another run already pushed
  MINE   this run's copy
Per key, recursively: a value only one side changed takes that side; a value both sides changed takes MINE (this run
finished last, so its reading is the newer one). Output keeps MINE's key order. Scalars are compared whole.
Lists of records that carry a unique identity (key, id, contract, t, d, date, …) are merged record by record the same way,
in MINE's order, so one run's edit to the US rows and another's to the CA rows of DATA.macro are both kept (Dec 22 2026:
lists were compared whole and the other run's edits were lost). When both runs changed which records a list holds (a
recomputed top-N, say) MINE is kept whole, as are lists without such an identity.
Dec 11 2026: two desk refreshes overlapped and the second failed with a merge conflict in data.json, losing its data."""
import json, sys

_MISSING = object()
ID_KEYS = ("key", "id", "contract", "code", "t", "d", "date", "event", "name", "k")


def _ident(*lists):
    """The first ID_KEYS field that every record of every list has, as a scalar unique within its list; else None."""
    if not all(isinstance(x, dict) for L in lists for x in L):
        return None
    for f in ID_KEYS:
        ok = True
        for L in lists:
            vals = [x.get(f, _MISSING) for x in L]
            if any(v is _MISSING or isinstance(v, (dict, list)) for v in vals) or len({json.dumps(v) for v in vals}) != len(vals):
                ok = False
                break
        if ok:
            return f
    return None


def _merge_records(base, theirs, mine):
    f = _ident(base, theirs, mine)
    if f is None:
        return mine
    key = lambda x: json.dumps(x[f])
    B, T, M = ({key(x): x for x in L} for L in (base, theirs, mine))
    if set(M) != set(B) and set(T) != set(B):
        return mine                                    # both runs changed the membership: keep this run's list
    out = []
    for k, x in M.items():
        v = merge(B.get(k, _MISSING), T.get(k, _MISSING), x)
        if v is not _MISSING:
            out.append(v)
    out += [x for k, x in T.items() if k not in M and k not in B]     # records only THEIRS added
    return out


def merge(base, theirs, mine):
    if mine == base:
        return theirs
    if theirs == base or theirs == mine:
        return mine
    if isinstance(base, dict) and isinstance(theirs, dict) and isinstance(mine, dict):
        out = {}
        for k in list(mine.keys()) + [k for k in theirs if k not in mine]:
            v = merge(base.get(k, _MISSING), theirs.get(k, _MISSING), mine.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(base, list) and isinstance(theirs, list) and isinstance(mine, list):
        return _merge_records(base, theirs, mine)
    return mine


def main(a):
    load = lambda p: json.load(open(p, encoding="utf-8"))
    base, theirs, mine = load(a[0]), load(a[1]), load(a[2])
    out = merge(base, theirs, mine)
    compact = open(a[2], encoding="utf-8").read(200).count("\n") <= 1   # keep the file's own layout
    sys.stdout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(out, ensure_ascii=False, indent=1))
    sys.stdout.write("\n")


if __name__ == "__main__":
    main(sys.argv[1:])
