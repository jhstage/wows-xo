"""Ship entries for ships the wiki has no page for: from the game's own files and the numbers.

Some ships (new lines, event and special ships) have no wiki page, so their drafts carried the
Wargaming API's numbers only. This fills in what the wiki would have given, from sources that
can't be guessed wrong:

- consumables, from the installed build's GameParams: what each slot carries, with its range,
  charges, active time and cooldown (ranges are stored in units of 30 m: 333.3 is 10 km);
- ``gimmick`` and ``weaknesses``, from the ship's numbers ranked against every ship of the same
  class and tier in the knowledge base ("spotted at 16.4 km: worst of 12 tier IX battleships"),
  labelled as coming from the numbers;
- threat ratings, recomputed now that radar and hydro are known.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .config import KNOWLEDGE_DIR

NO_WIKI = "# No wiki page found; numbers only."
FILLED = ("# No wiki page. Consumables: the game's own files (GameParams); gimmick and weaknesses: this ship's\n"
          "# numbers ranked against every ship of its class and tier.")
UNIT_M = 30  # GameParams distances are in 30 m units

# GameParams consumableType -> the knowledge base's consumable name (docs/knowledge-base-schema.md)
KIND = {"rls": "radar", "sonar": "hydro", "smokeGenerator": "smoke", "regenCrew": "heal", "airDefenseDisp": "dfaa",
        "fighter": "fighter", "scout": "spotter", "speedBoosters": "engine_boost",
        "artilleryBoosters": "reload_booster", "torpedoReloader": "other", "auxTorpBooster": "other",
        "submarineLocator": "other", "hydrophone": "other"}
SKIP = {"crashCrew"}  # every ship has damage control: it tells nothing about this one
CLASS_WORD = {"DD": "destroyer", "CA": "cruiser", "BB": "battleship", "CV": "carrier", "SS": "submarine"}
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"]
MIN_PEERS = 4  # fewer ships of the same class and tier: no ranking

# (field path, better when higher, how to say it)
METRICS = [
    (("concealment", "surface_km"), False, "spotted at {v:g} km"),
    (("firepower", "range_km"), True, "gun range {v:g} km"),
    (("firepower", "reload_s"), False, "main guns reload in {v:g} s"),
    (("firepower", "main_caliber_mm"), True, "{v:g} mm guns"),
    (("torpedoes", "range_km"), True, "torpedoes reach {v:g} km"),
]


def _d(o):
    return getattr(o, "__dict__", o)


def ship_consumables(game_dir: Path) -> dict[str, list[dict]]:
    """{ship index: consumables}, each {name, range_km?, duration_s?, notes}, for every ship in the build."""
    from .debrief import game_params
    from .operations import _catalog

    gp, cat = game_params(game_dir), _catalog(str(game_dir))
    abilities, ships = {}, {}
    for key, item in gp.items():
        d = _d(item)
        kind = _d(d.get("typeinfo") or {}).get("type")
        if kind == "Ability":
            abilities[d.get("name") or key] = d
        elif kind == "Ship" and d.get("index"):
            ships[d["index"]] = d
    out = {}
    for index, d in ships.items():
        items = []
        slots = sorted(_d(d.get("ShipAbilities") or {}).values(), key=lambda s: _d(s).get("slot", 0))
        for slot in slots:
            choices = []
            for ability, variant in _d(slot).get("abils") or []:
                v = _d(_d(abilities.get(ability) or {}).get(variant) or {})
                ctype = v.get("consumableType")
                if not v or ctype in SKIP:
                    continue
                logic = _d(v.get("logic") or {})
                title = cat.get(f"IDS_DOCK_CONSUME_TITLE_{ability.upper()}") or ability.split("_", 1)[-1]
                item = {"name": KIND.get(ctype, "other")}
                facts = []
                if isinstance(logic.get("distShip"), (int, float)):
                    item["range_km"] = round(logic["distShip"] * UNIT_M / 1000, 1)
                    facts.append(f"{item['range_km']:g} km")
                if ctype == "sonar" and isinstance(logic.get("distTorpedo"), (int, float)):
                    facts.append(f"torpedoes at {logic['distTorpedo'] * UNIT_M / 1000:.1f} km")
                n = v.get("numConsumables")
                facts.append("unlimited charges" if n == -1 else f"{n} charges" if n else "")
                if v.get("workTime"):
                    item["duration_s"] = float(v["workTime"])
                    facts.append(f"{v['workTime']:g}s action")
                if v.get("reloadTime"):
                    facts.append(f"{v['reloadTime']:g}s cooldown")
                item["notes"] = f"{title}: " + ", ".join(f for f in facts if f)
                choices.append(item)
            for item in choices:  # one slot, several choices: say so
                others = [c["notes"].split(":")[0] for c in choices if c is not item]
                if others:
                    item["notes"] += f" (or {', '.join(others)} in the same slot)"
                items.append(item)
        out[index] = items
    return out


def _get(data: dict, path: tuple[str, str]):
    v = (data.get(path[0]) or {}).get(path[1])
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _place(rank: int) -> str:
    return {1: "best", 2: "2nd best", 3: "3rd best"}.get(rank, f"{rank}th best")


def _worst(rank: int) -> str:
    return {1: "worst", 2: "2nd worst", 3: "3rd worst"}.get(rank, f"{rank}th worst")


def standouts(data: dict, cls: str, tier: int, peers: list[dict]) -> tuple[list[str], list[str]]:
    """(strengths, weaknesses): where this ship's numbers rank first or last among ``peers``
    (other ships of its class and tier), as short lines."""
    group = f"tier {ROMAN[tier] if 0 < tier < len(ROMAN) else tier} {CLASS_WORD.get(cls, cls)}s"
    good, bad = [], []
    for path, higher, say in METRICS:
        mine = _get(data, path)
        values = [v for p in peers if (v := _get(p, path)) is not None]
        if mine is None or len(values) + 1 < MIN_PEERS + 1:
            continue
        n = len(values) + 1
        better = sum(1 for v in values if (v > mine if higher else v < mine))
        worse = sum(1 for v in values if (v < mine if higher else v > mine))
        text, edge = say.format(v=mine), max(2, -(-n // 10))  # the top or bottom tenth, at least 2
        if better < edge:
            good.append(f"{text}: {_place(better + 1)} of {n} {group}")
        elif worse < edge:
            bad.append(f"{text}: {_worst(worse + 1)} of {n} {group}")
    return good, bad


def notable(cls: str, cons: list[dict]) -> list[str]:
    """Consumables that change how to fight this ship, by its class."""
    out = []
    for c in cons:
        title = c["notes"].split(":")[0]
        if c["name"] == "radar" or (c["name"] == "hydro" and cls in ("BB", "DD")) \
                or (c["name"] == "smoke" and cls in ("CA", "BB")) or (c["name"] == "fighter" and cls == "BB") \
                or c["name"] in ("reload_booster",) or "Torpedo Reload" in title:
            out.append(title + (f" {c['range_km']:g} km" if c.get("range_km") else ""))
    return list(dict.fromkeys(out))


def _ystr(s: str) -> str:
    import json

    return json.dumps(s, ensure_ascii=False)


def fill_entry(text: str, cons: list[dict], tier: int, peers: list[dict]) -> str:
    """A numbers-only draft with consumables, gimmick, weaknesses and threat filled in. Other text
    (hand-written or already filled) comes back unchanged."""
    from .kbdraft import threat

    if NO_WIKI not in text:
        return text
    data = yaml.safe_load(text)
    cls = data.get("class")
    good, bad = standouts(data, cls, tier, peers)
    names = {c["name"] for c in cons}
    if cls in ("CA", "BB") and "heal" not in names:
        bad.append("No Repair Party: damage taken stays taken")
    gear = notable(cls, cons)
    gimmick = "From its numbers: " + "; ".join(good + gear) if good or gear else \
        f"From its numbers: nothing stands out among {CLASS_WORD.get(cls, cls)}s of its tier"

    out = text.replace(NO_WIKI, FILLED)
    out = out.replace("\n  source: api\n", "\n  source: game\n", 1)
    block = []
    if cons:
        block.append("consumables:")
        for c in cons:
            block.append(f"  - name: {c['name']}")
            for k in ("range_km", "duration_s"):
                if k in c:
                    block.append(f"    {k}: {c[k]:g}")
            block.append(f"    notes: {_ystr(c['notes'])}")
        block.append("")
    block.append(f"gimmick: {_ystr(gimmick)}")
    shells = (data.get("firepower") or {}).get("shells") or []
    rating = threat(cls, bool(data.get("torpedoes")), cons, "HE" in shells, None)
    block += ["threat:"] + [f"  {k}: {v}" for k, v in rating.items()]
    out = re.sub(r"(?ms)^threat:\n(?:  \w+: \d+\n)+", "\n".join(block) + "\n", out, count=1)
    radar = next((c for c in cons if c["name"] == "radar" and c.get("range_km")), None)
    if radar and "\ncounters:\n" in out:
        out = out.replace("\ncounters:\n", "\ncounters:\n  - " + _ystr(
            f"Radar {radar['range_km']:g} km: a destroyer within that range behind cover can still be spotted") + "\n", 1)
    if bad:
        out = out.rstrip() + "\nweaknesses:\n" + "".join(f"  - {_ystr(b)}\n" for b in bad)
    return out


def fill_all(game_dir: Path, directory: Path = KNOWLEDGE_DIR, registry=None) -> int:
    """Fill every numbers-only draft in ``directory``; returns how many were filled."""
    from .registry import ShipRegistry

    files = [f for f in sorted(directory.glob("*.yaml")) if NO_WIKI in f.read_text(encoding="utf-8")]
    if not files:
        return 0
    registry = registry or ShipRegistry.load()
    tiers = {s.index: s.tier for s in registry.ships.values()}
    entries = {}
    for f in sorted(directory.glob("*.yaml")):
        try:
            d = yaml.safe_load(f.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(d, dict) and d.get("ship"):
            entries[d["ship"]] = d
    cons = ship_consumables(game_dir)
    filled = 0
    for f in files:
        text = f.read_text(encoding="utf-8")
        d = yaml.safe_load(text)
        index, tier = d.get("ship"), tiers.get(d.get("ship"))
        if index not in cons or not tier:
            continue
        peers = [e for i, e in entries.items()
                 if i != index and e.get("class") == d.get("class") and tiers.get(i) == tier]
        new = fill_entry(text, cons[index], tier, peers)
        if new != text:
            f.write_text(new, encoding="utf-8")
            filled += 1
    return filled
