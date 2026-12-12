import json

from wows_advisor import scores


def rec(ship, taken, *, sunk=False, clean=False, length=600, by_type=None, practise=None, drill=None, xo=None, goals=()):
    return {"ship": ship, "meta": {"taken": taken, "dealt": 30000, "sunk": sunk, "length_s": length,
                                   "by_type": by_type or {}},
            "short": {"clean": clean, "drill": drill}, "practise": practise,
            "facts": {"xo_check": {"verdict": xo}} if xo else {}, "goal_check": list(goals)}


def save(tmp_path, stem, r):
    (tmp_path / f"{stem}.json").write_text(json.dumps(r), encoding="utf-8")


def test_stamps_streaks_and_ribbons(tmp_path):
    save(tmp_path, "20261201_200000_a", rec("Santander", 2000, clean=True))
    save(tmp_path, "20261201_201000_b", rec("Ipiranga", 3000, clean=True, xo="held",
                                            goals=[{"text": "Battles sunk: 0%", "met": True}]))
    sc = scores.for_replay("20261201_201000_b.wowsreplay", directory=tmp_path)
    assert sc["stamp"] == "Clean" and sc["clean_streak"] == 2 and sc["survived_streak"] == 2
    assert sc["xo"] == "held"
    assert sc["ribbons"] == ["Clean battle", "Goal met: Battles sunk: 0%", "XO's call held"]
    save(tmp_path, "20261201_202000_c", rec("Ipiranga", 30000, sunk=True))
    sc = scores.for_replay("20261201_202000_c.wowsreplay", directory=tmp_path)
    assert sc["stamp"] == "Sunk" and sc["clean_streak"] == 0 and sc["survived_streak"] == 0


def test_the_last_battles_assignment_is_checked(tmp_path):
    set_it = rec("Santander", 12000, practise="Santander, CA secondaries: keep out. Next battle: under 2.5k of CA "
                 "secondaries (this time 5.0k).", drill="Next battle: Keep Yoshino out past 3 km.")
    save(tmp_path, "20261201_200000_a", set_it)
    save(tmp_path, "20261201_201000_b", rec("Santander", 8000, by_type={"CA secondaries": 1200, "BB AP": 6000}))
    t = scores.for_replay("20261201_201000_b.wowsreplay", directory=tmp_path)["assignment"]
    assert t == {"task": "Keep Yoshino out past 3 km.", "label": "CA secondaries", "limit": 2500, "took": 1200,
                 "passed": True}
    # A class-less label counts every class; an early sinking proves nothing.
    save(tmp_path, "20261201_200000_a", rec("Santander", 9000, practise="Next battle: under 3k of HE (this time 6k)."))
    save(tmp_path, "20261201_201000_b", rec("Santander", 8000, by_type={"CA HE": 2000, "DD HE": 1500}))
    assert scores.for_replay("20261201_201000_b.wowsreplay", directory=tmp_path)["assignment"]["passed"] is False
    save(tmp_path, "20261201_201000_b", rec("Santander", 8000, sunk=True, length=180))
    assert scores.for_replay("20261201_201000_b.wowsreplay", directory=tmp_path)["assignment"]["passed"] is None


def test_an_unsaved_record_is_scored_against_the_saved_ones(tmp_path):
    save(tmp_path, "20261201_200000_a", rec("Santander", 2000, clean=True))
    sc = scores.for_replay("20261201_201000_b.wowsreplay", rec("Santander", 1000, clean=True), directory=tmp_path)
    assert sc["clean_streak"] == 2
    assert scores.for_replay("nothing.wowsreplay", directory=tmp_path) is None
