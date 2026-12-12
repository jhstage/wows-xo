import yaml

from wows_advisor import kbdraft
from wows_advisor.knowledge import load_knowledge
from wows_advisor.registry import ShipInfo, ShipRegistry

PROFILE = {
    "artillery": {"gun_rate": 15.0, "distance": 15.8, "shells": {"AP": {"name": "152 mm AP"}, "HE": {"name": "152 mm HE"}},
                  "slots": {"0": {"name": "152 mm/50 Mk XXIII"}}},
    "torpedoes": {"distance": 10.0, "torpedo_speed": 62, "visibility_dist": 1.3},
    "concealment": {"detect_distance_by_ship": 11.6, "detect_distance_by_plane": 8.5},
}
WIKI = {
    "url": "https://wiki.worldofwarships.com/Ship:Testship", "pros": ["Good radar"], "cons": ["Thin armor", "Slow"],
    "belt": 114, "deck": 19, "extremities": 16, "he_pen": 30, "secondary_km": None, "has_sap": False,
    "torpedoes": None, "special": None,
    "consumables": "Consumables Slot 1: Repair Party (3 charges, 28.0s action, 80.0s cooldown) "
                   "Slot 2: Surveillance Radar (9km, 3 charges, 40.0s action, 120.0s cooldown) or "
                   "Hydroacoustic Search (3 charges, 100.0s action, 120.0s cooldown)",
}


def test_a_draft_is_a_valid_entry_with_its_numbers_and_threats(tmp_path):
    text = kbdraft.entry_yaml({"index": "PXSC001", "name": "Testship", "cls": "CA", "profile": PROFILE, "wiki": WIKI},
                              "2026-12-11", "15.12")
    d = yaml.safe_load(text)
    assert d["ship"] == "PXSC001" and d["class"] == "CA" and d["verified"]["patch"] == "15.12"
    assert d["firepower"] == {"main_caliber_mm": 152, "shells": ["AP", "HE"], "he_pen_mm": 30, "reload_s": 4.0,
                              "range_km": 15.8}
    assert d["torpedoes"]["range_km"] == 10 and d["concealment"]["surface_km"] == 11.6
    radar, hydro = [c for c in d["consumables"] if c["name"] in ("radar", "hydro")]
    assert radar["range_km"] == 9 and "range_km" not in hydro  # no range given: none guessed
    assert d["threat"]["DD"] == 3  # a radar cruiser
    assert d["weaknesses"] == ["Thin armor", "Slow"] and d["gimmick"] == "Good radar"
    (tmp_path / "testship.yaml").write_text(text, encoding="utf-8")
    assert load_knowledge(tmp_path).get("PXSC001")  # the app reads it


def test_no_wiki_page_gives_numbers_only():
    d = yaml.safe_load(kbdraft.entry_yaml({"index": "PXSD002", "name": "Boat", "cls": "DD", "profile": PROFILE,
                                           "wiki": {"missing": True}}, "2026-12-11", None))
    assert d["verified"]["source"] == "api" and "patch" not in d["verified"]
    assert "armor" not in d and "consumables" not in d and d["threat"]["BB"] == 3


class FakeApi:
    def __init__(self):
        self.calls = []

    def game_version(self):
        return "15.12"

    def get(self, endpoint, **params):
        self.calls.append(endpoint)
        return {i: {"modules_tree": {}, "default_profile": PROFILE} for i in params["ship_id"].split(",")}

    def top_profile(self, ship_id, tree):
        return tree.get("default_profile")


def test_draft_writes_only_ships_without_an_entry_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(kbdraft, "fetch_wiki", lambda name: {"missing": True})
    (tmp_path / "old.yaml").write_text("ship: PXSC001\nname: Old\nclass: CA\n# hand edited\n", encoding="utf-8")
    (tmp_path / "maestrale.yaml").write_text("ship: PXSD999\nname: Other\nclass: DD\n", encoding="utf-8")
    reg = ShipRegistry({
        1: ShipInfo(1, "PXSC001", "Old", 5, "Cruiser", "x", False),
        2: ShipInfo(2, "PISD105", "Maestrale", 5, "Destroyer", "italy", False),
        3: ShipInfo(3, "PXSB003", "Big One", 11, "Battleship", "x", False),
    }, "now")
    todo = kbdraft.missing(reg, tmp_path)
    assert [s.index for s in todo] == ["PISD105", "PXSB003"]
    assert [s.index for s in kbdraft.missing(reg, tmp_path, range(11, 12))] == ["PXSB003"]

    written = kbdraft.draft(FakeApi(), todo, tmp_path, workers=2)
    assert sorted(p.name for p in written) == ["big-one.yaml", "maestrale-pisd105.yaml"]  # name taken: keeps both
    assert "# hand edited" in (tmp_path / "old.yaml").read_text(encoding="utf-8")
    assert kbdraft.draft(FakeApi(), kbdraft.missing(reg, tmp_path), tmp_path) == []  # nothing left to draft
