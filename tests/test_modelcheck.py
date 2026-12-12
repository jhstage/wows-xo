import pytest

from wows_advisor import modelcheck, operations, roles


@pytest.fixture(autouse=True)
def keep_ops_dir(monkeypatch):
    monkeypatch.setattr(operations, "OPS_DIR", operations.OPS_DIR)  # samples() points it at the fixtures


class Fake:
    """A model that names the first enemy, quickly, or answers nothing useful."""

    def __init__(self, good=True):
        self.model, self.good = "fake", good

    def check(self):
        pass

    def chat(self, system, user, schema, **kw):
        if "briefing" in schema.get("properties", {}):
            if not self.good:
                return {"briefing": ["Play well.", "Stay safe."], "keys": [], "targets": [], "opening": "",
                        "watch": "", "goal": ""}
            import json
            first = json.loads(user)["enemies"][0]["ship"]
            return {"briefing": [f"{first} is the first threat at 10 km.", f"Sink {first} by 5:00."],
                    "keys": [f"Sink {first} by 5:00."], "targets": [{"ship": first, "why": "x"}],
                    "opening": "", "watch": "", "goal": ""}
        return {"cost": [], "worked": "", "xo_call": "", "lesson": ""}


def test_samples_cover_both_jobs(monkeypatch):
    monkeypatch.setattr(roles, "_table", None)
    battles = modelcheck.samples()
    assert len(battles) == 13 and roles._table
    brief = modelcheck.briefing_battles(battles, 4)
    assert len(brief) == 4 and all(b["arena"]["gameType"] != "EventBattle" for b in brief)
    assert len({b["arena"]["mapDisplayName"] for b in brief}) == 4
    assert all(b["record"]["facts"]["costs_to_report"] for b in modelcheck.report_battles(battles, 3))


def test_a_good_briefing_model_passes_and_a_vague_one_is_weak(monkeypatch):
    monkeypatch.setattr(roles, "_table", None)
    battles = modelcheck.briefing_battles(modelcheck.samples(), 3)
    reg, kb = modelcheck.load()
    good = modelcheck.check_briefing(Fake(), battles, reg, kb, say=lambda s: None)
    assert good.good and "own lines kept in 3 of 3" in good.verdict
    weak = modelcheck.check_briefing(Fake(good=False), battles, reg, kb, say=lambda s: None)
    assert not weak.good and weak.verdict.startswith("weak")


def test_a_report_model_that_names_nothing_is_weak(monkeypatch):
    monkeypatch.setattr(roles, "_table", None)
    battles = modelcheck.report_battles(modelcheck.samples(), 2)
    reg, _ = modelcheck.load()
    r = modelcheck.check_report(Fake(), battles, reg, say=lambda s: None)
    assert not r.good and "had to fill" in r.verdict
