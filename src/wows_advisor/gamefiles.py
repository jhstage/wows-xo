"""Read-only access to the game's packed resources (bin/<build>/idx + res_packages).

Each ``.idx`` file lists the paths packed into one ``.pkg`` volume. Records point at raw
DEFLATE streams. This is the format the official unpacker reads; only what the map layer
needs is implemented here: list paths, read one file, decode a minimap's alpha channel.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PackedFile:
    volume: Path
    offset: int
    compressed: bool
    size: int
    unpacked_size: int


def game_dir_from_replays(replays_dir: Path) -> Path:
    return replays_dir.parent


def latest_build(game_dir: Path) -> Path:
    """The newest bin/<build> folder that has an idx directory."""
    builds = [p for p in (game_dir / "bin").iterdir() if p.is_dir() and p.name.isdigit() and (p / "idx").is_dir()]
    if not builds:
        raise FileNotFoundError(f"No game build with an idx folder under {game_dir / 'bin'}")
    return max(builds, key=lambda p: int(p.name))


def read_index(idx_path: Path, packages_dir: Path) -> dict[str, PackedFile]:
    b = idx_path.read_bytes()
    magic, _, _, _, n_nodes, n_files, n_volumes = struct.unpack_from("<4sIIIIII", b, 0)
    if magic != b"ISFP":
        raise ValueError(f"{idx_path.name}: not a resource index")
    p_nodes, p_files, p_volumes = (p + 0x10 for p in struct.unpack_from("<QQQ", b, 0x20))

    def name_at(entry: int, length: int, pointer: int) -> str:
        return b[entry + pointer: entry + pointer + length].rstrip(b"\0").decode("utf-8", "replace")

    nodes: dict[int, tuple[str, int]] = {}
    for i in range(n_nodes):
        o = p_nodes + i * 32
        length, pointer, node_id, parent = struct.unpack_from("<QQQQ", b, o)
        nodes[node_id] = (name_at(o, length, pointer), parent)

    volumes: dict[int, str] = {}
    for i in range(n_volumes):
        o = p_volumes + i * 24
        length, pointer, volume_id = struct.unpack_from("<QQQ", b, o)
        volumes[volume_id] = name_at(o, length, pointer)

    def path(node_id: int) -> str:
        parts = []
        while node_id in nodes:
            name, node_id = nodes[node_id]
            parts.append(name)
        return "/".join(reversed(parts))

    files: dict[str, PackedFile] = {}
    for i in range(n_files):
        o = p_files + i * 48
        resource, volume, offset, compression, size, _crc, unpacked, _ = struct.unpack_from("<QQQQIIII", b, o)
        if volume in volumes:
            files[path(resource)] = PackedFile(packages_dir / volumes[volume], offset, bool(compression), size, unpacked)
    return files


def read_packed(entry: PackedFile) -> bytes:
    with entry.volume.open("rb") as f:
        f.seek(entry.offset)
        data = f.read(entry.size)
    if entry.compressed and entry.size != entry.unpacked_size:
        data = zlib.decompress(data, -15)
    return data


def find_space_files(game_dir: Path, names: tuple[str, ...] = ("minimap.png",)) -> dict[str, dict[str, PackedFile]]:
    """{space name: {file name: entry}} for every map package in the newest build."""
    build = latest_build(game_dir)
    out: dict[str, dict[str, PackedFile]] = {}
    for idx in sorted((build / "idx").glob("spaces_*.idx")):
        for path, entry in read_index(idx, game_dir / "res_packages").items():
            parts = path.split("/")
            if len(parts) == 3 and parts[0] == "spaces" and parts[2] in names:
                out.setdefault(parts[1], {})[parts[2]] = entry
    return out


def png_alpha(data: bytes) -> tuple[int, int, bytearray]:
    """Width, height and the alpha channel of an 8-bit RGBA, non-interlaced PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat = 8, bytearray()
    width = height = 0
    while pos < len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        body = data[pos + 8: pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if (depth, color, interlace) != (8, 6, 0):
                raise ValueError(f"unsupported PNG: depth {depth}, color type {color}, interlace {interlace}")
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        pos += 12 + length
    raw = zlib.decompress(bytes(idat))
    bpp, stride = 4, width * 4
    prev = bytearray(stride)
    alpha = bytearray(width * height)
    for y in range(height):
        start = y * (stride + 1)
        ftype = raw[start]
        line = bytearray(raw[start + 1: start + 1 + stride])
        if ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b_, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
                p = a + b_ - c
                pa, pb, pc = abs(p - a), abs(p - b_), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b_ if pb <= pc else c)) & 0xFF
        alpha[y * width:(y + 1) * width] = line[3::4]
        prev = line
    return width, height, alpha


CHUNK_KM = 3.0  # a terrain chunk: 100 world units of 30 m
BORDER_CHUNKS = 2  # the space extends this many chunks past the playable area on each side


def playable_km(settings: bytes | str) -> int | None:
    """The playable width of a map, in km, from its space.settings.

    ``<bounds>`` counts terrain chunks, including a border the ships can't reach: two chunks
    on each side. Checked against the wiki on 37 of 40 PvP maps, and on the operation maps
    by fitting ship tracks from replays to the minimap's land mask.
    """
    import re

    text = settings.decode("utf-8", "replace") if isinstance(settings, bytes) else settings
    found = {}
    for key in ("minX", "maxX"):
        m = re.search(rf'{key}\s*=\s*"\s*(-?\d+)' + "|" + rf"<{key}>\s*(-?\d+)", text)
        if not m:
            return None
        found[key] = int(m.group(1) or m.group(2))
    chunks = found["maxX"] - found["minX"] + 1 - 2 * BORDER_CHUNKS
    return round(chunks * CHUNK_KM) if chunks > 0 else None
