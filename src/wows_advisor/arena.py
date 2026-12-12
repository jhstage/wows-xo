"""Read the arena roster the client writes when a battle loads.

Two sources carry the same JSON:
- ``tempArenaInfo.json`` in the replays folder, present only while a battle is loaded;
- the header of every ``.wowsreplay`` file, which makes past battles usable as test data.

The roster carries player names and numeric ``shipId`` values, not ship names. Only our
own ship arrives named (``playerVehicle``, e.g. ``PVSB018-Ipiranga``); every other ship
is resolved through the ship registry (see ``registry.py``).
"""

from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

ARENA_FILENAME = "tempArenaInfo.json"

RELATION_SELF = 0
RELATION_ALLY = 1
RELATION_ENEMY = 2


class ArenaReadError(Exception):
    pass


@dataclass(frozen=True)
class Vehicle:
    player: str
    ship_id: int
    relation: int
    vehicle_id: int

    @property
    def is_bot(self) -> bool:
        # Co-op and operation bots are named like ":IJN_Bot_Name:".
        return self.player.startswith(":") and self.player.endswith(":")


@dataclass
class Roster:
    map_name: str
    game_type: str
    match_group: str
    scenario: str
    players_per_team: int
    date_time: str
    client_version: str
    our_player: str
    our_ship_index: str  # e.g. "PVSB018"; matches the registry's ship_id_str
    our_ship_label: str  # e.g. "Ipiranga", from playerVehicle
    ours: Vehicle
    allies: list[Vehicle] = field(default_factory=list)  # excludes us
    enemies: list[Vehicle] = field(default_factory=list)
    duration_s: int | None = None  # the battle timer, e.g. 1200 for a 20-minute battle

    @property
    def key(self) -> tuple[str, str, str]:
        """Identifies one battle, so the watcher handles each battle once. The player's name is hashed, so
        the key (shown in the page's links and logs) doesn't spell it out."""
        return (self.date_time, player_tag(self.our_player), self.our_ship_index)


def player_tag(name: str) -> str:
    """A short, stable stand-in for a player's name: the first 8 hex digits of its SHA-256."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def read_arena_info(path: Path) -> dict:
    """Return the arena JSON from a tempArenaInfo.json or a .wowsreplay file."""
    path = Path(path)
    try:
        if path.suffix.lower() == ".wowsreplay":
            with path.open("rb") as fh:
                header = fh.read(12)
                if len(header) < 12:
                    raise ArenaReadError(f"{path.name}: truncated replay header")
                _magic, _blocks, length = struct.unpack("<III", header)
                return json.loads(fh.read(length))
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ArenaReadError(f"{path.name}: {exc}") from exc


def parse_roster(info: dict) -> Roster:
    try:
        vehicles = [
            Vehicle(
                player=v.get("name", ""),
                ship_id=int(v["shipId"]),
                relation=int(v["relation"]),
                vehicle_id=int(v.get("id", 0)),
            )
            for v in info["vehicles"]
        ]
        ours = next(v for v in vehicles if v.relation == RELATION_SELF)
    except (KeyError, TypeError, ValueError, StopIteration) as exc:
        raise ArenaReadError(f"unexpected arena JSON: {exc!r}") from exc

    player_vehicle = info.get("playerVehicle", "")
    index, _, label = player_vehicle.partition("-")

    map_name = info.get("mapDisplayName") or info.get("mapName", "").removeprefix("spaces/")

    return Roster(
        map_name=map_name,
        game_type=info.get("gameType", ""),
        match_group=info.get("matchGroup", ""),
        scenario=info.get("scenario", ""),
        players_per_team=int(info.get("playersPerTeam", 0)),
        date_time=info.get("dateTime", ""),
        client_version=info.get("clientVersionFromExe", ""),
        our_player=info.get("playerName", ours.player),
        our_ship_index=index,
        our_ship_label=label.replace("-", " "),
        ours=ours,
        allies=[v for v in vehicles if v.relation == RELATION_ALLY],
        enemies=[v for v in vehicles if v.relation == RELATION_ENEMY],
        duration_s=int(info.get("duration") or info.get("battleDuration") or 0) or None,
    )


def load_roster(path: Path) -> Roster:
    return parse_roster(read_arena_info(path))


def latest_replay(replays_dir: Path) -> Path | None:
    replays = sorted(Path(replays_dir).glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime)
    return replays[-1] if replays else None
