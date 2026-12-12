from pathlib import Path

import yaml

from wows_advisor.advice import build_report, render_text
from wows_advisor.arena import load_roster
from wows_advisor.knowledge import load_knowledge, stub_for, validate
from wows_advisor.registry import ShipInfo, ShipRegistry

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def test_template_is_valid():
    data = yaml.safe_load((ROOT / "knowledge" / "_template.yaml").read_text(encoding="utf-8"))
    assert validate(data, "_template.yaml") == []


def test_validation_catches_mistakes():
    errors = validate(
        {
            "ship": "PX1",
            "name": "X",
            "class": "Cruiser",
            "armor": {"citadel": "tall", "bow_mm": "25"},
            "firepower": {"shells": ["HE", "APCR"]},
            "threat": {"DD": 5},
            "consumables": [{"name": "radar", "range": 10}],
            "speed": 30,
        },
        "x.yaml",
    )
    joined = "\n".join(errors)
    for needle in ("class 'Cruiser'", "armor.citadel", "armor.bow_mm", "APCR", "threat.DD", "`range`", "`speed`"):
        assert needle in joined


def test_class_from_index():
    from wows_advisor.registry import class_from_index

    assert class_from_index("PVSB018") == "BB"
    assert class_from_index("PGSC106") == "CA"
    assert class_from_index("PVSD014") == "DD"
    assert class_from_index("PXSC999") == "CA"
    assert class_from_index("garbage") is None


def test_stub_is_valid():
    assert validate(yaml.safe_load(stub_for("PGSC106", "Nürnberg", "CA")), "stub") == []
    assert validate(yaml.safe_load(stub_for("PVSB018", "Ipiranga", None)), "stub") == []


def test_report_joins_registry_and_knowledge(tmp_path):
    roster = load_roster(FIXTURES / "arena_random.json")
    radar_id = roster.enemies[0].ship_id
    registry = ShipRegistry(
        {
            roster.ours.ship_id: ShipInfo(roster.ours.ship_id, "PVSB018", "Ipiranga", 8, "Battleship", "pan_america"),
            radar_id: ShipInfo(radar_id, "PZZC001", "Radar Cruiser", 8, "Cruiser", "x"),
        }
    )
    kb_dir = tmp_path / "ships"
    kb_dir.mkdir()
    (kb_dir / "radar.yaml").write_text(
        "ship: PZZC001\nname: Radar Cruiser\nclass: CA\n"
        "consumables:\n  - name: radar\n    range_km: 10.0\nthreat:\n  BB: 3\n",
        encoding="utf-8",
    )
    kb = load_knowledge(kb_dir)
    assert not kb.errors

    report = build_report(roster, registry, kb)
    text = render_text(report)
    assert report.enemies[0].name == "Radar Cruiser"
    assert "Enemy radar: Radar Cruiser (10 km)" in report.flags
    assert "Severe threat to a BB: Radar Cruiser" in report.flags
    assert report.unresolved == len(roster.allies) + len(roster.enemies) - 1
    assert "You: Ipiranga (PVSB018)" in text
