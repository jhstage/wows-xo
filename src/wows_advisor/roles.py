"""Ship roles: what kind of threat a ship is, beyond its class.

"Kitakaze" means little to a captain who hasn't memorised it; "gunboat destroyer" says how it will
fight. The role comes from the game itself: every ship in GameParams carries an ``archetype``
(``DD_Art``, ``CA_Controller``, ``BB_Close``...), read once per game build into ``data/roles.json``
(derived from Wargaming's files, so not committed). Ships the game leaves ``Undefined`` (low tiers,
old and event ships) get an estimate from their numbers in ``knowledge/ships/``.

Each role has a short label and a note on how it fights and what to do about it. The notes carry no
numbers: where a number helps (its gun or torpedo range), it comes from the ship's own facts.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .config import DATA_DIR

ROLES_PATH = DATA_DIR / "roles.json"

# label, and how it fights / what to do about it (one line, no numbers)
ROLES: dict[str, tuple[str, str]] = {
    "DD_Art": ("gunboat destroyer",
               "fast-firing guns that out-damage bigger ships up close, whatever your angle: shoot it first or "
               "open the range, never sail at it"),
    "DD_Hybrid": ("hybrid destroyer",
                  "guns and torpedoes, and usually spotting for its team: expect torpedoes while it's unspotted, "
                  "kill it when it's lit"),
    "DD_Auxiliary": ("torpedo destroyer",
                     "stealthy, long-range torpedoes, weak guns: change course and speed while it's unspotted, "
                     "and gun it down the moment it's lit"),
    "CA_Spammer": ("high-firepower cruiser",
                   "pours shells (often HE and fire) at range: angle won't stop HE, so break line of sight or "
                   "trade only from cover"),
    "CA_Hybrid": ("heavy hybrid cruiser",
                  "heavy AP and armour: angle against it and don't show broadside at mid range"),
    "CA_Controller": ("area-control cruiser",
                      "radar or hydro around islands, fragile in the open: destroyers stay out of its radar, "
                      "battleships punish its broadside"),
    "CA_Auxiliary": ("support cruiser",
                     "torpedoes or aircraft at short range: keep it beyond its torpedo range"),
    "BB_Close": ("brawling battleship",
                 "secondaries and armour that want you close: keep it past its secondary range and burn it "
                 "from distance"),
    "BB_Mid": ("mid-range battleship",
               "accurate AP at mid range: stay angled, and only show broadside right after it fires"),
    "BB_Far": ("long-range battleship",
               "snipes at long range and is weakest up close: don't sail broadside in its sight lines; close "
               "behind cover"),
    "CV_Universalist": ("carrier", "aircraft at any range: stay near your team's AA and don't sail alone"),
    "CV_Anti-Large": ("anti-heavy carrier",
                      "aircraft that hit big ships hard: stay near your team's AA and turn into the attack run"),
    "SS_Close": ("close-range submarine",
                 "homing torpedoes up close: break the ping lock by turning, and keep moving"),
    "SS_Far": ("long-range submarine", "long-range homing torpedoes: turn hard when pinged, and keep moving"),
    # A class alone, for ships with neither an archetype nor numbers to estimate from (old, low tier).
    "DD": ("destroyer", "stealthy, with torpedoes and light guns: change course while it's unspotted, and "
                        "shoot it when it's lit"),
    "CA": ("cruiser", "fast-firing guns, often HE, and thin armour: angle won't stop HE, so fight it from range "
                      "or behind cover"),
    "BB": ("battleship", "heavy AP and armour: stay angled, and show broadside only right after it fires"),
}

# 'gunboat destroyer' -> 'DD': the class a type belongs to.
LABEL_CLASS = {label: key.split("_")[0] for key, (label, _note) in ROLES.items()}

_lock = threading.Lock()
_table: dict[str, str] | None = None
_building = False


def build_table(game_dir: Path) -> dict[str, str]:
    """{ship index: archetype} for every ship the game gives one."""
    from .debrief import game_params

    out = {}
    for item in game_params(game_dir).values():
        d = getattr(item, "__dict__", {})
        ti = getattr(d.get("typeinfo"), "__dict__", {})
        if ti.get("type") == "Ship" and d.get("index") and str(d.get("archetype")) in ROLES:
            out[d["index"]] = str(d["archetype"])
    return out


def _load(game_dir: Path | None, path: Path) -> dict[str, str] | None:
    """The cached table if it is this build's; None if it must be rebuilt."""
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if game_dir is not None:
        from .gamefiles import latest_build

        try:
            if cached.get("build") != latest_build(game_dir).name:
                return None
        except (OSError, FileNotFoundError):
            pass
    return cached.get("roles") or {}


def table(game_dir: Path | None, path: Path = ROLES_PATH, wait: bool = False) -> dict[str, str]:
    """The roles for the installed build. Building it reads GameParams (several seconds), so unless
    ``wait`` it happens in the background after a patch, and estimates stand in until it's done."""
    global _table, _building
    with _lock:
        if _table is not None:
            return _table
        cached = _load(game_dir, path)
        if cached is not None:
            _table = cached
            return _table
        if game_dir is None or _building:
            return {}
        _building = True

    def build() -> None:
        global _table, _building
        from .gamefiles import latest_build

        try:
            roles = build_table(game_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"build": latest_build(game_dir).name, "roles": roles}), encoding="utf-8")
            with _lock:
                _table = roles
        except Exception as exc:  # unusual game files: estimates only
            print(f"Could not read ship roles from the game: {exc!r}", flush=True)
        finally:
            _building = False

    if wait:
        build()
        return _table or {}
    threading.Thread(target=build, name="ship-roles", daemon=True).start()
    return {}


def reset() -> None:
    """Forget the loaded table (tests, or a new build)."""
    global _table
    with _lock:
        _table = None


def estimate(cls: str | None, kb: dict | None) -> str | None:
    """A role from the ship's numbers, for ships the game doesn't label."""
    kb = kb or {}
    fire = kb.get("firepower") or {}
    torps = kb.get("torpedoes") or {}
    reload_s, mm, range_km = fire.get("reload_s"), fire.get("main_caliber_mm"), fire.get("range_km")
    radar = any(c.get("name") in ("radar", "hydro") for c in kb.get("consumables") or [])
    if cls == "DD":
        if reload_s is None:
            return "DD"
        if reload_s <= 3.5:
            return "DD_Art"
        if (torps.get("range_km") or 0) >= 9 and reload_s >= 4.5:
            return "DD_Auxiliary"
        return "DD_Hybrid"
    if cls == "CA":
        if radar:
            return "CA_Controller"
        if mm and reload_s and mm <= 155 and reload_s <= 7.5:
            return "CA_Spammer"
        return "CA_Hybrid" if mm else "CA"
    if cls == "BB":
        if not range_km:
            return "BB"
        return "BB_Far" if range_km >= 21 else "BB_Mid"
    if cls == "CV":
        return "CV_Universalist"
    if cls == "SS":
        return "SS_Close"
    return None


def role(index: str | None, cls: str | None, kb: dict | None, roles: dict[str, str]) -> dict | None:
    """{key, label, note, estimated} for a ship; None if nothing is known."""
    key = roles.get(index or "")
    estimated = key is None
    if key is None:
        key = estimate(cls, kb)
    if key is None:
        return None
    label, note = ROLES[key]
    out = {"key": key, "label": label, "note": note, "estimated": estimated}
    radar = next((c for c in (kb or {}).get("consumables") or [] if c.get("name") == "radar"), None)
    if radar:
        out["radar_km"] = radar.get("range_km")
        if key != "CA_Controller":
            out["note"] += f"; it carries radar ({radar['range_km']} km)" if radar.get("range_km") else "; it carries radar"
    return out


def plural(label: str, n: int) -> str:
    """'gunboat destroyer' -> '2 gunboat destroyers'."""
    return f"{n} {label}" + ("s" if n != 1 else "")


def labels_by_name(registry, kb, table: dict[str, str]) -> dict[str, str]:
    """{ship name: type label} for every ship in the registry: to read past damage by type."""
    out = {}
    for info in registry.ships.values():
        entry = kb.get(info.index) if kb is not None else None
        r = role(info.index, info.class_short, entry.data if entry else None, table)
        if r:
            out[info.name] = r["label"]
    return out


def parts(note: str) -> tuple[str, str]:
    """A role note split into how the type fights and what to do about it."""
    fights, _, counter = note.partition(": ")
    return fights, counter
