import json
import threading
import time
import urllib.request
from pathlib import Path

from wows_advisor.advice import build_report, report_to_dict
from wows_advisor.arena import load_roster
from wows_advisor.knowledge import load_knowledge
from wows_advisor.registry import ShipInfo, ShipRegistry
from wows_advisor.server import Feed, serve

FIXTURES = Path(__file__).parent / "fixtures"


def test_report_dict_ranks_enemies_by_threat(tmp_path):
    roster = load_roster(FIXTURES / "arena_random.json")
    a, b = roster.enemies[0].ship_id, roster.enemies[1].ship_id
    registry = ShipRegistry({
        roster.ours.ship_id: ShipInfo(roster.ours.ship_id, "PVSB018", "Ipiranga", 8, "Battleship", "x"),
        a: ShipInfo(a, "PZZD001", "Mild", 8, "Destroyer", "x"),
        b: ShipInfo(b, "PZZD002", "Scary", 8, "Destroyer", "x"),
    })
    kb_dir = tmp_path / "ships"
    kb_dir.mkdir()
    (kb_dir / "mild.yaml").write_text("ship: PZZD001\nname: Mild\nthreat:\n  BB: 1\n", encoding="utf-8")
    (kb_dir / "scary.yaml").write_text("ship: PZZD002\nname: Scary\nthreat:\n  BB: 3\n", encoding="utf-8")

    battle = report_to_dict(build_report(roster, registry, load_knowledge(kb_dir)))
    assert [e["name"] for e in battle["enemies"][:2]] == ["Scary", "Mild"]
    assert battle["enemies"][0]["threat"] == 3
    assert battle["enemies"][2]["threat"] is None
    assert battle["mode"] == "Random" and battle["us"]["cls"] == "BB"
    json.dumps(battle)  # must be JSON-serializable


def test_feed_serves_page_and_battles(tmp_path):
    feed = Feed(tmp_path)
    feed.add_roster(load_roster(FIXTURES / "arena_coop.json"), "replay")
    feed.add_roster(load_roster(FIXTURES / "arena_random.json"), "live")
    feed.add_roster(load_roster(FIXTURES / "arena_random.json"), "live")  # same battle again: no duplicate

    server = serve(feed, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        data = json.load(urllib.request.urlopen(base + "/api/battles", timeout=5))
        assert [b["mode"] for b in data["battles"]] == ["Random", "Co-op"]
        page = urllib.request.urlopen(base + "/", timeout=5)
        assert "<h1>XO</h1>" in page.read().decode("utf-8")
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        # Another site's name pointed at 127.0.0.1 (DNS rebinding), or a cross-site page: refused.
        port = server.server_address[1]
        for headers in ({"Host": f"evil.example:{port}"}, {"Origin": "http://evil.example"}):
            req = urllib.request.Request(base + "/api/battles", headers=headers)
            try:
                urllib.request.urlopen(req, timeout=5)
                raise AssertionError(f"served {headers}")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
        req = urllib.request.Request(base + "/api/battles", headers={"Host": f"localhost:{port}"})
        assert urllib.request.urlopen(req, timeout=5).status == 200
    finally:
        server.shutdown()
        server.server_close()


def test_finished_replay_shows_a_debrief_and_keeps_the_lesson(tmp_path, monkeypatch):
    from wows_advisor import debrief

    card = {"ship": "Ipiranga", "taken": 5950, "hits": 1, "lines": ["Most of it: BB AP 100%."],
            "by_type": [{"type": "BB AP", "damage": 5950, "share": 1.0}], "sources": []}
    kept = []
    from types import SimpleNamespace

    from wows_advisor import aar

    monkeypatch.setattr(debrief, "analyse_file", lambda path, registry, game_dir, maps: SimpleNamespace(card=card))
    monkeypatch.setattr(aar, "AAR_DIR", tmp_path / "aar")
    monkeypatch.setattr(debrief, "remember", kept.append)
    feed = Feed(tmp_path)
    roster = load_roster(FIXTURES / "arena_random.json")
    q = feed.subscribe()
    assert feed.debrief_replay(tmp_path / "x.wowsreplay", roster) is card
    # Not on the feed yet (the feed started after it): the card is added, then debriefed.
    assert feed.battles[0]["debrief"] is card and kept == [card]
    kinds = []
    while not q.empty():
        kinds.append(q.get()[1].get("debrief"))
    assert kinds[-1] is card

    monkeypatch.setattr(debrief, "analyse_file", lambda *a: (_ for _ in ()).throw(ValueError("odd replay")))
    assert feed.debrief_replay(tmp_path / "y.wowsreplay", roster) is None  # never takes the feed down
    feed.add_roster(roster, "live")  # a rebuild keeps the debrief
    assert feed.battles[0]["debrief"] is card

    # With a coach: the battle (with its XO briefing) goes to it for the after-action report.
    monkeypatch.setattr(debrief, "analyse_file", lambda path, registry, game_dir, maps: SimpleNamespace(card=card))
    got = []

    class Coach:
        game = True

        def after_battle(self, key, an, battle):
            got.append((key, battle["xo"]))

        def pending(self):
            return 0

    feed.coach = Coach()
    feed._update(feed.battles[0]["key"], xo={"state": "ready", "watch": "BB AP"})
    feed.debrief_replay(tmp_path / "x.wowsreplay", roster)
    for _ in range(50):
        if got:
            break
        time.sleep(0.02)
    assert got == [(feed.battles[0]["key"], {"state": "ready", "watch": "BB AP"})]
    # One already written is shown, not written again.
    aar.save("z.wowsreplay", {"state": "ready", "cost": ["a"], "facts": {}, "meta": {}}, tmp_path / "aar")
    feed.debrief_replay(tmp_path / "z.wowsreplay", roster)
    shown = dict(feed.battles[0]["aar"])
    assert shown.pop("score")["stamp"] is None  # a record without measurements gets no stamp
    assert shown == {"state": "ready", "cost": ["a"]} and len(got) == 1


def test_battles_sort_live_first_then_newest():
    from wows_advisor.server import _newest_first

    battles = [
        {"key": "a", "source": "replay", "started": "07.12.2026 22:28:36"},
        {"key": "b", "source": "replay", "started": "07.12.2026 21:27:15"},  # a late debrief of an old battle
        {"key": "c", "source": "live", "started": "07.12.2026 20:00:00"},
    ]
    assert [b["key"] for b in sorted(battles, key=_newest_first)] == ["c", "a", "b"]


def test_finished_replay_stops_the_live_clock(tmp_path, monkeypatch):
    from wows_advisor import server

    feed = server.Feed(tmp_path)
    roster = type("R", (), {"key": ("07.12.2026 19:41:00", "me", "PJSC209")})()
    feed.battles = [{"key": "|".join(roster.key), "source": "live", "clock_t0": 1.0, "started": "07.12.2026 19:41:00"}]
    monkeypatch.setattr(server, "load_roster", lambda path: roster)
    monkeypatch.setattr(server, "mode_key", lambda scenario: None, raising=False)
    monkeypatch.setattr(feed, "debrief_replay", lambda *a, **k: None)
    monkeypatch.setattr(server.operations, "is_scripted", lambda r: False)
    roster.scenario = ""
    feed.learn_replay(tmp_path / "x.wowsreplay")
    assert feed.battles[0]["source"] == "replay"


def _live_clock(tmp_path, monkeypatch, packet_times):
    """Track a battle whose live replay holds packets stamped with these stream times."""
    import os
    import struct

    from wows_advisor import server

    monkeypatch.setattr(server, "LAYOUT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "LAYOUT_GIVE_UP_SECONDS", 0.3)
    monkeypatch.setattr(server, "mode_key", lambda scenario: None)
    logged = []
    monkeypatch.setattr(server, "clock_log", logged.append)
    feed = server.Feed(tmp_path)
    roster = type("R", (), {"key": ("13.12.2026 16:36:07", "me", "PSSC107"), "scenario": "", "map_name": "Gold Harbor"})()
    feed.battles = [{"key": "|".join(roster.key), "source": "live", "clock_t0": None, "started": "13.12.2026 16:36:07"}]
    live, arena = tmp_path / server.LIVE_REPLAY, tmp_path / server.ARENA_FILENAME
    live.write_bytes(b"".join(struct.pack("<IIf", 2, 8, t) + b"ab" for t in packet_times))
    arena.write_text("{}", encoding="utf-8")
    now = time.time()
    # The game reuses the file: it was created, and last shows as modified, well before this battle.
    os.utime(live, (now - 600, now - 600))
    os.utime(arena, (now - 50, now - 50))
    feed._tracking = 1
    feed._track(roster, 1)
    return feed.battles[0]["clock_t0"], logged, now


def test_the_clock_starts_from_the_live_streams_own_packet_times(tmp_path, monkeypatch):
    """File dates don't mark the battle (the live replay is reused): the packets' stream times do."""
    t0, logged, now = _live_clock(tmp_path, monkeypatch, [0.0, 12.5, 45.0, 0.0])
    assert t0 is not None and abs(t0 / 1000 - (now - 45.0)) < 2
    assert logged and logged[0].startswith("clock started for Gold Harbor")


def test_no_clock_from_a_live_stream_left_by_an_older_battle(tmp_path, monkeypatch):
    t0, logged, _ = _live_clock(tmp_path, monkeypatch, [0.0, 900.0])
    assert t0 is None
    assert logged == ["no clock for Gold Harbor: the live replay held an older battle"]


def test_no_clock_while_the_live_stream_is_empty(tmp_path, monkeypatch):
    t0, logged, _ = _live_clock(tmp_path, monkeypatch, [])
    assert t0 is None
    assert logged == ["no clock for Gold Harbor: the live replay was still empty"]
