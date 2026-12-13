from types import SimpleNamespace as NS

from wows_advisor import orders
from wows_advisor.matchup import Fact, Matchup
from wows_advisor.voice import plan, spoken


def kb(radar=None):
    return NS(consumable=lambda name: {"range_km": radar} if name == "radar" and radar else None)


def ship(name, cls, threat, facts=(), conceal=None, radar=None):
    return NS(name=name, cls=cls, threat=threat, kb=kb(radar), info=None,
              matchup=Matchup(facts=list(facts), threat=threat, scored=True, conceal_km=conceal))


def report(us, enemies, allies=(), scenario_duration=1200):
    return NS(us=us, enemies=list(enemies), allies=list(allies), our_cls=us.cls, roles={}, operation=None,
              roster=NS(duration_s=scenario_duration))


def test_a_radar_cruiser_hunts_the_destroyers_its_radar_beats(monkeypatch):
    monkeypatch.setattr(orders, "_role_key", lambda row, table: "CA_Controller" if row.name == "Us" else None)
    us = ship("Us", "CA", None, radar=10)
    enemies = [
        ship("Kitakaze", "DD", 3, [Fact("", "danger", 1.0, cat="spotting")], conceal=6.1),
        ship("Shimakaze", "DD", 2, [Fact("", "danger", 0.5, cat="torps")], conceal=5.8),
        ship("Yamato", "BB", 3, [Fact("", "danger", 1.0, cat="ap_bow")]),
        ship("Atlanta", "CA", 2, [Fact("", "danger", 1.0, cat="he")]),
        ship("Smolensk", "CA", 2, [Fact("", "danger", 1.0, cat="he")]),
    ]
    o = orders.build(report(us, enemies, allies=[ship("Ally DD", "DD", None)]))
    assert o["job"] == "Destroyer hunter" and o["win"] == "Their 2 DDs die by 10:30"
    # Even the destroyer that threatens us most is a hunt target: our radar out-sees it.
    assert [h["ship"] for h in o["hunt"]] == ["Kitakaze", "Shimakaze"]
    assert o["hunt"][0]["why"] == "radar beats its 6.1 km"
    assert o["meet"][0] == {"ship": "Yamato", "do": "angle away and kite", "threat": 3}
    assert all(m["ship"] not in ("Kitakaze", "Shimakaze") for m in o["meet"])
    # Times in the game's own countdown.
    assert [p["left"] for p in o["phases"]] == ["20:00", "16:00", "5:00"]
    assert [p["from_s"] for p in o["phases"]] == [30, 270, 930]


def test_two_ships_of_one_name_are_one_order(monkeypatch):
    monkeypatch.setattr(orders, "_role_key", lambda row, table: None)
    us = ship("Us", "BB", None)
    twins = [ship("Tokachi", "BB", 1, [Fact("", "advantage", -0.5, cat="range")]) for _ in range(2)]
    o = orders.build(report(us, twins))
    assert [h["ship"] for h in o["hunt"]] == ["Tokachi"]


def test_the_voice_says_each_phase_order_as_it_begins():
    battle = {"duration_s": 1200, "enemies": [{"name": "Yamato", "cls": "BB", "tier": 10, "role": {"key": "BB_Far"}}],
              "orders": {"job": "Destroyer hunter", "phases": [
                  {"name": "Opening", "order": "Follow your DDs to the caps", "from_s": 30},
                  {"name": "Mid", "order": "Radar their DDs out of caps", "from_s": 270},
                  {"name": "Endgame", "order": "Hold caps, keep cover", "from_s": 930}]}}
    said = {c.id: (c.at_s, c.text) for c in plan(battle, ())}
    assert said["orders-opening"] == (30, "Orders: Destroyer hunter. Follow your destroyers to the caps.")
    assert said["orders-mid"] == (270, "Mid game. Radar their destroyers out of caps.")
    assert said["orders-endgame"] == (930, "Endgame. Hold caps, keep cover.")
    assert spoken("Stay in AA groups") == "Stay in A A groups"
