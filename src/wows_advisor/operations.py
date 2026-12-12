"""Operations and other scripted battles: what the XO knows about them.

PvP maps are mirror images, so one team's start predicts the other's (layouts.py). Operations
are not: the enemy arrives in scripted waves, and tempArenaInfo.json lists only our team. The
script is the same every run, so it is learned from your *finished* replays of it:

- each enemy bot, by its script name (e.g. ``IDS_OP_01_03_EN_11``): its ship, when its wave
  spawns, and when and where it was first spotted (compass bearing and distance from our spawn);
- the friendly bots (ships to escort or protect);
- the operation's name and objective, from the game's English text files.

During a battle nothing about the enemy is read from the live stream: the timeline shown in an
operation comes only from earlier runs. knowledge/operations/<scenario>.yaml holds what was
learned; ``learn-layouts`` and the feed (after each battle) keep it current.
"""

from __future__ import annotations

import io
import math
import pickle
import re
import struct
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from .config import PROJECT_ROOT
from .replay import ENTITY_CREATE, METRES_PER_UNIT, VEHICLE, packets, read_layout, read_stream

OPS_DIR = PROJECT_ROOT / "knowledge" / "operations"
HEADER = (
    "# Learned from your finished replays of this operation (learn-layouts, and the feed after\n"
    "# each battle). spawn_s: seconds after the battle loads that the ship joins the battle;\n"
    "# seen_s and seen: when and where it was first spotted, from your spawn. Averages over runs.\n"
    "# spawn and at: our team's start and the first sighting, in world units of 30 m (x east,\n"
    "# z north, (0, 0) the map center), for drawing on the minimap.\n"
)
KEY_ORDER = ("scenario", "map", "name", "goal", "about", "runs", "run_keys", "spawn", "friendly", "enemies")
WAVE_GAP_S = 30  # enemies first spotted within this many seconds of each other are one wave

# Keys of a bot's row in the arena's player lists (game 15.11). Rows are pickled lists of
# (key, value) pairs; humans and bots use different key sets.
BOT_NAME, BOT_ENTITY, BOT_SHIP, BOT_TEAM = 20, 25, 26, 28
PLAYER_TEAM = 0  # in operations the players' side is team 0


class _Opaque:
    """Stands in for any game class a pickle names, so nothing from the replay is executed."""

    def __init__(self, *args, **kwargs):
        pass

    def __setstate__(self, state):
        pass


class _SafeUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        return _Opaque


def _bot_rows(body: bytes) -> list[dict]:
    """Bot rows from one method call's pickled arguments (empty if it carries none)."""
    out: list[dict] = []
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
            name = d.get(BOT_NAME)
            if isinstance(name, str) and name.startswith("IDS_") and isinstance(d.get(BOT_SHIP), int):
                out.append(d)
    return out


@dataclass
class Bot:
    key: str  # script name, e.g. IDS_OP_01_03_EN_11
    team: int
    entity_id: int
    ship_id: int
    spawn_s: float  # when the battle announced it
    seen_s: float | None = None  # first spotted (its entity created on our client)
    seen_at: tuple[float, float] | None = None


@dataclass
class OperationRun:
    scenario: str
    map_name: str
    spawn: tuple[float, float] | None
    bots: list[Bot] = field(default_factory=list)

    @property
    def enemy_team(self) -> int:
        return 1 - PLAYER_TEAM


def read_run(stream: bytes, scenario: str, map_name: str) -> OperationRun:
    """Bots, their wave times and first sightings, from a finished replay's packet stream."""
    layout = read_layout(stream)
    run = OperationRun(scenario, map_name, layout.spawn_center)
    by_entity: dict[int, Bot] = {}
    for kind, t, body in packets(stream):
        if kind == ENTITY_CREATE and len(body) >= 26:
            eid, etype = struct.unpack_from("<iH", body, 0)
            bot = by_entity.get(eid)
            if etype == VEHICLE and bot and bot.seen_s is None:
                x, _y, z = struct.unpack_from("<3f", body, 14)
                bot.seen_s, bot.seen_at = t, (x, z)
        elif kind == 0x08 and b"IDS_" in body:
            for d in _bot_rows(body):
                eid = d.get(BOT_ENTITY)
                if not isinstance(eid, int) or eid in by_entity:
                    continue
                bot = Bot(d[BOT_NAME], int(d.get(BOT_TEAM) or 0), eid, d[BOT_SHIP], t)
                by_entity[eid] = bot
                run.bots.append(bot)
    return run


def run_from_file(path: Path) -> OperationRun:
    from .arena import load_roster

    roster = load_roster(path)
    return read_run(read_stream(path), roster.scenario, roster.map_name)


# ---------------------------------------------------------------- game text


@lru_cache(maxsize=1)
def _catalog(game_dir: str) -> dict[str, str]:
    """English strings from the game's global.mo (gettext catalog), {} if not found."""
    from .gamefiles import latest_build

    try:
        mo = (latest_build(Path(game_dir)) / "res" / "texts" / "en" / "LC_MESSAGES" / "global.mo").read_bytes()
        _magic, _rev, n, keys_at, values_at = struct.unpack_from("<5I", mo, 0)
    except (OSError, FileNotFoundError, struct.error):
        return {}
    cat = {}
    for i in range(n):
        kl, ko = struct.unpack_from("<II", mo, keys_at + i * 8)
        vl, vo = struct.unpack_from("<II", mo, values_at + i * 8)
        cat[mo[ko:ko + kl].decode("utf-8", "replace")] = mo[vo:vo + vl].decode("utf-8", "replace")
    return cat


def texts(scenario: str, game_dir: Path | None) -> dict[str, str]:
    """{name, goal, about} for a scenario, from the game's own text, as far as it has them."""
    cat = _catalog(str(game_dir)) if game_dir else {}
    s = scenario.upper()
    base = re.sub(r"_(EASY|MEDIUM|HARD|HIGH_LVL.*)$", "", s)
    def first(*keys):
        return next((cat[k] for k in keys if cat.get(k)), None)
    return {k: v for k, v in {
        "name": first(f"IDS_SCENARIO_{s}", f"IDS_{s}_NAME", f"IDS_SCENARIO_{base}", f"IDS_{base}_NAME",
                      f"IDS_{s}", f"IDS_{base}_HIGH_LVL_FLAGSHIPS_DROP_NAME"),
        "goal": first(f"IDS_{s}_GOAL", f"IDS_{base}_GOAL", f"IDS_{s}_TASK"),
        "about": first(f"IDS_{s}_DESCRIPTION", f"IDS_{base}_DESCRIPTION"),
    }.items() if v}


def bot_label(key: str, game_dir: Path | None) -> str | None:
    return (_catalog(str(game_dir)) if game_dir else {}).get(key)


# ---------------------------------------------------------------- store

_write_lock = threading.Lock()


def _bearing(origin: tuple[float, float], point: tuple[float, float]) -> str:
    """ "NE 12 km": compass direction and distance from origin (north = +z)."""
    dx, dz = point[0] - origin[0], point[1] - origin[1]
    km = math.hypot(dx, dz) * METRES_PER_UNIT / 1000
    if km < 1.5:
        return "at your spawn"
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return f"{names[round(math.degrees(math.atan2(dx, dz)) / 45) % 8]} {km:.0f} km"


def _path(scenario: str, directory: Path) -> Path:
    return directory / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', scenario)}.yaml"


def family(scenario: str) -> str:
    """The scenario without its difficulty or tier bracket: same script, different ships."""
    return re.sub(r"_(?:EASY|MEDIUM|HARD|HIGH)(?:_LVL.*)?$|_\d+LVL$", "", scenario, flags=re.I)


def load_intel(scenario: str, directory: Path | None = None) -> tuple[dict | None, bool]:
    """(intel, exact): this scenario's file, else one of another difficulty of the same
    operation (exact=False: same waves and timing, different ships)."""
    directory = directory or OPS_DIR
    data = load(scenario, directory)
    if data:
        return data, True
    if directory.is_dir():
        fam = family(scenario)
        for path in sorted(directory.glob("*.yaml")):
            other = load(path.stem, directory)
            if other and other.get("scenario") and family(other["scenario"]) == fam:
                return other, False
    return None, False


LIKELY_TIERS = 1  # enemies within this many tiers of our ship count as "at your tier"
LIKELY_MIN_OPS, LIKELY_MIN_SHIPS = 2, 8  # less than this is too thin to call a pattern


def elsewhere(scenario: str, tier: int, directory: Path | None = None) -> tuple[list[dict], int]:
    """(enemies, operations): every enemy learned in *other* operations within LIKELY_TIERS of
    ``tier``, and how many operations they came from. For a first run, before this operation's
    own lineup is known: what operations at this tier have sent at you, not what this one will."""
    directory = directory or OPS_DIR
    if not directory.is_dir() or not tier:
        return [], 0
    fam, seen, ships = family(scenario), set(), []
    for path in sorted(directory.glob("*.yaml")):
        data = load(path.stem, directory)
        other = family(data["scenario"]) if data and data.get("scenario") else None
        if not other or other == fam or other in seen:  # one difficulty per operation, so none counts twice
            continue
        near = [e for e in data.get("enemies") or []
                if e.get("tier") and abs(int(e["tier"]) - tier) <= LIKELY_TIERS]
        if near:
            seen.add(other)
            ships.extend(near)
    return ships, len(seen)


def load(scenario: str, directory: Path = OPS_DIR) -> dict | None:
    path = _path(scenario, directory)
    if not scenario or not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None


def _avg(old: float | None, new: float | None, n: int) -> float | None:
    if new is None:
        return old
    if old is None:
        return round(new)
    return round((old * n + new) / (n + 1))


def _avg_xz(old, new: tuple[float, float] | None, n: int) -> list[int] | None:
    """A point averaged over runs, as [x, z] in world units."""
    if new is None:
        return old
    if not old or n <= 0:
        return [round(new[0]), round(new[1])]
    return [round((old[0] * n + new[0]) / (n + 1)), round((old[1] * n + new[1]) / (n + 1))]


def _backfill(data: dict, run: OperationRun) -> bool:
    """Positions from a run already counted, for files learned before positions were kept."""
    changed = False
    if run.spawn and not data.get("spawn"):
        data["spawn"] = _avg_xz(None, run.spawn, 0)
        changed = True
    enemies = {e["key"]: e for e in data.get("enemies") or []}
    for bot in run.bots:
        e = enemies.get(bot.key)
        if e is not None and bot.seen_at and not e.get("at"):
            e["at"] = _avg_xz(None, bot.seen_at, 0)
            changed = True
    return changed


class _Point(list):
    """[x, z], written on one line."""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(_Point, lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True))


def _write(path: Path, data: dict) -> None:
    ordered = {k: data[k] for k in KEY_ORDER if k in data}
    ordered.update({k: v for k, v in data.items() if k not in ordered})
    if ordered.get("spawn"):
        ordered["spawn"] = _Point(ordered["spawn"])
    ordered["enemies"] = [{**e, "at": _Point(e["at"])} if e.get("at") else e for e in ordered.get("enemies") or []]
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.dump(ordered, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=110)
    path.write_text(HEADER + text, encoding="utf-8")


def learn(run: OperationRun, registry=None, game_dir: Path | None = None, directory: Path = OPS_DIR,
          key: str | None = None) -> bool:
    """Merge one finished run into the operation's file. ``key`` dedupes runs (the battle key).

    A run already counted only fills in positions the file lacks."""
    if not run.bots:
        return False
    path = _path(run.scenario, directory)
    with _write_lock:
        data = load(run.scenario, directory) or {}
        seen_runs = data.get("run_keys") or []
        if key and key in seen_runs:
            if _backfill(data, run):
                _write(path, data)
                return True
            return False
        n = int(data.get("runs") or 0)
        data.update({"scenario": run.scenario, "map": run.map_name, **texts(run.scenario, game_dir)})
        data["runs"] = n + 1
        if key:
            data["run_keys"] = (seen_runs + [key])[-20:]
        spawn = _avg_xz(data.get("spawn"), run.spawn, n)
        if spawn:
            data["spawn"] = spawn

        def ship(bot: Bot) -> dict:
            info = registry.get(bot.ship_id) if registry else None
            out = {"key": bot.key, "ship_id": bot.ship_id}
            label = bot_label(bot.key, game_dir)
            if label:
                out["label"] = label
            if info:
                out.update({"ship": info.name, "cls": info.class_short, "tier": info.tier})
            return out

        friendly = {f["key"]: f for f in data.get("friendly") or []}
        enemies = {e["key"]: e for e in data.get("enemies") or []}
        for bot in run.bots:
            if bot.team != run.enemy_team:
                friendly.setdefault(bot.key, ship(bot))
                continue
            e = enemies.get(bot.key) or {**ship(bot), "runs": 0}
            k = int(e.get("runs") or 0)
            e["spawn_s"] = _avg(e.get("spawn_s"), bot.spawn_s, k)
            e["seen_s"] = _avg(e.get("seen_s"), bot.seen_s, k)
            if bot.seen_at and run.spawn:
                e["seen"] = _bearing(run.spawn, bot.seen_at)
            at = _avg_xz(e.get("at"), bot.seen_at, k)
            if at:
                e["at"] = at
            e["runs"] = k + 1
            enemies[bot.key] = e
        data["friendly"] = list(friendly.values())
        data["enemies"] = sorted(enemies.values(), key=lambda e: (e.get("spawn_s") or 0, e["key"]))
        _write(path, data)
        return True


def contact_s(enemy: dict) -> float:
    """When this enemy usually shows up: first spotted, else when it spawned."""
    return enemy.get("seen_s") if enemy.get("seen_s") is not None else enemy.get("spawn_s") or 0


def waves(enemies: list[dict]) -> list[list[dict]]:
    """Enemies grouped into waves of contact: ships first spotted close together in time.

    Ships placed at the start can stay out of sight for minutes, so contact time, not spawn
    time, is what the captain plans around.
    """
    out: list[list[dict]] = []
    for e in sorted(enemies, key=contact_s):
        if out and contact_s(e) - contact_s(out[-1][0]) <= WAVE_GAP_S:
            out[-1].append(e)
        else:
            out.append([e])
    return out


def is_scripted(roster) -> bool:
    """Operations and events: battles whose enemy is not (fully) in the roster at load."""
    from .layouts import mode_key

    return roster.game_type in ("PVEBattle", "EventBattle") or not mode_key(roster.scenario)
