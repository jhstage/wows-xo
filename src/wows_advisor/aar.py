"""After-action report: what cost you the battle, what worked, and whether the XO's call held.

Built after the battle from the finished replay only (positions of every ship are fair game once
the battle is over): the debrief (who hurt us, with what, when), our own ship's track (where we
were, how we were angled to the shooter, whether we were moving when the big hits landed), the
battle's kills, the damage we dealt, and the XO's pre-battle briefing.

The facts are assembled here, deterministically. A local model then writes a short report from
them: three points on what cost us, one on what worked, a verdict on the briefing, and one lesson
for the next battle in this ship. Like the briefing (llm.py), every ship it names and every number
it gives is checked against the facts; a clause that fails is dropped, and a point that is lost
is replaced by a plain one built from the facts.
"""

from __future__ import annotations

import json
import math
import re
import struct
import time
from collections import defaultdict
from pathlib import Path

from .config import DATA_DIR
from .debrief import Analysis, _damages, _k, _kind_label, category
from . import roles
from .llm import _GRID, OllamaClient, what_sinks_us
from .replay import METRES_PER_UNIT, packets

AAR_DIR = DATA_DIR / "aar"  # one JSON per battle, by replay name (git-ignored)

# Packets (game 15.11; found by shape, checked on a whole night of replays):
OWN_POSITION = 0x2C  # our own ship: entity, 0, x, y, z, yaw, pitch, roll (yaw 0 = north, + = east)
POSITION = 0x0A  # every other ship our client saw: entity, space, x, y, z, error xyz, yaw, pitch, roll, flag
STOPPED_UPS = 0.25  # world units per second: below ~3 kt, the ship is dead in the water
TRACK_STEP_S = 5.0  # the hit map's track: a point at least this often...
TRACK_POINTS = 240  # ...and no more than this many
MAP_HITS = 12  # the hit map's salvos: the biggest this many...
MAP_HIT_FLOOR = 500  # ...that did at least this much
SALVO_S = 3.0  # one attacker's hits of one kind this close together are one salvo
SEEN_WITHIN_S = 20.0  # a shooter's last known position counts this long
NEAR_KM = 15.0  # "broadside to the nearest enemy" only counts enemies this close
BIG_HITS = 5
COST_FLOOR = 3000  # a ship must deal at least this much to be a cost worth a line...
COST_SHARE = 0.10  # ...and at least this share of all the damage taken
CLEAN_BELOW = 5000  # a battle with less than this taken in all is clean, whoever dealt it


# ---------------------------------------------------------------- reading the stream


def own_track(stream_packets, us: int) -> list[tuple[float, float, float, float]]:
    """Our ship's (t, x, z, yaw) through the battle."""
    out = []
    for kind, t, body in stream_packets:
        if kind == OWN_POSITION and len(body) == 32:
            e1, e2, x, _y, z, yaw, _p, _r = struct.unpack("<ii6f", body)
            if e1 == us and e2 == 0:
                out.append((t, x, z, yaw))
    return out


def positions(stream_packets) -> dict[int, list[tuple[float, float, float]]]:
    """Every other ship's (t, x, z), from when our client saw it."""
    out: dict[int, list] = defaultdict(list)
    for kind, t, body in stream_packets:
        if kind == POSITION and len(body) == 45:
            e = struct.unpack_from("<i", body, 0)[0]
            x, _y, z = struct.unpack_from("<3f", body, 8)
            out[e].append((t, x, z))
    return out


def kills(stream_packets, known: set[int]) -> list[tuple[float, int, int]]:
    """(t, killed, killer) for every ship sunk, found by shape: a method whose every call is
    (killed entity, killer entity, reason), each ship killed at most once."""
    calls: dict[tuple[int, int], list] = defaultdict(list)
    for kind, t, body in stream_packets:
        if kind == 0x08 and len(body) == 24:
            eid, mid, ln = struct.unpack_from("<iII", body, 0)
            if ln == 12:
                calls[(eid, mid)].append((t, *struct.unpack_from("<iiI", body, 12)))
    best: list = []
    for cs in calls.values():
        killed = [c[1] for c in cs]
        if all(k in known for k in killed) and len(set(killed)) == len(killed) \
                and all(c[2] in known or c[2] <= 0 for c in cs) and len(cs) > len(best):
            best = cs
    return [(t, k, f) for t, k, f, _reason in best]


def dealt(stream_packets, us: int) -> dict[int, float]:
    """Damage our ship dealt, per target entity: the damage-received method on every other ship
    (the same method our own hits came through), summed where we are the attacker."""
    calls: dict[tuple[int, int], list[bytes]] = defaultdict(list)
    for kind, _t, body in stream_packets:
        if kind == 0x08 and len(body) >= 12:
            eid, mid, ln = struct.unpack_from("<iII", body, 0)
            calls[(eid, mid)].append(body[12:12 + ln])
    # Our damage-received method: on our entity, every call shaped like DAMAGES.
    ours = [mid for (eid, mid), cs in calls.items() if eid == us and all(_damages(pl) for pl in cs)]
    if not ours:
        return {}
    mid = max(ours, key=lambda m: len(calls[(us, m)]))
    out: dict[int, float] = defaultdict(float)
    for (eid, m), cs in calls.items():
        if m != mid or eid == us:
            continue
        for pl in cs:
            for attacker, dmg in _damages(pl) or []:
                if attacker == us and dmg > 0:
                    out[eid] += dmg
    return dict(out)


# ---------------------------------------------------------------- geometry


def _clock(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 60}:{s % 60:02d}"


def _at(track: list, t: float):
    """The track sample nearest t (track sorted by time)."""
    if not track:
        return None
    lo, hi = 0, len(track) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if track[mid][0] < t:
            lo = mid + 1
        else:
            hi = mid
    best = min((track[i] for i in (lo - 1, lo) if 0 <= i < len(track)), key=lambda s: abs(s[0] - t))
    return best


def _speed(track: list, t: float, half: float = 2.0) -> float | None:
    """World units per second around t."""
    a, b = _at(track, t - half), _at(track, t + half)
    if not a or not b or b[0] <= a[0]:
        return None
    return math.hypot(b[1] - a[1], b[2] - a[2]) / (b[0] - a[0])


def aspect(ours: tuple[float, float, float], other: tuple[float, float]) -> float:
    """Degrees between our bow and the line to the other ship: 0 bow-on, 90 broadside, 180 stern-on."""
    x, z, yaw = ours
    bearing = math.atan2(other[0] - x, other[1] - z)
    d = (bearing - yaw + math.pi) % (2 * math.pi) - math.pi
    return abs(math.degrees(d))


def aspect_word(deg: float) -> str:
    if abs(deg - 90) <= 30:
        return "broadside"
    if deg < 30:
        return "bow-in"
    if deg > 150:
        return "stern-on"
    return "angled"


def _seen(pos: dict, entity: int, t: float):
    """Where a ship was at t, if our client saw it within SEEN_WITHIN_S."""
    track = pos.get(entity)
    s = _at(track, t) if track else None
    return s if s and abs(s[0] - t) <= SEEN_WITHIN_S else None


def _km(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1]) * METRES_PER_UNIT / 1000


# ---------------------------------------------------------------- the facts


def _dmg(big: dict) -> float:
    return big.get("damage", 0)


def _pct(x: float) -> str:
    return f"{round(x * 100)}%"


# Which damage buckets each of the XO's dangers (llm.DANGERS) means.
DANGER_BUCKETS = {
    "BB AP into your broadside": lambda c: c == "BB AP",
    "BB AP": lambda c: c == "BB AP",
    "Torpedoes": lambda c: c.endswith("torpedoes") or c == "flooding",
    "Heavy cruiser AP citadels": lambda c: c == "CA AP",
    "Carrier strikes": lambda c: c.endswith("aircraft"),
    "Carrier planes": lambda c: c.endswith("aircraft"),
    "HE/SAP through your ends": lambda c: c.endswith((" HE", " SAP")) or c == "fire",
    "HE/SAP and fires": lambda c: c.endswith((" HE", " SAP")) or c == "fire",
    "Enemy destroyers' guns": lambda c: c.startswith("DD ") and not c.endswith("torpedoes"),
    "Enemy destroyers": lambda c: c.startswith("DD "),
}
UNTESTED_BELOW = 3000  # took less than this: the briefing's danger was never tested


def check_briefing(battle: dict, card: dict) -> dict | None:
    """Did the XO's call hold? Deterministic: the share of our damage from the danger it named
    (and from the ships it named), against the biggest bucket we actually took."""
    xo = battle.get("xo") or {}
    if xo.get("state") not in (None, "ready") or not (xo.get("watch") or xo.get("briefing")):
        return None
    ranking = what_sinks_us((battle.get("us") or {}).get("cls"), battle.get("enemies") or [])
    taken = card.get("taken") or 0
    by_type = card.get("by_type") or []
    enemy_names = [e["name"] for e in battle.get("enemies") or []]
    said = " ".join([xo.get("watch") or "", *[t["ship"] for t in xo.get("targets") or []]])
    named = [n for n in enemy_names if n and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", said)]
    by_ship = {s["ship"]: s["damage"] for s in card.get("sources") or [] if s.get("enemy")}
    named_share = sum(by_ship.get(n, 0) for n in named) / taken if taken else 0.0
    danger = ranking[0]["danger"] if ranking else None
    bucket = DANGER_BUCKETS.get(danger or "")
    danger_share = sum(t["damage"] for t in by_type if bucket(t["type"])) / taken if bucket and taken else None
    top = by_type[0] if by_type else None
    if taken < UNTESTED_BELOW:
        verdict = "untested"
    elif bucket is not None:
        verdict = "held" if (top and bucket(top["type"])) or (danger_share or 0) >= 0.35 else "missed"
        if verdict == "missed" and named_share >= 0.5:
            verdict = "partly"  # the right ship, the wrong weapon
    else:  # radar, spotting, range: not a damage type; judge by the ships it named
        verdict = "held" if named_share >= 0.35 else "missed"
    out = {"watch": xo.get("watch"), "danger": danger, "named_ships": named, "verdict": verdict,
           "named_share": _pct(named_share)}
    if danger_share is not None:
        out["danger_share"] = _pct(danger_share)
    if top:
        out["top_damage"] = f"{top['type']} {_pct(top['share'])}"
    return out


def briefing_line(check: dict | None) -> str | None:
    """The verdict as one plain sentence (also the fallback when the model's is unusable)."""
    if not check:
        return None
    watch = check.get("danger") or "its top danger"
    if check["verdict"] == "untested":
        return f"The XO's watch ({watch}) was never tested: you took little damage."
    share = check.get("danger_share") or check.get("named_share")
    if check["verdict"] == "partly":
        return (f"The XO's call held in part: {', '.join(check['named_ships'])} did {check['named_share']} of your "
                f"damage, but {watch} was only {share}; the most was {check.get('top_damage')}.")
    word = "held" if check["verdict"] == "held" else "missed"
    top = f"; the most was {check['top_damage']}" if check.get("top_damage") and word == "missed" else ""
    return f"The XO's call {word}: {watch} was {share} of your damage{top}."


def build_facts(an: Analysis, battle: dict | None, registry, game_dir: Path | None = None) -> dict:
    """Everything the AAR may say, from one finished replay (and its battle card, for the briefing)."""
    from .debrief import _entities
    from .operations import bot_label

    battle = battle or {}
    card = an.card
    pk = list(packets(an.stream))
    ships, us = _entities(pk, an.roster)
    ships = {**ships, **an.ships}

    def name(entity: int) -> tuple[str, str | None]:
        s = ships.get(entity)
        info = registry.get(s.ship_id) if s else None
        label = bot_label(s.key, game_dir) if s and s.key else None
        return (info.name if info else label or "an unidentified ship"), (info.class_short if info else None)

    track = own_track(pk, us) if us is not None else []
    pos = positions(pk)
    end_t = max((t for _k2, t, _b in pk), default=0.0)
    # The battle starts when we first move: before that is the countdown.
    start_t = next((s[0] for i, s in enumerate(track[1:], 1)
                    if math.hypot(s[1] - track[0][1], s[2] - track[0][2]) > 3), track[0][0] if track else 0.0)
    top_speed = 0.0
    for t in range(int(start_t), int(end_t), 5):
        v = _speed(track, t)
        if v:
            top_speed = max(top_speed, v)

    size_km = (getattr(an.map_entry, "data", None) or {}).get("size_km")

    def region(p) -> str | None:
        if not size_km or not p:
            return None
        from .maps import region_of

        return region_of(p[1], p[2], size_km)

    known = set(ships) | ({us} if us is not None else set())
    sunk = kills(pk, known)
    death = next(((t, f) for t, k, f in sunk if k == us), None)
    over_t = death[0] if death else end_t

    # Salvos: one attacker's hits of one kind close together.
    salvos: list[dict] = []
    for h in sorted(an.hits, key=lambda h: h.t):
        label = _kind_label(h.kind, h.mm)
        last = next((s for s in reversed(salvos) if s["entity"] == h.attacker and s["kind"] == label), None)
        if last and h.t - last["t_last"] <= SALVO_S:
            last["damage"] += h.damage
            last["t_last"] = h.t
            last["n"] += 1
        else:
            salvos.append({"entity": h.attacker, "kind": label, "raw": h.kind, "t": h.t, "t_last": h.t,
                           "damage": h.damage, "n": 1})

    taken = card.get("taken") or 0
    shell_total = broadside_dmg = stopped_dmg = 0.0
    for h in an.hits:
        me = _at(track, h.t)
        v = _speed(track, h.t)
        if v is not None and v < STOPPED_UPS:
            stopped_dmg += h.damage
        if h.kind in ("AP", "HE", "SAP", "secondaries"):
            shooter = _seen(pos, h.attacker, h.t)
            if me and shooter:
                shell_total += h.damage
                if aspect_word(aspect(me[1:], shooter[1:])) == "broadside":
                    broadside_dmg += h.damage

    big = []
    floor = max(1500.0, 0.08 * taken)
    for s in sorted(salvos, key=lambda s: -s["damage"])[:BIG_HITS]:
        if s["damage"] < floor:
            continue
        who, cls = name(s["entity"])
        me = _at(track, s["t"])
        shooter = _seen(pos, s["entity"], s["t"])
        v = _speed(track, s["t"])
        parts = [f"{_clock(s['t'] - start_t)} {who}: {s['kind']} {_k(s['damage'])}"
                 + (f" ({s['n']} hits)" if s["n"] > 1 else "")]
        hit = {"clock": round(s["t"] - start_t), "ship": who, "cls": cls, "kind": s["kind"],
               "damage": round(s["damage"]), "n": s["n"]}  # the same, for the drills (meta)
        if me and shooter and s["raw"] not in ("fire", "flooding"):
            a = aspect(me[1:], shooter[1:])
            hit.update(aspect=aspect_word(a), km=round(_km(me[1:3], shooter[1:]), 1))
            parts.append(f"we were {aspect_word(a)} to it ({round(a)}°) at {hit['km']:.1f} km")
        elif s["raw"] not in ("fire", "flooding"):
            parts.append("the shooter wasn't spotted")
        if v is not None and top_speed:
            hit["speed"] = 0 if v < STOPPED_UPS else round(min(1.0, v / top_speed) * 100)
            parts.append("dead in the water" if v < STOPPED_UPS else f"at {_pct(min(1.0, v / top_speed))} of our top speed")
        if region(me):
            hit["region"] = region(me)
            parts.append(f"in {region(me)}")
        big.append({"t": s["t"], "clock": _clock(s["t"] - start_t), "damage": s["damage"], "ship": who, "cls": cls,
                    "text": ", ".join(parts), "hit": hit})
    big.sort(key=lambda b: b["t"])

    # Seconds dead in the water, and broadside to the nearest enemy, while the battle ran for us.
    stopped_s = broadside_s = near_s = 0
    for t in range(int(start_t) + 1, int(over_t)):
        v = _speed(track, t)
        if v is not None and v < STOPPED_UPS:
            stopped_s += 1
        me = _at(track, t)
        if not me:
            continue
        near = None
        for e, s in ships.items():
            if not s.enemy:
                continue
            p = _seen(pos, e, t)
            if p and (d := _km(me[1:3], p[1:])) <= NEAR_KM and (near is None or d < near[0]):
                near = (d, p)
        if near:
            near_s += 1
            if aspect_word(aspect(me[1:], near[1][1:])) == "broadside":
                broadside_s += 1

    exposure = []
    if shell_total:
        exposure.append(f"{_pct(broadside_dmg / shell_total)} of the gun damage from ships we could see "
                        f"landed while we were broadside to the shooter")
    if near_s >= 30:
        exposure.append(f"broadside to the nearest enemy {_pct(broadside_s / near_s)} of the time one was "
                        f"within {NEAR_KM:.0f} km ({_clock(near_s)} in range)")
    if stopped_s >= 10:
        exposure.append(f"dead in the water for {_clock(stopped_s)} in total"
                        + (f"; {_k(stopped_dmg)} taken while stopped" if stopped_dmg >= 500 else ""))

    our_kills = [(t, name(k)[0]) for t, k, f in sunk if f == us and k != us]
    given = dealt(pk, us) if us is not None else {}
    given_total = sum(given.values())

    timeline = []
    if track:
        timeline.append("0:00 battle starts" + (f", we spawn in {region(track[0])}" if region(track[0]) else ""))
    if an.hits:
        h = min(an.hits, key=lambda h: h.t)
        timeline.append(f"{_clock(h.t - start_t)} first damage taken: {name(h.attacker)[0]}, {_kind_label(h.kind, h.mm)}")
        if taken:
            run = 0.0
            for h in sorted(an.hits, key=lambda h: h.t):
                run += h.damage
                if run >= taken / 2:
                    timeline.append(f"{_clock(h.t - start_t)} half of all damage taken by now")
                    break
    timeline += [f"{_clock(t - start_t)} we sank {n}" for t, n in our_kills]
    timeline += [f"{b['clock']} big hit from {b['ship']}" for b in sorted(big, key=lambda b: -_dmg(b))[:3]]
    if death:
        killer, cls = name(death[1]) if death[1] in ships else ("an unknown ship", None)
        last = next((h for h in sorted(an.hits, key=lambda h: -h.t) if h.attacker == death[1]), None)
        how = _kind_label(last.kind, last.mm) if last else None
        timeline.append(f"{_clock(death[0] - start_t)} we were sunk by {killer}" + (f" ({how})" if how else ""))
    else:
        timeline.append(f"{_clock(end_t - start_t)} battle over; we survived")
    timeline.sort(key=lambda line: [int(x) for x in line.split(" ")[0].split(":")])

    worked = []
    if given_total:
        top = sorted(given.items(), key=lambda kv: -kv[1])[:2]
        worked.append(f"we dealt {_k(given_total)} damage: " + ", ".join(f"{name(e)[0]} {_k(d)}" for e, d in top))
    if our_kills:
        worked.append("we sank " + ", ".join(n for _t, n in our_kills))
    if not death:
        worked.append("we survived the battle")
    cats = {t["type"] for t in card.get("by_type") or []}
    for bucket in ("torpedoes", "fire", "flooding"):
        if not any(c.endswith(bucket) for c in cats) and taken:
            worked.append(f"no {bucket} damage taken")

    us_card = battle.get("us") or {}
    xo = battle.get("xo") or {}
    check = check_briefing(battle, card) if battle else None
    facts = {
        "our_ship": f"{card.get('ship')}" + (f" ({us_card['cls']})" if us_card.get("cls") else ""),
        "battle": {
            "map": card.get("map"), "mode": battle.get("mode"),
            "length": _clock(end_t - start_t),
            "outcome": (f"sunk at {_clock(death[0] - start_t)}" if death else "survived"),
        },
        "damage_taken": {
            "total": _k(taken), "hits": card.get("hits"),
            "by_type": [f"{t['type']} {_pct(t['share'])} ({_k(t['damage'])})" for t in card.get("by_type") or []],
            "by_ship": [f"{s['ship']}{'' if s['enemy'] else ' (ally)'}: {_k(s['damage'])} ("
                        + ", ".join(f"{t['type']} {_k(t['damage'])}" for t in s["types"][:3]) + ")"
                        for s in card.get("sources") or []],
        },
        "big_hits": [b["text"] for b in big],
        "exposure": exposure,
        "timeline": timeline,
        "what_worked": worked,
    }
    if death:
        killer = name(death[1])[0] if death[1] in ships else "an unknown ship"
        facts["battle"]["sunk_by"] = killer
    if xo.get("briefing"):
        facts["xo_briefing"] = {"lines": xo.get("briefing"), "targets": [t["ship"] for t in xo.get("targets") or []],
                                "watch": xo.get("watch")}
    if check:
        facts["xo_check"] = check
    shooter_classes = {}  # enemy and ally names to class, so the drills needn't look them up
    for e in ships:
        if e != us:
            n, c = name(e)
            if c:
                shooter_classes[n] = c
    # Kept for the record and the session report, not shown to the model.
    meta = {
        "taken": taken, "dealt": round(given_total), "kills": [n for _t, n in our_kills],
        "sunk": bool(death), "sunk_by": facts["battle"].get("sunk_by"),
        "sunk_how": None, "by_type": {t["type"]: t["damage"] for t in card.get("by_type") or []},
        "length_s": round(end_t - start_t), "stopped_s": stopped_s,
        "broadside_gun_share": round(broadside_dmg / shell_total, 2) if shell_total else None,
        "verdict": check["verdict"] if check else None,
        "big_hits": [b["hit"] for b in big],
        "classes": shooter_classes,
    }
    if death:
        last = next((h for h in sorted(an.hits, key=lambda h: -h.t) if h.attacker == death[1]), None)
        meta["sunk_how"] = category(name(death[1])[1], last.kind) if last else None

    # The captain's goals going into this battle, measured here; and the attackers' own numbers
    # (torpedo range, who spots whom first), so "what to do differently" can carry a range.
    from . import growth
    gs = growth.goals(card.get("ship"), card.get("started"))
    checks = [growth.measure(g, meta) for g in gs]
    if checks:
        facts["goals"] = [{"goal": g["text"], "this_battle": c["text"], "drill": g["drill"]} for g, c in zip(gs, checks)]
    attackers = [s["ship"] for s in card.get("sources") or [] if s.get("enemy")]
    before = growth.record_vs(card.get("ship"), attackers, card.get("started"))
    if before:
        facts["these_enemies_before"] = before
    on_card = {e["name"]: e for e in battle.get("enemies") or []}
    numbers = {n: [f["text"] for f in on_card[n].get("all_facts") or []][:4] for n in attackers[:3] if n in on_card}
    if any(numbers.values()):
        facts["attacker_facts"] = {n: v for n, v in numbers.items() if v}
    # What cost enough to be worth a line: 0 to 3 enemy ships, each over the floor (a clean battle has none).
    worth = costs_worth(card.get("sources") or [], taken)
    facts["costs_to_report"] = [_source_line(x) for x in worth]
    trouble = None
    if worth:
        trouble = trouble_of(worth[0], type_of(worth[0]["ship"], on_card, ships, registry, game_dir, name))
        facts["the_most_trouble"] = trouble
    record = {"facts": facts, "meta": meta, "goal_check": checks, "ship": card.get("ship"),
              "hitmap": hit_map(track, salvos, pos, start_t, over_t, size_km, bool(death), name)}
    from . import drills
    drill = drills.for_battle(record, {}, gs)
    record["drill"] = drill
    record["practise"] = drills.line(drill, "This battle") if drill else None
    record["short"] = short(meta, trouble, drill, taken, facts["battle"])
    return record


def hit_map(track: list, salvos: list[dict], pos: dict, start_t: float, over_t: float, size_km: float | None,
            sunk: bool, name) -> dict | None:
    """Where we went and where we were hit, for the after-action card's minimap; points in percent of the
    map (x east, y south). From the finished replay only. The biggest salvos, each with the shooter's last
    position our client saw (if any)."""
    if not size_km or not track:
        return None
    from .maps import _pct

    def xy(p) -> list[float]:
        d = _pct(p, size_km)
        return [round(min(100.0, max(0.0, d["x"])), 1), round(min(100.0, max(0.0, d["y"])), 1)]

    path, t = [], start_t
    step = max(TRACK_STEP_S, (over_t - start_t) / TRACK_POINTS)
    while t <= over_t:
        s = _at(track, t)
        if s and (not path or xy(s[1:3]) != path[-1]):
            path.append(xy(s[1:3]))
        t += step
    last = _at(track, over_t)
    if last and xy(last[1:3]) != (path[-1] if path else None):
        path.append(xy(last[1:3]))
    hits = []
    shown = [s for s in salvos if s["raw"] not in ("fire", "flooding") and s["damage"] >= MAP_HIT_FLOOR]
    for s in sorted(shown, key=lambda s: -s["damage"])[:MAP_HITS]:
        me = _at(track, s["t"])
        if not me:
            continue
        shooter = _seen(pos, s["entity"], s["t"])
        hits.append({"at": xy(me[1:3]), "from": xy(shooter[1:3]) if shooter else None,
                     "kind": "torp" if s["raw"] == "torpedoes" else "air" if s["raw"] == "aircraft" else "gun",
                     "damage": round(s["damage"]), "clock": _clock(s["t"] - start_t),
                     "text": f"{name(s['entity'])[0]}: {s['kind']} {_k(s['damage'])}"})
    return {"size_km": size_km, "track": path, "sunk": sunk,
            "hits": sorted(hits, key=lambda h: [int(x) for x in h["clock"].split(":")])}


def trouble_of(source: dict, kind: dict | None) -> dict:
    """The costliest ship (a debrief source) and, if known, its type: how it fights, what to do."""
    return {"ship": source["ship"], "damage": _k(source["damage"]),
            "weapon": source["types"][0]["type"] if source.get("types") else None,
            **({"type": kind["label"], "how_it_fights": roles.parts(kind["note"])[0],
                "against_it": roles.parts(kind["note"])[1]} if kind else {})}


def costs_worth(sources: list[dict], taken: float) -> list[dict]:
    """The enemy ships that cost enough to be worth a line, most first: at most 3."""
    if (taken or 0) < CLEAN_BELOW:
        return []
    floor = max(COST_FLOOR, COST_SHARE * (taken or 0))
    return [s for s in sources if s.get("enemy") and (s.get("damage") or 0) >= floor][:3]


def _source_line(s: dict) -> str:
    return f"{s['ship']}: {_k(s['damage'])} (" + ", ".join(f"{t['type']} {_k(t['damage'])}" for t in s["types"][:3]) + ")"


def type_of(ship: str, on_card: dict, ships: dict, registry, game_dir, name) -> dict | None:
    """A ship's type: from the battle card if it was there, else from the game's roles."""
    if (on_card.get(ship) or {}).get("role"):
        return on_card[ship]["role"]
    for e, s in ships.items():
        info = registry.get(s.ship_id) if s else None
        if info and name(e)[0] == ship:
            return roles.role(info.index, info.class_short, None, roles.table(game_dir))
    return None


def short(meta: dict, trouble: dict | None, drill: dict | None, taken: float, battle: dict) -> dict:
    """The report in three lines, measured: the verdict, what cost most (named, with its type and what
    to do about that type), and one drill. A clean battle says so instead of inventing a problem."""
    kills = meta.get("kills") or []
    verdict = (f"Sunk at {battle['outcome'].removeprefix('sunk at ')}" + (f" by {meta['sunk_by']}" if meta.get("sunk_by") else "")
               if meta.get("sunk") else "Survived")
    verdict += f"; took {_k(taken)}, dealt {_k(meta.get('dealt') or 0)}"
    if kills:
        verdict += f", sank {', '.join(kills[:3])}" + (f" and {len(kills) - 3} more" if len(kills) > 3 else "")
    out = {"verdict": verdict + ".", "trouble": None, "drill": None, "clean": not trouble}
    if not trouble:
        out["trouble"] = ("Clean battle: " + (f"only {_k(taken)} taken in all" if (taken or 0) < CLEAN_BELOW else
                          f"no ship dealt you more than {_k(max(COST_FLOOR, COST_SHARE * (taken or 0)))}")
                          + ". Nothing to change.")
        return out
    line = f"{trouble['ship']} gave you the most trouble: {trouble['damage']}" + (
        f" ({trouble['weapon']})" if trouble.get("weapon") else "") + "."
    if trouble.get("type"):
        line += f" It's {_a(trouble['type'])} {trouble['type']}: {trouble['how_it_fights']}"
        if _off_type(trouble.get("weapon"), trouble["how_it_fights"]):
            line += f"; this time its {trouble['weapon'].split()[-1]} did the damage"
        line += "."
        if not drill:  # the measured drill is the fix when there is one; else what works on the type
            line += f" Against it: {trouble['against_it']}."
    out["trouble"] = line
    if drill:
        out["drill"] = f"Next battle: {drill['action']}."
    return out


def _a(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def _off_type(weapon: str | None, fights: str) -> bool:
    """The ship hurt us with something its type isn't known for (a gunboat's torpedoes)."""
    w, f = (weapon or "").casefold(), fights.casefold()
    if "torpedo" in w:
        return "torpedo" not in f
    if "secondar" in w:
        return "secondar" not in f
    if w.endswith((" ap", " he", " sap")) or w in ("ap", "he", "sap"):
        return not any(k in f for k in ("gun", "shell", " ap", " he", "ap ", "he "))
    return False


# ---------------------------------------------------------------- checking the model's answer

_NUM = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(\s*k\b)?")
_TIME = re.compile(r"\b\d{1,2}:\d{2}\b")
# Ship names that are also everyday words: only a capitalized mid-sentence use counts as a ship.
COMMON_WORDS = {"black", "lightning", "daring", "gallant", "hope", "victory", "dragon", "monarch", "conqueror",
                "vanguard", "neptune", "thunderer", "icarus", "smith", "champion", "independence", "colossus",
                "defence", "dreadnought", "hermes", "nelson", "rodney", "indomitable", "implacable", "orion"}


def _values(text: str) -> list[float]:
    """Every number in text, as a value: '12.3k' -> 12300, '4,500' -> 4500, '45%' -> 45."""
    out = []
    for m in _NUM.finditer(_TIME.sub(" ", text)):
        raw = m.group(1)
        if re.fullmatch(r"\d{1,3}(,\d{3})+", raw):
            v = float(raw.replace(",", ""))
        else:
            v = float(raw.replace(",", "."))
        out.append(v * 1000 if m.group(2) else v)
    return out


class Checker:
    """What the AAR may name: ships and numbers from the facts, nothing else."""

    def __init__(self, facts: dict, all_ship_names: set[str]):
        blob = json.dumps(facts, ensure_ascii=False)
        self.ships = {n for n in all_ship_names if n and n in blob}
        self.unknown = sorted((all_ship_names - self.ships), key=len, reverse=True)
        self.allowed_ships = sorted(self.ships, key=len, reverse=True)
        masked = self._mask(blob)
        self.numbers = _values(masked)
        self.times = set(_TIME.findall(blob))

    def _mask(self, text: str) -> str:
        """Ship names blanked out ("Z-46" is a ship, not the number 46)."""
        for n in [*self.allowed_ships, *self.unknown]:
            if n in text:
                text = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", " ", text)
        return text

    def _number_ok(self, v: float) -> bool:
        return any(abs(v - a) <= max(0.51, 0.02 * abs(a)) for a in self.numbers)

    def problems(self, text: str) -> list[str]:
        bad = []
        rest = text
        for n in self.allowed_ships:  # longest first: "Jean Bart B" before "Jean Bart"
            rest = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", " ", rest)
        for n in self.unknown:
            if n.casefold() in COMMON_WORDS:
                hit = re.search(rf"(?<=[a-z,;] ){re.escape(n)}(?!\w)", rest)
            else:
                hit = re.search(rf"(?<!\w){re.escape(n)}(?!\w)", rest)
            if hit:
                bad.append(f"ship {n}")
                rest = rest.replace(n, " ")
        bad += [f"number {v:g}" for v in _values(rest) if not self._number_ok(v)]
        bad += [f"time {t}" for t in _TIME.findall(text) if t not in self.times]
        bad += [m.group(0) for m in _GRID.finditer(rest)]
        return bad

    def clean(self, text: str, words: int, dropped: list[str]) -> str:
        """The text without its clauses that name things not in the facts ("" if little is left)."""
        text = " ".join(str(text or "").split())
        if not text:
            return ""
        if not self.problems(text):
            return _short(text, words)
        kept = []
        for c in re.split(r"(?<=[,;:.])\s+|\s+(?=\()|\s+(?:—|–)\s+", text):
            p = self.problems(c)
            if p:
                dropped.append(f"{c.strip()}  [{', '.join(p)}]")
            else:
                kept.append(c)
        out = " ".join(kept).strip().rstrip(",;:—–")
        if len(out.split()) < 5:
            return ""
        return _short(out if out.endswith((".", "!", "?")) else out + ".", words)


def _short(text: str, words: int) -> str:
    parts = str(text).split()
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


# ---------------------------------------------------------------- the model

SYSTEM = """You are the executive officer (XO) writing the after-action report for the captain of a warship
in World of Warships, right after the battle. The captain is experienced: no beginner advice, no
pleasantries, nothing generic like "use cover" or "angle your ship" unless the facts show exactly when it
went wrong and what it cost.

You get the battle as JSON. Use ONLY those facts: every ship you name and every number you write must be
in the JSON, exactly as it appears there (times as m:ss, damage like 12.3k, shares like 45%). Never add
ship knowledge or numbers that aren't there.

- cost: one point per entry of costs_to_report, in that order, each at most 34 words. If costs_to_report
  is empty the battle was clean: return an empty list, and never invent a problem. Each names the source
  (ship and damage type) and the moment (time, range, angle, speed from big_hits), then the adjustment: a specific change with a number the captain can steer by, taken
  from attacker_facts, big_hits or goals. "Harugumo's torpedoes reach 8 km and it spotted you first: hold
  beyond 8 km until it is spotted; you were at 1.8 km at 28% speed" is an adjustment. "Avoid broadside",
  "maintain distance", "better positioning" or "situational awareness" without a number are not.
  The first point names the_most_trouble's ship with its type ("Kitakaze, a gunboat destroyer, ...") and
  uses against_it for the adjustment, with a number from the facts.
- worked: one sentence, at most 25 words, on what went right, from what_worked.
- xo_call: one sentence, at most 25 words: did the XO's pre-battle call hold? Use xo_check's verdict
  (held, partly: the right ship but another weapon, missed, untested) and its numbers, e.g. "The XO said
  watch BB AP; it was 45% of your damage." If there is no xo_check, say the XO didn't brief this battle.
- lesson: one line, at most 24 words, for the next battle in this ship: the drill that would have saved
  the most damage, with its number. When goals shows a goal missed this battle, the lesson is that
  goal's drill applied to what happened here. these_enemies_before shows what the same ships did
  before: if it happened again, say so ("second battle running"). Write the drill out in full with
  its number; never just say "apply the drill". If costs_to_report is empty and no goal was missed, the
  battle was clean: leave the lesson empty."""

SCHEMA = {
    "type": "object",
    "properties": {
        "cost": {"type": "array", "items": {"type": "string"}, "minItems": 0, "maxItems": 3},
        "worked": {"type": "string"},
        "xo_call": {"type": "string"},
        "lesson": {"type": "string"},
    },
    "required": ["cost", "worked", "xo_call", "lesson"],
}


def fallback_costs(facts: dict) -> list[str]:
    """Plain points from the facts, for when the model's are unusable: only the costs worth reporting."""
    if "costs_to_report" not in facts:  # a record from before the threshold
        return [f"{line}." for line in ((facts.get("damage_taken") or {}).get("by_ship") or [])[:3]]
    return [f"{line}." for line in facts["costs_to_report"]]


REPORT_CONTEXT = 16384  # the report model once the game is closed: room for gpt-oss's reasoning


def write_aar(record: dict, client: OllamaClient, all_ship_names: set[str], timeout: float | None = None,
              keep_alive: str | None = None, context: int | None = None) -> dict:
    """Ask the model for the report and check it. ``record`` is build_facts()'s output."""
    from .llm import TIMEOUT_S

    facts = record["facts"]
    client.check()
    started = time.monotonic()
    answer = client.chat(SYSTEM, json.dumps(facts, ensure_ascii=False), SCHEMA, timeout=timeout or TIMEOUT_S * 3,
                         keep_alive=keep_alive, context=context)
    check = Checker(facts, all_ship_names)
    dropped: list[str] = []
    worth = fallback_costs(facts)
    cost = [c for c in (check.clean(x, 34, dropped) for x in answer.get("cost") or [] if str(x).strip())
            if c][:len(worth)]
    filled = 0
    for line in worth:
        if len(cost) >= len(worth):
            break
        if line not in cost:
            cost.append(line)
            filled += 1
    xo_line = check.clean(answer.get("xo_call", ""), 28, dropped)
    plain = briefing_line(facts.get("xo_check"))
    if plain and (not xo_line or not _agrees(xo_line, facts["xo_check"]["verdict"])):
        if xo_line:
            dropped.append(f"{xo_line}  [contradicts the verdict: {facts['xo_check']['verdict']}]")
        xo_line = plain
    worked = check.clean(answer.get("worked", ""), 28, dropped)
    if not worked and facts.get("what_worked"):
        w = facts["what_worked"][0]
        worked = w[0].upper() + w[1:] + "."
    worked = worked[:1].upper() + worked[1:] if worked else worked
    lesson = _lesson(check.clean(answer.get("lesson", ""), 26, dropped), record, dropped)
    if _clean_battle(record, facts) and lesson:  # nothing cost enough to coach on: no invented problem
        dropped.append(f"{lesson}  [a clean battle needs no lesson]")
        lesson = ""
    return {
        "cost": cost,
        "worked": worked,
        "xo_call": xo_line or (None if facts.get("xo_check") else "The XO didn't brief this battle."),
        "lesson": lesson,
        "goal_check": record.get("goal_check") or [],
        "practise": record.get("practise"),
        "short": record.get("short"),
        "hitmap": record.get("hitmap"),
        "length": "long",
        "dropped": dropped,
        "filled": filled,
        "model": client.model,
        "seconds": round(time.monotonic() - started, 1),
    }


def _clean_battle(record: dict, facts: dict) -> bool:
    """Nothing over the cost threshold, and no goal missed: nothing to coach."""
    missed = any(c.get("met") is False for c in record.get("goal_check") or [])
    return "costs_to_report" in facts and not facts["costs_to_report"] and not missed


def _lesson(text: str, record: dict, dropped: list[str]) -> str:
    """The model's lesson if it is one the captain can act on; else the drill of a goal missed here."""
    from . import growth
    from .llm import TRUISMS

    if text and TRUISMS.search(text) and not re.search(r"\d", text):
        dropped.append(f"{text}  [a truism with nothing to steer by]")
        text = ""
    if text and _RECITED.search(text):
        dropped.append(f"{text}  [recites a drill instead of saying what to change]")
        text = ""
    if text:
        return text
    missed = next((c for c in record.get("goal_check") or [] if c.get("met") is False), None)
    if missed:
        drill = growth.METRICS[missed["key"]]["drill"]
        return f"{missed['text']}. Drill: {drill}."
    if record.get("drill"):  # the battle's own costliest pattern, worked out from the hits
        return record["drill"]["action"] + "."
    return ""


_RECITED = re.compile(r"\bapply the drill\b", re.I)  # "Apply the drill: ...": a goal's drill read back


def _agrees(text: str, verdict: str) -> bool:
    """A verdict sentence mustn't say the opposite of the measured verdict."""
    t = text.casefold()
    negative = re.search(r"\b(missed|wrong|didn't hold|did not hold|failed|off the mark|not hold)\b", t)
    positive = re.search(r"\b(held|right|correct|accurate|confirmed|was on|proved)\b", t)
    if verdict == "partly":
        return bool(re.search(r"\b(part|partly|partially|but|though|however|only)\b", t))
    if verdict == "held":
        return not negative
    if verdict == "missed":
        return not positive or bool(negative)
    return not (positive or negative) or "never tested" in t or "little damage" in t


def deterministic(record: dict) -> dict:
    """The report without a model (Ollama off or busy): the facts, plainly."""
    facts = record["facts"]
    w = (facts.get("what_worked") or [None])[0]
    return {
        "cost": fallback_costs(facts)[:3],
        "worked": (w[0].upper() + w[1:] + ".") if w else "",
        "xo_call": briefing_line(facts.get("xo_check")),
        "lesson": "" if _clean_battle(record, facts) else _lesson("", record, []),
        "goal_check": record.get("goal_check") or [],
        "practise": record.get("practise"),
        "short": record.get("short"),
        "hitmap": record.get("hitmap"),
        "length": "short",
        "dropped": [], "filled": 0, "model": None, "seconds": 0,
    }


# ---------------------------------------------------------------- storage


def _path(replay: str, directory: Path) -> Path:
    return directory / (re.sub(r"[^A-Za-z0-9_.-]", "_", Path(replay).stem) + ".json")


def save(replay: str, aar: dict, directory: Path | None = None) -> None:
    directory = directory or AAR_DIR
    directory.mkdir(parents=True, exist_ok=True)
    _path(replay, directory).write_text(json.dumps(aar, ensure_ascii=False, indent=1), encoding="utf-8")


def load(replay: str, directory: Path | None = None) -> dict | None:
    try:
        return json.loads(_path(replay, directory or AAR_DIR).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
