import pytest

from wows_advisor import ask, talk

BATTLE = {
    "clock_t0": 1_000_000, "duration_s": 1200,
    "enemies": [
        {"name": "Yamato", "cls": "BB", "threat": 3, "facts": [
            {"short": "AP overmatches your bow", "kind": "danger"}, {"short": "Outranges you (26 vs 16 km)", "kind": "danger"}],
         "kb": {"consumables": [], "torpedoes": None}},
        {"name": "Kitakaze", "cls": "DD", "threat": 2, "facts": [{"short": "Spots you first", "kind": "danger"}],
         "kb": {"consumables": [], "torpedoes": {"range_km": 10}}},
        {"name": "Moskva", "cls": "CA", "threat": 1, "facts": [],
         "kb": {"consumables": [{"name": "radar", "range_km": 11.7}], "torpedoes": None}},
    ],
    "allies": [{"name": "Nürnberg", "cls": "CA", "role": {"label": "Area-control cruiser"}}],
    "orders": {"job": "Destroyer hunter", "win": "Their 1 DDs die by 10:30",
               "hunt": [{"ship": "Kitakaze", "why": "radar beats its 6.1 km"}],
               "meet": [{"ship": "Yamato", "do": "angle away and kite", "threat": 3}],
               "phases": [{"name": "Opening", "order": "Follow your DDs to the caps", "from_s": 30},
                          {"name": "Mid", "order": "Radar their DDs out of caps", "from_s": 270},
                          {"name": "Endgame", "order": "Hold caps, keep cover", "from_s": 930}]},
}


@pytest.mark.parametrize("heard, said", [
    ("What about the Yamato?", "Yamato: Severe threat. A P overmatches your bow. Outranges you (26 versus 16 kilometers). "
                               "Angle away and kite."),
    ("kitty casey", "Kitakaze: Real threat. Spots you first. Hunt it: radar beats its 6.1 kilometers."),
    ("who has radar", "Radar: Moskva. Longest 11.7 kilometers, Moskva."),
    ("any hydro", "No enemy hydro."),
    ("torpedoes", "Torpedoes on 1: longest 10 kilometers, Kitakaze."),
    ("is there a carrier", "No enemy carrier."),
    ("who should I shoot", "Kitakaze: radar beats its 6.1 kilometers."),
    ("what's my job", "Destroyer hunter. Mid: Radar their destroyers out of caps."),
    ("how much time is left", "15 minutes 0 seconds left."),
    ("their destroyers", "Enemy destroyers: Kitakaze."),
    ("Nuremberg", "Nürnberg is on our team, Area-control cruiser."),
    ("mumble", ask.HELP),
])
def test_answers(heard, said):
    # 330 s after load: 300 s of battle, so the mid phase, 15:00 on the game's clock.
    assert ask.answer(BATTLE, heard, now_ms=1_000_000 + 330_000) == said


def test_repeat_and_no_battle():
    assert ask.answer(BATTLE, "say again", last="Yamato: Severe threat.") == "Yamato: Severe threat."
    assert ask.answer(None, "radar") == "No battle loaded."


class FakeRecorder:
    def __init__(self):
        self.on = False

    def start(self):
        self.on = True

    def stop(self):
        self.on = False
        return [0.0] * 100


def test_hold_ask_release():
    keys, now, said = [], [0.0], []
    loop = talk.Talk(lambda: keys[-1], FakeRecorder(), lambda audio, names: "who has radar", lambda: BATTLE,
                     said.append, clock=lambda: now[0])
    keys.append(True)
    assert loop.step() is None and loop.recorder.on  # held: recording
    now[0] = 1.5
    assert loop.step() is None
    keys.append(False)
    assert loop.step() == "Radar: Moskva. Longest 11.7 kilometers, Moskva."
    assert said == ["Radar: Moskva. Longest 11.7 kilometers, Moskva."] and not loop.recorder.on
    # A tap too short to be a question is dropped without a word.
    keys.append(True)
    loop.step()
    now[0] = 1.6
    keys.append(False)
    assert loop.step() is None and len(said) == 1


def test_names_prime_the_recognizer_and_failures_ask_again():
    seen = {}

    def recognize(audio, names):
        seen["names"] = names
        raise RuntimeError("no model")

    keys, now, said = [True], [0.0], []
    loop = talk.Talk(lambda: keys[-1], FakeRecorder(), recognize, lambda: BATTLE, said.append, clock=lambda: now[0])
    loop.step()
    now[0], keys[0] = 2.0, False
    assert loop.step() == "Say again." and "Yamato" in seen["names"] and "Nürnberg" in seen["names"]


def test_key_names():
    assert talk.key_code("xbutton2") == 0x06 and talk.key_code("F13") == 0x7C and talk.key_code("V") == 0x56
    assert talk.key_code("nonsense") is None


def test_radio_filter_keeps_the_words_in_the_radio_band():
    np = pytest.importorskip("numpy")
    from wows_advisor.neural import radio

    rate = 24_000
    t = np.arange(rate) / rate
    low, mid = np.sin(2 * np.pi * 100 * t), np.sin(2 * np.pi * 1000 * t)
    out_low, out_mid = radio(low, rate), radio(mid, rate)
    assert len(out_mid) > len(mid)  # the squelch bursts at each end
    words = slice(int(rate * 0.13), -int(rate * 0.13))  # past the squelch bursts
    assert np.abs(out_low[words]).max() < 0.1 and np.abs(out_mid[words]).max() > 0.5


def test_talk_setup_with_no_keyboard_downloads_nothing(monkeypatch, capsys):
    import io
    from types import SimpleNamespace

    from wows_advisor import cli, neural

    monkeypatch.setattr(talk, "missing", lambda: [])
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    monkeypatch.setattr(cli, "_battle_loaded", lambda cfg: False)
    monkeypatch.setattr(talk, "model_ready", lambda: False)
    monkeypatch.setattr(neural, "ready", lambda: False)
    fetched = []
    monkeypatch.setattr(talk, "download_model", lambda: fetched.append("stt"))
    monkeypatch.setattr(neural, "download", lambda: fetched.append("voice"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    cli.cmd_talk_setup(SimpleNamespace(yes=False), None)
    out = capsys.readouterr().out
    assert fetched == [] and "speech model: skipped" in out and "neural voice: skipped" in out
