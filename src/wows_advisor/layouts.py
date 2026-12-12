"""Cap circles and spawn sides per map and mode, learned from replays.

knowledge/layouts/<space>.yaml holds, per game mode, the caps (position, radius, starting
owner) and the spawn centers our team has had there. ``learn-layouts`` fills it from the
replays folder; the feed adds each live battle as it starts.

Coordinates are world units of 30 m: x grows east, z grows north, (0, 0) is the map center.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import PROJECT_ROOT
from .replay import METRES_PER_UNIT, Cap, Layout, enemy_spawn, layout_from_file, our_team

LAYOUT_DIR = PROJECT_ROOT / "knowledge" / "layouts"
HEADER = (
    "# Learned from your replays (learn-layouts, and the feed at each battle start).\n"
    "# World units of 30 m: x east, z north, (0, 0) the map center. Cap team = starting owner\n"
    "# (0 or 1; null = neutral). spawns = our team's center at the start, one per battle.\n"
)
SPAWNS_KEPT = 20
SAME_SPAWN = 5.0  # world units: the same spawn seen twice (e.g. a replay and its live file)

_write_lock = threading.Lock()


def mode_key(scenario: str) -> str | None:
    """The layout family of a scenario: ``domination_3point_coop`` -> ``domination_3point``.

    None for operations, events and other scenarios whose layout is not a PvP map mode.
    """
    s = (scenario or "").lower()
    m = re.match(r"(domination_\dpoint|domination|standart|standard|epicenter|armsrace)", s)
    if not m:
        return None
    return "standard" if m.group(1) == "standart" else m.group(1)


@dataclass
class LearnedMode:
    caps: list[Cap] = field(default_factory=list)
    spawns: list[tuple[float, float]] = field(default_factory=list)


def _path(space: str, directory: Path) -> Path:
    """The map's file: one plain name in the folder, whatever the replay calls the map."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", space.removeprefix("spaces/")).strip(".") or "_"
    return directory / f"{name}.yaml"


def load(space: str, scenario: str, directory: Path = LAYOUT_DIR) -> LearnedMode | None:
    key = mode_key(scenario)
    path = _path(space, directory)
    if not key or not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return None
    entry = (data.get("modes") or {}).get(key)
    if not entry:
        return None
    caps = [Cap(0, float(c["x"]), float(c["z"]), float(c["radius"]),
                index=ord(c["letter"]) - ord("A"), team=c.get("team")) for c in entry.get("caps") or []]
    return LearnedMode(caps, [(float(x), float(z)) for x, z in entry.get("spawns") or []])


def learn(space: str, scenario: str, layout: Layout, directory: Path = LAYOUT_DIR) -> bool:
    """Merge one battle's layout into the store; True if anything new was recorded."""
    key = mode_key(scenario)
    spawn = layout.spawn_center
    if not key or (not layout.caps and spawn is None):
        return False
    path = _path(space, directory)
    with _write_lock:
        data = {}
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                return False  # don't overwrite a file someone broke by hand
        modes = data.setdefault("modes", {})
        entry = modes.setdefault(key, {})
        before = repr(entry)
        if layout.caps:
            entry["caps"] = [{"letter": c.letter, "x": round(c.x), "z": round(c.z), "radius": round(c.radius),
                              "team": c.team} for c in layout.caps]
        spawns = entry.setdefault("spawns", [])
        if spawn and all(abs(spawn[0] - x) + abs(spawn[1] - z) > SAME_SPAWN for x, z in spawns):
            spawns.append([round(spawn[0]), round(spawn[1])])
            del spawns[:-SPAWNS_KEPT]
        if repr(entry) == before:
            return False
        out = {"space": space.removeprefix("spaces/"), "modes": dict(sorted(modes.items()))}
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + yaml.safe_dump(out, sort_keys=False, default_flow_style=None, width=110),
                        encoding="utf-8")
        return True


def learn_from_replays(replays_dir: Path, directory: Path = LAYOUT_DIR, log=print) -> int:
    from .arena import ArenaReadError, load_roster

    learned = 0
    for path in sorted(replays_dir.glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime):
        if path.name == "temp.wowsreplay":
            continue
        try:
            roster = load_roster(path)
            if not mode_key(roster.scenario):
                continue
            layout = layout_from_file(path)
        except (ArenaReadError, OSError, ValueError) as exc:
            log(f"  {path.name}: skipped ({exc})")
            continue
        if learn(roster.map_name, roster.scenario, layout, directory):
            learned += 1
            log(f"  {roster.map_name} {mode_key(roster.scenario)}: {len(layout.caps)} caps")
    return learned


# ---------------------------------------------------------------- one battle


@dataclass
class Sides:
    """Where things are in this battle, in world units."""

    caps: list[Cap]
    our_team: int | None = None
    us: tuple[float, float] | None = None  # our team's spawn center
    them: tuple[float, float] | None = None  # enemy spawn (mirrored from ours)
    me: tuple[float, float] | None = None  # our ship at the start
    live: bool = False  # from this battle's own stream, not only earlier battles

    def owner(self, cap: Cap) -> str | None:
        if cap.team is None or self.our_team is None:
            return None
        return "us" if cap.team == self.our_team else "them"

    def km(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 * METRES_PER_UNIT / 1000


def sides(space: str, scenario: str, live: Layout | None, directory: Path = LAYOUT_DIR) -> Sides | None:
    """Caps and spawn sides for this battle: its own start if read, else what earlier battles showed."""
    if not mode_key(scenario):
        return None  # operations: their zones are objectives, not caps
    learned = load(space, scenario, directory)
    caps = (live.caps if live and live.caps else None) or (learned.caps if learned else [])
    us = live.spawn_center if live else None
    if not caps and us is None:
        return None
    out = Sides(caps=caps, us=us, me=live.me if live else None, live=bool(live))
    if us is not None:
        out.our_team = our_team(caps, us)
        out.them = enemy_spawn(caps, us, learned.spawns if learned else [])
    return out
