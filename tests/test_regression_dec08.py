"""The 13 battles of 8 Dec 2026, run back through the advisor: the done-when checks of docs/goals.md.

The fixtures (tests/fixtures/dec08, built by scripts/make_fixtures.py) hold each battle's roster with
the players' names taken out, its debrief and its after-action facts, and the game's archetype for
the ships in them, so these run without the game installed.
"""

import json
from pathlib import Path

import pytest

from wows_advisor import aar, coach, drills, llm, operations, roles, voice
from wows_advisor.advice import build_report, report_to_dict
from wows_advisor.arena import parse_roster
from wows_advisor.knowledge import load_knowledge
from wows_advisor.registry import ShipRegistry

FIX = Path(__file__).parent / "fixtures" / "dec08"
BATTLES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIX.glob("2026*.json"))}
TABLE = json.loads((FIX / "roles.json").read_text(encoding="utf-8"))
REG = ShipRegistry.load()
KB = load_knowledge()


@pytest.fixture(autouse=True)
def game_roles(monkeypatch):
    monkeypatch.setattr(roles, "_table", TABLE)
    # The operations' timelines as they were frozen with the fixtures, not the player's own learned files.
    monkeypatch.setattr(operations, "OPS_DIR", FIX / "operations")


def fixture(part: str) -> dict:
    return next(v for k, v in BATTLES.items() if part in k)


def card(fx: dict) -> dict:
    return report_to_dict(build_report(parse_roster(fx["arena"]), REG, KB), "replay")


def event(fx: dict) -> bool:
    return fx["arena"].get("gameType") == "EventBattle"


def short(fx: dict) -> dict:
    """The after-action report's three measured lines, from the fixture's inputs."""
    d, rec = fx["debrief"], fx["record"]
    worth = aar.costs_worth(d["sources"], d["taken"])
    kinds = {e["name"]: e.get("role") for e in card(fx)["enemies"]}
    trouble = aar.trouble_of(worth[0], kinds.get(worth[0]["ship"])) if worth else None
    drill = drills.for_battle(rec, {}, [])
    return aar.short(rec["meta"], trouble, drill, d["taken"], rec["facts"]["battle"])


class Model:
    """A model that names the top threat without its type: the advisor adds it."""

    model = "fake"

    def __init__(self, ship: str):
        self.ship, self.calls = ship, 0

    def check(self):
        pass

    def chat(self, system, user, schema, **kw):
        self.calls += 1
        return {"briefing": [f"{self.ship} is the first threat at 8 km.", "Hold the C cap for 3 minutes."],
                "keys": [f"Sink {self.ship} before 5:00."], "targets": [{"ship": self.ship, "why": "it spots you"}],
                "opening": "", "watch": "", "goal": ""}


def test_there_are_thirteen_battles_and_no_player_names():
    assert len(BATTLES) == 13
    for fx in BATTLES.values():
        names = {v["name"] for v in fx["arena"]["vehicles"]}
        assert all(n == "Captain" or n.startswith(("Player", "IDS_", ":")) for n in names)
        assert fx["arena"]["playerName"] == "Captain"


def test_every_identified_enemy_carries_a_type_outside_events():
    for name, fx in BATTLES.items():
        if event(fx):
            continue
        enemies = [e for e in card(fx)["enemies"] if e["cls"] != "?"]  # not in the registry: nothing to type
        assert enemies and all(e.get("role") for e in enemies), name


def test_every_briefing_names_its_threats_by_type():
    for name, fx in BATTLES.items():
        b = card(fx)
        if event(fx):
            continue
        top = next(e for e in b["enemies"] if e.get("role"))
        xo = llm.brief(b, Model(top["name"]))
        label = top["role"]["label"]
        assert f"{top['name']} ({label})" in xo["briefing"][0], name
        assert xo["targets"][0]["type"] == label, name
        assert all(f"({e['role']['label']})" in line for line in llm.threat_lines(b)
                   for e in b["enemies"] if e.get("role") and line.startswith(e["name"] + " (")), name


def test_horrors_of_the_abyss_says_there_is_no_intel():
    events = [fx for fx in BATTLES.values() if event(fx)]
    assert len(events) == 2
    for fx in events:
        b = card(fx)
        assert llm.no_intel(b)
        model = Model("nobody")
        xo = llm.brief(b, model)
        assert xo["no_intel"] and model.calls == 0 and xo["briefing"][0].startswith("No intel for this mode")
        assert voice.online_line(b) == "XO online. No intel for this mode."
        assert voice.target_line(b) is None


def test_santander_reads_clean():
    fx = fixture("212051_PVSC109-Santander")
    assert fx["debrief"]["taken"] == 870
    assert aar.costs_worth(fx["debrief"]["sources"], fx["debrief"]["taken"]) == []
    s = short(fx)
    assert s["clean"] and s["trouble"] == "Clean battle: only 870 taken in all. Nothing to change."
    assert s["drill"] is None


def test_newport_names_kitakaze_as_a_gunboat_destroyer():
    fx = fixture("205812_PVSC108-Ignacio-Allende_s02_Naval_Defense")
    kitakaze = next(e for e in card(fx)["enemies"] if e["name"] == "Kitakaze")
    assert kitakaze["role"]["label"] == "gunboat destroyer"
    s = short(fx)
    assert s["trouble"].startswith("Kitakaze gave you the most trouble: 24.9k (100 mm HE). It's a gunboat destroyer:")
    assert "Kitakaze" in s["drill"] and "9 km" in s["drill"]


def test_the_night_report_drills_by_class_against_type():
    records = [fx["record"] for fx in BATTLES.values()]
    types = roles.labels_by_name(REG, KB, TABLE)
    path = coach.write_session(records, Path(pytest.importorskip("tempfile").mkdtemp()),
                               classes={i.name: i.class_short for i in REG.ships.values()}, types=types)
    md = path.read_text(encoding="utf-8")
    practise = md.split("## Practise next time")[1].split("##")[0]
    assert "1. Cruisers, high-firepower cruiser HE: HE from high-firepower cruisers ignores your angle" in practise
    assert "Cruisers, gunboat destroyer torpedoes: From 1:00 on, when gunboat destroyers are within 8 km" in practise
    assert "(Harugumo, Kitakaze)" in practise  # the ships, as examples only
