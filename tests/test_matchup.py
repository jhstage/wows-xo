from pathlib import Path

from wows_advisor.knowledge import ShipKnowledge
from wows_advisor.matchup import Side, assess, built_concealment


def side(name, cls, tier, **sections):
    data = {"ship": name, "name": name, "class": cls, **sections}
    return Side(name, cls, tier, ShipKnowledge(name, name, data, Path(f"{name}.yaml")))


BB = side(
    "Our BB", "BB", 8,
    armor={"bow_mm": 32},
    firepower={"main_caliber_mm": 356, "shells": ["AP", "HE"], "he_pen_mm": 59, "reload_s": 33, "range_km": 18.7},
    concealment={"surface_km": 15.2},
)
DD = side(
    "Their DD", "DD", 8,
    armor={"bow_mm": 19},
    firepower={"main_caliber_mm": 127, "shells": ["AP", "HE"], "he_pen_mm": 21, "reload_s": 3.3, "range_km": 11.6},
    torpedoes={"range_km": 9.2, "speed_kt": 55, "detect_km": 1.1},
    concealment={"surface_km": 7.2},
    consumables=[{"name": "smoke"}],
)


def texts(m):
    return [f.text for f in m.facts]


def test_built_concealment_applies_camo_skill_and_module():
    assert built_concealment(15.2, 8) == 11.9  # x0.97 x0.9 x0.9
    assert built_concealment(15.2, 7) == 13.3  # no module slot below tier VIII
    assert built_concealment(None, 8) is None


def test_destroyer_against_battleship_is_relative_and_specific():
    m = assess(DD, BB)
    assert m.scored and m.threat >= 2
    joined = "\n".join(texts(m))
    assert "spotted at ~11.9 km, it only at ~5.7 km" in joined
    assert "Can torp you unspotted" in joined and "~8 s to react" in joined
    assert "can't get through your 32 mm ends" in joined  # 21 mm HE vs 32 mm plating
    assert "You outrange it by 7.1 km" in joined


def test_overmatch_and_range_between_battleships():
    big = side(
        "Big BB", "BB", 9,
        firepower={"main_caliber_mm": 460, "shells": ["AP", "HE"], "he_pen_mm": 76, "range_km": 23.9},
        armor={"bow_mm": 32},
        concealment={"surface_km": 16.0},
    )
    m = assess(big, BB)
    joined = "\n".join(texts(m))
    assert "Its 460 mm AP overmatches your 32 mm bow" in joined
    assert "Outranges you by 5.2 km" in joined
    assert "Its HE" not in joined  # battleship HE always pens plating: not worth a line
    assert m.threat == 3


def test_radar_matters_to_a_destroyer_not_a_battleship():
    cruiser = side(
        "Radar CA", "CA", 8,
        firepower={"main_caliber_mm": 152, "shells": ["AP", "HE"], "he_pen_mm": 30, "reload_s": 7.5, "range_km": 14},
        consumables=[{"name": "radar", "range_km": 10.0}],
        concealment={"surface_km": 11.0},
    )
    assert any("Radar 10 km" in t for t in texts(assess(cruiser, DD)))
    assert not any("Radar" in t for t in texts(assess(cruiser, BB)))


def test_deep_water_torps_cannot_hit_a_destroyer():
    deep = side("Deep BB", "BB", 8, firepower={"range_km": 20}, torpedoes={"range_km": 8, "speed_kt": 60, "deep_water": True})
    assert any("pass under you" in t for t in texts(assess(deep, DD)))


def test_missing_knowledge_falls_back_to_class_rule():
    cv = side("A CV", "CV", 8, threat={"BB": 2})
    m = assess(cv, BB)
    assert m.threat == 2 and not m.scored
    unknown = Side("Unknown", "CA", 8, None)
    assert assess(unknown, BB).threat is None
