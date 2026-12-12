"""Ship registry: numeric shipId -> identity (index, name, tier, class, nation).

The arena roster only names our own ship, so every other ship is resolved here. The
registry is a JSON file synced from the Wargaming Public API encyclopedia
(``wows-advisor sync-ships``), kept in the repo so the advisor works offline after one sync.

Raw combat stats (concealment, torpedo range, reload ...) also come from the API; that
layer is added to this sync when the matchup model needs it. The curated tactical layer
lives in ``knowledge/ships/*.yaml`` (see ``knowledge.py``).
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA_DIR

REGISTRY_PATH = DATA_DIR / "ships.json"

API_HOSTS = {
    "na": "api.worldofwarships.com",
    "eu": "api.worldofwarships.eu",
    "asia": "api.worldofwarships.asia",
}

CLASS_SHORT = {
    "Destroyer": "DD",
    "Cruiser": "CA",
    "Battleship": "BB",
    "AirCarrier": "CV",
    "Submarine": "SS",
}


INDEX_CLASS = {"D": "DD", "C": "CA", "B": "BB", "A": "CV", "S": "SS"}


def class_from_index(index: str) -> str | None:
    """Ship codes read P<nation>S<class><number>, e.g. PVSB018 = battleship."""
    if len(index) >= 4 and index[0] == "P" and index[2] == "S":
        return INDEX_CLASS.get(index[3])
    return None


@dataclass(frozen=True)
class ShipInfo:
    ship_id: int
    index: str  # e.g. "PVSB018", the game's internal ship code
    name: str
    tier: int
    ship_class: str  # API "type": Destroyer | Cruiser | Battleship | AirCarrier | Submarine
    nation: str
    is_premium: bool = False

    @property
    def class_short(self) -> str:
        return CLASS_SHORT.get(self.ship_class, self.ship_class[:2].upper())


class ShipRegistry:
    def __init__(self, ships: dict[int, ShipInfo], synced_at: str | None = None):
        self.ships = ships
        self.synced_at = synced_at
        self._by_index = {s.index: s for s in ships.values()}

    def __len__(self) -> int:
        return len(self.ships)

    def get(self, ship_id: int) -> ShipInfo | None:
        return self.ships.get(ship_id)

    def by_index(self, index: str) -> ShipInfo | None:
        return self._by_index.get(index)

    @classmethod
    def load(cls, path: Path = REGISTRY_PATH) -> ShipRegistry:
        if not path.is_file():
            return cls({})
        raw = json.loads(path.read_text(encoding="utf-8"))
        ships = {int(k): ShipInfo(**v) for k, v in raw.get("ships", {}).items()}
        return cls(ships, raw.get("synced_at"))

    def save(self, path: Path = REGISTRY_PATH, source: str = "") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "synced_at": self.synced_at,
            "source": source,
            "ships": {str(k): asdict(v) for k, v in sorted(self.ships.items())},
        }
        path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


# API errors worth retrying: upstream hiccups and the per-second request cap.
TRANSIENT_ERRORS = {"SOURCE_NOT_AVAILABLE", "REQUEST_LIMIT_EXCEEDED"}


def _get_with_retry(url: str, timeout: float, attempts: int = 4) -> dict:
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                body = json.load(resp)
        except OSError as exc:  # network errors, HTTP 5xx
            if attempt == attempts - 1:
                raise RuntimeError(f"Wargaming API unreachable: {exc}") from exc
        else:
            if body.get("status") == "ok":
                return body
            error = body.get("error") or {}
            if error.get("message") not in TRANSIENT_ERRORS or attempt == attempts - 1:
                raise RuntimeError(f"Wargaming API error: {error}")
        time.sleep(1.5 * (attempt + 1))
    raise AssertionError("unreachable")


def fetch_from_wg_api(app_id: str, realm: str = "na", timeout: float = 30) -> ShipRegistry:
    host = API_HOSTS.get(realm)
    if not host:
        raise ValueError(f"unknown realm {realm!r}; use one of {', '.join(API_HOSTS)}")

    fields = "ship_id,ship_id_str,name,tier,type,nation,is_premium,is_special"
    ships: dict[int, ShipInfo] = {}
    page, page_total = 1, 1
    while page <= page_total:
        query = urllib.parse.urlencode(
            {"application_id": app_id, "fields": fields, "page_no": page, "language": "en"}
        )
        body = _get_with_retry(f"https://{host}/wows/encyclopedia/ships/?{query}", timeout)
        page_total = body.get("meta", {}).get("page_total", 1)
        for item in body["data"].values():
            if not item:
                continue
            ships[int(item["ship_id"])] = ShipInfo(
                ship_id=int(item["ship_id"]),
                index=item["ship_id_str"],
                name=item["name"],
                tier=int(item["tier"]),
                ship_class=item["type"],
                nation=item["nation"],
                is_premium=bool(item.get("is_premium") or item.get("is_special")),
            )
        page += 1

    return ShipRegistry(ships, datetime.now(timezone.utc).isoformat(timespec="seconds"))
