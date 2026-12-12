"""Practise drills built from the hits themselves, not written by a model.

A drill names the damage that cost the most (a class and weapon: "DD HE"), who dealt it, at what range
and minute and how we were sailing, then gives a change with a number to steer by and a target for next
time. The models only interpret; what to practise is worked out here, so it can't come out as a truism.

The inputs are after-action records (aar.build_facts' facts and meta, as saved under data/aar/).

With ``types`` (ship name to type, roles.labels_by_name) a drill is about an enemy type and weapon
("gunboat destroyer HE") instead of a class, and the night report groups by our own class
("Cruisers"): the drill names the type, with tonight's ships as examples only."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# Old records keep their big hits only as text: read them back.
_BIG_HIT = re.compile(
    r"^(?P<clock>\d+:\d\d) (?P<ship>.+?): (?P<kind>.+?) (?P<dmg>\d+(?:\.\d)?k|\d+)(?: \((?P<n>\d+) hits\))?"
    r"(?:, we were (?P<aspect>[\w-]+) to it \(\d+°\) at (?P<km>[\d.]+) km)?"
    r"(?:, the shooter wasn't spotted)?"
    r"(?:, (?P<stopped>dead in the water)|, at (?P<speed>\d+)% of our top speed)?"
    r"(?:, in (?P<region>\w+))?")
_BY_SHIP = re.compile(r"^(?P<ship>.+?): [\d.]+k? \((?P<types>.*)\)$")
_PART = re.compile(r"^(?:(?P<mm>\d+) mm )?(?P<weapon>[\w-]+) (?P<dmg>\d+(?:\.\d)?k|\d+)$")

WEAPONS = {"AP": "AP", "HE": "HE", "SAP": "HE", "secondaries": "secondaries", "torpedoes": "torpedoes"}
MIN_DAMAGE = 5000  # a pattern worth a drill: at least this much over the night...
MIN_SHARE = 0.15  # ...and at least this share of what that ship took
DEATH_WEIGHT = 20000  # a sinking counts for this much damage when ranking what to practise
TORPEDO_KM = {"DD": 8, "CA": 8, "BB": 8, "SS": 6}  # when no torpedo hit has a range


def amount(text: str) -> float:
    return float(text[:-1]) * 1000 if text.endswith("k") else float(text)


def k(value: float) -> str:
    return f"{value / 1000:.1f}k" if value >= 1000 else f"{round(value)}"


def seconds(clock: str | None) -> int | None:
    m = re.match(r"(\d+):(\d\d)", clock or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


def _clock(s: int) -> str:
    return f"{s // 60}:{s % 60:02d}"


@dataclass
class Hit:
    battle: str
    ship: str
    cls: str | None
    weapon: str  # AP, HE (SAP too), secondaries, torpedoes
    kind: str  # as the facts write it: "100 mm HE"
    damage: float
    n: int = 1
    clock: int | None = None
    aspect: str | None = None
    km: float | None = None
    speed: int | None = None  # % of our top speed; 0 when dead in the water
    region: str | None = None

    def text(self) -> str:
        parts = [f"{self.ship} {self.kind} {k(self.damage)}" + (f" ({self.n} hits)" if self.n > 1 else "")]
        if self.km is not None:
            parts.append(f"at {self.km:.1f} km")
        if self.clock is not None:
            parts.append(_clock(self.clock))
        if self.aspect:
            parts.append(self.aspect + (f" at {self.speed}% speed" if self.speed else
                                        " and dead in the water" if self.speed == 0 else ""))
        if self.region:
            parts.append(f"in {self.region}")
        return (f"{self.battle}: " if self.battle else "") + ", ".join(parts)


def _weapon(kind: str) -> str | None:
    return WEAPONS.get(kind.split()[-1]) if kind else None


def big_hits(record: dict, classes: dict[str, str], label: str = "") -> list[Hit]:
    """The battle's big hits: structured where the record has them (meta), else read from the facts."""
    out = []
    for b in (record.get("meta") or {}).get("big_hits") or []:
        w = _weapon(b.get("kind") or "")
        if w:
            out.append(Hit(label, b["ship"], b.get("cls") or classes.get(b["ship"]), w, b["kind"], b["damage"],
                           b.get("n") or 1, b.get("clock"), b.get("aspect"), b.get("km"), b.get("speed"),
                           b.get("region")))
    if out or (record.get("meta") or {}).get("big_hits") is not None:
        return out
    for text in (record.get("facts") or {}).get("big_hits") or []:
        m = _BIG_HIT.match(text)
        w = _weapon(m["kind"]) if m else None
        if not w:
            continue
        out.append(Hit(label, m["ship"], classes.get(m["ship"]), w, m["kind"], amount(m["dmg"]), int(m["n"] or 1),
                       seconds(m["clock"]), m["aspect"], float(m["km"]) if m["km"] else None,
                       0 if m["stopped"] else int(m["speed"]) if m["speed"] else None, m["region"]))
    return out


def shooters(record: dict, classes: dict[str, str]) -> dict[str, Counter]:
    """Per pattern ('DD HE'), the enemy ships that dealt it and how much: from the damage table."""
    out: dict[str, Counter] = defaultdict(Counter)
    for line in ((record.get("facts") or {}).get("damage_taken") or {}).get("by_ship") or []:
        m = _BY_SHIP.match(line)
        if not m or m["ship"].endswith("(ally)"):
            continue
        cls = classes.get(m["ship"])
        for part in m["types"].split(", "):
            p = _PART.match(part.strip())
            w = _weapon(p["weapon"]) if p else None
            if w and cls:
                out[f"{cls} {'HE' if w == 'HE' else w}"][m["ship"]] += amount(p["dmg"])
    return out


def _pattern(hit: Hit) -> str | None:
    return f"{hit.cls} {hit.weapon}" if hit.cls else None


@dataclass
class Pattern:
    ship: str  # ours (or our class, in the night report)
    key: str  # "DD HE", as meta's by_type writes it; or "gunboat destroyer HE" by type
    damage: float = 0.0
    battles: set = field(default_factory=set)
    deaths: int = 0
    hits: list = field(default_factory=list)
    by_shooter: Counter = field(default_factory=Counter)
    kind: str | None = None  # the enemy type, when the pattern is by type

    @property
    def weapon(self) -> str:
        w = self.key.split()[-1]
        return "HE" if w == "SAP" else w

    @property
    def cls(self) -> str:
        if self.kind:
            from .roles import LABEL_CLASS

            return LABEL_CLASS.get(self.kind, self.kind)
        return self.key.split()[0]

    @property
    def label(self) -> str:
        """'DD HE' or 'gunboat destroyer HE'; just 'HE' when the shooters' class isn't known."""
        return self.weapon if self.cls == "?" else self.key

    def score(self) -> float:
        """Damage, a sinking counting extra, and a pattern that came back battle after battle more than a one-off."""
        return (self.damage + DEATH_WEIGHT * self.deaths) * min(2.0, 1 + 0.2 * (len(self.battles) - 1))


def patterns(ship: str, records: list[dict], classes: dict[str, str], labels: list[str] | None = None) -> list[Pattern]:
    """What hurt this ship, by class and weapon, across the records: most costly first."""
    found: dict[str, Pattern] = {}
    for i, r in enumerate(records):
        label = labels[i] if labels else ""
        meta = r.get("meta") or {}
        classes = {**classes, **(meta.get("classes") or {})}
        hits = big_hits(r, classes, label)
        who = shooters(r, classes)
        for key, dmg in (meta.get("by_type") or {}).items():
            if key.split()[-1] not in WEAPONS:
                continue  # fire and flooding follow from HE and torpedoes: drilled through those
            key = key.replace("SAP", "HE") if key.endswith("SAP") else key
            p = found.setdefault(key, Pattern(ship, key))
            p.damage += dmg
            p.battles.add(i)
            p.by_shooter.update(who.get(key) or {})
            if meta.get("sunk") and (meta.get("sunk_how") or "").replace("SAP", "HE") == key:
                p.deaths += 1
        for h in hits:
            key = _pattern(h)
            if key is None:  # class unknown: the pattern with this weapon that did the most here
                options = [x for x in (meta.get("by_type") or {}) if x.split()[-1].replace("SAP", "HE") == h.weapon]
                key = max(options, key=lambda x: meta["by_type"][x], default=None)
                key = key.replace("SAP", "HE") if key else None
            if key in found:
                found[key].hits.append(h)
                if not found[key].by_shooter.get(h.ship):
                    found[key].by_shooter[h.ship] += h.damage
    return sorted(found.values(), key=lambda p: -p.score())


def type_patterns(group: str, records: list[dict], classes: dict[str, str], types: dict[str, str],
                  labels: list[str] | None = None) -> list[Pattern]:
    """What hurt us, by enemy type and weapon ("gunboat destroyer HE"), from each battle's damage table;
    a shooter with no known type falls back to its class ("DD HE"). Most costly first."""
    found: dict[str, Pattern] = {}

    def kind(ship: str, cls: dict[str, str]) -> tuple[str | None, str | None]:
        t = types.get(ship)
        return (t, t) if t else (cls.get(ship), None)

    for i, r in enumerate(records):
        label = labels[i] if labels else ""
        meta = r.get("meta") or {}
        cls = {**classes, **(meta.get("classes") or {})}
        for line in ((r.get("facts") or {}).get("damage_taken") or {}).get("by_ship") or []:
            m = _BY_SHIP.match(line)
            if not m or m["ship"].endswith("(ally)"):
                continue
            name, t = kind(m["ship"], cls)
            if not name:
                continue
            for part in m["types"].split(", "):
                pm = _PART.match(part.strip())
                w = _weapon(pm["weapon"]) if pm else None
                if not w:
                    continue
                key = f"{name} {w}"
                p = found.setdefault(key, Pattern(group, key, kind=t))
                p.damage += amount(pm["dmg"])
                p.battles.add(i)
                p.by_shooter[m["ship"]] += amount(pm["dmg"])
        if meta.get("sunk") and meta.get("sunk_by") and meta.get("sunk_how"):
            name, _t = kind(meta["sunk_by"], cls)
            w = _weapon(meta["sunk_how"])
            if name and w and f"{name} {w}" in found:
                found[f"{name} {w}"].deaths += 1
        for h in big_hits(r, cls, label):
            name, _t = kind(h.ship, cls)
            if name and f"{name} {h.weapon}" in found:
                found[f"{name} {h.weapon}"].hits.append(h)
    return sorted(found.values(), key=lambda p: -p.score())


def focus(p: Pattern, most: int = 2) -> tuple[list[str], list[Hit]]:
    """Who to name (the ships that dealt most of it) and the big hits they landed (all of the pattern's, if none)."""
    names = [n for n, _d in p.by_shooter.most_common(most)]
    if not names:
        names = list(dict.fromkeys(h.ship for h in sorted(p.hits, key=lambda h: -h.damage)))[:most]
    theirs = [h for h in p.hits if h.ship in names]
    return names, theirs or p.hits


def _mid_km(hits: list[Hit]) -> float | None:
    """The range most of the damage landed at: the damage-weighted median."""
    ranged = sorted((h for h in hits if h.km is not None), key=lambda h: h.km)
    total = sum(h.damage for h in ranged)
    run = 0.0
    for h in ranged:
        run += h.damage
        if run >= total / 2:
            return h.km
    return None


def _kms(hits: list[Hit], most: int = 3) -> str:
    kms = sorted(h.km for h in sorted(hits, key=lambda h: -h.damage)[:most] if h.km is not None)
    words = [f"{x:.1f}" for x in kms]
    return "" if not words else words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" and {words[-1]}"


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def _km_up(km: float, add: float) -> int:
    return int(math.ceil(km + add))


def action(p: Pattern, by_type: bool = False) -> str | None:
    """The change to make, with a range (and a time where the hits say when): None if there's nothing to say.
    ``by_type`` speaks of the enemy type ("gunboat destroyers"), not the ships that dealt it."""
    names, hits = focus(p)
    if not names:
        return None
    who = _join(names)
    one = len(names) == 1
    if by_type and p.kind:
        who, one = p.kind + "s", False
    it, is_, they = ("it", "is", "it") if one else ("them", "are", "they")
    s_ = "s" if one else ""
    kms = sorted(h.km for h in hits if h.km is not None)
    far, mid, at = (kms[-1] if kms else None), _mid_km(hits), _kms(hits)
    clocks = sorted(h.clock for h in hits if h.clock is not None)
    when = f"From {_clock(clocks[0] // 60 * 60)} on, w" if clocks and clocks[0] >= 60 else "W"
    aspects = Counter(h.aspect for h in hits if h.aspect)
    aspect = aspects.most_common(1)[0][0] if aspects else None
    charging = [h for h in hits if h.aspect == "bow-in" and (h.speed or 0) >= 80]

    if p.weapon == "torpedoes":
        # Where a torpedo hits is closer than where it was launched: never under a typical torpedo range.
        reach = max(TORPEDO_KM.get(p.cls, 8), _km_up(far, 2) if far is not None else 0)
        return (f"{when}hen {who} {is_} within {reach} km and you can't see {it}, turn or change speed every 20 s, "
                f"and never hold a straight course toward where {'it was' if one else 'they were'} last seen")
    if p.weapon == "secondaries":
        if far is None:
            return f"Keep {who} out past 11 km: the secondaries reached you"
        return f"Keep {who} out past {_km_up(far, 1.5)} km: the secondaries hit you at {at} km"
    if p.weapon == "AP":
        if mid is None:
            return None
        if aspect == "broadside":
            return (f"Inside {_km_up(mid, 3)} km of {who}, stay within 30° of bow or stern and show broadside "
                    f"only right after {they} fire{s_}; the big AP hits came at {at} km")
        return (f"Angling didn't stop the AP from {who} at {at} km: keep {it} past {_km_up(mid, 4)} km, or an "
                f"island between you, until {they} turn{s_} away")
    if p.weapon == "HE":
        if p.cls == "DD":
            line = (f"{when}hen {who} {is_} spotted" + (f" inside {_km_up(mid, 2)} km" if mid is not None else "")
                    + f", make {it} your first target or turn away and open the range")
            if charging:
                h = max(charging, key=lambda h: h.damage)
                line += f"; you sailed at {it} bow-in at {h.speed}% speed and took {k(h.damage)}"
            return line
        if mid is None:
            return None
        return (f"HE from {who} ignores your angle, so range is the lever: the big hits came at {at} km. Fight "
                f"{it} from past {_km_up(mid, 3)} km, and inside that turn away after 2 salvos or break line of sight")
    return None


def target(p: Pattern, nights: int, goals: list[dict] | None = None, when: str = "Next session",
           period: str = "tonight") -> str:
    """What to aim for next session: the matching growth goal, else half of tonight's per-battle damage."""
    for g in goals or []:
        key = g.get("key")
        if (key == "torpedoes" and p.weapon == "torpedoes") or (key == "broadside" and p.weapon == "AP"):
            return f"Goal: {g['text']}"
    per = p.damage / max(1, nights)
    goal = max(500, int(per / 2 / 500) * 500)
    if nights == 1:
        return f"{when}: under {k(goal)} of {p.label} (this time {k(per)})"
    return f"{when}: under {k(goal)} of {p.label} per battle ({period} {k(per)} per battle)"


def evidence(p: Pattern, nights: int) -> str:
    worst = max(focus(p)[1], key=lambda h: h.damage, default=None)
    line = f"{k(p.damage)} of {p.label}"
    if p.kind:  # by type: the ships behind it, as examples
        line += f" ({', '.join(n for n, _d in p.by_shooter.most_common(3))})"
    line += f" in {len(p.battles)} of {nights} battles" if nights > 1 else ""
    if p.deaths:
        line += f", {p.deaths} sinking{'s' if p.deaths != 1 else ''}"
    return line + (f"; worst: {worst.text()}" if worst else "")


def build(by_ship: dict[str, list[dict]], classes: dict[str, str], labels: dict[str, list[str]] | None = None,
          goals: dict[str, list[dict]] | None = None, most: int = 3, per_ship: int = 2,
          when: str = "Next session", period: str = "tonight", types: dict[str, str] | None = None,
          generic: bool = False) -> list[dict]:
    """The night's drills, most valuable first: {ship, threat, action, evidence, target, score}.
    ``types`` keys them by enemy type; ``generic`` words the change for the type, not the ships."""
    candidates = []
    for ship, rs in by_ship.items():
        taken = sum((r.get("meta") or {}).get("taken") or 0 for r in rs)
        found = (type_patterns(ship, rs, classes, types, (labels or {}).get(ship)) if types
                 else patterns(ship, rs, classes, (labels or {}).get(ship)))
        for p in found:
            if p.damage < MIN_DAMAGE and not p.deaths:
                continue
            if taken and p.damage / taken < MIN_SHARE and not p.deaths:
                continue
            what = action(p, generic)
            if not what:
                continue
            candidates.append({"ship": ship, "threat": p.label, "action": what, "evidence": evidence(p, len(rs)),
                               "target": target(p, len(rs), (goals or {}).get(ship), when, period), "score": p.score(),
                               "battles": len(rs)})
    candidates.sort(key=lambda d: (-d["score"], -d["battles"]))
    out: list[dict] = []
    for d in candidates:
        if len(out) >= most:
            break
        if sum(1 for x in out if x["ship"] == d["ship"]) >= per_ship:
            continue
        out.append(d)
    return out


def line(d: dict, when: str = "Tonight") -> str:
    """One drill as a line of the report."""
    return f"{d['ship']}, {d['threat']}: {d['action']}. {when}: {d['evidence']}. {d['target']}."


def for_battle(record: dict, classes: dict[str, str], goals: list[dict] | None = None) -> dict | None:
    """The one drill a single battle shows (the after-action report's 'next time')."""
    ship = record.get("ship") or "?"
    ds = build({ship: [record]}, classes, {ship: [""]}, {ship: goals or []}, most=1, when="Next battle")
    return ds[0] if ds else None
