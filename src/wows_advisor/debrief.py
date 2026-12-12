"""After the battle: what damaged our ship, read from the finished replay, and the lessons it adds.

Fair play: this reads a *finished* replay only (never ``temp.wowsreplay``), after the battle is
over, and only the damage our own ship received: who hit us, with what, and how much.

From the packet stream (method calls, packet 0x08):
- our ship's damage-received calls: a list of (attacker entity, damage) per server tick;
- our Avatar's artillery and torpedo salvos (a type id per shot) and shot "kills" (where each shell or
  torpedo ended), which tie a damage tick to the shell that caused it.

Method numbers change between game versions, so each method is found by the shape of its
arguments (see ``scripts/entity_defs/alias.xml``: DAMAGES, SHOTS_PACK, SHOTKILLS_PACK), not by
number. Shell type ids become AP / HE / SAP and a caliber through the game's GameParams, read
once per game build into ``data/ammo.json``.

A tick with no shell or torpedo landing from that ship is damage over time: flooding if that
ship torpedoed us earlier, fire otherwise.
"""

from __future__ import annotations

import io
import json
import pickle
import re
import struct
import threading
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from .arena import Roster
from .config import DATA_DIR, PROJECT_ROOT
from .replay import ENTITY_CREATE, VEHICLE, packets

AMMO_PATH = DATA_DIR / "ammo.json"
LESSONS_DIR = PROJECT_ROOT / "knowledge" / "lessons"
METHOD_CALL = 0x08
HIT_WINDOW_S = (-1.0, 0.1)  # a shell or torpedo landing this long before (or just after) a damage tick caused it
FLOOD_AFTER_TORP_S = 120.0
SHELL_FLIGHT_S = 30.0  # longest a shell can be in the air
TORP_RUN_S = 300.0
SECONDARY_RATIO = 0.75  # a shell this much smaller than the ship's largest is a secondary
KEEP_BATTLES = 30
SHELL = {"AP": "AP", "HE": "HE", "CS": "SAP"}
LESSONS_HEADER = (
    "# What damaged you in this ship, learned from your finished replays (the feed, after each\n"
    "# battle). Damage you took, by enemy class and damage type, and by enemy ship. Newest first.\n"
)


# ---------------------------------------------------------------- ammo (GameParams)


class _Params:
    """Stands in for every GameParams class: keeps its state as attributes, runs no game code."""

    def __init__(self, *args, **kwargs):
        pass

    def __setstate__(self, state):
        if isinstance(state, dict):
            self.__dict__.update(state)


class _ParamsUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        return _Params


def game_params(game_dir: Path) -> dict:
    """The installed build's GameParams: {name: entry}, each entry's state in its ``__dict__``."""
    from .gamefiles import latest_build, read_index, read_packed

    build = latest_build(game_dir)
    entry = read_index(build / "idx" / "system_data.idx", game_dir / "res_packages").get("content/GameParams.data")
    if entry is None:
        raise FileNotFoundError("content/GameParams.data not found in the game's resources")
    root = _ParamsUnpickler(io.BytesIO(zlib.decompress(read_packed(entry)[::-1])), encoding="latin1").load()
    if isinstance(root, dict) and "" in root:
        root = root[""]
    return root


def build_ammo_table(game_dir: Path) -> dict[int, dict]:
    """{params id: {type, mm}} for every shell, torpedo and bomb in the game's GameParams."""
    root = game_params(game_dir)
    out: dict[int, dict] = {}
    for item in root.values():
        d = getattr(item, "__dict__", {})
        ti = getattr(d.get("typeinfo"), "__dict__", {})
        if ti.get("type") != "Projectile" or not isinstance(d.get("id"), int):
            continue
        species = ti.get("species")
        kind = SHELL.get(d.get("ammoType"), d.get("ammoType")) if species == "Artillery" else species
        mm = round((d.get("bulletDiametr") or 0) * 1000)
        out[d["id"]] = {"type": kind, "mm": mm or None, "alpha": d.get("alphaDamage")}
    return out


_ammo_lock = threading.Lock()


def ammo_table(game_dir: Path | None, path: Path = AMMO_PATH) -> dict[int, dict]:
    """The ammo table for the installed game build, rebuilt only when the build changes."""
    if game_dir is None:
        return {}
    from .gamefiles import latest_build

    with _ammo_lock:
        try:
            build = latest_build(game_dir).name
        except (OSError, FileNotFoundError):
            return {}
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("build") == build:
                return {int(k): v for k, v in cached["ammo"].items()}
        except (OSError, ValueError, KeyError):
            pass
        try:
            table = build_ammo_table(game_dir)
        except Exception as exc:  # unusual game files: debrief without shell types
            print(f"Could not read shell types from the game: {exc!r}", flush=True)
            return {}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"build": build, "ammo": table}), encoding="utf-8")
        return table


# ---------------------------------------------------------------- reading the replay


def _count(pl: bytes, o: int) -> tuple[int, int]:
    """A BigWorld array length: one byte, or 0xFF and three more."""
    n = pl[o]
    if n == 0xFF:
        return int.from_bytes(pl[o + 1:o + 4], "little"), o + 4
    return n, o + 1


def _damages(pl: bytes) -> list[tuple[int, float]] | None:
    """ARRAY of DAMAGES {vehicleID: ENTITY_ID, damage: FLOAT}, or None if the payload isn't one."""
    try:
        n, o = _count(pl, 0)
        if n == 0 or len(pl) != o + 8 * n:
            return None
        out = [struct.unpack_from("<if", pl, o + 8 * i) for i in range(n)]
    except (IndexError, struct.error):
        return None
    # A shell that shatters still reports 0 damage: one of those must not hide the rest.
    return out if all(e > 0 and 0 <= d < 1e6 for e, d in out) else None


def _shots(pl: bytes) -> list[tuple[int, int, int]] | None:
    """ARRAY of SHOTS_PACK -> [(owner, params id, shot id)], or None."""
    try:
        n, o = _count(pl, 0)
        out = []
        for _ in range(n):
            pid, owner, _salvo = struct.unpack_from("<Iii", pl, o)
            if owner <= 0:
                return None
            c, o = _count(pl, o + 12)
            for _ in range(c):
                out.append((owner, pid, struct.unpack_from("<H", pl, o + 32)[0]))  # SHOT: shotID after 32 bytes
                o += 48
        return out if n and o == len(pl) else None
    except (IndexError, struct.error):
        return None


def _torpedoes(pl: bytes) -> list[tuple[int, int, int]] | None:
    """ARRAY of TORPEDOES_PACK -> [(owner, params id, shot id)], or None."""
    try:
        n, o = _count(pl, 0)
        out = []
        for _ in range(n):
            pid, owner, _salvo, _skin = struct.unpack_from("<IiiI", pl, o)
            if owner <= 0:
                return None
            c, o = _count(pl, o + 16)
            for _ in range(c):
                sid = struct.unpack_from("<H", pl, o + 24)[0]  # after pos and dir
                o += 27  # pos, dir, shotID, armed
                for size in (44, 31):  # maneuver and acoustic dumps: None, or this many bytes
                    flag = pl[o]
                    if flag not in (0, 1):
                        return None
                    o += 1 + (size if flag else 0)
                out.append((owner, pid, sid))
        return out if n and o == len(pl) else None
    except (IndexError, struct.error):
        return None


def _kills(pl: bytes) -> list[tuple[int, int]] | None:
    """ARRAY of SHOTKILLS_PACK -> [(owner, shot id)], or None."""
    try:
        n, o = _count(pl, 0)
        out = []
        for _ in range(n):
            owner, _hit_type = struct.unpack_from("<iB", pl, o)
            if owner <= 0:
                return None
            c, o = _count(pl, o + 5)
            for _ in range(c):
                sid = struct.unpack_from("<H", pl, o + 12)[0]
                flag = pl[o + 14]  # terminal ballistics: None, or 29 bytes
                if flag not in (0, 1):
                    return None
                o += 15 + (29 if flag else 0)
                out.append((owner, sid))
        return out if n and o == len(pl) else None
    except (IndexError, struct.error):
        return None


@dataclass(frozen=True)
class Ship:
    ship_id: int
    enemy: bool
    key: str | None = None  # a bot's script name (IDS_...), for its label in operations


def _entities(stream_packets: list, roster: Roster) -> tuple[dict[int, Ship], int | None]:
    """({vehicle entity id: ship}, our entity id), from the pickled player rows in the stream.

    Players are matched to the roster by their arena vehicle id. Bot rows carry their own ship
    id and team (operations.py reads the same rows); in operations their vehicle ids don't match
    the roster's, and ships sent in later aren't on it at all."""
    from .operations import BOT_ENTITY, BOT_NAME, BOT_SHIP, BOT_TEAM, PLAYER_TEAM, _SafeUnpickler

    roster_ships = {v.vehicle_id: Ship(v.ship_id, v in roster.enemies) for v in [*roster.allies, *roster.enemies]}
    vids = set(roster_ships) | {roster.ours.vehicle_id}
    ally_ship_ids = {v.ship_id for v in roster.allies}
    enemy_ship_ids = {v.ship_id for v in roster.enemies}
    bots: dict[int, tuple[int, int, str]] = {}  # entity -> (ship id, team, key)
    teams: Counter[tuple[int, bool]] = Counter()  # (bot team, on the roster as an enemy)
    created = set()
    for kind, _t, body in stream_packets:
        if kind == ENTITY_CREATE and len(body) >= 6:
            eid, etype = struct.unpack_from("<iH", body, 0)
            if etype == VEHICLE:
                created.add(eid)
    out: dict[int, Ship] = {}
    us = None
    for kind, _t, body in stream_packets:
        if kind != METHOD_CALL or b"\x80\x02" not in body:
            continue
        i = 0
        while (i := body.find(b"\x80\x02", i)) >= 0:
            try:
                obj = _SafeUnpickler(io.BytesIO(body[i:]), encoding="latin1").load()
            except Exception:
                i += 2
                continue
            i += 2
            if not isinstance(obj, list):
                continue
            for row in obj:
                try:
                    d = dict(row)
                except (TypeError, ValueError):
                    continue
                if isinstance(d.get(BOT_ENTITY), int) and isinstance(d.get(BOT_SHIP), int) \
                        and isinstance(d.get(BOT_NAME), str) and d[BOT_NAME].startswith(("IDS_", ":")):
                    team = int(d.get(BOT_TEAM) or 0)
                    bots.setdefault(d[BOT_ENTITY], (d[BOT_SHIP], team, d[BOT_NAME]))
                    if d[BOT_SHIP] in ally_ship_ids ^ enemy_ship_ids:
                        teams[(team, d[BOT_SHIP] in enemy_ship_ids)] += 1
                    continue
                values = [v for v in d.values() if type(v) is int]  # not bools
                vid = next((v for v in values if v in vids), None)
                eid = next((v for v in values if v in created), None)
                if vid is not None and eid is not None:
                    if vid == roster.ours.vehicle_id:
                        us = eid
                    else:
                        out.setdefault(eid, roster_ships[vid])
    # Which bot team is the enemy: the one whose ships the roster lists as enemies.
    enemy_teams = {t for (t, is_enemy), n in teams.items() if is_enemy and n >= teams.get((t, False), 0)}
    for eid, (ship_id, team, key) in bots.items():
        enemy = team in enemy_teams if enemy_teams else team != PLAYER_TEAM
        out.setdefault(eid, Ship(ship_id, enemy, key if key.startswith("IDS_") else None))
    return out, us


@dataclass
class Hit:
    t: float
    attacker: int  # entity id
    damage: float
    kind: str  # AP, HE, SAP, secondaries, torpedoes, fire, flooding, aircraft
    mm: int | None = None


def read_hits(stream: bytes, roster: Roster, ammo: dict[int, dict],
              carriers: set[int] = frozenset()) -> tuple[list[Hit], dict[int, Ship]]:
    """Every damage tick our ship took, with who did it and with what; and who each entity is.

    ``carriers``: ship ids of carriers, whose plane strikes we never see fired."""
    pk = list(packets(stream))
    ships, us = _entities(pk, roster)
    if us is None:
        return [], ships
    calls: dict[tuple[int, int], list[tuple[float, bytes]]] = defaultdict(list)
    for kind, t, body in pk:
        if kind == METHOD_CALL and len(body) >= 12:
            eid, mid, ln = struct.unpack_from("<iII", body, 0)
            calls[(eid, mid)].append((t, body[12:12 + ln]))

    def find(parse, entity: int | None = None):
        """The method (on ``entity``, or any) whose every call has this shape, naming ships we know;
        the one with most calls. Shapes, not numbers: the numbers change with game versions."""
        best = None
        for (eid, _mid), cs in calls.items():
            if entity is not None and eid != entity:
                continue
            parsed = [parse(pl) for _t, pl in cs]
            if any(x is None for x in parsed):
                continue
            owners = [x[0] for rows in parsed for x in rows]
            if sum(o in ships for o in owners) * 2 < len(owners):
                continue
            if best is None or len(cs) > len(best):
                best = cs
        return best or []

    damage_calls = find(_damages, us)
    # Shells and torpedoes number their shots apart, so one id can mean either: the launch is the
    # latest one of that id before it landed, as long as the weapon could still be travelling.
    launches: dict[tuple[int, int], list[tuple[float, str, int]]] = defaultdict(list)  # (owner, id) -> [(t, kind, params id)]
    biggest: dict[int, int] = defaultdict(int)  # owner -> largest caliber seen
    for t, pl in find(_shots):
        for owner, pid, sid in _shots(pl):
            launches[(owner, sid)].append((t, "shell", pid))
            biggest[owner] = max(biggest[owner], (ammo.get(pid) or {}).get("mm") or 0)
    for t, pl in find(_torpedoes):
        for owner, pid, sid in _torpedoes(pl):
            launches[(owner, sid)].append((t, "torpedo", pid))

    def launch(key: tuple[int, int], landed_at: float) -> tuple[str, int] | None:
        fit = [(t, k, pid) for t, k, pid in launches.get(key, ())
               if 0 <= landed_at - t <= (SHELL_FLIGHT_S if k == "shell" else TORP_RUN_S)]
        return max(fit)[1:] if fit else None

    landed: list[tuple[float, int, int]] = []  # (time, owner, shot id)
    for t, pl in find(_kills):
        landed.extend((t, owner, sid) for owner, sid in _kills(pl))

    hits: list[Hit] = []
    torped: dict[int, float] = {}
    for t, pl in damage_calls:
        for attacker, dmg in _damages(pl):
            if dmg <= 0:
                continue
            near = [launch((o, sid), kt) for kt, o, sid in landed
                    if o == attacker and HIT_WINDOW_S[0] <= kt - t <= HIT_WINDOW_S[1]]
            ship = ships.get(attacker)
            plane = bool(ship and ship.ship_id in carriers)
            if not near:
                kind = "flooding" if attacker in torped and t - torped[attacker] <= FLOOD_AFTER_TORP_S else "fire"
                hits.append(Hit(t, attacker, dmg, kind))
                continue
            if any(n and n[0] == "torpedo" for n in near):
                torped[attacker] = t
                hits.append(Hit(t, attacker, dmg, "aircraft" if plane else "torpedoes"))
                continue
            shells = [ammo.get(n[1], {"type": "shell", "mm": None, "alpha": 0}) for n in near if n]
            if not shells:  # it landed, but we never saw it fired: a plane's weapon or an unseen salvo
                hits.append(Hit(t, attacker, dmg, "aircraft" if plane else "shells"))
                continue
            a = max(shells, key=lambda s: s.get("alpha") or 0)
            kind, mm = a.get("type") or "shell", a.get("mm")
            if mm and biggest[attacker] and mm < SECONDARY_RATIO * biggest[attacker]:
                kind = "secondaries"
            hits.append(Hit(t, attacker, dmg, kind, mm))
    # Fire ticks repeat one value; an HE shell landing nearby can't make them hits.
    groups: dict[tuple[int, int], list[Hit]] = defaultdict(list)
    for h in hits:
        groups[(h.attacker, round(h.damage))].append(h)
    for g in groups.values():
        dot = [h for h in g if h.kind in ("fire", "flooding")]
        if len(g) >= 3 and len(dot) * 2 >= len(g):
            kind = Counter(h.kind for h in dot).most_common(1)[0][0]
            for h in g:
                h.kind, h.mm = kind, None
    return hits, ships


# ---------------------------------------------------------------- the debrief


def _k(x: float) -> str:
    return f"{x / 1000:.1f}k" if x >= 1000 else f"{x:.0f}"


def _kind_label(kind: str, mm: int | None) -> str:
    if kind in ("AP", "HE", "SAP") and mm:
        return f"{mm} mm {kind}"
    return kind


def category(cls: str | None, kind: str) -> str:
    """The lesson bucket: 'BB AP', 'DD torpedoes', 'fire'."""
    if kind in ("fire", "flooding"):
        return kind
    return f"{cls or '?'} {kind}"


def build_debrief(roster: Roster, hits: list[Hit], ships: dict[int, Ship], registry, our_name: str | None = None,
                  map_name: str | None = None, source: str | None = None, game_dir: Path | None = None) -> dict:
    """What hurt us this battle: totals by ship and by damage type, and a few lines for the card."""
    from .operations import bot_label

    def who(entity: int) -> tuple[str, str | None]:
        s = ships.get(entity)
        info = registry.get(s.ship_id) if s else None
        label = bot_label(s.key, game_dir) if s and s.key else None
        return (info.name if info else label or "an unidentified ship"), (info.class_short if info else None)

    total = sum(h.damage for h in hits)
    by_ship: dict[int, list[Hit]] = defaultdict(list)
    for h in hits:
        by_ship[h.attacker].append(h)
    sources = []
    for entity, hs in sorted(by_ship.items(), key=lambda kv: -sum(h.damage for h in kv[1])):
        name, cls = who(entity)
        kinds: dict[str, list] = {}
        for h in hs:
            label = _kind_label(h.kind, h.mm)
            k = kinds.setdefault(label, [0.0, 0])
            k[0] += h.damage
            k[1] += 1
        sources.append({
            "ship": name, "cls": cls, "enemy": entity not in ships or ships[entity].enemy,
            "damage": round(sum(h.damage for h in hs)),
            "types": [{"type": t, "damage": round(d), "hits": n} for t, (d, n) in sorted(kinds.items(), key=lambda kv: -kv[1][0])],
        })
    cats: Counter[str] = Counter()
    for h in hits:
        cats[category(who(h.attacker)[1], h.kind)] += h.damage
    by_type = [{"type": c, "damage": round(d), "share": round(d / total, 2) if total else 0} for c, d in cats.most_common()]
    lines = [] if hits else ["No damage taken."]
    if by_type:
        lines.append("Most of it: " + ", ".join(f"{t['type']} {t['share']:.0%}" for t in by_type[:3]) + ".")
    for s in sources[:3]:
        parts = ", ".join(f"{t['type']} {_k(t['damage'])}" for t in s["types"][:3])
        lines.append(f"{s['ship']}{'' if s['enemy'] else ' (ally)'}: {_k(s['damage'])} ({parts}).")
    return {
        "ship": our_name or roster.our_ship_label, "map": map_name, "started": roster.date_time, "source": source,
        "taken": round(total), "hits": len(hits), "sources": sources[:6], "by_type": by_type[:6], "lines": lines,
    }


@dataclass
class Analysis:
    """A finished replay, read once: the debrief card plus what the after-action report needs."""
    card: dict
    roster: Roster
    hits: list[Hit]
    ships: dict[int, Ship]
    stream: bytes
    map_entry: object | None = None  # maps.MapEntry, when known


def analyse_file(path: Path, registry, game_dir: Path | None, maps=None) -> Analysis:
    """Read one finished replay: the debrief card, every hit we took, and the packet stream."""
    from .arena import load_roster
    from .replay import read_stream

    if path.name == "temp.wowsreplay":
        raise ValueError("only finished replays are debriefed")
    roster = load_roster(path)
    info = registry.by_index(roster.our_ship_index)
    mk = maps.get(roster.map_name.removeprefix("spaces/")) if maps else None
    carriers = {sid for sid, i in registry.ships.items() if i.class_short == "CV"}
    stream = read_stream(path)
    hits, ships = read_hits(stream, roster, ammo_table(game_dir), carriers)
    card = build_debrief(roster, hits, ships, registry, info.name if info else None,
                         mk.name if mk else roster.map_name.removeprefix("spaces/"), path.name, game_dir)
    return Analysis(card, roster, hits, ships, stream, mk)


def debrief_file(path: Path, registry, game_dir: Path | None, maps=None) -> dict:
    """The debrief for one finished replay."""
    return analyse_file(path, registry, game_dir, maps).card


# ---------------------------------------------------------------- lessons per ship


def _lessons_path(ship: str, directory: Path) -> Path:
    return directory / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', ship)}.yaml"


def load_lessons(ship: str, directory: Path = LESSONS_DIR) -> list[dict]:
    path = _lessons_path(ship, directory)
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return []
    return [b for b in data.get("battles") or [] if isinstance(b, dict)]


_lessons_lock = threading.Lock()


def remember(debrief: dict, directory: Path = LESSONS_DIR) -> bool:
    """Add one battle's damage to the ship's lessons file. False if it took no damage or is known."""
    if not debrief.get("taken") or not debrief.get("ship"):
        return False
    record = {
        "replay": debrief.get("source"), "started": debrief.get("started"), "map": debrief.get("map"),
        "taken": debrief["taken"],
        "by_type": {t["type"]: t["damage"] for t in debrief["by_type"]},
        "by_ship": {s["ship"]: s["damage"] for s in debrief["sources"] if s["enemy"]},
    }
    with _lessons_lock:
        battles = load_lessons(debrief["ship"], directory)
        if any(b.get("replay") == record["replay"] and b.get("started") == record["started"] for b in battles):
            return False
        battles = sorted([record, *battles], key=lambda b: _when(b.get("started")) or datetime.min, reverse=True)[:KEEP_BATTLES]
        directory.mkdir(parents=True, exist_ok=True)
        out = {"ship": debrief["ship"], "battles": battles}
        _lessons_path(debrief["ship"], directory).write_text(
            LESSONS_HEADER + yaml.safe_dump(out, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
    return True


def remember_aar(ship: str | None, replay: str | None, started: str | None, report: dict,
                 directory: Path = LESSONS_DIR) -> bool:
    """Add an after-action report's conclusions to that battle in the ship's lessons file.

    The next briefing in this ship then gets the lesson (see ``relevant``). False if the battle
    isn't in the file (it took no damage) or the report has nothing to keep."""
    if not ship or not (report.get("lesson") or report.get("cost")):
        return False
    keep = {k: v for k, v in {
        "lesson": report.get("lesson") or None,
        "cost": [c for c in report.get("cost") or []][:3] or None,
        "xo_call": (report.get("meta") or {}).get("verdict"),
        "model": report.get("model"),
    }.items() if v}
    with _lessons_lock:
        battles = load_lessons(ship, directory)
        for b in battles:
            if b.get("replay") == replay and b.get("started") == started:
                if b.get("aar") == keep:
                    return False
                b["aar"] = keep
                break
        else:
            return False
        out = {"ship": ship, "battles": battles}
        _lessons_path(ship, directory).write_text(
            LESSONS_HEADER + yaml.safe_dump(out, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
    return True


def _when(started: str | None) -> datetime | None:
    try:
        return datetime.strptime(started or "", "%d.%m.%Y %H:%M:%S")
    except ValueError:
        return None


def relevant(ship: str | None, enemies: list[dict], started: str | None = None,
             directory: Path = LESSONS_DIR, limit: int = 5) -> list[str]:
    """Lines for the next briefing in this ship: what has hurt it most, against this lineup.

    Only battles before ``started`` count, so a briefing never learns from its own battle."""
    if not ship:
        return []
    now = _when(started)
    past = [b for b in load_lessons(ship, directory)
            if not (now and (_when(b.get("started")) or datetime.min) >= now) and b.get("taken")]
    if not past:
        return []
    present = {e.get("cls") for e in enemies}
    names = {e.get("name") for e in enemies}
    taken = sum(b["taken"] for b in past)
    cats: Counter[str] = Counter()
    for b in past:
        cats.update(b.get("by_type") or {})
    # A bucket matters this battle if this lineup can deal it (fire and flooding: anyone).
    live = [(c, d) for c, d in cats.most_common() if c in ("fire", "flooding") or c.split(" ")[0] in present]
    out = []
    if live and taken:
        n = len(past)
        out.append(f"Damage you took in your last {n} battle{'s' if n > 1 else ''} in {ship}: "
                   + ", ".join(f"{c} {d / taken:.0%}" for c, d in live[:3]) + ".")
    # The after-action reports' conclusions, newest first (past is newest first).
    said = set()
    for b in past:
        lesson = (b.get("aar") or {}).get("lesson")
        if lesson and lesson not in said and len(said) < 2:
            said.add(lesson)
            out.append(f"After-action lesson ({b.get('map') or 'last battle'}): {lesson}")
    seen: dict[str, list] = {}
    for b in past:
        for name, d in (b.get("by_ship") or {}).items():
            if name in names:
                s = seen.setdefault(name, [0, 0, b.get("map")])
                s[0] += d
                s[1] += 1
    for name, (d, n, where) in sorted(seen.items(), key=lambda kv: -kv[1][0] / kv[1][1])[:2]:
        avg = d / n
        if avg >= 2000:
            out.append(f"{name} has done {_k(avg)} to you per battle" + (f" ({n} battles)." if n > 1 else f" (last time on {where})."))
    return out[:limit]
