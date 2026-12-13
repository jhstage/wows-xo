"""Join the roster with the registry and knowledge base, then apply the deterministic rules.

Each enemy gets a matchup against our ship (matchup.py): relative facts and a threat score
built from them. Team-level flags cover spotting consumables, severe threats and composition.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from dataclasses import dataclass, field

from .arena import Roster, Vehicle
from .knowledge import KnowledgeBase, ShipKnowledge
from . import operations, roles
from .layouts import Sides, sides
from .maps import MapBase, MapKnowledge, analyze as analyze_map, map_dict, mode_name
from .matchup import BUILD_NOTE, Matchup, Side, assess, built_concealment
from .registry import ShipInfo, ShipRegistry, class_from_index
from .replay import Layout

CLASS_ORDER = ["DD", "CA", "BB", "CV", "SS"]
SPOTTING = ("radar", "hydro")


@dataclass
class ShipRow:
    vehicle: Vehicle
    info: ShipInfo | None
    kb: ShipKnowledge | None
    matchup: Matchup | None = None
    expected: dict | None = None  # operations: learned from earlier runs, not in the roster

    def side(self) -> Side:
        return Side(self.name, self.cls if self.info else (self.kb.data.get("class") if self.kb else None),
                    self.tier or None, self.kb)

    @property
    def threat(self) -> int | None:
        return self.matchup.threat if self.matchup else None

    @property
    def name(self) -> str:
        return self.info.name if self.info else f"ship #{self.vehicle.ship_id}"

    @property
    def cls(self) -> str:
        return self.info.class_short if self.info else "?"

    @property
    def tier(self) -> int:
        return self.info.tier if self.info else 0

    def sort_key(self) -> tuple:
        order = CLASS_ORDER.index(self.cls) if self.cls in CLASS_ORDER else len(CLASS_ORDER)
        return (order, -self.tier, self.name)


@dataclass
class MatchReport:
    roster: Roster
    us: ShipRow
    our_index: str
    allies: list[ShipRow]
    enemies: list[ShipRow]
    flags: list[str] = field(default_factory=list)
    unresolved: int = 0
    our_cls: str | None = None
    watch: list[str] = field(default_factory=list)
    map_kb: MapKnowledge | None = None
    sides: Sides | None = None  # caps and spawn sides, once known
    operation: dict | None = None  # operations and events: name, goal, waves learned from earlier runs
    roles: dict[str, str] = field(default_factory=dict)  # ship index -> the game's archetype (roles.py)
    orders: dict | None = None  # the one-glance game plan (orders.py)


def row_role(row: ShipRow, table: dict[str, str]) -> dict | None:
    """What kind of threat the ship is (roles.py): the game's archetype, else an estimate."""
    index = row.info.index if row.info else None
    return roles.role(index, row.cls, row.kb.data if row.kb else None, table)


def _types(rows: list[ShipRow], table: dict[str, str]) -> dict[str, int]:
    """{'gunboat destroyer': 2, ...}, most first; ships with no known role left out."""
    c = Counter(r["label"] for row in rows if (r := row_role(row, table)))
    return dict(c.most_common())


def _row(v: Vehicle, registry: ShipRegistry, kb: KnowledgeBase) -> ShipRow:
    info = registry.get(v.ship_id)
    return ShipRow(v, info, kb.get(info.index) if info else None)


def composition(rows: list[ShipRow]) -> str:
    counts = Counter(r.cls for r in rows)
    parts = [f"{counts[c]} {c}" for c in CLASS_ORDER if counts[c]]
    if counts["?"]:
        parts.append(f"{counts['?']} unknown")
    return " / ".join(parts) or "none"


def _listing(counts: Counter[str], limit: int = 4) -> str:
    """ "Atlanta, Seattle ×2 +3": at most ``limit`` names, so a flag fits one glance."""
    items = [name if n == 1 else f"{name} ×{n}" for name, n in counts.items()]
    extra = sum(counts.values()) - sum(n for _, n in list(counts.items())[:limit])
    return ", ".join(items[:limit]) + (f" +{extra}" if extra > 0 else "")


def _operation(roster: Roster, enemies: list[ShipRow], registry: ShipRegistry, kb: KnowledgeBase,
               game_dir: Path | None) -> tuple[list[ShipRow], dict]:
    """Operations and events: what earlier runs showed, joined with the roster.

    The roster lists only the enemies present at load (sometimes none). Earlier runs of the
    same scenario add the later waves as ``expected`` rows, and give every enemy its usual
    time and bearing of first contact. Intel from another difficulty of the same operation
    gives the timeline but not the ships (they differ by tier)."""
    table = roles.table(game_dir)
    intel, exact = operations.load_intel(roster.scenario)
    intel = intel or {}
    info = {**operations.texts(roster.scenario, game_dir), **{k: intel[k] for k in ("name", "goal", "about") if intel.get(k)}}
    waves = operations.waves(intel.get("enemies") or [])

    def wave_rows(w: list[dict]) -> list[ShipRow]:
        return [_row(Vehicle(player=e.get("label") or e["key"], ship_id=int(e["ship_id"]), relation=2, vehicle_id=0),
                     registry, kb) for e in w if e.get("ship_id")]

    wave_of = {e["key"]: (n, e) for n, w in enumerate(waves) for e in w}

    def mark(row: ShipRow, n: int, e: dict, later: bool) -> ShipRow:
        row.expected = {"wave": n, "contact_s": operations.contact_s(e), "seen": e.get("seen"),
                        "label": e.get("label"), "runs": e.get("runs"), "later": later}
        return row

    rows = []
    for row in enemies:  # present at load: add when and where they usually show up
        hit = wave_of.get(row.vehicle.player)
        rows.append(mark(row, *hit, False) if hit and exact else row)
    if exact:
        listed = {r.vehicle.player for r in enemies}
        for n, wave in enumerate(waves):
            for e in wave:
                if e["key"] in listed:
                    continue
                v = Vehicle(player=e.get("label") or e["key"], ship_id=int(e["ship_id"]), relation=2, vehicle_id=0)
                rows.append(mark(_row(v, registry, kb), n, e, True))
    # Friendly bots (ships to escort or protect) are on the roster at load, by script name.
    roster_friendly = [operations.bot_label(v.player, game_dir) or v.player.removeprefix("IDS_")
                       for v in roster.allies if v.player.startswith("IDS_")]
    op = {
        **info,
        "runs": intel.get("runs") or 0,
        "exact": exact,
        "friendly": [f.get("label") or f.get("ship") or f["key"] for f in intel.get("friendly") or []] or roster_friendly,
        "at_load": {"enemies": len(enemies), "friendly": len(roster_friendly)},
        "spawn": intel.get("spawn"),  # world units; drawn on the minimap by maps.op_layout
        "waves": [{"contact_s": operations.contact_s(w[0]), "count": len(w),
                   "classes": dict(Counter(e.get("cls") or "?" for e in w)),
                   # From the other difficulty the ships differ by tier, but mostly not by type.
                   "types": _types(wave_rows(w), table),
                   "where": next((e.get("seen") for e in w if e.get("seen")), None),
                   "runs": max(int(e.get("runs") or 0) for e in w),
                   "points": [{"x": e["at"][0], "z": e["at"][1], "cls": e.get("cls")}
                              for e in w if e.get("at")]} for w in waves],
    }
    if not op["runs"]:
        op["likely"] = _likely(roster, registry, kb, table)
    return rows, op


def _likely(roster: Roster, registry: ShipRegistry, kb: KnowledgeBase, table: dict[str, str]) -> dict | None:
    """First run of an operation: the enemy classes and types your other operations at this
    tier sent, as shares. A pattern, not this operation's lineup; None when too few are learned."""
    ours = registry.get(roster.ours.ship_id)
    if not ours:
        return None
    ships, n_ops = operations.elsewhere(roster.scenario, ours.tier)
    if n_ops < operations.LIKELY_MIN_OPS or len(ships) < operations.LIKELY_MIN_SHIPS:
        return None
    classes = Counter(e.get("cls") for e in ships if e.get("cls"))
    total = sum(classes.values()) or 1
    rows = [_row(Vehicle(player=e["key"], ship_id=int(e["ship_id"]), relation=2, vehicle_id=0), registry, kb)
            for e in ships if e.get("ship_id")]
    return {
        "operations": n_ops,
        "ships": len(ships),
        "tiers": [max(1, ours.tier - operations.LIKELY_TIERS), ours.tier + operations.LIKELY_TIERS],
        "classes": {c: round(100 * n / total) for c, n in classes.most_common()},  # percent, most first
        "types": dict(list(_types(rows, table).items())[:3]),
    }


def build_report(roster: Roster, registry: ShipRegistry, kb: KnowledgeBase,
                 maps: MapBase | None = None, layout: Layout | None = None,
                 game_dir: Path | None = None) -> MatchReport:
    """``layout`` is the battle's start read from its replay stream; without it, caps come from
    earlier battles on this map and mode (if any) and the spawn side stays unknown.

    In operations and events the roster lists only the enemies present at load: earlier runs
    of the same scenario add the later waves (marked ``expected``), with time and bearing of contact.
    ``game_dir`` gives the game's own name and objective for the scenario."""
    us = _row(roster.ours, registry, kb)
    our_index = us.info.index if us.info else roster.our_ship_index
    if us.kb is None:
        us.kb = kb.get(our_index)

    allies = sorted((_row(v, registry, kb) for v in roster.allies), key=ShipRow.sort_key)
    enemies = sorted((_row(v, registry, kb) for v in roster.enemies), key=ShipRow.sort_key)
    operation = None
    if operations.is_scripted(roster):
        enemies, operation = _operation(roster, enemies, registry, kb, game_dir)
    report = MatchReport(roster, us, our_index, allies, enemies)
    report.operation = operation
    report.roles = roles.table(game_dir)
    report.map_kb = maps.get(roster.map_name) if maps else None
    if maps is not None:
        report.sides = sides(roster.map_name, roster.scenario, layout)
    report.unresolved = sum(1 for r in [us, *allies, *enemies] if r.info is None)

    our_cls = us.cls if us.info else (us.kb.data.get("class") if us.kb else None) or class_from_index(our_index)
    report.our_cls = our_cls

    us_side = us.side()
    us_side.cls = our_cls
    for row in enemies:
        row.matchup = assess(row.side(), us_side)

    for kind in SPOTTING:
        carriers = Counter(
            f"{r.name} ({c['range_km']:g} km)" if c.get("range_km") else r.name
            for r in enemies
            if r.kb and (c := r.kb.consumable(kind))
        )
        if carriers:
            report.flags.append(f"Enemy {kind}: {_listing(carriers)}")

    watch = sorted((r for r in enemies if r.threat and r.matchup and r.matchup.facts),
                   key=lambda r: -r.threat)[:2]
    if watch:
        report.watch = [r.name for r in watch]
        report.flags.append("Watch first: " + ", ".join(r.name for r in watch))

    if our_cls:
        severe = Counter(r.name for r in enemies if r.threat == 3)
        if severe:
            report.flags.append(f"Severe threat to a {our_cls}: {_listing(severe)}")

    enemy_dd = sum(1 for r in enemies if r.cls == "DD")
    if enemy_dd >= 4:
        report.flags.append(f"{enemy_dd} enemy destroyers")
    if any(r.cls == "CV" for r in enemies):
        report.flags.append("Enemy carrier present")
    if any(r.cls == "SS" for r in enemies):
        report.flags.append("Enemy submarine present")
    from . import orders

    report.orders = orders.build(report)
    return report


def render_text(report: MatchReport) -> str:
    r = report.roster
    lines = [
        f"=== {report.map_kb.name if report.map_kb else r.map_name} · {mode_name(r.scenario) or r.game_type} "
        f"{r.players_per_team}v{r.players_per_team} · {r.date_time} ===",
        f"You: {report.us.info.name if report.us.info else r.our_ship_label} "
        f"({report.our_index}){'' if report.us.kb else '  [no knowledge-base entry]'}",
        "",
    ]

    def table(title: str, rows: list[ShipRow]) -> None:
        lines.append(f"{title} ({len(rows)}): {composition(rows)}")
        for row in rows:
            tier = f"T{row.tier}" if row.tier else "  "
            kb = "kb" if row.kb else "  "
            bot = " (bot)" if row.vehicle.is_bot else ""
            threat = "" if row.threat is None else f"  [threat {row.threat}]"
            lines.append(f"  {row.cls:<2} {tier:<3} {kb}  {row.name}{bot}{threat}")
            if row.matchup:
                lines.extend(f"        {'!' if f.kind == 'danger' else '+' if f.kind == 'advantage' else '·'} {f.text}"
                             for f in row.matchup.top(3))
        lines.append("")

    table("ENEMY", sorted(report.enemies, key=lambda r: -(r.threat if r.threat is not None else -1)))
    table("ALLY", report.allies)

    if report.flags:
        lines.append("Flags:")
        lines.extend(f"  - {f}" for f in report.flags)
        lines.append("")
    map_notes = analyze_map(report, report.map_kb)
    if map_notes:
        lines.append("Map:")
        lines.extend(f"  {'!' if n.kind == 'danger' else '+' if n.kind == 'advantage' else '·'} {n.text}" for n in map_notes)
        lines.append("")
    if report.unresolved:
        lines.append(f"{report.unresolved} ship(s) not in the registry: run `wows-advisor sync-ships`.")
    lines.append(BUILD_NOTE + ".")
    return "\n".join(lines).rstrip() + "\n"


GAME_TYPES = {
    "RandomBattle": "Random",
    "CooperativeBattle": "Co-op",
    "RankedBattle": "Ranked",
    "PVEBattle": "Operation",
    "EventBattle": "Event",
    "ClanBattle": "Clan",
}


def _kb_summary(kb: ShipKnowledge | None, tier: int | None = None) -> dict | None:
    """The parts of a knowledge entry worth showing in a glance."""
    if kb is None:
        return None
    conceal = kb.section("concealment")
    torps = kb.section("torpedoes")
    fire = kb.section("firepower")
    armor = kb.section("armor")
    return {
        "gimmick": kb.data.get("gimmick") or None,
        "playstyle": kb.data.get("playstyle") or None,
        "counters": kb.data.get("counters") or [],
        "weaknesses": kb.data.get("weaknesses") or [],
        "concealment_km": built_concealment(conceal.get("surface_km"), tier),
        "base_concealment_km": conceal.get("surface_km"),
        "air_concealment_km": conceal.get("air_km"),
        "torpedoes": (
            {k: torps.get(k) for k in ("range_km", "speed_kt", "detect_km", "deep_water")} if torps else None
        ),
        "gun_range_km": fire.get("range_km"),
        "shells": fire.get("shells") or [],
        "reload_s": fire.get("reload_s"),
        "citadel": armor.get("citadel"),
        "bow_mm": armor.get("bow_mm"),
        "consumables": [
            {k: c.get(k) for k in ("name", "range_km", "duration_s", "notes")}
            for c in kb.data.get("consumables") or []
            if c.get("name") != "other"
        ],
        "draft": "first draft" in kb.path.read_text(encoding="utf-8")[:600] if kb.path.exists() else False,
    }


def _row_dict(row: ShipRow, our_cls: str | None, table: dict[str, str] | None = None) -> dict:
    m = row.matchup
    threat = m.threat if m else (row.kb.threat_to(our_cls) if (row.kb and our_cls) else None)
    return {
        "name": row.name,
        "cls": row.cls,
        "tier": row.tier or None,
        "player": row.vehicle.player,
        "bot": row.vehicle.is_bot,
        "threat": threat,
        "threat_from": None if threat is None else ("matchup" if m and m.scored else "class"),
        "facts": [f.as_dict() for f in m.top(3)] if m else [],
        "all_facts": [f.as_dict() for f in m.facts] if m else [],
        "kb": _kb_summary(row.kb, row.tier or None),
        "expected": row.expected,
        "role": row_role(row, table or {}),
    }


def report_to_dict(report: MatchReport, source: str = "live") -> dict:
    """JSON-ready view of a report for the UI. ``source`` is "live" or "replay"."""
    r = report.roster
    enemies = [_row_dict(row, report.our_cls, report.roles) for row in report.enemies]
    # Rank by threat to us; unknown threat after known, then the usual class/tier order.
    order = {id(d): i for i, d in enumerate(enemies)}
    enemies.sort(key=lambda d: (-(d["threat"] if d["threat"] is not None else -1), order[id(d)]))
    return {
        "key": "|".join(r.key),
        "source": source,
        "map": r.map_name,
        "mode": GAME_TYPES.get(r.game_type, r.game_type),
        "team_size": r.players_per_team,
        "started": r.date_time,
        "duration_s": r.duration_s,
        "us": {
            "name": report.us.info.name if report.us.info else r.our_ship_label,
            "cls": report.our_cls,
            "tier": report.us.tier or None,
            "kb": _kb_summary(report.us.kb, report.us.tier or None),
            "role": row_role(report.us, report.roles),
        },
        "build_note": BUILD_NOTE,
        "flags": report.flags,
        "enemy_mix": composition(report.enemies),
        "enemy_types": _types(report.enemies, report.roles),
        "ally_mix": composition(report.allies),
        "enemies": enemies,
        "allies": [_row_dict(row, report.our_cls, report.roles) for row in report.allies],
        "unresolved": report.unresolved,
        # Filled by later layers; the page shows a placeholder panel while these are empty.
        "map_info": map_dict(report, report.map_kb),
        "map_notes": None,  # free text from a later layer (e.g. the local model); the page shows it under the map notes
        "plan": None,  # the local model's game plan: text or a list of paragraphs
        "operation": report.operation,
        "orders": report.orders,
        "clock_t0": None,  # epoch ms when the battle loaded, once the live replay shows it
        "xo": None,  # the local model's briefing (llm.py), filled in after the battle loads
        "lessons": [],  # what hurt us in this ship in past battles (debrief.py), for the XO
        "debrief": None,  # what hurt us this battle, once its replay is written (debrief.py)
    }
