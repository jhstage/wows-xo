"""Tactical knowledge base: one hand-maintained YAML file per ship in knowledge/ships/.

This is the curated layer the API does not have: armor quirks, what a ship's gimmick does,
how to play against it, and a per-class threat rating. Entries join the roster by the
ship's game index (e.g. ``PVSB018``). Field reference: knowledge/_template.yaml and
docs/knowledge-base-schema.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import KNOWLEDGE_DIR

CLASSES = {"DD", "CA", "BB", "CV", "SS"}
CITADEL = {"none", "low", "normal", "high", "turtleback", "submerged"}
SHELLS = {"HE", "AP", "SAP"}
SOURCES = {"port", "wiki", "api", "game", "experience"}
CONSUMABLES = {
    "radar", "hydro", "smoke", "heal", "super_heal", "dfaa", "fighter", "spotter",
    "engine_boost", "reload_booster", "sonar", "other",
}

NUM = (int, float)

# section -> {field: expected type(s)}
SECTIONS: dict[str, dict[str, Any]] = {
    "verified": {"patch": str, "date": object, "source": str},
    "armor": {
        "citadel": str, "bow_mm": NUM, "midship_mm": NUM, "deck_mm": NUM,
        "bow_tank": bool, "notes": str,
    },
    "firepower": {
        "main_caliber_mm": NUM, "shells": list, "he_pen_mm": NUM, "sap_pen_mm": NUM,
        "reload_s": NUM, "range_km": NUM, "effective_range_km": NUM, "notes": str,
    },
    "torpedoes": {"range_km": NUM, "speed_kt": NUM, "detect_km": NUM, "deep_water": bool, "notes": str},
    "concealment": {"surface_km": NUM, "air_km": NUM},
    "threat": {c: int for c in CLASSES},
}
TOP_LEVEL = {"ship": str, "name": str, "class": str, "consumables": list, "gimmick": str,
             "playstyle": str, "counters": list, "weaknesses": list} | {s: dict for s in SECTIONS}
CONSUMABLE_FIELDS = {"name": str, "range_km": NUM, "duration_s": NUM, "notes": str}


@dataclass
class ShipKnowledge:
    ship: str
    name: str
    data: dict[str, Any]
    path: Path

    def section(self, name: str) -> dict[str, Any]:
        return self.data.get(name) or {}

    def consumable(self, name: str) -> dict[str, Any] | None:
        return next((c for c in self.data.get("consumables") or [] if c.get("name") == name), None)

    def threat_to(self, ship_class_short: str) -> int | None:
        return self.section("threat").get(ship_class_short)


@dataclass
class KnowledgeBase:
    entries: dict[str, ShipKnowledge] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def get(self, index: str) -> ShipKnowledge | None:
        return self.entries.get(index)


def _check_type(value: Any, expected: Any, where: str, errors: list[str]) -> None:
    if value is None or expected is object:
        return
    if expected is NUM and isinstance(value, bool):
        errors.append(f"{where}: expected a number, got {value!r}")
    elif not isinstance(value, expected):
        name = "number" if expected is NUM else getattr(expected, "__name__", str(expected))
        errors.append(f"{where}: expected {name}, got {value!r}")


def validate(data: Any, where: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return [f"{where}: top level must be a mapping"]

    for key in ("ship", "name"):
        if not data.get(key):
            errors.append(f"{where}: `{key}` is required")
    for key, value in data.items():
        if key not in TOP_LEVEL:
            errors.append(f"{where}: unknown field `{key}`")
            continue
        _check_type(value, TOP_LEVEL[key], f"{where}: {key}", errors)

    for section, fields in SECTIONS.items():
        block = data.get(section)
        if not isinstance(block, dict):
            continue
        for key, value in block.items():
            if key not in fields:
                errors.append(f"{where}: unknown field `{section}.{key}`")
            else:
                _check_type(value, fields[key], f"{where}: {section}.{key}", errors)

    def check_enum(value: Any, allowed: set[str], label: str) -> None:
        if value is not None and value not in allowed:
            errors.append(f"{where}: {label} {value!r} not one of {sorted(allowed)}")

    check_enum(data.get("class"), CLASSES, "class")
    check_enum((data.get("armor") or {}).get("citadel"), CITADEL, "armor.citadel")
    check_enum((data.get("verified") or {}).get("source"), SOURCES, "verified.source")
    for shell in (data.get("firepower") or {}).get("shells") or []:
        check_enum(shell, SHELLS, "firepower.shells")
    for cls, rating in (data.get("threat") or {}).items():
        if isinstance(rating, int) and not 0 <= rating <= 3:
            errors.append(f"{where}: threat.{cls} must be 0-3, got {rating}")

    for i, item in enumerate(data.get("consumables") or []):
        label = f"{where}: consumables[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        check_enum(item.get("name"), CONSUMABLES, f"consumables[{i}].name")
        for key, value in item.items():
            if key not in CONSUMABLE_FIELDS:
                errors.append(f"{label}: unknown field `{key}`")
            else:
                _check_type(value, CONSUMABLE_FIELDS[key], f"{label}.{key}", errors)
    return errors


def load_knowledge(directory: Path = KNOWLEDGE_DIR) -> KnowledgeBase:
    kb = KnowledgeBase()
    if not directory.is_dir():
        return kb
    for path in sorted(directory.glob("*.y*ml")):
        where = path.name
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            kb.errors.append(f"{where}: YAML error: {exc}")
            continue
        errors = validate(data, where)
        if errors:
            kb.errors.extend(errors)
            continue
        if data["ship"] in kb.entries:
            kb.errors.append(f"{where}: duplicate entry for {data['ship']} "
                             f"(also in {kb.entries[data['ship']].path.name})")
            continue
        kb.entries[data["ship"]] = ShipKnowledge(data["ship"], data["name"], data, path)
    return kb


def stub_for(index: str, name: str, ship_class_short: str | None) -> str:
    """A minimal entry to fill in, for ships seen in battle but not yet in the knowledge base."""
    cls = f"class: {ship_class_short}\n" if ship_class_short in CLASSES else ""
    return (
        f"ship: {index}\nname: {yaml.safe_dump(name, allow_unicode=True).splitlines()[0]}\n{cls}\n"
        "# Fill in from knowledge/_template.yaml; leave out anything unverified.\n"
        "gimmick: \"\"\nthreat: {}\ncounters: []\n"
    )
