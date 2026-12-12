"""Practise drills built from the hits: who, what range, which minute, and a number to beat."""

from wows_advisor import aar, drills, growth

CLASSES = {"Kitakaze": "DD", "Z-52": "DD", "Tone": "CA", "Azuma": "CA", "Harugumo": "DD", "Alsace": "BB"}


def battle(by_type: dict, big_hits: list[str] | None = None, *, hits: list[dict] | None = None, by_ship=(),
           sunk_how: str | None = None, ship: str = "Ignacio Allende", started: str = "08.12.2026 20:58:12") -> dict:
    meta = {"taken": sum(by_type.values()), "dealt": 50000, "by_type": by_type, "sunk": bool(sunk_how),
            "sunk_how": sunk_how}
    if hits is not None:
        meta["big_hits"] = hits
    return {"ship": ship, "started": started, "map": "Naval Station Newport", "meta": meta,
            "facts": {"big_hits": big_hits or [], "damage_taken": {"by_ship": list(by_ship)}}}


KITAKAZE = ("6:48 Kitakaze: 100 mm HE 24.3k (39 hits), we were bow-in to it (8°) at 7.0 km, "
            "at 99% of our top speed, in C")


def test_a_gunboat_destroyer_charged_bow_in():
    r = battle({"DD HE": 30100, "CA HE": 11700}, [KITAKAZE],
               by_ship=["Kitakaze: 24.9k (100 mm HE 24.3k, torpedoes 609)", "Z-52: 5.7k (128 mm HE 5.7k)"])
    d = drills.for_battle(r, CLASSES)
    assert d["threat"] == "DD HE"
    assert d["action"] == ("From 6:00 on, when Kitakaze and Z-52 are spotted inside 9 km, make them your first target "
                           "or turn away and open the range; you sailed at them bow-in at 99% speed and took 24.3k")
    assert d["evidence"] == ("30.1k of DD HE; worst: Kitakaze 100 mm HE 24.3k (39 hits), at 7.0 km, 6:48, "
                             "bow-in at 99% speed, in C")
    assert d["target"] == "Next battle: under 15.0k of DD HE (this time 30.1k)"


def test_structured_hits_read_the_same_as_the_text():
    text = battle({"DD HE": 30100}, [KITAKAZE])
    structured = battle({"DD HE": 30100}, hits=[{"clock": 408, "ship": "Kitakaze", "cls": "DD", "kind": "100 mm HE",
                                                 "damage": 24300, "n": 39, "aspect": "bow-in", "km": 7.0,
                                                 "speed": 99, "region": "C"}])
    assert drills.for_battle(text, CLASSES) == drills.for_battle(structured, {})  # the record's own class


def test_torpedo_range_is_never_the_impact_distance():
    """A torpedo that hits at 0.7 km was launched much further out: warn from a torpedo range."""
    r = battle({"DD torpedoes": 20500}, ["1:35 Harugumo: torpedoes 20.5k, we were stern-on to it (170°) at 0.7 km, "
                                         "at 28% of our top speed, in S"], sunk_how="DD torpedoes")
    d = drills.for_battle(r, CLASSES)
    assert d["action"].startswith("From 1:00 on, when Harugumo is within 8 km and you can't see it, turn or change "
                                  "speed every 20 s")
    assert d["action"].endswith("toward where it was last seen") and ", 1 sinking" in d["evidence"]


def test_cruiser_he_is_about_range_not_angle():
    r = battle({"CA HE": 15400}, [
        "6:14 Tone: 203 mm HE 4.4k (2 hits), we were angled to it (46°) at 3.9 km, at 96% of our top speed, in C",
        "5:59 Tone: 203 mm HE 3.3k, we were bow-in to it (27°) at 6.3 km, at 84% of our top speed, in C",
        "5:15 Tone: 203 mm HE 3.3k, we were broadside to it (74°) at 11.7 km, at 76% of our top speed, in C"])
    d = drills.for_battle(r, CLASSES)
    assert d["action"] == ("HE from Tone ignores your angle, so range is the lever: the big hits came at 3.9, 6.3 "
                           "and 11.7 km. Fight it from past 10 km, and inside that turn away after 2 salvos or break "
                           "line of sight")


def test_small_damage_is_not_worth_a_drill():
    assert drills.for_battle(battle({"BB secondaries": 580, "fire": 290}), CLASSES) is None
    # 6k is a lot alone, but not when it is a sliver of a 60k battle.
    r = battle({"CA HE": 54000, "BB AP": 6000}, [
        "3:00 Alsace: 380 mm AP 6.0k, we were broadside to it (91°) at 12.0 km, at 80% of our top speed"])
    assert drills.build({"Ignacio Allende": [r]}, CLASSES) == []  # and the CA HE has no hit to say where


def test_the_night_ranks_repeated_damage_and_sinkings_and_links_the_goal(tmp_path):
    a = battle({"DD torpedoes": 20000}, ["2:00 Harugumo: torpedoes 20.0k, we were angled to it (50°) at 2.0 km"],
               sunk_how="DD torpedoes", started="08.12.2026 20:00:00")
    b = battle({"CA HE": 9000, "DD torpedoes": 6000}, [
        "4:00 Tone: 203 mm HE 4.0k (2 hits), we were angled to it (46°) at 5.0 km"], started="08.12.2026 20:20:00")
    goals = {"Ignacio Allende": [{"key": "torpedoes", "text": "Damage taken from torpedoes: 74% over your last 2 "
                                                             "battles; goal ≤ 45% (standard 15%)"}]}
    ds = drills.build({"Ignacio Allende": [a, b]}, CLASSES, {"Ignacio Allende": ["20:00 X", "20:20 Y"]}, goals)
    assert [d["threat"] for d in ds] == ["DD torpedoes", "CA HE"]
    assert ds[0]["evidence"].startswith("26.0k of DD torpedoes in 2 of 2 battles, 1 sinking; worst: 20:00 X: Harugumo")
    assert ds[0]["target"].startswith("Goal: Damage taken from torpedoes: 74%")
    assert ds[1]["target"] == "Next session: under 2.0k of CA HE per battle (tonight 4.5k per battle)"
    assert drills.line(ds[1]).startswith("Ignacio Allende, CA HE: HE from Tone ignores your angle")


def test_unknown_class_is_named_by_weapon():
    r = battle({"? HE": 60000}, ["9:24 Deluge: 305 mm SAP 9.7k, we were broadside to it (88°) at 8.6 km"])
    assert drills.for_battle(r, {})["threat"] == "HE"


def test_a_lesson_that_recites_a_drill_gives_way_to_the_hits():
    record = {"goal_check": [], "drill": {"action": "Keep Alsace out past 12 km: the secondaries hit you at 10.4 km"}}
    dropped: list[str] = []
    lesson = aar._lesson("Apply the drill: below half health, step back behind the second line.", record, dropped)
    assert lesson == "Keep Alsace out past 12 km: the secondaries hit you at 10.4 km."
    assert "recites a drill" in dropped[0]
    assert aar._lesson("", record, []) == lesson  # empty: the same


def test_the_briefing_gets_the_drills_of_recent_battles(tmp_path):
    for i, stamp in enumerate(("20:00:00", "20:20:00")):
        r = battle({"DD HE": 30100}, [KITAKAZE], started=f"08.12.2026 {stamp}",
                   by_ship=["Kitakaze: 24.9k (100 mm HE 24.3k, torpedoes 609)"])
        aar.save(f"r{i}.wowsreplay", r, tmp_path)
    g = growth.for_battle("Ignacio Allende", ["Kitakaze"], "08.12.2026 21:00:00", tmp_path, CLASSES)
    d = g["drills"][0]
    assert d["threat"] == "DD HE" and d["action"].startswith("From 6:00 on, when Kitakaze is spotted inside 9 km")
    assert d["target"] == "This battle: under 15.0k of DD HE per battle (last 2 30.1k per battle)"
    assert d["line"].startswith("Ignacio Allende, DD HE: ") and "Last 2 battles: 60.2k of DD HE in 2 of 2 battles" in d["line"]


def test_by_type_groups_ships_of_a_type_and_falls_back_to_class():
    from wows_advisor import drills

    def rec(by_ship, taken):
        return {"meta": {"taken": taken}, "facts": {"damage_taken": {"by_ship": by_ship}}}

    rs = [rec(["Kitakaze: 12k (100 mm HE 12k)", "Mystery: 6k (torpedoes 6k)"], 20000),
          rec(["Harugumo: 9k (127 mm HE 9k)", "Ally (ally): 5k (AP 5k)"], 12000)]
    ps = drills.type_patterns("Cruisers", rs, {"Mystery": "DD"}, {"Kitakaze": "gunboat destroyer",
                                                                  "Harugumo": "gunboat destroyer"})
    assert [(p.key, p.damage, len(p.battles)) for p in ps] == [("gunboat destroyer HE", 21000, 2), ("DD torpedoes", 6000, 1)]
    gun = ps[0]
    assert gun.kind == "gunboat destroyer" and gun.cls == "DD" and gun.label == "gunboat destroyer HE"
    assert drills.evidence(gun, 2).startswith("21.0k of gunboat destroyer HE (Kitakaze, Harugumo) in 2 of 2 battles")
    assert ps[1].kind is None and ps[1].cls == "DD"
