import json

from wows_advisor import growth
from wows_advisor.llm import concrete


def _aar(tmp_path, name, started, meta, big_hits=(), map_name="Trident"):
    (tmp_path / f"{name}.json").write_text(json.dumps({
        "ship": "Takahashi", "started": started, "map": map_name,
        "facts": {"big_hits": list(big_hits)}, "meta": meta,
    }), encoding="utf-8")


def test_goals_pick_the_worst_measures_with_step_targets(tmp_path):
    hit = "1:35 Harugumo: torpedoes 20.5k, we were stern-on to it (167°) at 1.8 km, at 28% of our top speed, in S"
    _aar(tmp_path, "a", "07.12.2026 22:00:00", {"taken": 40000, "dealt": 30000, "sunk": True, "stopped_s": 0,
                                                "broadside_gun_share": 0.9, "by_type": {"DD torpedoes": 20000}},
         [hit], "Empress Augusta Bay")
    _aar(tmp_path, "b", "08.12.2026 19:00:00", {"taken": 30000, "dealt": 60000, "sunk": False, "stopped_s": 0,
                                                "broadside_gun_share": 0.7, "by_type": {"CA HE": 30000}})
    gs = growth.goals("Takahashi", directory=tmp_path)
    assert [g["key"] for g in gs][:1] == ["broadside"]  # 80% against a 40% standard: furthest off
    g = gs[0]
    assert g["target"] == 0.6 and g["recent"] == [0.7, 0.9]  # halfway, in 5% steps; newest first
    assert "80%" in g["text"] and "≤ 60%" in g["text"]
    assert growth.measure(g, {"taken": 20000, "broadside_gun_share": 0.5})["met"] is True
    # Only battles before the one being briefed count.
    assert growth.goals("Takahashi", before="07.12.2026 23:00:00", directory=tmp_path)[0]["battles"] == 1
    rec = growth.record_vs("Takahashi", ["Harugumo", "Lion"], directory=tmp_path)
    assert rec and rec[0].startswith("Harugumo last time (Empress Augusta Bay, 1:35)")


def test_truisms_are_not_advice():
    b = {"enemies": [{"name": "Harugumo"}]}
    assert not concrete("Maintain situational awareness and avoid broadside exposure.", b)
    assert not concrete("Use cover wisely.", b)
    assert concrete("Stay above 8 km from Harugumo until it is spotted.", b)
    assert concrete("Harugumo out-spots you: let it show first.", b)


def test_session_report_carries_goals(tmp_path):
    from wows_advisor import coach

    meta = {"taken": 40000, "dealt": 30000, "sunk": False, "stopped_s": 0, "broadside_gun_share": 0.9,
            "by_type": {"DD torpedoes": 20000}}
    _aar(tmp_path, "a", "07.12.2026 22:00:00", meta)
    check = {"key": "broadside", "value": 0.9, "target": 0.6, "met": False, "text": "x"}
    rec = {"ship": "Takahashi", "started": "08.12.2026 19:00:00", "map": "Trident", "meta": meta,
           "facts": {}, "goal_check": [check], "lesson": ""}
    facts = coach.session_facts([rec], goals_dir=tmp_path)
    s = facts["ships"]["Takahashi"]
    assert s["goals_tonight"][0].startswith("gun damage taken while broadside to the shooter (goal ≤ 60%): met in 0 of 1")
    assert facts["goals_next"] and "Last" not in facts["goals_next"][0]["goal"]
    assert "in any ship" in facts["goals_next"][0]["goal"]  # across all ships, not one at a time
    md = coach.write_session([rec], tmp_path / "out", goals_dir=tmp_path).read_text(encoding="utf-8")
    assert "## Goals for next session" in md and "Across all your ships" in md
