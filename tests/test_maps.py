import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

from wows_advisor.gamefiles import png_alpha
from wows_advisor.knowledge import ShipKnowledge
from wows_advisor.maps import MapKnowledge, analyze, caps_in, mode_name
from wows_advisor.matchup import Fact, Matchup
from wows_advisor.terrain import measure


def make_png(width, height, alpha_at):
    """An RGBA PNG whose alpha is alpha_at(x, y); rows use a mix of filter types."""
    raw = bytearray()
    prev = bytes(width * 4)
    for y in range(height):
        line = bytes(v for x in range(width) for v in (10, 20, 30, alpha_at(x, y)))
        ftype = y % 3  # 0 none, 1 sub, 2 up
        if ftype == 1:
            line_f = bytes((line[i] - (line[i - 4] if i >= 4 else 0)) & 0xFF for i in range(len(line)))
        elif ftype == 2:
            line_f = bytes((line[i] - prev[i]) & 0xFF for i in range(len(line)))
        else:
            line_f = line
        raw += bytes([ftype]) + line_f
        prev = line

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def test_png_alpha_decodes_filtered_rows():
    w, h, alpha = png_alpha(make_png(12, 9, lambda x, y: 255 if x > 6 else 0))
    assert (w, h) == (12, 9)
    assert all(alpha[y * 12 + x] == (255 if x > 6 else 0) for y in range(9) for x in range(12))


def test_terrain_regions_find_cover_and_open_sea():
    # 120 px map, 30 km across: one island block in the east-center, sea everywhere else.
    size = 120
    alpha = bytearray(size * size)
    for y in range(50, 70):
        for x in range(90, 110):
            alpha[y * size + x] = 255
    m = measure(size, size, alpha, 30)
    regions = m["regions"]
    assert regions["E"]["land_pct"] > 15 and regions["W"]["land_pct"] == 0
    assert regions["E"]["cover_pct"] > regions["W"]["cover_pct"]
    assert regions["W"]["open_pct"] > 80  # far from the only island
    assert m["farthest_km"] > 15


def test_scenario_names():
    assert caps_in("domination_4point_coop") == 4
    assert mode_name("domination_2point_coop") == "Domination, 2 caps"
    assert caps_in("armsrace") is None and mode_name("armsrace") == "Arms Race"


def _row(name, cls, facts=(), kb=None):
    m = Matchup(facts=[Fact(f, "danger", 1.0, f) for f in facts])
    return SimpleNamespace(name=name, cls=cls, matchup=m, kb=kb)


def _ship_kb(name, data):
    return ShipKnowledge(name, name, {"ship": name, "name": name, **data}, Path(f"{name}.yaml"))


def test_map_notes_join_terrain_with_lineup():
    terrain = {
        "land_pct": 6, "cover_pct": 25, "open_pct": 45, "farthest_km": 18,
        "regions": {r: {"land_pct": 0, "cover_pct": 5, "open_pct": 80, "farthest_km": 15}
                    for r in ("NW", "N", "NE", "W", "C", "E", "SW", "S", "SE")},
    }
    terrain["regions"]["E"] = {"land_pct": 12, "cover_pct": 55, "open_pct": 3, "farthest_km": 6}
    kb = MapKnowledge("x", {"space": "x", "name": "Test", "terrain": terrain}, Path("x.yaml"))
    far_bb = _row("Longbow", "BB", ["Outranges you (23.9 vs 18.7 km)"],
                  _ship_kb("Longbow", {"firepower": {"range_km": 23.9}}))
    dd = _row("Sneak", "DD", ["Stealth torps 9 km, 8 s to react"])
    us = SimpleNamespace(kb=_ship_kb("Us", {"firepower": {"range_km": 18.7}, "gimmick": "Secondary build"}))
    report = SimpleNamespace(roster=SimpleNamespace(scenario="domination_3point"), us=us, our_cls="BB",
                             enemies=[far_bb, dd], allies=[_row("Friend", "CA")])
    text = "\n".join(f"{n.kind}: {n.text}" for n in analyze(report, kb))
    assert "Open map" in text and "Cover E." in text
    assert "advantage: Fight in the islands (E)" in text and "secondaries" in text
    assert "danger: Avoid open water" in text and "Longbow 23.9 km vs your 18.7" in text
    assert "danger: Islands (E) hide torp launches: Sneak" in text
    assert "3 caps · DDs 1 vs your 0. They'll cap and spot first." in text


def test_map_notes_know_sides_once_the_spawn_is_read():
    from wows_advisor.layouts import Sides
    from wows_advisor.maps import layout_dict, region_of
    from wows_advisor.replay import Cap

    terrain = {"land_pct": 6, "cover_pct": 25, "open_pct": 45, "farthest_km": 18,
               "regions": {r: {"land_pct": 0, "cover_pct": 5, "open_pct": 80, "farthest_km": 15}
                           for r in ("NW", "N", "NE", "W", "C", "E", "SW", "S", "SE")}}
    terrain["regions"]["S"]["open_pct"] = 95
    kb = MapKnowledge("x", {"space": "x", "name": "Test", "size_km": 30, "terrain": terrain}, Path("x.yaml"))
    # 30 km map = 1000 units across. We start south; home cap B is south, A north is theirs.
    caps = [Cap(1, 0, 300, 100, index=0, team=0), Cap(2, 0, -300, 100, index=1, team=1)]
    sides = Sides(caps=caps, our_team=1, us=(0, -450), them=(0, 450), me=(0, -400), live=True)
    us = SimpleNamespace(kb=_ship_kb("Us", {"firepower": {"range_km": 18.7}}))
    report = SimpleNamespace(roster=SimpleNamespace(scenario="domination_2point"), us=us, our_cls="BB",
                             enemies=[], allies=[], sides=sides)
    text = "\n".join(n.text for n in analyze(report, kb))
    assert "You start S, enemy N (mirrored). Caps from you: B home 3, A theirs 21 km." in text
    assert "Open your S, their NW, their N." in text
    assert region_of(-400, 400, 30) == "NW" and region_of(0, 0, 30) == "C"
    lay = layout_dict(sides, 30)
    assert lay["us"] == {"x": 50.0, "y": 95.0} and lay["caps"][0]["owner"] == "them"
    assert lay["caps"][0]["r"] == 10.0  # 100 units of a 1000-unit map


def test_playable_size_is_the_bounds_less_a_two_chunk_border():
    from wows_advisor.gamefiles import playable_km

    # Bees to Honey: 20 chunks of 3 km, less 2 on each side -> the wiki's 48 km.
    assert playable_km(b'<space.settings>\n\t<bounds\n\t\t\tminX="-10"\n\t\t\tmaxX="9"\n\t\t\tminY="-10" />') == 48
    assert playable_km("<bounds> <minX> -8 </minX> <maxX> 7 </maxX> </bounds>") == 36  # older element form
    assert playable_km(b"<space.settings/>") is None


def test_operation_contacts_are_drawn_by_wave_on_the_minimap():
    from wows_advisor.maps import op_layout

    op = {"spawn": [0, -400], "waves": [
        {"contact_s": 90, "points": [{"x": 0, "z": 0, "cls": "DD"}, {"x": 200, "z": 0, "cls": "CA"}]},
        {"contact_s": 300, "points": [{"x": 900, "z": 0, "cls": "BB"}]},  # first seen past the edge
        {"contact_s": 400, "points": []},  # no positions learned for this one
    ]}
    lay = op_layout(op, 30)  # 30 km: 1000 world units across, center at 50 %
    assert lay["us"] == {"x": 50.0, "y": 90.0}
    first, second = lay["waves"]
    assert first["wave"] == 0 and [p["x"] for p in first["points"]] == [50.0, 70.0] and first["x"] == 60.0
    assert second["wave"] == 1 and second["points"][0]["x"] == 98.5 and second["points"][0]["edge"]
    assert op_layout(op, None) is None and op_layout({"waves": []}, 30) is None
