"""Battle layout from a replay's packet stream: cap circles and where your team spawned.

A ``.wowsreplay`` is: JSON header blocks, then a Blowfish-encrypted, zlib-compressed packet
stream (each 8-byte block is XORed with the previous decrypted block). The client also writes
``temp.wowsreplay`` while a battle runs: that one is the bare packet stream, with no header and
no encryption, growing as the battle goes.

Only what the start of a battle shows every player is read: the caps (InteractiveZone
entities), your own position, and your team's ships at the spawn moment. Enemy ships appear
in the stream only once spotted; they are never read here.

World units are 30 m. x grows east, z grows north; (0, 0) is the map center.
"""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from .blowfish import Blowfish

KEY = bytes([0x29, 0xB7, 0xC9, 0x09, 0x38, 0x3F, 0x84, 0x88, 0xFA, 0x98, 0xEC, 0x4E, 0x13, 0x19, 0x79, 0xFB])
METRES_PER_UNIT = 30.0
SPAWN_WINDOW_S = 1.0  # ships created within this many seconds of the start are the spawn lineup

# Packet types (BigWorld replay stream).
CELL_PLAYER_CREATE = 0x01
ENTITY_CREATE = 0x05

# Entity type ids: 1-based order of <ClientServerEntities> in scripts/entities.xml.
VEHICLE = 2
INTERACTIVE_ZONE = 14


@dataclass
class Cap:
    entity_id: int
    x: float
    z: float
    radius: float  # world units
    index: int | None = None  # 0 = A, 1 = B, ...
    team: int | None = None  # starting owner: 0, 1, or None for neutral

    @property
    def letter(self) -> str | None:
        return chr(ord("A") + self.index) if self.index is not None and 0 <= self.index < 26 else None


@dataclass
class Layout:
    caps: list[Cap] = field(default_factory=list)
    me: tuple[float, float] | None = None  # our ship at spawn
    team_spawn: list[tuple[float, float]] = field(default_factory=list)  # our team at spawn
    complete: bool = False  # the stream got past the spawn moment

    @property
    def spawn_center(self) -> tuple[float, float] | None:
        pts = self.team_spawn or ([self.me] if self.me else [])
        if not pts:
            return None
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _payload_offset(data: bytes) -> int:
    magic, blocks = struct.unpack_from("<II", data, 0)
    if magic != 0x11343212:
        raise ValueError("not a World of Warships replay")
    pos = 8
    for _ in range(blocks):
        (length,) = struct.unpack_from("<I", data, pos)
        pos += 4 + length
    return pos


def decrypt(data: bytes, max_bytes: int | None = None) -> bytes:
    """The decompressed packet stream (as much as the file holds, for a battle in progress)."""
    payload = data[_payload_offset(data):]
    if max_bytes is not None:
        payload = payload[:max_bytes]
    bf = Blowfish(KEY)
    out = bytearray()
    prev = 0
    end = len(payload) - len(payload) % 8
    for i in range(8, end, 8):  # the first block is skipped
        block = struct.unpack("<q", bf.decrypt_block(payload[i:i + 8]))[0]
        if prev:
            block ^= prev
        prev = block
        out += struct.pack("<q", block)
    d = zlib.decompressobj()
    try:
        return d.decompress(bytes(out))
    except zlib.error:
        return b""


def packets(stream: bytes):
    """(type, time, body) for every complete packet."""
    o = 0
    while o + 12 <= len(stream):
        size, kind, t = struct.unpack_from("<IIf", stream, o)
        if o + 12 + size > len(stream):
            return
        yield kind, t, stream[o + 12:o + 12 + size]
        o += 12 + size


def _parse_cap_state(state: bytes, cap: Cap) -> None:
    """Fill radius, starting team and index from an InteractiveZone's property blob.

    The blob is a count, then (property index, value) pairs; the sizes below were read off
    game 15.11 replays. Index 0 is teamId (UINT8, 255 = none), 4 a 3-byte visual state, 5 the
    radius (FLOAT32), 8 a GUID string, 10 componentsState, in which the control point's index
    on the map follows the zone's 8-byte id. If the layout changes, parsing stops early and
    the caps fall back to creation order.
    """
    try:
        count, pos = state[0], 1
        for _ in range(count):
            prop = state[pos]
            pos += 1
            if prop == 0:
                cap.team = None if state[pos] == 0xFF else state[pos]
                pos += 1
            elif prop in (1, 2, 3, 9, 11):
                pos += 1
            elif prop == 4:  # visual state: three bytes
                pos += 3
            elif prop in (5, 6):
                value = struct.unpack_from("<f", state, pos)[0]
                if prop == 5 and value > 0:
                    cap.radius = value
                pos += 4
            elif prop == 7:
                pos += 8
            elif prop == 8:
                pos += 1 + state[pos]
            elif prop == 10:
                # present flag, 8-byte id, then (present 1, 0, index, ...) for the control point
                body = state[pos:]
                if body[:1] == b"\x01" and len(body) >= 13 and body[9] == 1:
                    cap.index = body[11]
                break
            else:
                break
    except (IndexError, struct.error):
        pass


def read_layout(stream: bytes) -> Layout:
    layout = Layout()
    for kind, t, body in packets(stream):
        if t > SPAWN_WINDOW_S and kind != ENTITY_CREATE:
            layout.complete = True
            if layout.me and layout.caps:
                break
            continue
        if kind == CELL_PLAYER_CREATE and len(body) >= 24 and layout.me is None:
            x, _y, z = struct.unpack_from("<3f", body, 12)
            layout.me = (x, z)
        elif kind == ENTITY_CREATE and len(body) >= 42:
            entity_id, etype = struct.unpack_from("<iH", body, 0)
            x, _y, z = struct.unpack_from("<3f", body, 14)
            if etype == INTERACTIVE_ZONE:
                (blob_len,) = struct.unpack_from("<I", body, 38)
                cap = Cap(entity_id, x, z, radius=0.0)
                _parse_cap_state(body[42:42 + blob_len], cap)
                if all(c.entity_id != entity_id for c in layout.caps):
                    layout.caps.append(cap)
            elif etype == VEHICLE and t <= SPAWN_WINDOW_S:
                layout.team_spawn.append((x, z))
    # Labels: trust parsed indices only if they are a clean 0..n-1 set; else order by creation.
    idx = sorted(c.index for c in layout.caps if c.index is not None)
    if idx != list(range(len(layout.caps))):
        for i, c in enumerate(layout.caps):
            c.index = i
    layout.caps.sort(key=lambda c: c.index)
    return layout


REPLAY_MAGIC = 0x11343212
HEADER_ALLOWANCE = 1 << 20  # arena JSON blocks before the payload are well under this


def read_stream(path: Path, max_bytes: int | None = None) -> bytes:
    """The packet stream of a finished replay, or of ``temp.wowsreplay`` during a battle."""
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + HEADER_ALLOWANCE if max_bytes else -1)
    if len(data) >= 4 and struct.unpack_from("<I", data, 0)[0] == REPLAY_MAGIC:
        return decrypt(data, max_bytes)
    return data[:max_bytes] if max_bytes else data  # live file: already plain packets


def stream_time(path: Path) -> float | None:
    """Seconds since the stream began, from its packets' timestamps (headers only).

    The highest time, not the last packet's: a finished stream ends with a marker stamped 0.
    """
    times = [t for _kind, t, _body in packets(read_stream(path))]
    return max(times) if times else None


def layout_from_file(path: Path, max_bytes: int | None = 200_000) -> Layout:
    """The spawn-moment layout; the first ~200 KB of stream always covers it."""
    return read_layout(read_stream(path, max_bytes))


# ---------------------------------------------------------------- sides

# Maps are built so the two teams' halves mirror each other. Each candidate is a symmetry of
# the square map; the one that maps the caps onto themselves (and one team's home caps onto
# the other's) also carries one spawn onto the other.
TRANSFORMS = {
    "point": lambda x, z: (-x, -z),
    "mirror_x": lambda x, z: (-x, z),
    "mirror_z": lambda x, z: (x, -z),
    "diagonal": lambda x, z: (z, x),
    "antidiagonal": lambda x, z: (-z, -x),
}
CAP_TOLERANCE = 50.0  # world units (1.5 km): how far a mirrored cap may land from a real one


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def swaps(caps: list[Cap]) -> list[str]:
    """Names of the symmetries that map the cap set onto itself, swapping the teams' caps."""
    out = []
    for name, fn in TRANSFORMS.items():
        ok = True
        for c in caps:
            mx, mz = fn(c.x, c.z)
            want = None if c.team is None else 1 - c.team
            if not any(_dist((mx, mz), (o.x, o.z)) <= CAP_TOLERANCE and o.team == want for o in caps):
                ok = False
                break
        if ok:
            out.append(name)
    return out


def enemy_spawn(caps: list[Cap], ours: tuple[float, float],
                seen: list[tuple[float, float]] = ()) -> tuple[float, float] | None:
    """Where the enemy team starts, mirrored from ours.

    Of the symmetries the caps allow, the team swap is the one that carries our spawn far away;
    when spawns from earlier battles on the far side are known, the closest match to them wins.
    """
    names = swaps(caps) or list(TRANSFORMS)
    images = [(TRANSFORMS[n](*ours)) for n in names]
    far = max(_dist(ours, p) for p in images)
    if far < 100:  # no symmetry moves us far: no sensible guess
        return None
    images = [p for p in images if _dist(ours, p) >= 0.8 * far]
    others = [s for s in seen if _dist(s, ours) > 0.5 * far]
    if others:
        return min(images, key=lambda p: min(_dist(p, s) for s in others))
    return max(images, key=lambda p: _dist(ours, p))


def our_team(caps: list[Cap], ours: tuple[float, float]) -> int | None:
    """Team id we play for: the owner of the team-held cap nearest our spawn (None if all neutral)."""
    owned = [c for c in caps if c.team in (0, 1)]
    if not owned:
        return None
    return min(owned, key=lambda c: _dist((c.x, c.z), ours)).team
