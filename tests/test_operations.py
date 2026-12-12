import pickle
import struct

import yaml

from wows_advisor import operations
from wows_advisor.operations import (_bot_rows, contact_s, family, learn, load, load_intel, read_run, texts, waves)

from test_replay import entity_create, packet


def bot_row(name, entity, ship, team):
    return [(0, 1), (operations.BOT_NAME, name), (operations.BOT_ENTITY, entity),
            (operations.BOT_SHIP, ship), (operations.BOT_TEAM, team)]


def method(entity_id, rows):
    return struct.pack("<iI", entity_id, 126) + b"\x00" * 6 + pickle.dumps(rows, protocol=2)


def test_bot_rows_never_run_code_from_the_replay(tmp_path):
    marker = tmp_path / "ran"
    # A pickle that, if loaded with the stock unpickler, would call os.system.
    evil = b"\x80\x02cos\nsystem\nq\x00X" + struct.pack("<I", len(f"echo > {marker}")) + f"echo > {marker}".encode() + b"\x85R."
    body = b"\x00" * 10 + evil + pickle.dumps([bot_row("IDS_X_EN_1", 7, 4000, 1)], protocol=2)
    rows = _bot_rows(body)
    assert not marker.exists()
    assert [r[operations.BOT_NAME] for r in rows] == ["IDS_X_EN_1"]


def operation_stream():
    return b"".join([
        packet(0x01, 0.0, bytes(12) + struct.pack("<3f", 0, 0, -400)),
        packet(0x05, 0.0, entity_create(1, 2, 0, -420)),
        packet(0x08, 0.0, method(1, [bot_row("IDS_OP_EN_1", 101, 4001, 1), bot_row("IDS_OP_ALLY", 102, 4002, 0)])),
        packet(0x08, 60.0, method(1, [bot_row("IDS_OP_EN_2", 103, 4003, 1)])),
        packet(0x05, 90.0, entity_create(101, 2, 0, 0)),  # first enemy spotted 12 km north of our spawn
        packet(0x05, 100.0, entity_create(103, 2, 400, -400)),
    ])


def test_read_run_times_waves_and_first_contacts():
    run = read_run(operation_stream(), "OP_TEST_MEDIUM_LVL", "s99")
    by_key = {b.key: b for b in run.bots}
    assert set(by_key) == {"IDS_OP_EN_1", "IDS_OP_ALLY", "IDS_OP_EN_2"}
    assert by_key["IDS_OP_EN_2"].spawn_s == 60 and by_key["IDS_OP_EN_2"].seen_s == 100
    assert by_key["IDS_OP_EN_1"].seen_at == (0, 0)


def test_learned_operation_groups_contacts_into_waves(tmp_path):
    run = read_run(operation_stream(), "OP_TEST_MEDIUM_LVL", "s99")
    assert learn(run, directory=tmp_path, key="battle-1")
    assert not learn(run, directory=tmp_path, key="battle-1")  # same battle twice
    data = load("OP_TEST_MEDIUM_LVL", tmp_path)
    assert data["runs"] == 1 and [f["key"] for f in data["friendly"]] == ["IDS_OP_ALLY"]
    first = next(e for e in data["enemies"] if e["key"] == "IDS_OP_EN_1")
    assert first["seen"] == "N 13 km" and first["seen_s"] == 90
    # Contacts 10 s apart are one wave, even though one spawned a minute after the other.
    assert [[e["key"] for e in w] for w in waves(data["enemies"])] == [["IDS_OP_EN_1", "IDS_OP_EN_2"]]
    assert contact_s(first) == 90
    # Another difficulty of the same operation borrows the timeline, flagged as inexact.
    assert family("OP_TEST_HIGH_LVL") == family("OP_TEST_MEDIUM_LVL") == "OP_TEST"
    intel, exact = load_intel("OP_TEST_HIGH_LVL", tmp_path)
    assert intel["scenario"] == "OP_TEST_MEDIUM_LVL" and not exact


def test_operation_texts_come_from_the_game_catalog(monkeypatch):
    catalog = {"IDS_SCENARIO_OP_TEST_MEDIUM_LVL": "Raptor Rescue", "IDS_OP_TEST_MEDIUM_LVL_GOAL": "Escort the carrier."}
    monkeypatch.setattr(operations, "_catalog", lambda game_dir: catalog)
    assert texts("OP_TEST_MEDIUM_LVL", "game") == {"name": "Raptor Rescue", "goal": "Escort the carrier."}


def test_learned_operation_keeps_positions_for_the_minimap(tmp_path):
    run = read_run(operation_stream(), "OP_TEST_MEDIUM_LVL", "s99")
    assert learn(run, directory=tmp_path, key="battle-1")
    data = load("OP_TEST_MEDIUM_LVL", tmp_path)
    assert data["spawn"] == [0, -420]  # our team's ships at the start
    assert next(e for e in data["enemies"] if e["key"] == "IDS_OP_EN_2")["at"] == [400, -400]
    text = (tmp_path / "OP_TEST_MEDIUM_LVL.yaml").read_text(encoding="utf-8")
    assert "spawn: [0, -420]" in text and "at: [400, -400]" in text
    # A second run averages the points.
    run.spawn, run.bots[0].seen_at = (0, -400), (100, 0)
    assert learn(run, directory=tmp_path, key="battle-2")
    data = load("OP_TEST_MEDIUM_LVL", tmp_path)
    assert data["spawn"] == [0, -410] and data["enemies"][0]["at"] == [50, 0]


def test_a_run_already_learned_backfills_missing_positions(tmp_path):
    run = read_run(operation_stream(), "OP_TEST_MEDIUM_LVL", "s99")
    assert learn(run, directory=tmp_path, key="battle-1")
    data = load("OP_TEST_MEDIUM_LVL", tmp_path)
    del data["spawn"]
    for e in data["enemies"]:
        e.pop("at")
    operations._write(tmp_path / "OP_TEST_MEDIUM_LVL.yaml", data)  # as written before positions were kept
    assert learn(run, directory=tmp_path, key="battle-1")
    again = load("OP_TEST_MEDIUM_LVL", tmp_path)
    assert again["runs"] == 1 and again["spawn"] == [0, -420] and all(e.get("at") for e in again["enemies"])
    assert not learn(run, directory=tmp_path, key="battle-1")  # nothing left to fill


def write_op(directory, scenario, enemies):
    (directory / f"{scenario}.yaml").write_text(
        yaml.safe_dump({"scenario": scenario, "runs": 1, "enemies": enemies}), encoding="utf-8")


def enemy(n, cls, tier):
    return {"key": f"IDS_EN_{n}", "ship_id": 4000 + n, "cls": cls, "tier": tier}


def test_a_first_run_draws_on_other_operations_at_this_tier(tmp_path):
    write_op(tmp_path, "OP_A_MEDIUM_LVL", [enemy(1, "DD", 8), enemy(2, "CA", 9), enemy(3, "BB", 5)])
    write_op(tmp_path, "OP_A_HIGH_LVL", [enemy(4, "CV", 8)])  # the same operation again: counted once
    write_op(tmp_path, "OP_B", [enemy(5, "CA", 7)])
    write_op(tmp_path, "OP_NEW_HARD", [enemy(6, "SS", 8)])  # another difficulty of this one: not "other"
    ships, n_ops = operations.elsewhere("OP_NEW_EASY", 8, tmp_path)
    assert n_ops == 2
    assert sorted(e["key"] for e in ships) == ["IDS_EN_4", "IDS_EN_5"]  # OP_A's first file in name order
    write_op(tmp_path, "OP_A_HIGH_LVL", [enemy(3, "BB", 5)])  # tier 5: outside the window, so OP_A's next file
    ships, n_ops = operations.elsewhere("OP_NEW_EASY", 8, tmp_path)
    assert n_ops == 2 and sorted(e["key"] for e in ships) == ["IDS_EN_1", "IDS_EN_2", "IDS_EN_5"]
    assert operations.elsewhere("OP_NEW_EASY", 0, tmp_path) == ([], 0)
