"""Turn a night's replays into regression fixtures, with every player's name taken out.

    .venv\\Scripts\\python.exe scripts\\make_fixtures.py --date 2026-12-08 --name dec08

Writes tests/fixtures/<name>/<replay stem>.json per battle and roles.json (the game's archetype for
the ships in them, so the tests run without the game installed). Each battle file holds:

- arena: the roster as the replay header gives it, cut to what parse_roster reads. Our own name
  becomes "Captain", other players "Player1", "Player2"...; bot labels ("IDS_...", ":Kriti:") stay;
- debrief: who dealt what to us (ships only);
- record: the after-action facts and meta (no model-written text but the XO's briefing lines).

It refuses to write a fixture that still holds any of the night's player names.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wows_advisor import aar, coach, debrief, roles  # noqa: E402
from wows_advisor.advice import build_report, report_to_dict  # noqa: E402
from wows_advisor.arena import parse_roster, read_arena_info  # noqa: E402
from wows_advisor.config import load_config  # noqa: E402
from wows_advisor.gamefiles import game_dir_from_replays  # noqa: E402
from wows_advisor.knowledge import load_knowledge  # noqa: E402
from wows_advisor.maps import load_maps  # noqa: E402
from wows_advisor.registry import ShipRegistry  # noqa: E402
from wows_advisor.replay import layout_from_file  # noqa: E402

ARENA_KEYS = ("vehicles", "playerVehicle", "mapDisplayName", "mapName", "gameType", "matchGroup", "scenario",
              "playersPerTeam", "dateTime", "clientVersionFromExe", "duration", "battleDuration")
RECORD_KEYS = ("ship", "started", "map", "replay", "facts", "meta", "goal_check")


def is_bot(name: str) -> bool:
    """Operation bots carry script names (IDS_...), co-op bots their ship's name in colons."""
    return name.startswith("IDS_") or (name.startswith(":") and name.endswith(":"))


def scrub_arena(info: dict) -> tuple[dict, set[str]]:
    """The arena cut to what the advisor reads, players renamed. Returns it and the names taken out."""
    out = {k: info[k] for k in ARENA_KEYS if k in info}
    names: set[str] = set()
    n = 0
    vehicles = []
    for v in info.get("vehicles") or []:
        name = v.get("name", "")
        if v.get("relation") == 0:
            new = "Captain"
        elif is_bot(name):
            new = name
        else:
            n += 1
            new = f"Player{n}"
        if new != name and name:
            names.add(name)
        vehicles.append({"shipId": v["shipId"], "relation": v["relation"], "id": v.get("id", 0), "name": new})
    out["vehicles"] = vehicles
    out["playerName"] = "Captain"
    if info.get("playerName"):
        names.add(info["playerName"])
    return out, names


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="the night to take (YYYY-MM-DD); default: the latest")
    ap.add_argument("--name", required=True, help="folder under tests/fixtures")
    args = ap.parse_args()

    cfg = load_config()
    replays = cfg.replays_dir
    day = date.fromisoformat(args.date) if args.date else None
    paths = coach.session_replays(replays, day=day)
    if not paths:
        sys.exit("No replays for that night.")
    game = game_dir_from_replays(replays)
    registry, kb, maps = ShipRegistry.load(), load_knowledge(), load_maps()
    table = roles.table(game, wait=True)
    out_dir = ROOT / "tests" / "fixtures" / args.name
    out_dir.mkdir(parents=True, exist_ok=True)

    every_name: set[str] = set()
    files: dict[Path, str] = {}
    indices: set[str] = set()
    for path in paths:
        raw = read_arena_info(path)
        arena, names = scrub_arena(raw)
        every_name |= names
        roster = parse_roster(raw)
        try:
            layout = layout_from_file(path)
        except (OSError, ValueError):
            layout = None
        battle = report_to_dict(build_report(roster, registry, kb, maps, layout, game), "replay")
        an = debrief.analyse_file(path, registry, game, maps)
        record = aar.build_facts(an, battle, registry, game)
        card = an.card
        fixture = {
            "arena": arena,
            "debrief": {k: card[k] for k in ("ship", "map", "started", "taken", "hits", "sources", "by_type")},
            "record": {**{k: record.get(k) for k in RECORD_KEYS if k in record}, "ship": card["ship"],
                       "started": card["started"], "map": card["map"], "replay": path.name},
        }
        for v in arena["vehicles"]:
            info = registry.get(int(v["shipId"]))
            if info:
                indices.add(info.index)
        for e in battle["enemies"]:  # operation waves add ships that weren't on the roster at load
            if e.get("expected"):
                info = next((i for i in registry.ships.values() if i.name == e["name"]), None)
                if info:
                    indices.add(info.index)
        for s in card["sources"]:
            info = next((i for i in registry.ships.values() if i.name == s["ship"]), None)
            if info:
                indices.add(info.index)
        files[out_dir / f"{path.stem}.json"] = json.dumps(fixture, ensure_ascii=False, indent=1)

    # Each operation's learned timeline, frozen with the battles (no briefing text, no replay names), so
    # the tests don't depend on the player's own knowledge/operations.
    from wows_advisor import operations
    import yaml
    for scenario in sorted({json.loads(t)["arena"].get("scenario") for p, t in files.items()} - {None, ""}):
        intel, _exact = operations.load_intel(scenario)
        if intel:
            src = operations._path(intel["scenario"], operations.OPS_DIR)
            d = yaml.safe_load(src.read_text(encoding="utf-8"))
            d.pop("about", None)
            d.pop("run_keys", None)
            files[out_dir / "operations" / src.name] = yaml.safe_dump(d, sort_keys=False, allow_unicode=True)
    files[out_dir / "roles.json"] = json.dumps({i: table[i] for i in sorted(indices) if i in table}, indent=1)
    # No player's name may survive, anywhere (bot labels were kept on purpose).
    for p, text in files.items():
        for name in every_name:
            if len(name) >= 3 and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text):
                sys.exit(f"Refusing to write {p.name}: it still holds a player's name.")
    for p, text in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n", encoding="utf-8")
    print(f"Wrote {len(files) - 1} battles and roles.json to {out_dir.relative_to(ROOT)} "
          f"({len(every_name)} player names taken out)")


if __name__ == "__main__":
    main()
