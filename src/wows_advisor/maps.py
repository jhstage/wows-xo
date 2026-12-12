"""Map knowledge and map analysis.

knowledge/maps/<space>.yaml holds one entry per map, keyed by the game's space name (the
roster's ``mapDisplayName``, e.g. ``16_OC_bees_to_honey``). ``sync-maps`` writes first drafts:
the display name from the Wargaming API, size and description from the wiki, terrain measured
from the game's own minimap (land mask), plus the minimap image in data/maps/ for the feed.

``analyze`` turns that terrain into notes about *this* battle: where your ship's strengths and
the enemy's threats play out, in compass terms (north is up). Once the battle starts and the
spawn is read (see layouts.py), regions are tagged with whose side they are on and the caps
are listed by distance.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import DATA_DIR, PROJECT_ROOT
from .replay import METRES_PER_UNIT
from .terrain import REGIONS

MAP_KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge" / "maps"
MAP_IMAGE_DIR = DATA_DIR / "maps"
AUTO_HEADER = "# Auto-generated first draft"
# The public repo ships map entries without the wiki's description (its text isn't ours to share);
# sync-maps fetches it on the player's own machine.
MISSING_DESCRIPTION = "description: null  # the wiki's text: sync-maps fetches it"
SIZE_FROM_BOUNDS = "from the space.settings bounds, less their 2-chunk border"
WIKI = "https://wiki.worldofwarships.com/"
UA = "Mozilla/5.0 (wows-advisor research)"

COVERED_PCT = 40  # a region is "covered" when this much of its water is within 2 km of an island
OPEN_PCT = 50  # a region is "open sea" when this much of its water is over 5 km from any island


@dataclass
class MapKnowledge:
    space: str
    data: dict[str, Any]
    path: Path

    @property
    def name(self) -> str:
        return self.data.get("name") or self.space

    @property
    def terrain(self) -> dict:
        return self.data.get("terrain") or {}

    def regions(self) -> dict[str, dict]:
        return self.terrain.get("regions") or {}

    def covered(self) -> list[str]:
        rs = self.regions()
        return sorted((r for r, s in rs.items() if s.get("cover_pct", 0) >= COVERED_PCT),
                      key=lambda r: -rs[r]["cover_pct"])

    def open(self) -> list[str]:
        rs = self.regions()
        return sorted((r for r, s in rs.items() if s.get("open_pct", 0) >= OPEN_PCT),
                      key=lambda r: -rs[r]["open_pct"])


@dataclass
class MapBase:
    entries: dict[str, MapKnowledge] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def get(self, space: str) -> MapKnowledge | None:
        return self.entries.get(space.removeprefix("spaces/"))


def load_maps(directory: Path = MAP_KNOWLEDGE_DIR) -> MapBase:
    base = MapBase()
    if not directory.is_dir():
        return base
    for path in sorted(directory.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            base.errors.append(f"{path.name}: YAML error: {exc}")
            continue
        if not isinstance(data, dict) or not data.get("space"):
            base.errors.append(f"{path.name}: needs a `space` field")
            continue
        base.entries[data["space"]] = MapKnowledge(data["space"], data, path)
    return base


def caps_in(scenario: str) -> int | None:
    m = re.search(r"domination_(\d)point", scenario or "")
    return int(m.group(1)) if m else None


def mode_name(scenario: str) -> str | None:
    s = (scenario or "").lower()
    if caps_in(s):
        return f"Domination, {caps_in(s)} caps"
    if s.startswith("domination"):
        return "Domination"
    for key, name in (("standart", "Standard battle"), ("standard", "Standard battle"), ("epicenter", "Epicenter"),
                      ("armsrace", "Arms Race")):
        if key in s:
            return name
    return None


# ---------------------------------------------------------------- analysis


@dataclass
class MapNote:
    text: str
    kind: str = "info"  # "danger", "advantage" or "info"

    def as_dict(self) -> dict:
        return {"text": self.text, "kind": self.kind}


def _half(size_km: float) -> float:
    """Half the map's width in world units."""
    return size_km * 1000 / METRES_PER_UNIT / 2


def region_of(x: float, z: float, size_km: float) -> str:
    h = _half(size_km)
    col = min(2, max(0, int((x + h) / (2 * h) * 3)))
    row = min(2, max(0, int((h - z) / (2 * h) * 3)))
    return REGIONS[row][col]


def region_center(region: str, size_km: float) -> tuple[float, float]:
    h = _half(size_km)
    for row, names in enumerate(REGIONS):
        if region in names:
            col = names.index(region)
            return (-h + (col + 0.5) * 2 * h / 3, h - (row + 0.5) * 2 * h / 3)
    return (0.0, 0.0)


def side_tags(sides, size_km: float | None) -> dict[str, str]:
    """{region: "yours" | "theirs"} for regions clearly nearer one spawn than the other."""
    if not sides or not sides.us or not sides.them or not size_km:
        return {}
    tags = {}
    for row in REGIONS:
        for r in row:
            c = region_center(r, size_km)
            d_us, d_them = sides.km(c, sides.us), sides.km(c, sides.them)
            if d_us < 0.7 * d_them:
                tags[r] = "yours"
            elif d_them < 0.7 * d_us:
                tags[r] = "theirs"
    return tags


def _where(regions: list[str], limit: int = 3, tags: dict[str, str] | None = None) -> str:
    """Compass codes as printed on the minimap grid: "your E, C, their N"."""
    tags = tags or {}
    word = {"yours": "your", "theirs": "their"}
    return ", ".join(f"{word[tags[r]]} {r}" if r in tags else r for r in regions[:limit])


def _names(rows, limit: int = 3) -> str:
    names = [r.name for r in rows]
    if len(names) > limit:
        return ", ".join(names[:limit]) + f" +{len(names) - limit}"
    return ", ".join(names)


def _has(row, prefix: str) -> bool:
    return bool(row.matchup) and any(f.short.startswith(prefix) for f in row.matchup.facts)


def analyze(report, kb: MapKnowledge | None) -> list[MapNote]:
    """Short notes about this battle's map, against our ship and this enemy lineup.

    Regions are the compass codes drawn on the minimap (NW … SE, C for center).
    """
    notes: list[MapNote] = []
    caps = caps_in(report.roster.scenario)
    if kb is None or not kb.regions():
        if caps:
            notes.append(MapNote(f"{caps} caps."))
        return notes

    t = kb.terrain
    covered, open_ = kb.covered(), kb.open()
    sides = getattr(report, "sides", None)
    size_km = kb.data.get("size_km")
    tags = side_tags(sides, size_km)

    def where(regions: list[str], limit: int = 3) -> str:
        return _where(regions, limit, tags)

    us = report.us
    us_kb = us.kb.data if us.kb else {}
    our_range = (us_kb.get("firepower") or {}).get("range_km")
    our_cls = report.our_cls
    enemies = report.enemies

    # 0. Sides, once the battle has started.
    if sides and sides.us and size_km:
        mine, theirs = region_of(*sides.us, size_km), sides.them and region_of(*sides.them, size_km)
        line = f"You start {mine}" + (f", enemy {theirs} (mirrored)." if theirs else ".")
        origin = sides.me or sides.us
        if sides.caps:
            ranked = sorted(sides.caps, key=lambda c: sides.km((c.x, c.z), origin))
            parts = []
            for c in ranked:
                own = sides.owner(c)
                tag = " home" if own == "us" else " theirs" if own == "them" else ""
                parts.append(f"{c.letter}{tag} {sides.km((c.x, c.z), origin):.0f}")
            line += " Caps from you: " + ", ".join(parts) + " km."
        notes.append(MapNote(line))

    # 1. What kind of map this is.
    open_pct = t.get("open_pct", 0)
    feel = "Open map" if open_pct >= 40 else "Close-quarters map" if open_pct <= 28 else "Mixed map"
    line = f"{feel}: {open_pct:.0f}% of water is 5+ km from islands."
    if covered:
        line += f" Cover {where(covered)}."
    if open_:
        line += f" Open {where(open_)}."
    notes.append(MapNote(line))

    # 2. Where our ship wants to fight.
    outrangers = [r for r in enemies if _has(r, "Outranges you")]
    outranged = [r for r in enemies if r.cls != "DD" and _has(r, "You outrange")]
    secondaries = "secondar" in (us_kb.get("gimmick") or "").lower() or "secondar" in (us_kb.get("playstyle") or "").lower()
    close_range = our_cls in ("DD", "SS") or secondaries or len(outrangers) >= 2
    long_range = our_cls in ("BB", "CA") and len(outranged) >= 2 and not secondaries

    if close_range and covered:
        why = []
        if outrangers:
            why.append(f"blocks the range of {_names(outrangers, 2)}")
        if secondaries:
            why.append("lets your secondaries reach")
        if our_cls == "DD":
            why.append("blocks their spotting")
        notes.append(MapNote(f"Fight in the islands ({where(covered)})" + (f": cover {', '.join(why)}." if why else "."),
                             "advantage"))
    if outrangers and open_:
        far = max(outrangers, key=lambda r: (r.kb.section("firepower").get("range_km") or 0) if r.kb else 0)
        rng = far.kb.section("firepower").get("range_km") if far.kb else None
        notes.append(MapNote(f"Avoid open water ({where(open_, 2)}): "
                             + (f"{far.name} {rng:g} km vs your {our_range:g}" if rng and our_range else _names(outrangers))
                             + (f" (+{len(outrangers) - 1} more outranging you)." if len(outrangers) > 1 else "."), "danger"))
    if long_range and open_:
        notes.append(MapNote(f"Open water ({where(open_, 2)}) suits your {our_range:g} km guns vs "
                             f"{_names(outranged, 2)}.", "advantage"))

    # 3. Threats the terrain helps.
    torps = [r for r in enemies if _has(r, "Stealth torps")]
    if torps and covered and our_cls in ("BB", "CA"):
        notes.append(MapNote(f"Islands ({where(covered, 2)}) hide torp launches: {_names(torps)}.", "danger"))
    radar = [r for r in enemies if r.kb and r.kb.consumable("radar")]
    if radar and covered and (our_cls in ("DD", "SS") or (us.kb and us.kb.consumable("smoke"))):
        ranges = sorted({c.get("range_km") for r in radar if (c := r.kb.consumable("radar")) and c.get("range_km")})
        rtxt = f" {'/'.join(f'{x:g}' for x in ranges)} km" if ranges else ""
        notes.append(MapNote(f"Radar{rtxt} behind islands ({where(covered, 2)}): {_names(radar, 2)}. "
                             "Find them before you smoke or cap.", "danger"))
    if any(r.cls == "CV" for r in enemies) and open_pct >= 35:
        notes.append(MapNote("Enemy carrier, open map: little island cover from planes. Stay near your AA.", "danger"))

    # 4. Caps and destroyers.
    if caps:
        theirs = sum(1 for r in enemies if r.cls == "DD")
        ours = sum(1 for r in report.allies if r.cls == "DD") + (1 if our_cls == "DD" else 0)
        line, kind = f"{caps} caps · DDs {theirs} vs your {ours}.", "info"
        if theirs > ours:
            line, kind = line + " They'll cap and spot first.", "danger"
        elif ours > theirs:
            line, kind = line + " Your side should cap first.", "advantage"
        notes.append(MapNote(line, kind))
    return notes


def _pct(p: tuple[float, float], size_km: float) -> dict:
    h = _half(size_km)
    return {"x": round((p[0] + h) / (2 * h) * 100, 2), "y": round((h - p[1]) / (2 * h) * 100, 2)}


def layout_dict(sides, size_km: float | None) -> dict | None:
    """Caps and spawns as percentages of the minimap (left, top), for drawing over it."""
    if not sides or not size_km:
        return None
    h = _half(size_km)
    return {
        "caps": [{**_pct((c.x, c.z), size_km), "r": round(c.radius / (2 * h) * 100, 2), "letter": c.letter,
                  "owner": sides.owner(c)} for c in sides.caps],
        "us": _pct(sides.us, size_km) if sides.us else None,
        "them": _pct(sides.them, size_km) if sides.them else None,
        "me": _pct(sides.me, size_km) if sides.me else None,
        "live": sides.live,
    }


EDGE_PCT = 1.5  # contacts first seen past the playable edge (bots spawn in the border) sit on it


def op_layout(op: dict | None, size_km: float | None) -> dict | None:
    """An operation's learned spawn and first contacts, as minimap percentages.

    Contacts are grouped by wave (index into op["waves"]), each wave with a label point at
    the middle of its contacts, so the map reads against the contact rail's times.
    """
    if not op or not size_km:
        return None
    clamp = lambda v: min(100 - EDGE_PCT, max(EDGE_PCT, v))  # noqa: E731
    waves = []
    for n, w in enumerate(op.get("waves") or []):
        pts = []
        for p in w.get("points") or []:
            raw = _pct((p["x"], p["z"]), size_km)
            pt = {"x": clamp(raw["x"]), "y": clamp(raw["y"]), "cls": p.get("cls")}
            if pt["x"] != raw["x"] or pt["y"] != raw["y"]:
                pt["edge"] = True
            pts.append(pt)
        if pts:
            waves.append({"wave": n, "contact_s": w.get("contact_s"), "points": pts,
                          "x": round(sum(p["x"] for p in pts) / len(pts), 2),
                          "y": round(sum(p["y"] for p in pts) / len(pts), 2)})
    spawn = op.get("spawn")
    if not waves and not spawn:
        return None
    return {"caps": [], "us": _pct(spawn, size_km) if spawn else None, "them": None, "me": None,
            "live": False, "waves": waves}


def map_dict(report, kb: MapKnowledge | None) -> dict:
    """The map part of the feed: name, size, mode, image, caps and spawns, notes."""
    space = report.roster.map_name.removeprefix("spaces/")
    image = MAP_IMAGE_DIR / f"{space}.png"
    size_km = kb.data.get("size_km") if kb else None
    return {
        "space": space,
        "name": kb.name if kb else None,
        "size_km": kb.data.get("size_km") if kb else None,
        "mode": mode_name(report.roster.scenario),
        "image": f"/maps/{space}.png" if image.exists() else None,
        "about": kb.data.get("description") if kb else None,
        "covered": kb.covered() if kb else [],
        "open": kb.open() if kb else [],
        "sides": side_tags(getattr(report, "sides", None), size_km),
        "layout": layout_dict(getattr(report, "sides", None), size_km)
        or op_layout(getattr(report, "operation", None), size_km),
        "notes": [n.as_dict() for n in analyze(report, kb)],
    }


# ---------------------------------------------------------------- sync


def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_arenas(app_id: str, realm: str = "na") -> list[dict]:
    """[{map_id, name, space}] from the Wargaming API."""
    host = {"na": "api.worldofwarships.com", "eu": "api.worldofwarships.eu",
            "asia": "api.worldofwarships.asia"}.get(realm, "api.worldofwarships.com")
    url = f"https://{host}/wows/encyclopedia/battlearenas/?application_id={urllib.parse.quote(app_id)}"
    body = json.loads(_get(url))
    if body.get("status") != "ok":
        raise RuntimeError(f"Wargaming API: {body.get('error')}")
    out = []
    for item in (body.get("data") or {}).values():
        m = re.search(r"/spaces/(.+?)_minimap", item.get("icon") or "")
        if m:
            out.append({"map_id": item["battle_arena_id"], "name": item["name"], "space": m.group(1)})
    return out


def fetch_wiki(name: str) -> dict:
    """Size and description from the wiki's map page; {} when there is no page."""
    try:
        page = _get(WIKI + urllib.parse.quote(name.replace(" ", "_"))).decode("utf-8", "replace")
    except Exception:
        return {}
    out: dict[str, Any] = {}
    m = re.search(r">(\d+)\s*x\s*(\d+)</span><br\s*/?><span[^>]*>Size, km", page)
    if m:
        out["size_km"] = int(m.group(1))
    m = re.search(r'id="Basic_Description".*?<p>(.*?)</p>', page, re.S)
    if m:
        text = html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))
        text = re.sub(r"\s+", " ", text).strip()
        # The description often runs into the game-mode sentence; keep the terrain part.
        text = re.split(r"\s(?:Beside|Besides|Apart from) the\b", text)[0].strip()
        out["description"] = text
    return out


def _yaml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def entry_yaml(arena: dict, wiki: dict, terrain: dict, today: str, size_note: str = "") -> str:
    lines = [
        f"{AUTO_HEADER} ({today}). Name: Wargaming API. Size and description: "
        f"{WIKI}{arena['name'].replace(' ', '_')}.",
        "# Terrain: measured from the game's minimap (north up). cover = water within 2 km of an island;",
        "# open = water over 5 km from any island. Edit freely; sync-maps leaves hand-edited files alone.",
        f"space: {arena['space']}",
        f"map_id: {arena['map_id']}",
        f"name: {_yaml_str(arena['name'])}",
        f"size_km: {wiki.get('size_km') or terrain.get('_size_km')}" + (f"  # {size_note}" if size_note else ""),
    ]
    if wiki.get("description"):
        lines.append(f"description: {_yaml_str(wiki['description'])}")
    lines.append("notes: []")
    lines.append("terrain:")
    for k in ("land_pct", "cover_pct", "open_pct", "farthest_km"):
        lines.append(f"  {k}: {terrain[k]}")
    lines.append("  regions:")
    for r, s in terrain["regions"].items():
        lines.append(f"    {r}: {{land_pct: {s['land_pct']}, cover_pct: {s['cover_pct']}, "
                     f"open_pct: {s['open_pct']}, farthest_km: {s['farthest_km']}}}")
    return "\n".join(lines) + "\n"


def sync_maps(app_id: str, realm: str, game_dir: Path, refresh: bool = False, log=print) -> int:
    from datetime import date

    from .gamefiles import find_space_files, playable_km, png_alpha, read_packed
    from .terrain import measure

    arenas = fetch_arenas(app_id, realm)
    spaces = find_space_files(game_dir, ("minimap.png", "space.settings"))
    MAP_KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    MAP_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    for arena in sorted(arenas, key=lambda a: a["space"]):
        files = spaces.get(arena["space"])
        if not files:
            log(f"  {arena['name']}: no minimap in the game files, skipped")
            continue
        png = read_packed(files["minimap.png"])
        (MAP_IMAGE_DIR / f"{arena['space']}.png").write_bytes(png)
        path = MAP_KNOWLEDGE_DIR / f"{arena['space']}.yaml"
        if path.exists():
            text = path.read_text(encoding="utf-8")
            hand_edited = not text.startswith(AUTO_HEADER)
            if hand_edited or not (refresh or MISSING_DESCRIPTION in text):
                continue
        wiki = fetch_wiki(arena["name"])
        # Operation maps have no wiki size: their space.settings bounds give it.
        bounds = playable_km(read_packed(files["space.settings"])) if "space.settings" in files else None
        size = wiki.get("size_km") or bounds
        note = "" if wiki.get("size_km") else SIZE_FROM_BOUNDS if bounds else "guessed: no wiki size"
        terrain = measure(*png_alpha(png), size or 42)
        terrain["_size_km"] = size or 42
        path.write_text(entry_yaml(arena, wiki, terrain, date.today().isoformat(), note), encoding="utf-8")
        written += 1
        log(f"  {arena['name']} ({arena['space']}): {size or '42?'} km, open {terrain['open_pct']}%, "
            f"cover {terrain['cover_pct']}%")
    return written
