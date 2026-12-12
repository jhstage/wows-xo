"""Matchup model: what one enemy ship means for *our* ship, from both knowledge entries.

Every fact compares a number on their side with one on ours (spotting range, gun range,
overmatch, HE penetration, torpedoes, radar). The facts also set the threat score, so the
score says why, not just "destroyers are bad for battleships".

Distances use a typical build, not the port's base value: permanent camouflage (-3%),
Concealment Expert (-10%) and the concealment upgrade (-10%, tier VIII and up). The UI says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .knowledge import ShipKnowledge

CAMO = 0.97
CONCEALMENT_EXPERT = 0.90
CONCEALMENT_MODULE = 0.90  # sixth upgrade slot, tier VIII+
OVERMATCH = 14.3
TORP_METRES_PER_KT = 2.6  # in-game metres per second per knot of torpedo speed

BUILD_NOTE = "~ means a typical build: camo, Concealment Expert and, at tier VIII+, the concealment upgrade"


def built_concealment(base_km: float | None, tier: int | None) -> float | None:
    if not base_km:
        return None
    factor = CAMO * CONCEALMENT_EXPERT * (CONCEALMENT_MODULE if (tier or 0) >= 8 else 1.0)
    return round(base_km * factor, 1)


@dataclass
class Side:
    """One ship's numbers, pulled from its knowledge entry."""

    name: str
    cls: str | None
    tier: int | None
    kb: ShipKnowledge | None

    def _sec(self, name: str) -> dict:
        return self.kb.section(name) if self.kb else {}

    @property
    def base_conceal(self) -> float | None:
        return self._sec("concealment").get("surface_km")

    @property
    def conceal(self) -> float | None:
        return built_concealment(self.base_conceal, self.tier)

    @property
    def gun_range(self) -> float | None:
        return self._sec("firepower").get("range_km")

    @property
    def caliber(self) -> float | None:
        return self._sec("firepower").get("main_caliber_mm")

    @property
    def shells(self) -> list[str]:
        return self._sec("firepower").get("shells") or []

    @property
    def he_pen(self) -> float | None:
        return self._sec("firepower").get("he_pen_mm")

    @property
    def sap_pen(self) -> float | None:
        return self._sec("firepower").get("sap_pen_mm")

    @property
    def reload(self) -> float | None:
        return self._sec("firepower").get("reload_s")

    @property
    def bow(self) -> float | None:
        return self._sec("armor").get("bow_mm")

    @property
    def torps(self) -> dict:
        t = self._sec("torpedoes")
        return t if t.get("range_km") else {}

    def consumable(self, name: str) -> dict | None:
        return self.kb.consumable(name) if self.kb else None


@dataclass
class Fact:
    text: str
    kind: str  # "danger", "advantage" or "info"
    weight: float = 0.0
    short: str = ""  # a few words for one row of the threat list; the text is for the detail view
    cat: str = ""  # what it is about: spotting, range, ap_bow, ap_citadel, he, torps, radar, hydro, ...

    def as_dict(self) -> dict:
        return {"text": self.text, "short": self.short or self.text, "kind": self.kind, "cat": self.cat}


@dataclass
class Matchup:
    facts: list[Fact] = field(default_factory=list)
    threat: int | None = None
    scored: bool = False  # False: threat came from the knowledge entry's class rule
    conceal_km: float | None = None  # their built concealment

    def top(self, n: int = 3) -> list[Fact]:
        # Tier gaps are true but generic: any specific fact of the same weight goes first.
        ranked = sorted(self.facts, key=lambda f: (-abs(f.weight), f.short.startswith("T") and " vs your T" in f.short, f.kind != "danger"))
        return [f for f in ranked if f.kind != "info"][:n] or ranked[:n]


def _km(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _facts(them: Side, us: Side) -> list[Fact]:
    """Each fact has a full sentence (detail view) and a short form (one row of the threat list)."""
    facts: list[Fact] = []

    def add(text: str, kind: str, w: float = 0.0, short: str | None = None, cat: str = "") -> None:
        facts.append(Fact(text, kind, w, short or text, cat))

    our_cls = us.cls

    if them.tier and us.tier and abs(them.tier - us.tier) >= 2:
        if them.tier > us.tier:
            add(f"Tier {them.tier} vs your {us.tier}: more health and better guns", "danger", 0.5,
                f"T{them.tier} vs your T{us.tier}", cat="tier")
        else:
            add(f"Tier {them.tier} vs your {us.tier}: less health; you can trade with it", "advantage", -0.5,
                f"T{them.tier} vs your T{us.tier}", cat="tier")

    # Spotting: who sees whom first. Each ship is seen at its own concealment range.
    if them.conceal and us.conceal and them.cls != "CV":  # a carrier's planes do its spotting
        gap = us.conceal - them.conceal
        if gap >= 1.0:
            add(f"Sees you first: you're spotted at ~{_km(us.conceal)} km, it only at ~{_km(them.conceal)} km",
                "danger", 1.0 if gap >= 2.0 else 0.5,
                f"Sees you first ({_km(us.conceal)} vs {_km(them.conceal)} km)", cat="spotting")
        elif gap <= -1.0:
            add(f"You see it first: it's spotted at ~{_km(them.conceal)} km, you at ~{_km(us.conceal)} km",
                "advantage", -0.25, f"You see it first ({_km(them.conceal)} vs {_km(us.conceal)} km)", cat="spotting")

    # Gun range.
    if them.gun_range and us.gun_range:
        diff = them.gun_range - us.gun_range
        if diff >= 1.5:
            w = 1.0 if diff >= 3 else 0.5
            if them.conceal and us.conceal and us.conceal < them.conceal - 1:
                w /= 2  # it can only use the range once someone spots you
            add(f"Outranges you by {_km(diff)} km ({_km(them.gun_range)} vs your {_km(us.gun_range)})",
                "danger", w, f"Outranges you ({_km(them.gun_range)} vs {_km(us.gun_range)} km)", cat="range")
        elif diff <= -1.5:
            # Range barely helps against a destroyer you can't see until it is close.
            add(f"You outrange it by {_km(-diff)} km ({_km(us.gun_range)} vs its {_km(them.gun_range)})",
                "advantage", 0.0 if them.cls == "DD" else -0.5,
                f"You outrange it ({_km(us.gun_range)} vs {_km(them.gun_range)} km)", cat="range")

    # Their AP against our bow; not meaningful for destroyers (everything overmatches them).
    if our_cls in ("BB", "CA") and them.caliber and us.bow and "AP" in them.shells:
        if them.caliber >= OVERMATCH * us.bow:
            add(f"Its {them.caliber:g} mm AP overmatches your {us.bow:g} mm bow: angling won't bounce it",
                "danger", 1.0 if them.cls in ("BB", "CA") else 0.5,
                f"Overmatches your bow ({them.caliber:g} mm)", cat="ap_bow")
        elif them.cls in ("BB", "CA"):
            need = OVERMATCH * us.bow
            add(f"Its {them.caliber:g} mm AP can't overmatch your {us.bow:g} mm bow "
                f"(needs {need:.0f} mm): bow-on bounces it", "advantage", -0.25, "Bow-on bounces its AP", cat="ap_bow")

    # Heavy-cruiser AP against a cruiser's citadel.
    heavy = them.caliber and them.caliber >= 203 and "AP" in them.shells
    if our_cls == "CA" and them.cls == "CA" and heavy and (us.caliber or 0) < 203:
        add(f"Its {them.caliber:g} mm AP can citadel you broadside; your {us.caliber or '?':g} mm guns are lighter",
            "danger", 0.5, f"{them.caliber:g} mm AP citadels your broadside", cat="ap_citadel")

    # Our torpedoes against it, when we can launch before it sees us.
    ot = us.torps
    if ot and them.cls in ("BB", "CA") and us.conceal and ot.get("range_km", 0) > us.conceal:
        add(f"You can torp it unspotted: your torps reach {_km(ot['range_km'])} km, you're seen at ~{_km(us.conceal)} km",
            "advantage", -0.25, f"You torp it unspotted ({_km(ot['range_km'])} km)", cat="our_torps")

    # Our AP against their bow.
    if them.cls in ("BB", "CA") and us.caliber and them.bow and "AP" in us.shells:
        if us.caliber >= OVERMATCH * them.bow:
            add(f"Your {us.caliber:g} mm AP overmatches its {them.bow:g} mm bow: AP works even bow-on",
                "advantage", -0.5, "Your AP overmatches its bow", cat="our_ap")
        else:
            add(f"Your {us.caliber:g} mm AP bounces off its {them.bow:g} mm bow when angled: "
                "wait for broadside or use HE", "info", 0.0, "Your AP bounces its bow: wait for broadside", cat="our_ap")

    # Their HE/SAP against our plating (ends). Destroyers get pen'd by anything.
    pen, shell = (them.sap_pen, "SAP") if them.sap_pen else (them.he_pen, "HE")
    if our_cls in ("BB", "CA") and them.cls != "BB" and pen and us.bow and shell in them.shells:
        if pen >= us.bow:
            fast = them.reload is not None and them.reload <= 8
            add(f"Its {shell} ({pen:g} mm pen) gets through your {us.bow:g} mm ends"
                + (f", every {them.reload:g} s" if fast else ""), "danger", 1.0 if fast else 0.5,
                f"{shell} pens your ends ({pen:g} vs {us.bow:g} mm" + (f", {them.reload:g} s)" if fast else ")"), cat="he")
        elif them.cls in ("DD", "CA"):
            add(f"Its {shell} ({pen:g} mm pen) can't get through your {us.bow:g} mm ends: "
                "only fires and superstructure", "advantage", -0.25 if them.cls == "DD" else -0.5,
                f"{shell} can't pen your ends ({pen:g} vs {us.bow:g} mm)", cat="he")

    # Torpedoes.
    t = them.torps
    if t:
        rng, spd, det, deep = t.get("range_km"), t.get("speed_kt"), t.get("detect_km"), t.get("deep_water")
        if deep and our_cls == "DD":
            add("Deep-water torpedoes: they pass under you", "advantage", -0.25, "Its torps pass under you", cat="torps")
        else:
            parts = [f"{_km(rng)} km"] + ([f"{spd:g} kt"] if spd else [])
            react = det * 1000 / (spd * TORP_METRES_PER_KT) if det and spd else None
            if react is not None:
                parts.append(f"seen {_km(det)} km out, ~{react:.0f} s to react")
            tail = f", {react:.0f} s to react" if react is not None else ""
            if them.conceal and rng > them.conceal:
                text = f"Can torp you unspotted: torps reach {', '.join(parts)}; it's seen at ~{_km(them.conceal)} km"
                short = f"Stealth torps {_km(rng)} km{tail}"
                w = 1.0 if our_cls in ("BB", "CA") else 0.5
            else:
                text = f"Torps: {', '.join(parts)}"
                short = f"Torps {_km(rng)} km{tail}"
                w = 0.25
            if react is not None and react < 6:
                w += 0.5
            add(text, "danger", w, short, cat="torps")

    # Spotting consumables, when we rely on concealment or smoke.
    we_hide = our_cls in ("DD", "SS") or us.consumable("smoke") is not None
    if we_hide:
        radar = them.consumable("radar")
        if radar:
            r = radar.get("range_km")
            if r and us.conceal and r > us.conceal:
                add(f"Radar {_km(r)} km: reaches past your ~{_km(us.conceal)} km concealment and into smoke",
                    "danger", 1.5 if our_cls == "DD" else 1.0, f"Radar {_km(r)} km beats your {_km(us.conceal)} km", cat="radar")
            elif r:
                add(f"Radar {_km(r)} km: shorter than your ~{_km(us.conceal or 0)} km concealment, "
                    "but it lights you in smoke inside that", "danger", 0.5, f"Radar {_km(r)} km: smoke unsafe", cat="radar")
            else:
                add("Radar: lights you up in smoke", "danger", 1.0, "Radar: smoke unsafe", cat="radar")
        if them.consumable("hydro"):
            add("Hydro: finds you in smoke at close range and spots your torps", "danger",
                1.0 if our_cls == "DD" else 0.5, "Hydro: smoke and torps unsafe close in", cat="hydro")

    # A carrier's planes: we have no plane data, so say what we can about air spotting.
    if them.cls == "CV" and us.kb:
        air = us._sec("concealment").get("air_km")
        if air:
            add(f"Planes spot you at {_km(air)} km (base air concealment)", "info", 0.0,
                f"Planes spot you at {_km(air)} km", cat="planes")
    return facts


def _score(facts: list[Fact], them: Side) -> int:
    total = 0.5 + sum(f.weight for f in facts)  # every armed ship can hurt you a little
    if them.cls == "BB":
        total += 0.5  # big guns can citadel or delete a broadside without any edge
    if total < 0.75:
        return 0
    if total < 1.75:
        return 1
    if total < 2.75:
        return 2
    return 3


def assess(them: Side, us: Side) -> Matchup:
    """Facts and a 0-3 threat score for ``them`` against ``us``."""
    m = Matchup(conceal_km=them.conceal)
    if them.kb is None or us.kb is None:
        m.threat = them.kb.threat_to(us.cls) if (them.kb and us.cls) else None
        return m
    m.facts = _facts(them, us)
    # Carriers and submarines: our data can't describe planes or sub weapons, so keep the class rule.
    if them.cls in ("CV", "SS") or not (them.gun_range or them.torps):
        m.threat = them.kb.threat_to(us.cls) if us.cls else None
    else:
        m.threat = _score(m.facts, them)
        m.scored = True
    return m
