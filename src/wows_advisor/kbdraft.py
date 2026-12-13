"""First-draft knowledge entries for ships that have none (``wows-advisor kb-draft``).

For each ship in the registry without a file in knowledge/ships, at any tier:
- numbers from the Wargaming API in the ship's top configuration (best hull, guns, torpedoes, fire
  control and engine): gun range and reload, shells, torpedoes, concealment;
- from the ship's page on the official wiki: armor, HE/SAP penetration, secondary range, consumables
  (radar and hydro ranges), and its pros and cons;
- a rule-based threat rating per class (docs/knowledge-base-schema.md) and counters from the numbers.

It never overwrites a file, so hand edits stay. A ship with no wiki page gets the API numbers only.
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import yaml

from .config import KNOWLEDGE_DIR
from .registry import API_HOSTS, ShipInfo, ShipRegistry

WIKI_SHIP = "https://wiki.worldofwarships.com/Ship:"
USER_AGENT = {"User-Agent": "Mozilla/5.0 (wows-advisor)"}
MODULE_PARAM = {"Artillery": "artillery_id", "Hull": "hull_id", "Torpedoes": "torpedoes_id",
                "Suo": "fire_control_id", "Engine": "engine_id"}
CONSUMABLES = [  # (pattern on the wiki's consumable name, the knowledge base's name)
    (r"Surveillance Radar", "radar"), (r"Hydroacoustic Search", "hydro"), (r"Smoke Generator", "smoke"),
    (r"Repair Party|Specialized Repair Teams|Repair Teams", "heal"), (r"Defensive AA Fire", "dfaa"),
    (r"Fighter", "fighter"), (r"Spotting Aircraft", "spotter"),
    (r"Engine Boost|Emergency Engine Power", "engine_boost"), (r"Main Battery Reload Booster", "reload_booster"),
    (r"Submarine Surveillance|Hydrophone|Torpedo Reload Booster|Auxiliary and Torpedo Weaponry|Rudder Gears",
     "other"),
]
_api_gate = threading.Semaphore(3)


# ---------------------------------------------------------------- fetching

class Api:
    def __init__(self, app_id: str, realm: str = "na"):
        host = API_HOSTS.get(realm)
        if not host:
            raise ValueError(f"unknown realm {realm!r}; use one of {', '.join(API_HOSTS)}")
        self.base, self.app_id = f"https://{host}/wows/encyclopedia", app_id

    def get(self, endpoint: str, **params) -> dict:
        query = urllib.parse.urlencode({"application_id": self.app_id, **params})
        for attempt in range(6):
            with _api_gate:
                try:
                    with urllib.request.urlopen(f"{self.base}/{endpoint}/?{query}", timeout=60) as resp:
                        body = json.load(resp)
                except OSError:
                    body = {"status": "error", "error": {"message": "NETWORK"}}
                time.sleep(0.15)  # stays under the per-second cap
            if body.get("status") == "ok":
                return body["data"]
            if (body.get("error") or {}).get("message") not in ("SOURCE_NOT_AVAILABLE", "REQUEST_LIMIT_EXCEEDED",
                                                                  "NETWORK"):
                raise RuntimeError(f"Wargaming API error: {body.get('error')}")
            time.sleep(1.5 * (attempt + 1))
        raise RuntimeError("Wargaming API kept failing")

    def game_version(self) -> str | None:
        try:
            return self.get("info", fields="game_version").get("game_version")
        except RuntimeError:
            return None

    def top_profile(self, ship_id: int, tree: dict) -> dict | None:
        """The ship's numbers with its most advanced module of each kind fitted."""
        best: dict[str, dict] = {}
        for m in (tree.get("modules_tree") or {}).values():
            if m["type"] in MODULE_PARAM and (m["type"] not in best or m["price_xp"] > best[m["type"]]["price_xp"]):
                best[m["type"]] = m
        try:
            prof = self.get("shipprofile", ship_id=ship_id,
                            **{MODULE_PARAM[t]: m["module_id"] for t, m in best.items()})
            return prof.get(str(ship_id)) or tree.get("default_profile")
        except RuntimeError:
            return tree.get("default_profile")


def _li_items(raw: str, section_id: str) -> list[str]:
    m = re.search(r'<h3 id="%s">.*?</div>\s*<ul>(.*?)</ul>' % section_id, raw, re.S)
    if not m:
        return []
    items = [html.unescape(re.sub(r"<[^>]+>", "", li)).strip() for li in re.findall(r"<li>(.*?)</li>", m.group(1), re.S)]
    return [re.sub(r"\s+", " ", i) for i in items if i]


def parse_wiki(raw: str, url: str) -> dict:
    """What the drafts use from a ship's wiki page."""
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ").replace("•", " ")
    t = re.sub(r"\s+", " ", t)

    def num(label, after=None):
        base = t.find(after) if after else 0
        if base < 0:
            return None
        m = re.search(re.escape(label) + r"\s*([\d.]+)", t[base:])
        return float(m.group(1)) if m else None

    def between(start, ends, cap):
        i = t.find(start)
        if i < 0:
            return None
        js = [k for k in (t.find(e, i + len(start)) for e in ends) if k > 0]
        return t[i:min(min(js) if js else i + cap, i + cap)]

    stops = ["Secondary Battery", "AA Defense", "Airstrike", "Consumables"]
    return {
        "url": url,
        "pros": _li_items(raw, "Pros"),
        "cons": _li_items(raw, "Cons"),
        "belt": num("Belt (mm)"), "deck": num("Deck (mm)"), "extremities": num("Extremities (mm)"),
        "he_pen": num("Penetration (mm)", "HE SHELL"),
        "sap_pen": num("Penetration (mm)", "SAP SHELL") if "SAP SHELL" in t else None,
        "has_sap": "SAP SHELL" in t,
        "secondary_km": num("Secondary battery range (km)"),
        "torpedoes": between("TORPEDO LAUNCHERS", stops, 600) or between("TORPEDOES", stops, 700),
        "special": between("COMBAT INSTRUCTIONS", ["Compatible Upgrades", "Consumables"], 400),
        "consumables": between("Consumables Slot", ["Gallery", "Ship Change Log", "Upgrades"], 1100),
    }


def fetch_wiki(name: str) -> dict:
    url = WIKI_SHIP + urllib.parse.quote(name.replace(" ", "_"))
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=USER_AGENT)
            with urllib.request.urlopen(req, timeout=40) as resp:
                return parse_wiki(resp.read().decode("utf-8", "replace"), url)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"missing": True}
        except OSError:
            pass
        time.sleep(2 * (attempt + 1))
    return {"missing": True, "error": "fetch failed"}


CLONE = re.compile(r"\s+(?:2|TE|CLR)$")  # event and test copies: "Iowa 2", "Odin TE", "Conqueror CLR"


def base_name(name: str) -> str | None:
    """The ship a copy was made from, whose wiki page it can borrow; None for an original."""
    base = CLONE.sub("", name)
    return base if base != name else None


def fetch_wiki_or_base(name: str, fetch=None) -> dict:
    """The ship's wiki page, else its base ship's (event and test copies have none of their own).
    A borrowed page is marked ``borrowed: <base>``, so the draft says whose words they are."""
    fetch = fetch or fetch_wiki
    w = fetch(name)
    if w.get("missing") and (base := base_name(name)):
        b = fetch(base)
        if not b.get("missing"):
            return {**b, "borrowed": base}
    return w


# ---------------------------------------------------------------- writing

def _ystr(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _short(s: str, n: int = 200) -> str:
    s = s.strip().rstrip(".")
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def consumables(text: str | None, cls: str) -> list[dict]:
    out = []
    for slot in re.split(r"Slot \d+:", text or "")[1:]:
        for part in re.split(r"\) or ", slot):
            m = re.match(r"\s*([^()]+?)\s*\(([^)]*)", part)
            if not m:
                continue
            name, params = m.group(1).strip(), m.group(2).strip()
            kind = next((k for pat, k in CONSUMABLES if re.search(pat, name)), None)
            if not kind or (cls == "SS" and kind == "hydro"):
                continue
            item: dict = {"name": kind, "notes": f"{name}: {params}"}
            if rng := re.search(r"([\d.]+)\s*km", params):  # no range given: none guessed (hydro runs 3.5-6 km)
                item["range_km"] = float(rng.group(1))
            if act := re.search(r"([\d.]+)s action", params):
                item["duration_s"] = float(act.group(1))
            out.append(item)
    return out


def threat(cls: str, torps: bool, cons: list[dict], he: bool, secondary_km: float | None) -> dict:
    """The rule-based estimate in docs/knowledge-base-schema.md."""
    names = {c["name"] for c in cons}
    notes = " ".join(c["notes"] for c in cons)
    if cls == "DD":
        return dict(DD=2, CA=2 if torps else 1, BB=3 if torps else 2, CV=1, SS=2)
    if cls == "CA":
        return dict(DD=3 if "radar" in names else 2, CA=2, BB=2 if (torps or he) else 1, CV=1,
                    SS=2 if ("hydro" in names or "Submarine Surveillance" in notes) else 1)
    if cls == "BB":
        return dict(DD=2 if (secondary_km or 0) >= 7.5 else 1, CA=3, BB=2, CV=1, SS=1)
    if cls == "CV":
        return dict(DD=2, CA=2, BB=2, CV=1, SS=1)
    if cls == "SS":
        return dict(DD=1, CA=2, BB=3, CV=1, SS=1)
    return {}


def entry_yaml(rec: dict, today: str, patch: str | None) -> str:
    """One ship's draft entry. rec: index, name, cls, profile (API), wiki (parse_wiki or {missing})."""
    p, w, cls = rec.get("profile") or {}, rec.get("wiki") or {}, rec["cls"]
    has_wiki = bool(w) and not w.get("missing")
    patch_note = f", game {patch}" if patch else ""
    lines = [f"# Auto-generated first draft ({today}). Numbers: Wargaming API, top configuration{patch_note};",
             "# base values without camouflage, skills or upgrades.",
             (f"# Armor, consumables, pros/cons: {w['url']}" + (f" (the page of {w['borrowed']}, which this ship copies)"
                                                                   if w.get("borrowed") else "")
              if has_wiki else "# No wiki page found; numbers only."),
             "# threat ratings are rule-based estimates from class, torpedoes, radar/hydro and guns: adjust from experience.",
             f"ship: {rec['index']}", f"name: {_ystr(rec['name'])}", f"class: {cls}", "",
             "verified:"] + ([f'  patch: "{patch}"'] if patch else []) + [
             f"  date: {today}", f"  source: {'wiki' if has_wiki else 'api'}", ""]

    if has_wiki and (w.get("extremities") or w.get("deck") or w.get("belt")):
        lines.append("armor:")
        if cls in ("DD", "SS"):
            lines.append("  citadel: none")
        if w.get("extremities"):
            lines.append(f"  bow_mm: {w['extremities']:g}")
        if w.get("deck"):
            lines.append(f"  deck_mm: {w['deck']:g}")
        note = []
        if w.get("belt"):
            note.append(f"Belt {w['belt']:g} mm")
        if w.get("extremities"):
            note.append(f"ends overmatched by {w['extremities'] * 14.3:.0f} mm+ guns")
        if note:
            lines.append(f"  notes: {_ystr('; '.join(note))}")
        lines.append("")

    a = p.get("artillery") or {}
    shells: list[str] = []
    if a.get("gun_rate") and cls not in ("SS", "CV"):
        shells = sorted(set((a.get("shells") or {}).keys()) | ({"SAP"} if w.get("has_sap") else set()))
        slot0 = (a.get("slots") or {}).get("0") or {}
        cal = re.match(r"(\d+)\s*mm", slot0.get("name") or "") or re.match(
            r"(\d+)\s*mm", next(iter((a.get("shells") or {}).values()), {}).get("name") or "")
        lines.append("firepower:")
        if cal:
            lines.append(f"  main_caliber_mm: {int(cal.group(1))}")
        if shells:
            lines.append(f"  shells: [{', '.join(shells)}]")
        if "HE" in shells and w.get("he_pen"):
            lines.append(f"  he_pen_mm: {w['he_pen']:g}")
        if "SAP" in shells and w.get("sap_pen"):
            lines.append(f"  sap_pen_mm: {w['sap_pen']:g}")
        lines.append(f"  reload_s: {60 / a['gun_rate']:.1f}")
        if a.get("distance"):
            lines.append(f"  range_km: {a['distance']:g}")
        if w.get("secondary_km"):
            lines.append(f"  notes: {_ystr('Secondary range %g km' % w['secondary_km'])}")
        lines.append("")

    tp = p.get("torpedoes") or {}
    torps = None
    if tp.get("distance"):
        torps = (tp["distance"], tp["torpedo_speed"], tp["visibility_dist"])
    elif w.get("torpedoes"):
        def g(label):
            m = re.search(re.escape(label) + r"\s*([\d.]+)", w["torpedoes"])
            return float(m.group(1)) if m else None
        if g("Range (km)") and g("Speed (kt)") and g("Detectability (km)"):
            torps = (g("Range (km)"), g("Speed (kt)"), g("Detectability (km)"))
    dw = re.compile(r"deep[- ]?water", re.I)
    deep = cls != "SS" and bool(dw.search(w.get("torpedoes") or "") or re.search(r"\bdw\b", w.get("torpedoes") or "")
                                or any(dw.search(x) for x in (w.get("pros") or []) + (w.get("cons") or [])))
    if torps:
        lines += ["torpedoes:", f"  range_km: {torps[0]:g}", f"  speed_kt: {torps[1]:g}", f"  detect_km: {torps[2]:g}",
                  f"  deep_water: {'true' if deep else 'false'}", ""]

    c = p.get("concealment") or {}
    if c.get("detect_distance_by_ship"):
        lines += ["concealment:", f"  surface_km: {c['detect_distance_by_ship']:g}",
                  f"  air_km: {c['detect_distance_by_plane']:g}", ""]

    cons = consumables(w.get("consumables"), cls)
    if cons:
        lines.append("consumables:")
        for it in cons:
            lines.append(f"  - name: {it['name']}")
            for k in ("range_km", "duration_s"):
                if k in it:
                    lines.append(f"    {k}: {it[k]:g}")
            lines.append(f"    notes: {_ystr(it['notes'])}")
        lines.append("")

    gimmick, weaknesses = wiki_text(w)
    if gimmick:
        lines.append(gimmick)

    counters = []
    radar = next((x for x in cons if x["name"] == "radar"), None)
    if radar and radar.get("range_km"):
        counters.append(f"Radar {radar['range_km']:g} km: a destroyer within that range behind cover can still be spotted")
    if torps:
        counters.append(f"Torpedoes reach {torps[0]:g} km ({torps[1]:g} kt, seen at {torps[2]:g} km)"
                        + ("; deep-water, they can't hit destroyers" if deep else ""))
    if c.get("detect_distance_by_ship"):
        counters.append(f"Spotted at {c['detect_distance_by_ship']:g} km by ships (base)")
    lines.append("threat:")
    lines += [f"  {k}: {v}" for k, v in threat(cls, bool(torps), cons, "HE" in shells, w.get("secondary_km")).items()]
    if counters:
        lines += ["counters:"] + [f"  - {_ystr(x)}" for x in counters]
    lines += weaknesses
    return "\n".join(lines).rstrip() + "\n"


# The wiki's own words (a ship's pros, cons and combat instruction) aren't shipped in the public copy: its build
# swaps them for this line, and `kb-draft --wiki-text` fetches them again on the player's PC.
WIKI_TEXT_MARK = "# gimmick and weaknesses: the wiki's text, fetched by `wows-advisor kb-draft --wiki-text`"
DRAFT_HEADER = "# Auto-generated first draft"


def wiki_text(w: dict) -> tuple[str | None, list[str]]:
    """The entry's lines quoted from the wiki: its gimmick line, and its weaknesses block (empty if none)."""
    gimmick = None
    if w.get("special") and (eff := re.search(r"Effect when ready\s*(.*?)(?:Effect duration|$)", w["special"])):
        gimmick = "Combat instruction: " + _short(eff.group(1), 220)
    if not gimmick and w.get("pros"):
        gimmick = _short(w["pros"][0], 220)
    weak = ["weaknesses:"] + [f"  - {_ystr(_short(x))}" for x in w["cons"][:4]] if w.get("cons") else []
    return (f"gimmick: {_ystr(gimmick)}" if gimmick else None), weak


def strip_wiki_text(text: str) -> str:
    """A drafted entry without the wiki's words (its gimmick and weaknesses), marked for --wiki-text to fill.
    Hand-written entries, and drafts made without a wiki page, come back unchanged."""
    if not text.startswith(DRAFT_HEADER) or "\n  source: wiki\n" not in text or WIKI_TEXT_MARK in text:
        return text
    out, skipping, marked = [], False, False
    for line in text.splitlines():
        if skipping and line.startswith("  - "):
            continue
        skipping = False
        if line.startswith("weaknesses:"):
            skipping = True
            continue
        if line.startswith("gimmick:") or (line.startswith("threat:") and not marked):
            out.append(WIKI_TEXT_MARK)
            marked = True
            if line.startswith("gimmick:"):
                continue
        out.append(line)
    return "\n".join(out).rstrip() + "\n"


def fill_wiki_text(text: str, w: dict) -> str:
    """Put the wiki's words back where strip_wiki_text marked them."""
    gimmick, weak = wiki_text(w)
    lines = [line for line in text.splitlines() if line != WIKI_TEXT_MARK]
    if gimmick and WIKI_TEXT_MARK in text:
        lines.insert(text.splitlines().index(WIKI_TEXT_MARK), gimmick)
    return "\n".join(lines + weak).rstrip() + "\n"


def fill_all(directory: Path = KNOWLEDGE_DIR, fetch=None, workers: int = 4, progress=print) -> tuple[int, int]:
    """Fetch the wiki's words for every marked draft. Returns (filled, pages not found)."""
    fetch = fetch or fetch_wiki_or_base
    files = [f for f in sorted(directory.glob("*.yaml")) if WIKI_TEXT_MARK in f.read_text(encoding="utf-8")]
    filled, lost, lock = [], [], threading.Lock()

    def one(f: Path) -> None:
        text = f.read_text(encoding="utf-8")
        m = re.search(r"(?m)^name: (.+)$", text)
        w = fetch(yaml.safe_load(m.group(1))) if m else {"missing": True}
        with lock:
            if w.get("missing"):
                lost.append(f)
                return
            f.write_text(fill_wiki_text(text, w), encoding="utf-8")
            filled.append(f)
            if len(filled) % 50 == 0:
                progress(f"  {len(filled)}/{len(files)}")

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, files))
    return len(filled), len(lost)


def slug(name: str) -> str:
    s = name.lower()
    for a, b in (("ō", "o"), ("ö", "o"), ("ü", "u"), ("ä", "a"), ("é", "e"), ("è", "e"), ("ç", "c"), ("ř", "r"),
                 ("ł", "l"), ("ū", "u")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def covered(directory: Path) -> set[str]:
    """Ship codes that already have a file."""
    out = set()
    for f in directory.glob("*.yaml"):
        if m := re.search(r"(?m)^ship: (\S+)", f.read_text(encoding="utf-8")):
            out.add(m.group(1))
    return out


def missing(registry: ShipRegistry, directory: Path = KNOWLEDGE_DIR, tiers: range | None = None) -> list[ShipInfo]:
    have = covered(directory)
    return sorted((s for s in registry.ships.values() if s.index not in have and (tiers is None or s.tier in tiers)),
                  key=lambda s: (s.tier, s.name))


def draft(api: Api, ships: list[ShipInfo], directory: Path = KNOWLEDGE_DIR, workers: int = 4,
          progress=print) -> list[Path]:
    """Fetch and write a draft for each ship; returns the files written."""
    if not ships:
        return []
    today, patch = date.today().isoformat(), api.game_version()
    trees: dict[int, dict] = {}
    ids = [s.ship_id for s in ships]
    for i in range(0, len(ids), 100):
        data = api.get("ships", ship_id=",".join(map(str, ids[i:i + 100])), fields="ship_id,modules_tree,default_profile")
        trees.update({int(k): v for k, v in data.items() if v})

    directory.mkdir(parents=True, exist_ok=True)
    have, written, lock = covered(directory), [], threading.Lock()

    def one(s: ShipInfo) -> None:
        rec = {"index": s.index, "name": s.name, "cls": s.class_short,
               "profile": api.top_profile(s.ship_id, trees.get(s.ship_id) or {}), "wiki": fetch_wiki_or_base(s.name)}
        text = entry_yaml(rec, today, patch)
        with lock:
            if s.index in have:
                return
            target = directory / f"{slug(s.name) or s.index.lower()}.yaml"
            if target.exists():  # another ship of the same name (a variant): keep both
                target = directory / f"{slug(s.name)}-{s.index.lower()}.yaml"
            if target.exists():
                return
            target.write_text(text, encoding="utf-8")
            have.add(s.index)
            written.append(target)
            if len(written) % 25 == 0:
                progress(f"  {len(written)}/{len(ships)}")

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, ships))
    return written
