import json

from wows_advisor import growth, roles
from wows_advisor.llm import concrete, no_intel, threat_lines, typed


def test_game_archetype_wins_over_the_estimate():
    r = roles.role("PJSD219", "DD", {"firepower": {"reload_s": 6.0}}, {"PJSD219": "DD_Art"})
    assert r["label"] == "gunboat destroyer" and not r["estimated"]
    assert "shoot it first" in r["note"]


def test_estimates_for_ships_the_game_leaves_undefined():
    gun = {"firepower": {"reload_s": 2.8}, "torpedoes": {"range_km": 10}}
    torp = {"firepower": {"reload_s": 5.0}, "torpedoes": {"range_km": 12}}
    assert roles.estimate("DD", gun) == "DD_Art"
    assert roles.estimate("DD", torp) == "DD_Auxiliary"
    assert roles.estimate("DD", {"firepower": {"reload_s": 4.0}, "torpedoes": {"range_km": 8}}) == "DD_Hybrid"
    assert roles.estimate("CA", {"firepower": {"main_caliber_mm": 152, "reload_s": 6},
                                 "consumables": [{"name": "radar", "range_km": 9.0}]}) == "CA_Controller"
    assert roles.estimate("CA", {"firepower": {"main_caliber_mm": 155, "reload_s": 6}}) == "CA_Spammer"
    assert roles.estimate("CA", {"firepower": {"main_caliber_mm": 203, "reload_s": 12}}) == "CA_Hybrid"
    assert roles.estimate("BB", {"firepower": {"range_km": 23}}) == "BB_Far"
    # With no numbers at all, the class alone.
    assert roles.estimate("DD", {}) == "DD" and roles.estimate("BB", {}) == "BB"
    assert roles.role(None, "DD", {}, {})["label"] == "destroyer"
    assert roles.role(None, "?", {}, {}) is None and roles.LABEL_CLASS["cruiser"] == "CA"


def test_radar_is_named_on_any_class():
    kb = {"consumables": [{"name": "radar", "range_km": 7.5}]}
    r = roles.role("X", "DD", kb, {"X": "DD_Hybrid"})
    assert r["radar_km"] == 7.5 and "radar (7.5 km)" in r["note"]
    assert "carries radar" not in roles.role("Y", "CA", kb, {"Y": "CA_Controller"})["note"]  # its label says so


def _battle(*enemies):
    return {"enemies": [{"name": n, "cls": c, "tier": 10, "threat": t,
                         "role": {"label": label, "note": "n"} if label else None,
                         "all_facts": [{"text": f"{n} sees you first: you're spotted at 9.9 km"}]}
                        for n, c, label, t in enemies]}


def test_typed_names_the_type_once_and_corrects_wrong_ones():
    b = _battle(("Harugumo", "DD", "gunboat destroyer", 3), ("Kitakaze", "DD", "gunboat destroyer", 3),
                ("Adatara", "BB", "long-range battleship", 2))
    seen = set()
    lines = typed(["Harugumo and Kitakaze see us first.", "Watch Adatara (mid-range battleship).",
                   "Then sink Harugumo."], b, seen)
    assert lines[0] == "Harugumo (gunboat destroyer) and Kitakaze (gunboat destroyer) see us first."
    assert lines[1] == "Watch Adatara (long-range battleship)."
    assert lines[2] == "Then sink Harugumo."  # once is enough
    assert typed(["Kitakaze, a gunboat destroyer, waits in C."], b, set())[0].count("gunboat") == 1


def test_a_type_in_this_battle_makes_a_line_concrete():
    b = _battle(("Kitakaze", "DD", "gunboat destroyer", 3))
    assert concrete("Deal with the gunboat destroyer first.", b)
    assert not concrete("Deal with destroyers first.", b)


def test_threat_lines_name_the_ship_and_its_type():
    b = _battle(("Kitakaze", "DD", "gunboat destroyer", 3), ("Mystery", "?", None, 3))
    assert threat_lines(b) == ["Kitakaze (gunboat destroyer): kitakaze sees you first: you're spotted at 9.9 km"]


def test_no_intel_when_the_ships_are_unknown():
    unknown = {"enemies": [{"name": f"ship #{i}", "cls": "?", "tier": None} for i in range(12)]}
    assert "No intel for this mode" in no_intel(unknown)
    assert no_intel(_battle(("Kitakaze", "DD", "gunboat destroyer", 3))) is None


def test_record_against_the_types_in_this_lineup(tmp_path):
    def aar(name, started, by_ship):
        (tmp_path / f"{name}.json").write_text(json.dumps({
            "ship": "Takahashi", "started": started, "map": "Trident", "meta": {"taken": 1},
            "facts": {"damage_taken": {"by_ship": by_ship}}}), encoding="utf-8")

    aar("a", "07.12.2026 22:00:00", ["Harugumo: 12k (HE 12k)", "Yamato: 20k (AP 20k)"])
    aar("b", "08.12.2026 19:00:00", ["Kitakaze: 6.5k (HE 5k, torpedoes 1.5k)", "Ally (ally): 2k (AP 2k)"])
    types = {"Harugumo": "gunboat destroyer", "Kitakaze": "gunboat destroyer", "Yamato": "long-range battleship"}
    vt = growth.record_vs_types("Takahashi", types, {"gunboat destroyer": 2}, directory=tmp_path)
    assert vt == [{"type": "gunboat destroyer", "damage": 18500, "battles": 2, "of": 2,
                   "ships": ["Harugumo", "Kitakaze"]}]
    assert growth.type_line(vt[0]).startswith("Gunboat destroyers: 18.5k damage to you in 2 of your last 2")


def test_latex_from_small_models_is_made_plain():
    from wows_advisor.llm import _clean

    assert _clean(r"Cut torpedo damage from 39% to $\le 25\%$ by turning.", {"enemies": []}, 30) \
        == "Cut torpedo damage from 39% to ≤25% by turning."
