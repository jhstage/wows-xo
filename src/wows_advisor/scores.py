"""The battle's score, measured from the saved after-action records (data/aar): never from the model.

- stamp: Sunk, Clean (nothing cost enough to coach on) or Costly (survived, with costs worth a line);
- the XO's call: held, partly or missed (aar's xo_check);
- the assignment: the last battle in the same ship set one ("under 2.5k of CA secondaries"); did this
  battle meet it;
- streaks across all ships: clean battles, and battles survived, in a row up to this one;
- ribbons: what this battle earned (a clean battle, the assignment done, a goal met, the XO's call held).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import aar

EARLY_S = 300
TARGET = re.compile(r"under ([\d.]+)(k?) of (.+?) \(")


def _num(n: str, k: str) -> float:
    return float(n) * (1000 if k else 1)


def stamp(rec: dict) -> str | None:
    meta, short = rec.get("meta") or {}, rec.get("short") or {}
    if meta.get("sunk"):
        return "Sunk"
    if short.get("clean"):
        return "Clean"
    if short:
        return "Costly"
    return None


def history(directory: Path | None = None) -> list[tuple[str, dict]]:
    """Every saved record as (file stem, record), oldest first: the stems start yyyymmdd_hhmmss."""
    out = []
    for p in sorted((directory or aar.AAR_DIR).glob("*.json")):
        try:
            out.append((p.stem, json.loads(p.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def assignment(prev: dict, rec: dict) -> dict | None:
    """The previous battle's drill target, checked against this battle's damage of that kind."""
    m = TARGET.search(prev.get("practise") or "")
    if not m:
        return None
    limit, label = _num(m.group(1), m.group(2)), m.group(3)
    meta = rec.get("meta") or {}
    # "HE" (the shooters' class unknown) counts every class's HE; "CA AP" only cruisers' AP.
    took = float(sum(v for k, v in (meta.get("by_type") or {}).items() if k == label or k.endswith(" " + label)))
    drill = ((prev.get("short") or {}).get("drill") or "").removeprefix("Next battle: ")
    # Sunk inside 5 minutes: too short a battle to say the drill held.
    passed = None if meta.get("sunk") and (meta.get("length_s") or 0) < EARLY_S else took < limit
    return {"task": drill or f"Under {m.group(1)}{m.group(2)} of {label}", "label": label, "limit": limit,
            "took": round(took), "passed": passed}


def score(stem: str, rec: dict, hist: list[tuple[str, dict]]) -> dict:
    before = [r for s, r in hist if s < stem]
    st = stamp(rec)
    meta = rec.get("meta") or {}
    xo = ((rec.get("facts") or {}).get("xo_check") or {}).get("verdict")
    prev = next((r for r in reversed(before) if r.get("ship") == rec.get("ship")), None)
    task = assignment(prev, rec) if prev else None
    clean = survived = 0
    for r in [rec] + list(reversed(before)):
        s = stamp(r)
        if s != "Clean":
            break
        clean += 1
    for r in [rec] + list(reversed(before)):
        if stamp(r) in (None, "Sunk"):
            break
        survived += 1
    ribbons = []
    if st == "Clean":
        ribbons.append("Clean battle")
    if task and task["passed"]:
        ribbons.append("Assignment done")
    ribbons += [f"Goal met: {c['text']}" for c in rec.get("goal_check") or [] if c.get("met")]
    if xo == "held":
        ribbons.append("XO's call held")
    return {"stamp": st, "taken": meta.get("taken"), "dealt": meta.get("dealt"), "sunk_by": meta.get("sunk_by"),
            "xo": xo if xo in ("held", "partly", "missed") else None, "assignment": task,
            "clean_streak": clean, "survived_streak": survived, "ribbons": ribbons}


def for_replay(replay: str, rec: dict | None = None, directory: Path | None = None) -> dict | None:
    """The score of one battle by its replay name; ``rec`` for a record not saved yet. None if it can't
    be worked out: a score is never worth breaking the report for."""
    try:
        return _for_replay(replay, rec, directory)
    except Exception as exc:
        print(f"Could not score {replay}: {exc!r}", flush=True)
        return None


def _for_replay(replay: str, rec: dict | None, directory: Path | None) -> dict | None:
    hist = history(directory)
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(replay).stem)
    if rec is None:
        rec = next((r for s, r in hist if s == stem), None)
    if rec is None:
        return None
    return score(stem, rec, [(s, r) for s, r in hist if s != stem])
