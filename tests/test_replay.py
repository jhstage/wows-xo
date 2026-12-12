import json
import struct
import zlib

from wows_advisor.blowfish import Blowfish
from wows_advisor.layouts import learn, load, mode_key, sides
from wows_advisor.replay import (KEY, Cap, Layout, enemy_spawn, our_team, read_layout, read_stream, swaps)


def test_blowfish_known_vectors():
    assert Blowfish(bytes(8)).encrypt_block(bytes(8)).hex().upper() == "4EF997456198DD78"
    bf = Blowfish(b"\xff" * 8)
    assert bf.encrypt_block(b"\xff" * 8).hex().upper() == "51866FD5B85ECB8A"
    assert bf.decrypt_block(bytes.fromhex("51866FD5B85ECB8A")) == b"\xff" * 8


def packet(kind, t, body):
    return struct.pack("<IIf", len(body), kind, t) + body


def entity_create(entity_id, etype, x, z, state=b""):
    return (struct.pack("<iH", entity_id, etype) + bytes(8) + struct.pack("<3f", x, 0, z)
            + struct.pack("<3f", 0, 0, 0) + struct.pack("<I", len(state)) + state)


def cap_state(team, radius, index):
    # count, then (prop, value): team, radius, componentsState (present, 8-byte id, 1, 0, index, 0)
    comp = b"\x01" + bytes(8) + bytes([1, 0, index, 0])
    return bytes([3, 0, team, 5]) + struct.pack("<f", radius) + b"\x0a" + comp


def battle_start():
    return b"".join([
        packet(0x16, 0.0, b"\x09\x00\x00\x0015,11,0,0"),
        packet(0x01, 0.0, bytes(12) + struct.pack("<3f", 100, 0, -400)),
        packet(0x05, 0.0, entity_create(10, 2, 80, -420)),
        packet(0x05, 0.0, entity_create(11, 2, 120, -380)),
        packet(0x05, 0.0, entity_create(50, 14, 0, -300, cap_state(1, 110, 1))),  # B, team 1
        packet(0x05, 0.0, entity_create(51, 14, 0, 300, cap_state(0, 110, 0))),  # A, team 0
        packet(0x05, 5.0, entity_create(99, 2, 0, 450)),  # spotted later: not part of the spawn
        packet(0x08, 6.0, b"\x00" * 4),
    ])


def test_read_layout_from_a_live_stream(tmp_path):
    live = tmp_path / "temp.wowsreplay"
    live.write_bytes(battle_start())
    layout = read_layout(read_stream(live))
    assert layout.complete and layout.me == (100, -400)
    assert layout.team_spawn == [(80, -420), (120, -380)]
    assert [(c.letter, c.z, c.radius, c.team) for c in layout.caps] == [("A", 300, 110, 0), ("B", -300, 110, 1)]


def encrypt(stream: bytes) -> bytes:
    """Inverse of replay.decrypt: zlib, then Blowfish with each block XORed against the last."""
    data = zlib.compress(stream)
    data += bytes(-len(data) % 8)
    bf, prev, out = Blowfish(KEY), 0, bytearray(8)  # the first block is skipped on read
    for i in range(0, len(data), 8):
        (plain,) = struct.unpack("<q", data[i:i + 8])
        out += bf.encrypt_block(struct.pack("<q", plain ^ prev if prev else plain))
        prev = plain
    return bytes(out)


def test_read_stream_decrypts_a_finished_replay(tmp_path):
    header = json.dumps({"mapName": "spaces/x"}).encode()
    path = tmp_path / "battle.wowsreplay"
    path.write_bytes(struct.pack("<II", 0x11343212, 1) + struct.pack("<I", len(header)) + header
                     + encrypt(battle_start()))
    assert read_stream(path) == battle_start()


CRASH_ZONE = [Cap(1, -409, -120, 110, 0, 0), Cap(2, -120, -409, 110, 1, 1),
              Cap(3, 0, 0, 120, 2, None), Cap(4, 250, 250, 120, 3, None)]


def test_enemy_spawn_mirrors_ours_across_the_cap_symmetry():
    assert swaps(CRASH_ZONE) == ["diagonal"]  # A <-> B, C and D on the axis
    assert enemy_spawn(CRASH_ZONE, (305, -339)) == (-339, 305)
    assert our_team(CRASH_ZONE, (305, -339)) == 1  # B is nearer
    line = [Cap(1, -477, 0, 120, 0), Cap(2, 0, 0, 120, 1), Cap(3, 500, 0, 120, 2)]
    # Caps on a west-east line allow several symmetries; the spawn goes to the far side.
    assert enemy_spawn(line, (-57, -417))[1] > 400
    # A spawn seen on the far side in an earlier battle picks between them.
    assert enemy_spawn(line, (-57, -417), seen=[(-14, 406)]) == (-57, 417)


def test_layouts_are_learned_per_mode(tmp_path):
    assert mode_key("domination_3point_coop") == "domination_3point"
    assert mode_key("standart_revised") == "standard"
    assert mode_key("PCVO003_OP_01_03_s03_Labyrinth") is None
    layout = Layout(caps=CRASH_ZONE, me=(400, -300), team_spawn=[(305, -339)], complete=True)
    assert learn("spaces/52_Britain", "domination_4point_coop", layout, tmp_path)
    assert not learn("52_Britain", "domination_4point", layout, tmp_path)  # nothing new
    stored = load("52_Britain", "domination_4point_coop", tmp_path)
    assert [c.letter for c in stored.caps] == ["A", "B", "C", "D"] and stored.spawns == [(305, -339)]
    # Before the battle starts: caps from earlier battles, sides unknown.
    early = sides("52_Britain", "domination_4point_coop", None, tmp_path)
    assert len(early.caps) == 4 and early.us is None and early.owner(early.caps[0]) is None
    live = sides("52_Britain", "domination_4point_coop", layout, tmp_path)
    assert live.them == (-339, 305) and live.owner(live.caps[1]) == "us"
    assert sides("s03_Labyrinth", "PCVO003_OP_01_03_s03_Labyrinth", layout, tmp_path) is None
