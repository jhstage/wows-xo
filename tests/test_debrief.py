import pickle
import struct

from wows_advisor.arena import RELATION_ALLY, RELATION_ENEMY, RELATION_SELF, Roster, Vehicle
from wows_advisor.debrief import build_debrief, read_hits, relevant, remember
from wows_advisor.registry import ShipInfo, ShipRegistry

US, AVATAR, ALSACE, DD, ALLY, LATE = 1000, 999, 1001, 1002, 1003, 1004
AMMO = {
    101: {"type": "AP", "mm": 380, "alpha": 11900},
    102: {"type": "HE", "mm": 100, "alpha": 1400},
    103: {"type": "HE", "mm": 127, "alpha": 1800},
    201: {"type": "Torpedo", "mm": 610, "alpha": 15000},
}
# Method numbers are arbitrary on purpose: the reader finds methods by their arguments' shape.
DAMAGE, SHOTS, TORPS, KILLS, ROWS = 82, 127, 140, 131, 7


def packet(kind: int, t: float, body: bytes) -> bytes:
    return struct.pack("<IIf", len(body), kind, t) + body


def call(entity: int, method: int, t: float, payload: bytes) -> bytes:
    return packet(0x08, t, struct.pack("<iII", entity, method, len(payload)) + payload)


def damages(*rows) -> bytes:
    return bytes([len(rows)]) + b"".join(struct.pack("<if", e, d) for e, d in rows)


def shots(pid: int, owner: int, *sids: int) -> bytes:
    shot = lambda sid: b"\0" * 32 + struct.pack("<H", sid) + b"\0" * 14  # 48 bytes, shotID at 32
    return b"\x01" + struct.pack("<IiiB", pid, owner, 1, len(sids)) + b"".join(shot(s) for s in sids)


def torpedoes(pid: int, owner: int, sid: int) -> bytes:
    torp = b"\0" * 24 + struct.pack("<H", sid) + b"\x01" + b"\x00" + b"\x00"  # pos, dir, id, armed, no dumps
    return b"\x01" + struct.pack("<IiiIB", pid, owner, 1, 0, 1) + torp


def kills(owner: int, *sids: int) -> bytes:
    kill = lambda sid: b"\0" * 12 + struct.pack("<H", sid) + b"\x00"  # pos, id, no ballistics
    return b"\x01" + struct.pack("<iBB", owner, 0, len(sids)) + b"".join(kill(s) for s in sids)


def roster() -> Roster:
    return Roster("41_Conquest", "pve", "pve", "Co-op", 9, "07.12.2026 21:42:51", "15", "me", "PJSC209", "Takahashi",
                  ours=Vehicle("me", 7000, RELATION_SELF, 5000),
                  allies=[Vehicle(":Ally:", 9003, RELATION_ALLY, 5003)],
                  enemies=[Vehicle("enemy", 9001, RELATION_ENEMY, 5001), Vehicle(":Bot:", 9002, RELATION_ENEMY, 5002)])


def stream() -> bytes:
    rows = [
        [(12, 5000), (35, US), (26, "me")],  # players: arena vehicle id and entity id
        [(12, 5001), (35, ALSACE), (26, "enemy")],
        [(11, 5002), (20, ":Bot:"), (25, DD), (26, 9002), (28, 1)],  # bots carry ship id and team
        [(11, 5003), (20, ":Ally:"), (25, ALLY), (26, 9003), (28, 0)],
        [(11, 17), (20, "IDS_OP_EN_1"), (25, LATE), (26, 9001), (28, 1)],  # an operation's later ship
    ]
    out = [packet(0x05, 0.0, struct.pack("<iH", e, 2) + b"\0" * 40) for e in (US, ALSACE, DD, ALLY, LATE)]
    out.append(call(AVATAR, ROWS, 0.0, b"\0\0" + pickle.dumps(rows, protocol=2)))
    out += [
        call(AVATAR, SHOTS, 5.0, shots(103, DD, 3)),          # a shell id 3 that lands nowhere near us
        call(AVATAR, SHOTS, 10.0, shots(101, ALSACE, 7)),
        call(AVATAR, SHOTS, 10.5, shots(102, ALSACE, 8)),
        call(AVATAR, TORPS, 20.0, torpedoes(201, DD, 3)),     # the same id 3, now a torpedo
        call(AVATAR, KILLS, 12.0, kills(ALSACE, 7)),
        call(US, DAMAGE, 12.3, damages((ALSACE, 5950))),      # 380 mm AP
        call(AVATAR, KILLS, 13.0, kills(ALSACE, 8)),
        call(US, DAMAGE, 13.2, damages((ALSACE, 462))),       # 100 mm: a secondary
        call(AVATAR, KILLS, 60.0, kills(DD, 3)),
        call(US, DAMAGE, 60.2, damages((DD, 9000))),          # the torpedo, not the old shell
        call(US, DAMAGE, 70.0, damages((ALSACE, 148))),       # fire ticks: nothing landed
        call(US, DAMAGE, 71.0, damages((ALSACE, 148))),
        call(US, DAMAGE, 72.0, damages((ALSACE, 148))),
        call(US, DAMAGE, 80.0, damages((DD, 200))),           # after its torpedo: flooding
        call(US, DAMAGE, 90.0, damages((LATE, 1000))),        # a ship not on the roster
        call(ALLY, DAMAGE, 91.0, damages((ALSACE, 3000))),    # an ally's damage: not ours
    ]
    return b"".join(out)


REGISTRY = ShipRegistry({
    9001: ShipInfo(9001, "PFSB110", "Alsace", 10, "Battleship", "france"),
    9002: ShipInfo(9002, "PFSD110", "Kléber", 10, "Destroyer", "france"),
    9003: ShipInfo(9003, "PASC110", "Des Moines", 10, "Cruiser", "usa"),
})


def test_reads_who_hit_us_and_with_what():
    hits, ships = read_hits(stream(), roster(), AMMO)
    got = [(ships[h.attacker].ship_id, round(h.damage), h.kind, h.mm) for h in hits]
    assert got == [
        (9001, 5950, "AP", 380),
        (9001, 462, "secondaries", 100),
        (9002, 9000, "torpedoes", None),
        (9001, 148, "fire", None), (9001, 148, "fire", None), (9001, 148, "fire", None),
        (9002, 200, "flooding", None),
        (9001, 1000, "fire", None),
    ]
    assert ships[DD].enemy and ships[LATE].enemy and not ships[ALLY].enemy


def test_debrief_card_by_ship_and_type():
    hits, ships = read_hits(stream(), roster(), AMMO)
    card = build_debrief(roster(), hits, ships, REGISTRY, "Takahashi", "Conquest", "x.wowsreplay")
    assert card["taken"] == 17056 and card["hits"] == 8
    assert card["sources"][0]["ship"] == "Kléber" and card["sources"][0]["types"][0] == {"type": "torpedoes", "damage": 9000, "hits": 1}
    assert card["by_type"][0] == {"type": "DD torpedoes", "damage": 9000, "share": 0.53}
    assert {"type": "BB AP", "damage": 5950, "share": 0.35} in card["by_type"]
    assert card["lines"][0].startswith("Most of it: DD torpedoes 53%, BB AP 35%")


def test_no_damage_and_unknown_ship():
    r = roster()
    r.ours = Vehicle("me", 7000, RELATION_SELF, 4242)  # not in the stream's rows
    assert read_hits(stream(), r, AMMO)[0] == []
    card = build_debrief(r, [], {}, REGISTRY)
    assert card["taken"] == 0 and card["lines"] == ["No damage taken."]


def debrief_card(started: str, replay: str, by_type: dict, by_ship: dict) -> dict:
    return {"ship": "Takahashi", "source": replay, "started": started, "map": "Conquest",
            "taken": sum(by_type.values()),
            "by_type": [{"type": t, "damage": d} for t, d in by_type.items()],
            "sources": [{"ship": s, "damage": d, "enemy": True} for s, d in by_ship.items()]}


def test_lessons_are_kept_per_ship_and_fed_back(tmp_path):
    first = debrief_card("06.12.2026 20:00:00", "a.wowsreplay", {"BB AP": 9000, "fire": 3000, "DD HE": 4000},
                         {"Alsace": 9000, "Kléber": 4000})
    assert remember(first, tmp_path)
    assert not remember(first, tmp_path)  # the same battle again: once
    assert remember(debrief_card("07.12.2026 20:00:00", "b.wowsreplay", {"BB AP": 11000, "CV aircraft": 5000},
                                 {"Alsace": 11000, "Hakuryu": 5000}), tmp_path)
    assert (tmp_path / "Takahashi.yaml").is_file()

    lineup = [{"name": "Alsace", "cls": "BB"}, {"name": "Z-46", "cls": "DD"}]
    lines = relevant("Takahashi", lineup, "08.12.2026 20:00:00", tmp_path)
    # Only damage this lineup can deal (no carrier here), biggest first.
    assert lines[0] == "Damage you took in your last 2 battles in Takahashi: BB AP 62%, DD HE 12%, fire 9%."
    assert lines[1] == "Alsace has done 10.0k to you per battle (2 battles)."
    # A briefing never learns from its own battle or later ones.
    assert "last 1 battle in" in relevant("Takahashi", lineup, "07.12.2026 20:00:00", tmp_path)[0]
    assert relevant("Takahashi", lineup, "01.12.2026 20:00:00", tmp_path) == []
    assert relevant("Yamato", lineup, None, tmp_path) == []


def test_a_zero_damage_hit_does_not_hide_the_others():
    import struct

    from wows_advisor.debrief import _damages

    shattered = bytes([1]) + struct.pack("<if", 565349, 0.0)  # a shell that shattered on our armour
    assert _damages(shattered) == [(565349, 0.0)]
    assert _damages(bytes([1]) + struct.pack("<if", 565349, -5.0)) is None
