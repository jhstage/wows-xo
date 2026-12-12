import json
import struct
from pathlib import Path

import pytest

from wows_advisor.arena import RELATION_SELF, ArenaReadError, load_roster, parse_roster, read_arena_info

FIXTURES = Path(__file__).parent / "fixtures"


def test_random_battle_roster():
    roster = load_roster(FIXTURES / "arena_random.json")
    assert roster.game_type == "RandomBattle"
    assert roster.players_per_team == 12
    assert roster.ours.relation == RELATION_SELF
    assert roster.our_ship_index == "PVSB018"
    assert roster.our_ship_label == "Ipiranga"
    assert len(roster.allies) == 11
    assert len(roster.enemies) == 12
    assert roster.map_name == "22_tierra_del_fuego"


def test_coop_enemies_are_bots():
    roster = load_roster(FIXTURES / "arena_coop.json")
    assert roster.match_group == "cooperative"
    assert roster.enemies and all(v.is_bot for v in roster.enemies)
    assert not roster.ours.is_bot


def test_reads_arena_json_from_replay_header(tmp_path):
    info = json.loads((FIXTURES / "arena_coop.json").read_text(encoding="utf-8"))
    blob = json.dumps(info).encode()
    replay = tmp_path / "x.wowsreplay"
    replay.write_bytes(struct.pack("<III", 0x11343212, 3, len(blob)) + blob + b"\x00" * 64)
    assert read_arena_info(replay) == info


def test_partial_file_raises(tmp_path):
    path = tmp_path / "tempArenaInfo.json"
    path.write_text('{"vehicles": [', encoding="utf-8")
    with pytest.raises(ArenaReadError):
        load_roster(path)


def test_roster_without_self_raises():
    with pytest.raises(ArenaReadError):
        parse_roster({"vehicles": [{"name": "a", "shipId": 1, "relation": 2, "id": 1}]})


def test_the_battle_key_does_not_spell_out_the_player_name():
    roster = load_roster(FIXTURES / "arena_random.json")
    date, tag, ship = roster.key
    assert (date, ship) == (roster.date_time, "PVSB018")
    assert roster.our_player not in "|".join(roster.key)
    assert len(tag) == 8 and int(tag, 16) >= 0
    assert load_roster(FIXTURES / "arena_random.json").key == roster.key  # stable between reads
