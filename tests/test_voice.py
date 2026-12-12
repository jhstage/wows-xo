from wows_advisor.config import load_config
from wows_advisor.voice import Callouts, bearing, mix, plan, target_line

T0 = 1_000_000_000_000  # epoch ms the battle loaded


def op_battle(**extra):
    return {
        "key": "op", "source": "live", "clock_t0": T0, "duration_s": 1200,
        "enemies": [{"name": "Myoko", "expected": {"wave": 0}}],
        "operation": {"waves": [
            {"contact_s": 120, "classes": {"CA": 3}, "where": "S 12 km"},
            {"contact_s": 20, "classes": {"DD": 1}, "where": None},  # too soon for a 30 s warning
        ]},
        "xo": None,
        **extra,
    }


def run(callouts, battle, seconds):
    """Tick once per half second from load up to ``seconds``; return (elapsed, line) pairs."""
    heard = []
    for half in range(int(seconds * 2) + 1):
        t = half / 2
        for line in callouts.tick(battle, now_ms=T0 + t * 1000):
            heard.append((t, line))
    return heard


def test_words():
    assert mix({"CA": 3, "DD": 1}) == "three cruisers, one destroyer"
    assert bearing("SW 13 km") == "southwest" and bearing(None) == ""


def test_wave_warnings_at_thirty_and_ten_seconds():
    said = []
    heard = run(Callouts(said.append), op_battle(), 130)
    assert heard == [
        (0, "XO online."),
        (0, "Top threat: Myoko."),
        (10, "Contact in ten seconds: one destroyer."),
        (90, "Contact in thirty seconds: three cruisers, south."),
        (110, "Ten seconds, south."),
    ]
    assert said == [line for _, line in heard]


def test_each_callout_once_and_none_when_late():
    c = Callouts(lambda _: None)
    b = op_battle()
    # The feed starts 100 s in: the 30 s warning for the 120 s wave is 10 s stale and dropped.
    assert c.tick(b, now_ms=T0 + 100_000) == ["XO online.", "Top threat: Myoko."]
    assert c.tick(b, now_ms=T0 + 101_000) == []
    assert c.tick(b, now_ms=T0 + 110_000) == ["Ten seconds, south."]
    assert c.tick(b, now_ms=T0 + 110_500) == []


def test_waits_for_the_xo_then_names_its_target():
    c = Callouts(lambda _: None)
    b = op_battle(operation=None, xo={"state": "thinking"})
    assert c.tick(b, now_ms=T0 + 5_000) == ["XO online."]  # at once: the briefing comes later
    b["xo"] = {"state": "ready", "targets": [{"ship": "Yamato", "why": "..."}]}
    assert c.tick(b, now_ms=T0 + 6_000) == ["Sink the Yamato first."]


def test_no_intel_mode_says_so_once_and_names_no_target():
    c = Callouts(lambda _: None)
    ships = [{"name": f"ship #{i}", "cls": "?", "tier": None} for i in range(12)]
    b = op_battle(operation=None, enemies=ships, xo={"state": "ready", "no_intel": True, "targets": []})
    assert c.tick(b, now_ms=T0 + 1_000) == ["XO online. No intel for this mode."]
    assert c.tick(b, now_ms=T0 + 60_000) == []
    assert target_line(b) is None


def test_speaker_logs_what_it_said_and_where(tmp_path):
    from wows_advisor.voice import Speaker

    heard = []
    s = Speaker(device="Head$et'; rm", on_result=lambda *a: heard.append(a), log_path=tmp_path / "voice.log")
    assert s.device == "Headet rm"  # nothing that could break out of the script

    class Proc:  # what the speech process writes back
        stdout = [b"said\tdefault: Headset Earphone (CORSAIR)\tXO online.\r\n",
                  b"error\tNo audio device\tSink the Yamato first.\r\n", b"noise\r\n"]

    s._read(Proc())
    assert heard == [("said", "default: Headset Earphone (CORSAIR)", "XO online."),
                     ("error", "No audio device", "Sink the Yamato first.")]
    log = (tmp_path / "voice.log").read_text(encoding="utf-8")
    assert "said: XO online.  [default: Headset Earphone (CORSAIR)]" in log and "error: Sink the Yamato" in log


def test_voice_device_setting(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("voice_device = 'Headset'\n", encoding="utf-8")
    assert load_config(cfg).voice_device == "Headset" and load_config(tmp_path / "none.toml").voice_device == ""


def test_silent_for_replays_and_after_the_battle():
    c = Callouts(lambda _: None)
    assert c.tick(op_battle(source="replay"), now_ms=T0 + 90_000) == []
    assert c.tick(op_battle(), now_ms=T0 + 90_000, in_battle=False) == []


def test_pvp_minutes_left():
    b = op_battle(operation=None)
    times = [(c.at_s, c.text) for c in plan(b, (8, 3))]
    assert times == [(30 + 1200 - 480, "About eight minutes left."), (30 + 1200 - 180, "About three minutes left.")]
    assert plan(b, ()) == []


def test_voice_is_off_by_default(tmp_path):
    assert load_config(tmp_path / "missing.toml").voice is False
    cfg = tmp_path / "config.toml"
    cfg.write_text("voice = true\nvoice_phases = []\n", encoding="utf-8")
    loaded = load_config(cfg)
    assert loaded.voice is True and loaded.voice_phases == ()


def test_feed_tells_the_page_whether_voice_is_on(tmp_path):
    from wows_advisor.server import Feed

    feed = Feed(tmp_path)
    assert feed.status()["voice"] is False and feed.newest() is None and not feed.in_battle()
