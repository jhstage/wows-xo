"""The session report, all measured: the night's facts per ship, a trend line each, the drills from the hits."""

import json
import os
from datetime import date, datetime

from wows_advisor import aar, coach

NAMES = {"Takahashi", "Ipiranga", "Gustav den Store", "Ibuki", "Izumo", "Duncan", "Musashi", "Richelieu"}


def rec(started: str, ship: str = "Takahashi", *, taken: int = 30000, dealt: int = 60000, by_type: dict | None = None,
        sunk_by: str | None = None, sunk_at: str | None = None, big_hits: tuple = (), broadside: float | None = 0.4,
        near: int | None = None, model: str | None = None, lesson: str = "", where: str = "Trident") -> dict:
    """A battle as the session report gets it: an AAR (or facts only) with its facts and meta."""
    by_type = by_type or {"BB AP": taken}
    facts = {"battle": {"map": where, "length": "6:00", "outcome": f"sunk at {sunk_at}" if sunk_by else "survived"},
             "big_hits": list(big_hits),
             "exposure": [f"broadside to the nearest enemy {near}% of the time one was within 15 km (4:00 in range)"]
             if near is not None else []}
    meta = {"taken": taken, "dealt": dealt, "by_type": by_type, "sunk": bool(sunk_by), "sunk_by": sunk_by,
            "sunk_how": max(by_type, key=by_type.get) if sunk_by else None, "broadside_gun_share": broadside,
            "verdict": None, "kills": []}
    return {"started": f"07.12.2026 {started}:00", "ship": ship, "map": where, "facts": facts, "meta": meta,
            "model": model, "lesson": lesson, "cost": ["Gustav den Store's torpedoes did 25.8k."] if model else [],
            "replay": f"{started}.wowsreplay"}


def night() -> list[dict]:
    """Takahashi dies three times to torpedoes inside 3.2 km, early, and fades through the night."""
    torp = lambda clock, who, dmg, km: f"{clock} {who}: torpedoes {dmg}, we were angled to it (58°) at {km} km, at 85% of our top speed, in SE"
    return [
        rec("21:27", taken=47500, dealt=83200, by_type={"BB AP": 22100, "DD torpedoes": 25400}, broadside=0.0, near=24,
            big_hits=["2:18 Richelieu: 380 mm AP 18.2k, we were broadside to it (91°) at 6.1 km, at 96% of our top speed, in E"]),
        rec("21:42", taken=29400, dealt=68900, broadside=0.36, near=23),
        rec("21:55", taken=36700, dealt=72300, by_type={"BB torpedoes": 25800, "CA HE": 10900}, sunk_by="Gustav den Store",
            sunk_at="3:18", big_hits=[torp("3:15", "Gustav den Store", "25.8k", "3.2")], broadside=0.52, near=60),
        rec("22:01", taken=0, dealt=0, broadside=None),
        rec("22:06", taken=43500, dealt=153700, broadside=0.5, near=35),
        rec("22:36", taken=54700, dealt=78600, by_type={"BB torpedoes": 41500, "flooding": 13200}, sunk_by="Izumo",
            sunk_at="4:13", big_hits=[torp("2:34", "Duncan", "24.8k", "3.2"), "2:53 Duncan: flooding 4.8k (39 hits), at 83% of our top speed, in C"],
            broadside=0.66, near=33),
        rec("22:54", taken=52300, dealt=28400, by_type={"CA torpedoes": 41000, "DD torpedoes": 11300}, sunk_by="Ibuki",
            sunk_at="3:01", big_hits=[torp("2:59", "Ibuki", "41.0k", "2.4")], broadside=0.0, near=17,
            model="gpt-oss:20b", lesson="Turn away from Ibuki's side before 3 km."),
        rec("23:02", taken=9500, dealt=30900, by_type={"BB secondaries": 9500}, broadside=0.0, near=36),
        rec("20:35", "Ipiranga", taken=119400, dealt=102700, by_type={"BB AP": 60000, "DD HE": 59400},
            sunk_by="Musashi", sunk_at="10:52", broadside=0.64, where="The Solomons"),
    ]


# ---------------------------------------------------------------- the facts


def test_session_facts_say_what_the_deaths_share_and_how_the_night_went():
    records = sorted(night(), key=lambda r: r["started"])
    f = coach.session_facts(records)
    t = f["ships"]["Takahashi"]
    assert f["battles"] == 9 and f["from"] == "20:35" and f["to"] == "23:02"
    assert t["sunk"] == "3 of 8" and t["battles_without_damage"] == 1
    assert t["deaths_have_in_common"] == ["torpedoes did the most damage in 3 of 3 deaths",
                                          "all 3 came by 4:13 into the battle",
                                          "the biggest hit in each landed at 3.2 km or closer"]
    assert t["deaths"][0].startswith("21:55 Trident: sunk at 3:18 by Gustav den Store, took 36.7k; "
                                     "the biggest share BB torpedoes (70%); biggest hit 3:15 Gustav den Store")
    # Seven battles with damage: the first three against the last three.
    assert t["over_the_night"] == ("first 3 battles: dealt 74.8k, took 37.9k per battle; last 3: dealt 46.0k, "
                                   "took 38.8k (damage dealt down, damage taken about the same)")
    assert t["battles_in_order"][0] == "21:27 Trident: dealt 83.2k, took 47.5k in 6:00"
    assert t["battles_in_order"][2].endswith(", sunk")
    assert t["big_hits_by_weapon"][0] == "torpedoes: 3 big hits, 91.6k in all, from 2.4 to 3.2 km"
    assert "1 while broadside to the shooter" in t["big_hits_by_weapon"][1]  # Richelieu's AP
    assert t["biggest_hits"][0].startswith("22:54 Trident, 2:59 Ibuki: torpedoes 41.0k")
    # Best two by damage dealt (153.7k, 83.2k) against the other five.
    assert t["broadside_best_vs_rest"] == ("in the 2 battles with the most damage dealt, 25% of the gun damage taken "
                                           "landed while broadside to the shooter; in the other 5, 31%")
    assert t["broadside_to_nearest_enemy"] == "33% of the time an enemy was within 15 km (average)"
    assert t["xo_briefed"] == "0 of 8"
    # Only the battle with a written AAR brings its cost points and lesson.
    assert t["after_action_reports"] == [{"battle": "22:54 Trident", "cost": ["Gustav den Store's torpedoes did 25.8k."],
                                          "lesson": "Turn away from Ibuki's side before 3 km."}]
    # One death: nothing "in common", and too few battles for a trend over the night.
    i = f["ships"]["Ipiranga"]
    assert "deaths_have_in_common" not in i and "over_the_night" not in i and len(i["deaths"]) == 1
    assert "after_action_reports" not in i


# ---------------------------------------------------------------- the checks


# ---------------------------------------------------------------- the report


CLASSES = {"Gustav den Store": "BB", "Richelieu": "BB", "Ibuki": "CA", "Izumo": "BB", "Musashi": "BB", "Duncan": "BB"}


def test_session_report_reads_as_coaching(tmp_path):
    path = coach.write_session(night(), tmp_path, classes=CLASSES)
    md = path.read_text(encoding="utf-8")
    assert "9 battles: Ipiranga (1), Takahashi (8). Measured from your replays, on this PC." in md
    # The drills come from the hits: who, what range, which minute, and a number to beat next time.
    assert ("1. Takahashi, BB AP: Inside 10 km of Richelieu, stay within 30° of bow or stern and show broadside only "
            "right after it fires; the big AP hits came at 6.1 km. Tonight: 95.0k of BB AP in 4 of 8 battles; worst: "
            "21:27 Trident: Richelieu 380 mm AP 18.2k, at 6.1 km, 2:18, broadside at 96% speed, in E. "
            "Next session: under 5.5k of BB AP per battle (tonight 11.9k per battle).") in md
    assert ("2. Takahashi, BB torpedoes: From 2:00 on, when Gustav den Store and Duncan are within 8 km and you can't "
            "see them, turn or change speed every 20 s, and never hold a straight course toward where they were last "
            "seen. Tonight: 67.3k of BB torpedoes in 2 of 8 battles, 2 sinkings;") in md
    # The trend is measured: how the night went, how the sinkings went, what cost most.
    assert ("*Worse as the night went on: per battle, damage taken went from 37.9k to 38.8k and dealt from 74.8k to "
            "46.0k (first 3 battles against the last 3); sunk in 3 of 8, all by 4:13 into the battle; the biggest "
            "share came from BB AP (35%).*") in md
    assert ("*Sunk at 10:52 by Musashi, taking 119.4k and dealing 102.7k; most of the damage came from BB AP (50%).*"
            in md)
    assert ("- The deaths: torpedoes did the most damage in 3 of 3 deaths; all 3 came by 4:13 into the battle; "
            "the biggest hit in each landed at 3.2 km or closer.") in md
    page = coach.latest_report(tmp_path)
    assert "Takahashi: Worse as the night went on" in page["trends"][1]  # the feed page finds it by ship name
    assert page["practise"][0].startswith("Takahashi, BB AP: ") and page["drills"][0]["threat"] == "BB AP"


def test_a_trend_says_which_way_the_night_went():
    def five(taken, dealt):
        return [rec(f"2{i}:00", taken=t, dealt=d) for i, (t, d) in enumerate(zip(taken, dealt))]

    better = five([40000, 40000, 30000, 20000, 20000], [50000, 50000, 60000, 80000, 80000])
    assert coach.trend(better, coach.session_facts(better)["ships"]["Takahashi"]).startswith(
        "Better as the night went on: per battle, damage taken went from 40.0k to 20.0k and dealt from 50.0k to 80.0k")
    worse = five([20000, 20000, 30000, 40000, 40000], [80000, 80000, 60000, 80000, 80000])
    assert coach.trend(worse, coach.session_facts(worse)["ships"]["Takahashi"]).startswith("Worse as the night went on")
    steady = five([30000] * 5, [60000] * 5)
    assert "never sunk in 5" in coach.trend(steady, coach.session_facts(steady)["ships"]["Takahashi"])


def test_without_hits_to_work_from_the_drills_come_from_the_facts(tmp_path):
    records = [r for r in night() if not r["lesson"]]
    for r in records:
        r["facts"]["big_hits"] = []  # nothing says who, where or when
    md = coach.write_session(records, tmp_path).read_text(encoding="utf-8")
    assert "1. Takahashi: BB AP 43% of the damage you took; torpedoes did the most damage in 2 of 2 deaths." in md
    assert "2. Ipiranga: BB AP 50% of the damage you took." in md


def test_session_replays_for_a_given_night(tmp_path):
    stamp = lambda y, m, d, h, mi=0: datetime(y, m, d, h, mi).timestamp()
    for name, t in (("a.wowsreplay", stamp(2026, 12, 7, 20)), ("b.wowsreplay", stamp(2026, 12, 7, 21)),
                    ("c.wowsreplay", stamp(2026, 12, 8, 17)), ("d.wowsreplay", stamp(2026, 12, 8, 17, 30))):
        (tmp_path / name).write_bytes(b"")
        os.utime(tmp_path / name, (t, t))
    assert [p.name for p in coach.session_replays(tmp_path)] == ["c.wowsreplay", "d.wowsreplay"]
    assert [p.name for p in coach.session_replays(tmp_path, day=date(2026, 12, 7))] == ["a.wowsreplay", "b.wowsreplay"]
    assert coach.session_replays(tmp_path, day=date(2026, 12, 9)) == []
