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


def test_the_wiki_text_comes_out_and_goes_back_the_same():
    rec = {"index": "PXSC001", "name": "Testship", "cls": "CA", "profile": PROFILE, "wiki": WIKI}
    text = kbdraft.entry_yaml(rec, "2026-12-11", "15.12")
    stripped = kbdraft.strip_wiki_text(text)
    d = yaml.safe_load(stripped)
    assert "gimmick" not in d and "weaknesses" not in d and "Thin armor" not in stripped
    assert {**d, "gimmick": "Good radar", "weaknesses": ["Thin armor", "Slow"]} == yaml.safe_load(text)
    assert kbdraft.strip_wiki_text(stripped) == stripped
    assert kbdraft.fill_wiki_text(stripped, WIKI) == text


def test_only_wiki_drafts_are_stripped():
    numbers_only = kbdraft.entry_yaml({"index": "PXSD002", "name": "Boat", "cls": "DD", "profile": PROFILE,
                                       "wiki": {"missing": True}}, "2026-12-11", None)
    hand = 'ship: PXSC003\nname: "Mine"\nclass: CA\ngimmick: "my own words"\nweaknesses:\n  - "mine too"\n'
    assert kbdraft.strip_wiki_text(numbers_only) == numbers_only
    assert kbdraft.strip_wiki_text(hand) == hand


def test_wiki_text_fills_every_marked_draft(tmp_path):
    no_pros = {**WIKI, "pros": [], "cons": []}
    for name, wiki in (("Testship", WIKI), ("Plain", no_pros)):
        text = kbdraft.entry_yaml({"index": "PX" + name, "name": name, "cls": "CA", "profile": PROFILE, "wiki": wiki},
                                  "2026-12-11", "15.12")
        (tmp_path / f"{name}.yaml").write_text(kbdraft.strip_wiki_text(text), encoding="utf-8")
        (tmp_path / f"{name}.want").write_text(text, encoding="utf-8")
    (tmp_path / "Gone.yaml").write_text(kbdraft.strip_wiki_text(text).replace('"Plain"', '"Gone"'), encoding="utf-8")
    pages = {"Testship": WIKI, "Plain": no_pros}
    filled, lost = kbdraft.fill_all(tmp_path, fetch=lambda n: pages.get(n, {"missing": True}), progress=lambda *_: None)
    assert (filled, lost) == (2, 1)
    for name in pages:
        assert (tmp_path / f"{name}.yaml").read_text(encoding="utf-8") == (tmp_path / f"{name}.want").read_text(
            encoding="utf-8")
    assert kbdraft.WIKI_TEXT_MARK in (tmp_path / "Gone.yaml").read_text(encoding="utf-8")  # kept for a later try


def test_a_copy_borrows_its_base_ships_wiki_page_and_says_so():
    from wows_advisor import kbdraft

    pages = {"Iowa": {"url": "https://wiki.worldofwarships.com/Ship:Iowa", "pros": ["Fast"], "cons": []}}
    fetch = lambda name: pages.get(name, {"missing": True})  # noqa: E731
    assert kbdraft.base_name("Iowa 2") == "Iowa" and kbdraft.base_name("Odin TE") == "Odin"
    assert kbdraft.base_name("Conqueror CLR") == "Conqueror" and kbdraft.base_name("Utah") is None
    assert kbdraft.fetch_wiki_or_base("Iowa 2", fetch)["borrowed"] == "Iowa"
    assert kbdraft.fetch_wiki_or_base("Iowa", fetch).get("borrowed") is None
    assert kbdraft.fetch_wiki_or_base("Utah", fetch) == {"missing": True}
    assert kbdraft.fetch_wiki_or_base("Montana 2", fetch) == {"missing": True}  # no base page either
    text = kbdraft.entry_yaml({"index": "PASB919", "name": "Iowa 2", "cls": "BB", "profile": {},
                               "wiki": kbdraft.fetch_wiki_or_base("Iowa 2", fetch)}, "2026-12-13", None)
    assert "Ship:Iowa (the page of Iowa, which this ship copies)" in text and "source: wiki" in text
