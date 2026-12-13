"""Answers to spoken questions: the XO's side of push-to-talk (talk.py).

A question comes in as text from speech recognition ("what about the Yamato", "who has radar",
"what's my job") and goes out as one short spoken line. Answers come only from the battle the
page shows, built at load from the roster: the matchup facts, the orders and the clock. No
live enemy data, and no model, so the answer is there as soon as the words are.

Speech recognition mishears ship names, so names match loosely ("kitty casey" finds Kitakaze)
and a question it can't place gets a short "Say again" with what it can answer.
"""

from __future__ import annotations

import re
import time
import unicodedata
from difflib import SequenceMatcher

CLASS_WORDS = {"destroyer": "DD", "dd": "DD", "cruiser": "CA", "battleship": "BB", "bb": "BB",
               "carrier": "CV", "cv": "CV", "submarine": "SS", "sub": "SS"}
CLASS_SAY = {"DD": "destroyer", "CA": "cruiser", "BB": "battleship", "CV": "carrier", "SS": "submarine"}
THREAT_SAY = {3: "Severe threat", 2: "Real threat", 1: "Low threat", 0: "No threat"}
MATCH_MIN = 0.72  # how close a heard word must be to a ship name
HELP = "Say again. Ask about a ship, radar, torps, your job, targets, or time."

# Phrases (by stem) -> intent. First match wins, so the specific go before the general.
INTENTS = [
    ("repeat", r"\b(say again|repeat|again)\b"),
    ("radar", r"\bradar"),
    ("hydro", r"\b(hydro|sonar)"),
    ("torps", r"\b(torp|torpedo)"),
    ("planes", r"\b(carrier|planes?|aircraft|cv)\b"),
    ("hunt", r"\b(hunt|target|shoot|kill|focus|easy)"),
    ("threat", r"\b(threat|danger|worried|scar|avoid|watch out)"),
    ("win", r"\b(win|winning|wincon)"),
    ("time", r"\b(time|clock|how long|minutes?)\b"),
    ("job", r"\b(job|orders?|what (should|do) i do|plan|role|doing)\b"),
]


def fold(text: str) -> str:
    """Lower case, no accents, letters and digits only: "Nürnberg" -> "nurnberg"."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9 ]+", " ", text).strip()


def sound(text: str) -> str:
    """Letters that sound alike made the same, so a misheard name still matches: "kitty casey" ~ "kitakaze"."""
    text = text.replace("ph", "f").replace("ck", "k").replace("qu", "kw").replace("c", "k").replace("z", "s")
    text = text.replace("y", "i").replace("w", "v")
    return re.sub(r"(.)\1+", r"\1", text)


# Words of the question itself, never part of a ship's name as heard.
STOP = set("""a about again an and any are at be can do does doing enemy for go got has have how i in is it its
kill left long many me much my now of on or our say shoot should tell that the their them there they this time to
up us we what whats where which who whos why will win with you your about radar hydro sonar torps torpedo torpedoes
planes carrier carriers destroyer destroyers cruiser cruisers battleship battleships submarine submarines sub subs
threat threats target targets job orders plan hunt winning back push retreat everyone everybody anyone help
going right ok okay yes no""".split())
SHORT = 5  # names this short must be heard nearly exactly


def find_ship(heard: str, names: list[str]) -> str | None:
    """The ship name the question is about, matched loosely against what was heard."""
    words = [w for w in fold(heard).split() if w not in STOP]
    best, best_score = None, 0.0
    for name in names:
        target = fold(name).replace(" ", "")
        if not target:
            continue
        n = max(1, len(fold(name).split()))
        for size in {n, n + 1, max(1, n - 1)}:  # a name may be heard as more or fewer words
            for i in range(len(words) - size + 1):
                piece = "".join(words[i:i + size])
                if len(piece) < 3:
                    continue
                score = max(SequenceMatcher(None, piece, target).ratio(),
                            SequenceMatcher(None, sound(piece), sound(target)).ratio() - 0.03)
                if score > best_score:
                    best, best_score = name, score
    if best is None:
        return None
    need = 0.9 if len(fold(best).replace(" ", "")) <= SHORT else MATCH_MIN
    return best if best_score >= need else None


def intent(heard: str) -> str | None:
    text = fold(heard)
    for name, pattern in INTENTS:
        if re.search(pattern, text):
            return name
    return None


def _km(x) -> str:
    return f"{x:g} kilometers" if isinstance(x, (int, float)) else ""


def _consumable(row: dict, kind: str) -> dict | None:
    for c in (row.get("kb") or {}).get("consumables") or []:
        if c.get("name") == kind:
            return c
    return None


def _named(rows: list[dict], limit: int = 3) -> str:
    seen, out = set(), []
    for r in rows:
        if r["name"] not in seen:
            seen.add(r["name"])
            out.append(r["name"])
    more = len(out) - limit
    return ", ".join(out[:limit]) + (f", and {more} more" if more > 0 else "")


def ship_line(battle: dict, name: str) -> str:
    """One enemy (or ally) in a breath: how dangerous, why, and what to do."""
    from .voice import spoken

    enemy = next((r for r in battle.get("enemies") or [] if r["name"] == name), None)
    if enemy is None:
        ally = next((r for r in battle.get("allies") or [] if r["name"] == name), None)
        role = ((ally or {}).get("role") or {}).get("label")
        return f"{name} is on our team" + (f", {role}." if role else ".")
    parts = [f"{name}: {THREAT_SAY.get(enemy.get('threat'), 'Unknown threat')}."]
    facts = [f["short"] for f in enemy.get("facts") or [] if f.get("kind") == "danger"][:2]
    edges = [f["short"] for f in enemy.get("facts") or [] if f.get("kind") == "advantage"][:1]
    if facts:
        parts.append(". ".join(f.rstrip(".") for f in facts) + ".")
    orders = battle.get("orders") or {}
    meet = next((m for m in orders.get("meet") or [] if m["ship"] == name), None)
    hunt = next((h for h in orders.get("hunt") or [] if h["ship"] == name), None)
    if meet:
        parts.append(meet["do"].capitalize() + ".")
    elif hunt:
        parts.append(f"Hunt it: {hunt['why']}.")
    elif edges:
        parts.append(f"Your edge: {edges[0]}.")
    return spoken(" ".join(parts))


def answer(battle: dict | None, heard: str, now_ms: float | None = None, last: str | None = None) -> str:
    """The XO's reply to one question about the battle on screen."""
    from .voice import spoken

    if not battle:
        return "No battle loaded."
    enemies = battle.get("enemies") or []
    kind = intent(heard)
    if kind == "repeat":
        return last or "Nothing to repeat."
    # A ship named wins over a general question about it ("does the Yamato have radar" is about Yamato).
    names = [r["name"] for r in enemies] + [r["name"] for r in battle.get("allies") or []]
    ship = find_ship(heard, names)
    if ship and kind in (None, "threat", "hunt", "radar", "hydro", "torps"):
        return ship_line(battle, ship)

    orders = battle.get("orders") or {}
    if kind == "radar" or kind == "hydro":
        which = "radar" if kind == "radar" else "hydro"
        has = [(r, _consumable(r, which)) for r in enemies]
        has = [(r, c) for r, c in has if c]
        if not has:
            return f"No enemy {which}."
        has.sort(key=lambda rc: -(rc[1].get("range_km") or 0))
        top, line = has[0], f"{which.capitalize()}: {_named([r for r, _c in has])}."
        if top[1].get("range_km"):
            line += f" Longest {_km(top[1]['range_km'])}, {top[0]['name']}."
        return line
    if kind == "torps":
        torps = [r for r in enemies if (r.get("kb") or {}).get("torpedoes")]
        if not torps:
            return "No enemy torpedoes."
        far = max(torps, key=lambda r: r["kb"]["torpedoes"].get("range_km") or 0)
        return f"Torpedoes on {len(torps)}: longest {_km(far['kb']['torpedoes'].get('range_km'))}, {far['name']}."
    if kind == "planes":
        cvs = [r for r in enemies if r.get("cls") == "CV"]
        return f"Enemy carrier: {_named(cvs)}. Stay in your A A." if cvs else "No enemy carrier."
    if kind == "hunt":
        hunt = orders.get("hunt") or []
        if not hunt:
            return "No easy targets. Trade from cover."
        return spoken(" ".join(f"{h['ship']}: {h['why']}." for h in hunt))
    if kind == "threat":
        top = [r for r in enemies if (r.get("threat") or 0) >= 2][:2]
        if not top:
            return "Nothing severe on their side."
        return ship_line(battle, top[0]["name"])
    if kind == "win":
        return spoken((orders.get("win") or "Trade better, then push the caps").rstrip(".") + ".")
    if kind == "time":
        return time_line(battle, now_ms) or "No clock yet."
    if kind == "job":
        if not orders:
            return "No orders for this battle."
        phase = current_phase(orders, battle, now_ms)
        line = f"{orders['job']}." + (f" {phase['name']}: {phase['order']}." if phase else "")
        return spoken(line)
    # A class asked about: "their destroyers"
    for word in fold(heard).split():
        cls = CLASS_WORDS.get(word.rstrip("s"))
        if cls:
            rows = [r for r in enemies if r.get("cls") == cls]
            return f"Enemy {CLASS_SAY[cls]}s: {_named(rows)}." if rows else f"No enemy {CLASS_SAY[cls]}s."
    return HELP


def _elapsed(battle: dict, now_ms: float | None) -> float | None:
    t0 = battle.get("clock_t0")
    if not t0:
        return None
    return ((time.time() * 1000 if now_ms is None else now_ms) - t0) / 1000


def current_phase(orders: dict, battle: dict, now_ms: float | None) -> dict | None:
    now = _elapsed(battle, now_ms)
    phases = orders.get("phases") or []
    if now is None:
        return phases[0] if phases else None
    at = None
    for p in phases:
        if now >= p["from_s"]:
            at = p
    return at or (phases[0] if phases else None)


def time_line(battle: dict, now_ms: float | None) -> str | None:
    from .voice import PREBATTLE_S

    now = _elapsed(battle, now_ms)
    if now is None:
        return None
    left = (battle.get("duration_s") or 1200) - max(0.0, now - PREBATTLE_S)
    m, s = divmod(max(0, int(left)), 60)
    return f"{m} minutes {s} seconds left." if m else f"{s} seconds left."
