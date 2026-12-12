"""Growth goals per ship, measured from the after-action records, and the captain's record against a lineup.

Advice that only names a weakness ("avoid broadside exposure") doesn't change how anyone plays. This
module turns the after-action history into numbers the captain can steer by:

- goals: the two measures furthest from a good standard in this ship (say, 88% of gun damage taken
  while broadside, against 40%), each with a step-sized target, the recent values and the trend, and
  a drill: the concrete habit that moves that number, with the evidence from the captain's own battles;
- record: what each ship in this lineup has done to the captain in this ship before (when, at what
  range, with what), so the briefing can say "Harugumo sank you at 1:35 from 1.8 km last time".

Everything here is computed, never written by a model: the models get it as facts to plan around.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .aar import AAR_DIR

RECENT = 8  # battles a goal is measured over
ALL_SHIPS = "*"  # records(ALL_SHIPS): every ship's battles; habits like turning from torpedoes carry over
FEW = 3  # a ship with fewer battles than this gets the goals from all ships
MIN_FOR_TREND = 2


def _when(started: str | None) -> datetime | None:
    try:
        return datetime.strptime(started or "", "%d.%m.%Y %H:%M:%S")
    except ValueError:
        return None


def _share(meta: dict, word: str) -> float | None:
    taken = meta.get("taken") or 0
    if taken < 3000:  # a battle that barely touched us says nothing about how we get hit
        return None
    return sum(v for k, v in (meta.get("by_type") or {}).items() if word in k) / taken


def _trade(meta: dict) -> float | None:
    taken = meta.get("taken") or 0
    return (meta.get("dealt") or 0) / taken if taken >= 3000 else None


# key: label, unit, better ("lower"/"higher"), standard, how to read it from an AAR's meta, the drill.
METRICS: dict[str, dict] = {
    "broadside": {
        "label": "gun damage taken while broadside to the shooter", "unit": "%", "better": "lower", "standard": 0.40,
        "get": lambda m: m.get("broadside_gun_share") if (m.get("taken") or 0) >= 3000 else None,
        "drill": "inside a shooter's gun range, keep within 30° of bow or stern to it; turn in before it fires, "
                 "and show broadside only to shoot, for one salvo, then turn back",
        "evidence": re.compile(r"broadside", re.I),
    },
    "torpedoes": {
        "label": "damage taken from torpedoes", "unit": "%", "better": "lower", "standard": 0.15,
        "get": lambda m: _share(m, "torpedo"),
        "drill": "inside a DD's or cruiser's torpedo range while it is unspotted, change course or speed within "
                 "its reaction time; never sail straight toward its last known position",
        "evidence": re.compile(r"torpedo", re.I),
    },
    "sunk": {
        "label": "battles sunk", "unit": "%", "better": "lower", "standard": 0.30, "min_battles": 4,  # one sinking in two battles is noise
        "get": lambda m: 1.0 if m.get("sunk") else 0.0,
        "drill": "below half health, step back behind the second line and let the ships that out-tank you lead",
        "evidence": re.compile(r"sunk", re.I),
    },
    "stopped": {
        "label": "time dead in the water", "unit": "s", "better": "lower", "standard": 20,
        "get": lambda m: m.get("stopped_s"),
        "drill": "never sit under a quarter speed for more than 20 s with an enemy inside 15 km",
        "evidence": re.compile(r"speed", re.I),
    },
    "trade": {
        "label": "damage dealt per damage taken", "unit": "x", "better": "higher", "standard": 2.0,
        "get": _trade,
        "drill": "open fire from beyond the range the target spots you at, and stop firing before you take "
                 "return fire you can't angle against",
        "evidence": re.compile(r"broadside|at \d", re.I),
    },
}


def fmt(key: str, v: float | None) -> str:
    if v is None:
        return "?"
    unit = METRICS[key]["unit"]
    if unit == "%":
        return f"{round(v * 100)}%"
    if unit == "s":
        return f"{round(v)} s"
    return f"{v:.1f}x"


def records(ship: str | None, before: str | None = None, directory: Path | None = None) -> list[dict]:
    """This ship's after-action records (every ship's, for ALL_SHIPS), newest first; only battles before
    ``before`` (a start time)."""
    if not ship:
        return []
    cut = _when(before)
    out = []
    for p in (directory or AAR_DIR).glob("*.json"):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (ship != ALL_SHIPS and r.get("ship") != ship) or not isinstance(r.get("meta"), dict):
            continue
        t = _when(r.get("started"))
        if cut and t and t >= cut:
            continue
        out.append(r)
    return sorted(out, key=lambda r: _when(r.get("started")) or datetime.min, reverse=True)


def goals(ship: str | None, before: str | None = None, directory: Path | None = None, count: int = 2) -> list[dict]:
    """The ``count`` measures furthest from standard in this ship's recent battles, with step targets.
    For ALL_SHIPS, or a ship with fewer than FEW battles, they are measured over all ships' battles."""
    recs = records(ship, before, directory)[:RECENT]
    every = ship == ALL_SHIPS
    if ship and not every and len(recs) < FEW:
        recs, every = records(ALL_SHIPS, before, directory)[:RECENT], True
    if not recs:
        return []
    found = []
    for key, m in METRICS.items():
        vals = [v for v in (m["get"](r["meta"]) for r in recs) if v is not None]
        if len(vals) < m.get("min_battles", 1):
            continue
        avg = sum(vals) / len(vals)
        std = m["standard"]
        gap = (avg - std) / std if m["better"] == "lower" else (std - avg) / std
        if gap <= 0.1:
            continue
        target = (avg + std) / 2  # a step: halfway to the standard
        if m["unit"] == "%":
            target = round(target * 20) / 20  # 5% steps
        evidence = []
        for r in recs:
            for line in (r.get("facts") or {}).get("big_hits") or []:
                if m["evidence"].search(line) and len(evidence) < 2:
                    evidence.append(f"{r.get('map')}: {line}")
        found.append({
            "key": key, "label": m["label"], "better": m["better"], "battles": len(vals),
            "average": avg, "target": target, "standard": std,
            "recent": vals[:5],  # newest first
            "trend": (vals[0] - vals[-1]) if len(vals) >= MIN_FOR_TREND else None,
            "drill": m["drill"], "evidence": evidence, "gap": gap, "all_ships": every,
        })
    found.sort(key=lambda g: -g["gap"])
    return [_with_text(g) for g in found[:count]]


def _with_text(g: dict) -> dict:
    k = g["key"]
    sign = "≤" if g["better"] == "lower" else "≥"
    recent = " → ".join(fmt(k, v) for v in reversed(g["recent"]))
    g["text"] = (f"{g['label'][0].upper() + g['label'][1:]}: {fmt(k, g['average'])} over your last "
                 f"{g['battles']} battle{'s' if g['battles'] > 1 else ''}"
                 + (" in any ship" if g.get("all_ships") else "") + f"; goal {sign} {fmt(k, g['target'])}"
                 f" (standard {fmt(k, g['standard'])})")
    g["recent_text"] = recent
    return g


def measure(goal: dict, meta: dict) -> dict:
    """One battle against one goal: its value, whether the target was met, the change from the average."""
    m = METRICS[goal["key"]]
    v = m["get"](meta)
    met = None if v is None else (v <= goal["target"] if m["better"] == "lower" else v >= goal["target"])
    sign = "≤" if m["better"] == "lower" else "≥"
    text = (f"{m['label'][0].upper() + m['label'][1:]}: {fmt(goal['key'], v)} this battle, goal {sign} "
            f"{fmt(goal['key'], goal['target'])} ({'met' if met else 'missed' if met is False else 'not tested'}; "
            f"average was {fmt(goal['key'], goal['average'])})")
    return {"key": goal["key"], "value": v, "target": goal["target"], "met": met, "text": text}


_HIT = re.compile(r"^(\d+:\d\d) ([^:]+): (.+)$")


def record_vs(ship: str | None, enemy_names: list[str], before: str | None = None,
              directory: Path | None = None, limit: int = 4) -> list[str]:
    """What the ships in this lineup did to the captain in this ship before, newest first, with
    the moment, the weapon and the range: concrete enough to plan around."""
    names = set(enemy_names)
    out: list[str] = []
    seen: set[str] = set()
    for r in records(ship, before, directory):
        meta = r.get("meta") or {}
        for line in (r.get("facts") or {}).get("big_hits") or []:
            m = _HIT.match(line)
            if not m or m.group(2) not in names or m.group(2) in seen:
                continue
            seen.add(m.group(2))
            sunk = " and sank you" if meta.get("sunk_by") == m.group(2) else ""
            out.append(f"{m.group(2)} last time ({r.get('map')}, {m.group(1)}){sunk}: {m.group(3)}")
            if len(out) >= limit:
                return out
    return out


def record_vs_types(ship: str | None, types: dict[str, str], enemy_types: dict[str, int] | None,
                    before: str | None = None, directory: Path | None = None, least: float = 3000) -> list[dict]:
    """What each type in this lineup did to the captain in this ship over the recent battles, from the
    damage tables: [{type, damage, battles, of, ships}], most damage first. ``types`` maps ship names
    to type labels; only types in ``enemy_types`` (this battle's), and only above ``least`` damage."""
    from .drills import _BY_SHIP, _PART, amount

    wanted = set(enemy_types or {})
    recs = records(ship, before, directory)[:RECENT]
    totals: dict[str, float] = {}
    battles: dict[str, set] = {}
    ships: dict[str, dict[str, float]] = {}
    for n, r in enumerate(recs):
        for line in ((r.get("facts") or {}).get("damage_taken") or {}).get("by_ship") or []:
            m = _BY_SHIP.match(line)
            if not m or m["ship"].endswith("(ally)") or types.get(m["ship"]) not in wanted:
                continue
            t = types[m["ship"]]
            dmg = sum(amount(p["dmg"]) for part in m["types"].split(", ") if (p := _PART.match(part.strip())))
            totals[t] = totals.get(t, 0) + dmg
            battles.setdefault(t, set()).add(n)
            ships.setdefault(t, {})[m["ship"]] = ships.get(t, {}).get(m["ship"], 0) + dmg
    out = [{"type": t, "damage": round(d), "battles": len(battles[t]), "of": len(recs),
            "ships": [k for k, _ in sorted(ships[t].items(), key=lambda kv: -kv[1])[:2]]}
           for t, d in totals.items() if d >= least]
    return sorted(out, key=lambda x: -x["damage"])


def type_line(x: dict) -> str:
    """'Gunboat destroyers: 23.4k damage to you in 3 of your last 8 battles in this ship (Harugumo, Kitakaze)'."""
    k = f"{x['damage'] / 1000:.1f}k" if x["damage"] >= 1000 else str(x["damage"])
    label = x["type"][0].upper() + x["type"][1:] + "s"
    return (f"{label}: {k} damage to you in {x['battles']} of your last {x['of']} battles in this ship"
            + (f" ({', '.join(x['ships'])})" if x["ships"] else ""))


def recent_drills(ship: str | None, started: str | None, directory: Path | None = None,
                  classes: dict[str, str] | None = None, gs: list[dict] | None = None, most: int = 2) -> list[dict]:
    """What to practise in this ship, from the hits of its recent battles (drills.build), most costly first."""
    from . import drills

    recs = list(reversed(records(ship, started, directory)[:RECENT]))  # oldest first, like a night
    if not ship or not recs:
        return []
    labels = []
    for r in recs:
        t = _when(r.get("started"))
        labels.append(" ".join(x for x in (t.strftime("%d.%m %H:%M") if t else "", (r.get("map") or "").strip()) if x))
    found = drills.build({ship: recs}, classes or {}, {ship: labels}, {ship: gs or []}, most=most,
                         when="This battle", period=f"last {len(recs)}")
    for d in found:
        d["line"] = drills.line(d, f"Last {len(recs)} battle{'s' if len(recs) != 1 else ''}")
    return found


def for_battle(ship: str | None, enemy_names: list[str], started: str | None,
               directory: Path | None = None, classes: dict[str, str] | None = None,
               types: dict[str, str] | None = None, enemy_types: dict[str, int] | None = None) -> dict | None:
    """The growth block for a battle card: goals going in, the drills recent battles call for, and the
    record against this lineup."""
    gs = goals(ship, started, directory)
    vs = record_vs(ship, enemy_names, started, directory)
    ds = recent_drills(ship, started, directory, classes, gs)
    vt = record_vs_types(ship, types or {}, enemy_types, started, directory) if types else []
    if not gs and not vs and not ds and not vt:
        return None
    return {
        "goals": [{k: g.get(k) for k in ("key", "label", "better", "target", "average", "standard", "battles",
                                         "recent", "text", "recent_text", "drill", "evidence", "all_ships")}
                  for g in gs],
        "drills": [{k: d[k] for k in ("threat", "action", "evidence", "target", "line")} for d in ds],
        "record": vs,
        "vs_types": [{**x, "text": type_line(x)} for x in vt[:3]],
    }
