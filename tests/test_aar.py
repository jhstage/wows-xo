import json
import struct

from test_debrief import ALSACE, AMMO, AVATAR, DD, REGISTRY, US, packet, roster, stream

from wows_advisor import aar, coach
from wows_advisor.debrief import Analysis, build_debrief, read_hits, relevant, remember
from wows_advisor.llm import OllamaClient

NAMES = {"Alsace", "Kléber", "Des Moines", "Yamato", "Black", "Z-46"}


def full_stream() -> bytes:
    """The debrief test's battle, plus our track, Alsace's position and two kills."""
    out = [stream()]
    # Our ship: still for the countdown, then north (yaw 0) at 2 world units a second.
    for i in range(0, 200):
        t = i * 0.5
        z = max(0.0, (t - 5) * 2)
        out.append(packet(aar.OWN_POSITION, t, struct.pack("<ii6f", US, 0, 0.0, 0.0, z, 0.0, 0.0, 0.0)))
    # Alsace, seen due east of us (9 km) while it fires.
    for t in (10.0, 11.0, 12.0, 13.0):
        body = struct.pack("<ii3f3f3f", ALSACE, 0, 300.0, 0.0, 15.0, 0, 0, 0, 0, 0, 0) + b"\x01"
        out.append(packet(aar.POSITION, t, body))
    kill = lambda t, killed, killer: packet(0x08, t, struct.pack("<iII", AVATAR, 83, 12) + struct.pack("<iiI", killed, killer, 3))
    out += [kill(65.0, DD, US), kill(95.0, US, ALSACE)]
    return b"".join(out)


def analysis() -> Analysis:
    data = full_stream()
    hits, ships = read_hits(data, roster(), AMMO)
    card = build_debrief(roster(), hits, ships, REGISTRY, "Takahashi", "Conquest", "x.wowsreplay")
    return Analysis(card, roster(), hits, ships, data)


def battle(xo: bool = True) -> dict:
    b = {"us": {"name": "Takahashi", "cls": "CA"}, "mode": "Co-op",
         "enemies": [{"name": "Alsace", "cls": "BB", "threat": 3,
                      "all_facts": [{"kind": "danger", "cat": "ap_bow", "text": "380 mm AP overmatches our bow"}]},
                     {"name": "Kléber", "cls": "DD", "threat": 2,
                      "all_facts": [{"kind": "danger", "cat": "torps", "text": "torpedoes"}]}]}
    if xo:
        b["xo"] = {"state": "ready", "briefing": ["Alsace decides it."], "targets": [{"ship": "Alsace", "why": "x"}],
                   "watch": "BB AP into your broadside: Alsace."}
    return b


class FakeClient(OllamaClient):
    def __init__(self, answer, model="fake"):
        super().__init__(model)
        self.answer, self.calls, self.keep_alive = answer, 0, None

    def check(self):
        pass

    def chat(self, system, user, schema, timeout=0, keep_alive=None, think=None, context=None):
        self.calls += 1
        self.keep_alive, self.context = keep_alive, context
        return self.answer(schema) if callable(self.answer) else self.answer


# ---------------------------------------------------------------- the facts


def test_facts_from_the_replay():
    rec = aar.build_facts(analysis(), battle(), REGISTRY)
    f, meta = rec["facts"], rec["meta"]
    assert f["our_ship"] == "Takahashi (CA)"
    assert f["battle"]["outcome"].startswith("sunk at") and f["battle"]["sunk_by"] == "Alsace"
    # The 380 mm AP landed while we were broadside to Alsace, 9 km off, at full speed.
    ap = next(h for h in f["big_hits"] if "380 mm AP" in h)
    assert "Alsace" in ap and "broadside to it (90°) at 9.0 km" in ap and "at 100% of our top speed" in ap
    assert "the shooter wasn't spotted" in next(h for h in f["big_hits"] if "torpedoes" in h)
    assert f["exposure"][0].startswith("100% of the gun damage")
    assert any("we sank Kléber" in line for line in f["timeline"])
    assert any("we were sunk by Alsace" in line for line in f["timeline"])
    assert meta["kills"] == ["Kléber"] and meta["sunk"] and meta["taken"] == 17056
    assert f["xo_check"]["verdict"] == "missed" and f["xo_check"]["top_damage"] == "DD torpedoes 53%"
    json.dumps(rec)


def test_briefing_verdicts():
    card = {"taken": 20000, "by_type": [{"type": "BB AP", "damage": 12000, "share": 0.6},
                                        {"type": "DD torpedoes", "damage": 8000, "share": 0.4}],
            "sources": [{"ship": "Alsace", "damage": 12000, "enemy": True}, {"ship": "Kléber", "damage": 8000, "enemy": True}]}
    assert aar.check_briefing(battle(), card)["verdict"] == "held"
    # The right ship, another weapon: partly.
    card2 = {**card, "by_type": [{"type": "BB secondaries", "damage": 12000, "share": 0.6},
                                 {"type": "DD torpedoes", "damage": 8000, "share": 0.4}]}
    check = aar.check_briefing(battle(), card2)
    assert check["verdict"] == "partly" and check["named_share"] == "60%"
    assert aar.briefing_line(check).startswith("The XO's call held in part: Alsace did 60%")
    assert aar.check_briefing(battle(), {**card, "taken": 900})["verdict"] == "untested"
    assert aar.check_briefing(battle(xo=False), card) is None


# ---------------------------------------------------------------- checking the model


def test_checker_allows_only_ships_and_numbers_from_the_facts():
    facts = {"a": "Z-46: 4.2k (128 mm HE 4.2k)", "b": "45% at 3:12", "c": "Alsace 12.5 km"}
    c = aar.Checker(facts, NAMES)
    assert c.problems("Z-46 did 4.2k with 128 mm HE.") == []  # the 46 in Z-46 is a name, not a number
    assert c.problems("Z-46 did 4,200 at 3:12, 45% of it.") == []
    assert c.problems("Yamato did 4.2k.") == ["ship Yamato"]
    assert c.problems("45% at 3:13.") == ["time 3:13"]
    assert c.problems("Alsace at 18.0 km.") == ["number 18"]
    assert c.problems("Black smoke at 3:12 hid you.") == []  # a ship name that is also a word
    assert c.problems("You turned and Black fired.") == ["ship Black"]
    dropped = []
    assert c.clean("Z-46 did 4.2k at 3:12, then Yamato fired from 18 km.", 30, dropped) == "Z-46 did 4.2k at 3:12."
    assert len(dropped) == 1 and "Yamato" in dropped[0]


def test_aar_drops_what_isnt_in_the_facts_and_fills_from_them():
    rec = aar.build_facts(analysis(), battle(), REGISTRY)
    answer = {
        "cost": ["Kléber's torpedoes did 9.0k, 53% of all you took; turn away from Kléber sooner.",
                 "Yamato did 20.0k with AP; keep islands between you and Yamato.",
                 "Alsace hit you 47 times at 31.5 km."],
        "worked": "You sank Kléber.",
        "xo_call": "The XO's call held: BB AP was the danger.",
        "lesson": "In Takahashi, turn away from destroyers before 9.0k of torpedoes lands.",
    }
    out = aar.write_aar(rec, FakeClient(answer), NAMES)
    assert out["cost"][0].startswith("Kléber's torpedoes did 9.0k, 53%")
    # Only the ships over the threshold are costs: Kléber 9.2k and Alsace 6.9k of 17.1k, not Alsace's 1.0k fire.
    assert len(out["cost"]) == 2 and out["filled"] == 1
    assert not any("Yamato" in c or "47" in c for c in out["cost"])
    assert any("Yamato" in d for d in out["dropped"])
    # It said "held" against a measured miss: replaced by the plain verdict.
    assert out["xo_call"].startswith("The XO's call missed")
    assert out["worked"] == "You sank Kléber." and out["lesson"].startswith("In Takahashi")


# ---------------------------------------------------------------- lessons and the coach


def test_aar_lesson_reaches_the_next_briefing(tmp_path):
    an = analysis()
    assert remember(an.card, tmp_path)
    from wows_advisor.debrief import remember_aar

    report = {"lesson": "Turn away from Kléber before its torpedoes land.", "cost": ["a"], "meta": {"verdict": "missed"}}
    assert remember_aar("Takahashi", "x.wowsreplay", an.card["started"], report, tmp_path)
    lines = relevant("Takahashi", [{"name": "Kléber", "cls": "DD"}], "08.12.2026 20:00:00", tmp_path)
    assert "After-action lesson (Conquest): Turn away from Kléber before its torpedoes land." in lines
    assert not remember_aar("Takahashi", "other.wowsreplay", "01.01.2026 00:00:00", report, tmp_path)


def test_coach_tiers_models_and_writes_the_session_report(tmp_path):
    state = {"game": True, "battle": True}
    aar_answer = {"cost": ["Kléber's torpedoes did 9.0k."] * 3, "worked": "You sank Kléber.",
                  "xo_call": "The XO's call missed: DD torpedoes were 53%.", "lesson": "Watch Kléber's torpedoes."}
    small = FakeClient(aar_answer, "small")
    big = FakeClient(aar_answer, "big")
    published, reports = {}, []
    replays = tmp_path / "replays"
    replays.mkdir()
    (replays / "x.wowsreplay").write_bytes(b"")
    an = analysis()
    remember(an.card, tmp_path / "lessons")
    c = coach.Coach(small, "big", registry_loader=lambda: REGISTRY, make_client=lambda m, u: big,
                    publish_aar=lambda key, a: published.__setitem__(key, a), publish_report=reports.append,
                    in_battle=lambda: state["battle"], is_game_running=lambda: state["game"],
                    aar_dir=tmp_path / "aar", reports_dir=tmp_path / "reports", lessons_dir=tmp_path / "lessons",
                    replays_dir=replays, coaching="long",
                    types_loader=lambda: {"Kléber": "gunboat destroyer", "Alsace": "brawling battleship"})
    c.after_battle("k", an, battle())
    assert published["k"]["state"] == "queued"
    c.step()  # a battle is loaded: the GPU is the game's
    assert small.calls == 0 and big.calls == 0
    state["battle"] = False
    c.step()  # back in port, game running: the small model writes it, and it waits for the big one
    assert small.calls == 1 and big.calls == 0
    assert published["k"]["model"] == "small" and published["k"]["upgrade"]
    assert c.pending() == 1 and "Watch Kléber" in (tmp_path / "lessons" / "Takahashi.yaml").read_text(encoding="utf-8")
    state["game"] = False
    c.step()  # the game closed: the big model rewrites it, then the night's report (measured: no model)
    assert published["k"]["model"] == "big" and not published["k"]["upgrade"] and big.keep_alive == coach.REPORT_KEEP_ALIVE
    assert c.pending() == 0
    md = next((tmp_path / "reports").glob("*-session.md")).read_text(encoding="utf-8")
    # By our class against the enemy type and weapon; the ship that dealt it is an example.
    drill = ("1. Cruisers, gunboat destroyer torpedoes: When gunboat destroyers are within 8 km and you can't see "
             "them, turn or change speed every 20 s, and never hold a straight course toward where they were last "
             "seen. Tonight: 9.0k of gunboat destroyer torpedoes (Kléber); worst: 21:42 Conquest (Takahashi): "
             "Kléber torpedoes 9.0k, 0:53. Goal: Damage taken from torpedoes: 53% over your last 1 battle in any "
             "ship; goal ≤ 35% (standard 15%).")  # the growth goal it serves, across all ships
    assert "## Practise next time" in md and drill in md
    assert "### Takahashi: 1 battle" in md and "Sunk 1 of 1" in md
    assert reports and reports[-1]["practise"][0] == drill[3:]
    assert ("2. Cruisers, brawling battleship AP: Inside 12 km of brawling battleships, stay within 30° of bow or "
            "stern and show broadside only right after they fire") in md
    assert published["k"]["practise"].startswith("Takahashi, DD torpedoes: When Kléber is within 8 km")
    assert aar.load("x.wowsreplay", tmp_path / "aar")["model"] == "big"
    c.step()  # nothing left
    assert big.calls == 1


def _coach(tmp_path, state, coaching, small, big=None):
    published = {}
    c = coach.Coach(small, "big" if big else None, registry_loader=lambda: REGISTRY,
                    make_client=lambda m, u: big, publish_aar=lambda key, a: published.__setitem__(key, a),
                    in_battle=lambda: False, is_game_running=lambda: state["game"], aar_dir=tmp_path / "aar",
                    reports_dir=tmp_path / "reports", lessons_dir=tmp_path / "lessons", coaching=coaching)
    return c, published


def test_short_then_long_keeps_the_gpu_free_until_the_game_closes(tmp_path):
    answer = {"cost": ["Kléber's torpedoes did 9.0k."], "worked": "You sank Kléber.",
              "xo_call": "The XO's call missed: DD torpedoes were 53%.", "lesson": "Watch Kléber's torpedoes."}
    small = FakeClient(answer, "small")
    state = {"game": True}
    c, published = _coach(tmp_path, state, "short-then-long", small)  # no bigger model installed
    c.after_battle("k", analysis(), battle())
    c.step()  # game running: the three measured lines, no model
    assert small.calls == 0 and published["k"]["length"] == "short" and published["k"]["upgrade"]
    assert published["k"]["short"]["trouble"].startswith("Kléber gave you the most trouble: 9.2k")
    assert c.pending() == 1
    state["game"] = False
    c.step()  # closed: the full report, on the only model there is
    assert small.calls == 1 and published["k"]["length"] == "long" and not published["k"]["upgrade"]
    assert c.pending() == 0


def test_short_coaching_never_calls_the_model(tmp_path):
    small = FakeClient({}, "small")
    state = {"game": False}
    c, published = _coach(tmp_path, state, "short", small)
    c.after_battle("k", analysis(), battle())
    c.step()
    assert small.calls == 0 and published["k"]["length"] == "short" and not published["k"]["upgrade"]
    assert c.pending() == 0


def test_a_clean_battle_says_so_and_lists_no_costs():
    from wows_advisor.aar import costs_worth, short

    sources = [{"ship": "Alsace", "enemy": True, "damage": 620, "types": [{"type": "380 mm AP", "damage": 620}]},
               {"ship": "Yodo", "enemy": True, "damage": 250, "types": [{"type": "fire", "damage": 250}]}]
    assert costs_worth(sources, 870) == []
    s = short({"sunk": False, "dealt": 52100, "kills": ["Yodo"]}, None, None, 870, {"outcome": "survived"})
    assert s["clean"] and s["verdict"] == "Survived; took 870, dealt 52.1k, sank Yodo."
    assert s["trouble"] == "Clean battle: only 870 taken in all. Nothing to change."
    # Above the floor but under a tenth of a heavy battle's damage: not a cost either.
    big = [{"ship": "A", "enemy": True, "damage": 4000, "types": []}, {"ship": "B", "enemy": False, "damage": 9000, "types": []}]
    assert costs_worth([{"ship": "M", "enemy": True, "damage": 3500, "types": []}], 3500) == []  # under 5k in all
    assert costs_worth(big, 50000) == []
    assert [x["ship"] for x in costs_worth(big, 20000)] == ["A"]


def test_a_clean_battle_gets_no_invented_lesson_from_the_model():
    rec = aar.build_facts(analysis(), battle(), REGISTRY)
    rec["facts"]["costs_to_report"] = []
    rec["goal_check"] = []
    answer = {"cost": ["Kléber did 9.2k."], "worked": "we sank Kléber.", "xo_call": "The XO's call missed.",
              "lesson": "Avoid broadside to enemies within 15 km."}
    out = aar.write_aar(rec, FakeClient(answer), NAMES)
    assert out["cost"] == [] and out["lesson"] == "" and out["worked"] == "We sank Kléber."
    assert any("clean battle" in d for d in out["dropped"])


def test_the_trouble_line_names_the_ship_teaches_the_type_and_notes_an_odd_weapon():
    from wows_advisor.aar import short

    trouble = {"ship": "Kitakaze", "damage": "24.9k", "weapon": "100 mm HE", "type": "gunboat destroyer",
               "how_it_fights": "fast-firing guns that out-damage bigger ships up close, whatever your angle",
               "against_it": "shoot it first or open the range, never sail at it"}
    s = short({"sunk": False, "dealt": 30000, "kills": []}, trouble, None, 50000, {"outcome": "survived"})
    assert s["trouble"] == ("Kitakaze gave you the most trouble: 24.9k (100 mm HE). It's a gunboat destroyer: "
                            "fast-firing guns that out-damage bigger ships up close, whatever your angle. "
                            "Against it: shoot it first or open the range, never sail at it.")
    torps = short({"sunk": False, "dealt": 0, "kills": []}, {**trouble, "weapon": "torpedoes"},
                  {"action": "Turn every 20 s"}, 50000, {"outcome": "survived"})
    assert "this time its torpedoes did the damage." in torps["trouble"] and "Against it" not in torps["trouble"]
    assert torps["drill"] == "Next battle: Turn every 20 s."


def test_session_report_from_records_alone(tmp_path):
    rec = aar.build_facts(analysis(), battle(), REGISTRY)
    record = {**aar.deterministic(rec), "facts": rec["facts"], "meta": rec["meta"], "ship": "Takahashi",
              "started": "07.12.2026 21:42:51", "map": "Conquest", "replay": "x.wowsreplay", "lesson": "Angle earlier."}
    path = coach.write_session([record, {**record, "started": "07.12.2026 22:10:00"}], tmp_path)
    md = path.read_text(encoding="utf-8")
    assert path.name == "2026-12-07_2142-session.md"
    assert "2 battles: Takahashi (2). Measured from your replays, on this PC." in md
    assert "1. Takahashi, DD torpedoes: When Kléber is within 8 km" in md  # from the hits, not the lessons
    assert "in 2 of 2 battles" in md
    assert coach.latest_report(tmp_path)["battles"] == 2


def test_session_is_the_latest_run_of_replays(tmp_path):
    import os

    for name, t in (("a.wowsreplay", 1000), ("b.wowsreplay", 20000), ("c.wowsreplay", 21000), ("temp.wowsreplay", 21500)):
        (tmp_path / name).write_bytes(b"")
        os.utime(tmp_path / name, (t, t))
    assert [p.name for p in coach.session_replays(tmp_path)] == ["b.wowsreplay", "c.wowsreplay"]


def test_the_hit_map_draws_our_track_and_each_big_hit():
    track = [(t, 0.0, t * 2.0, 0.0) for t in range(0, 101)]  # north at 2 units a second
    pos = {7: [(40.0, 300.0, 80.0)]}
    salvos = [{"entity": 7, "kind": "406 mm AP", "raw": "AP", "t": 40.0, "damage": 9000.0},
              {"entity": 8, "kind": "torpedo", "raw": "torpedoes", "t": 70.0, "damage": 12000.0},
              {"entity": 7, "kind": "fire", "raw": "fire", "t": 75.0, "damage": 3000.0},  # no place: left out
              {"entity": 7, "kind": "406 mm HE", "raw": "HE", "t": 90.0, "damage": 200.0}]  # too small
    h = aar.hit_map(track, salvos, pos, 0.0, 100.0, 12.0, True, lambda e: ("Yamato", "BB"))
    assert h["sunk"] and h["size_km"] == 12.0
    assert h["track"][0] == [50.0, 50.0] and h["track"][-1][1] < 50  # starts mid-map, ends north
    assert [x["kind"] for x in h["hits"]] == ["gun", "torp"]  # in time order
    gun, torp = h["hits"]
    assert gun["from"][0] > gun["at"][0] and torp["from"] is None  # shooter east of us; the torpedo boat unseen
    assert gun["clock"] == "0:40" and gun["text"] == "Yamato: 406 mm AP 9.0k"
    assert all(0 <= v <= 100 for p in h["track"] for v in p)
    assert aar.hit_map(track, salvos, pos, 0.0, 100.0, None, False, lambda e: ("x", None)) is None  # no map size


def test_the_report_carries_the_hit_map():
    rec = aar.build_facts(analysis(), battle(), REGISTRY)
    assert "hitmap" in rec and "hitmap" in aar.deterministic(rec)
