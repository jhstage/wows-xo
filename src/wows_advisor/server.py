"""Local battle feed: a small HTTP server on 127.0.0.1 that pushes each battle to the page.

Routes:
  /            the feed page (web/index.html, with web/feed.css and web/feed.js)
  /api/battles battles seen this session, newest first (JSON)
  /events      Server-Sent Events: one "battle" event per battle, plus "status", "say" for each
               spoken callout (the page shows it as a caption) and "report" for a new session report

Only listens on localhost. Nothing leaves the machine.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .advice import build_report, report_to_dict
from .arena import ARENA_FILENAME, ArenaReadError, Roster, load_roster
from .knowledge import load_knowledge
from .layouts import learn, mode_key
from .maps import MAP_IMAGE_DIR, caps_in, load_maps
from . import aar, debrief, growth, operations, roles
from .gamefiles import game_dir_from_replays
from . import scores
from .llm import Client, XOUnavailable, brief
from .replay import Layout, layout_from_file, stream_time
from .registry import ShipRegistry

WEB_DIR = Path(__file__).parent / "web"
HISTORY_LIMIT = 25
KEEPALIVE_SECONDS = 15
LIVE_REPLAY = "temp.wowsreplay"  # the client writes the battle's packet stream here as it plays
LAYOUT_POLL_SECONDS = 2.0
LAYOUT_GIVE_UP_SECONDS = 300  # loading screen plus countdown, with room to spare
FRESH_SECONDS = 120  # a live stream older than the battle's arena file by more than this is a leftover


def clock_log(text: str) -> None:
    """Whether each battle got its clock, in data/voice.log beside the callouts that depend on it."""
    from .voice import log

    log(text)
    print(text, flush=True)
CAPS_GRACE_SECONDS = 60  # a domination battle with no caps read yet: keep looking this long


def _newest_first(b: dict) -> tuple:
    """Sort key: a live battle first, then by start time ("dd.mm.yyyy hh:mm:ss"), newest first."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+) (\d+):(\d+):(\d+)", b.get("started") or "")
    stamp = "".join(m.group(i) for i in (3, 2, 1, 4, 5, 6)) if m else ""
    return (b.get("source") != "live", -int(stamp) if stamp else 0)


class Feed:
    """Battles seen this session, and the browser connections waiting for new ones."""

    def __init__(self, replays_dir: Path, xo: Client | None = None):
        self.replays_dir = replays_dir
        self.battles: list[dict] = []  # newest first
        self.clients: list[queue.Queue] = []
        self.lock = threading.Lock()
        self.last_error: str | None = None
        self.xo = xo  # None: the XO briefing is switched off
        self.voice = False  # spoken callouts on (set by the ui command when it starts voice.Voice)
        self._tracking = 0  # bumps with each live battle, so an older tracker stops
        self._xo_ticket: dict[str, int] = {}
        self.coach = None  # coach.Coach: after-action and session reports (set by the ui command)
        self.report: dict | None = None  # the latest session report, shown between battles
        try:
            self.game_dir: Path | None = game_dir_from_replays(replays_dir)
        except Exception:
            self.game_dir = None

    # ------------------------------------------------------------ battles

    def add_roster(self, roster: Roster, source: str, layout: Layout | None = None, advise: bool = False) -> dict:
        """Build (or rebuild) a battle's card and push it. ``advise`` asks the XO for a briefing."""
        # Reload registry and knowledge base each battle, so edits to the YAML show up without a restart.
        kb = load_knowledge()
        registry = ShipRegistry.load()
        report = build_report(roster, registry, kb, load_maps(), layout, self.game_dir)
        battle = report_to_dict(report, source)
        battle["kb_errors"] = kb.errors
        battle["lessons"] = debrief.relevant(battle["us"]["name"], battle["enemies"], battle["started"])
        battle["growth"] = growth.for_battle(battle["us"]["name"], [e["name"] for e in battle["enemies"]],
                                             battle["started"],
                                             classes={i.name: i.class_short for i in registry.ships.values()},
                                             types=roles.labels_by_name(registry, kb, roles.table(self.game_dir)),
                                             enemy_types=battle.get("enemy_types"))
        with self.lock:
            old = next((b for b in self.battles if b["key"] == battle["key"]), None)
            if old:  # a rebuild of the same battle keeps its clock, its debrief and, until replaced, its briefing
                battle["clock_t0"] = old.get("clock_t0")
                battle["xo"] = old.get("xo")
                battle["debrief"] = old.get("debrief")
        if advise and self.xo:
            prev = battle.get("xo") or {}
            battle["xo"] = {**prev, "state": "thinking"}
        self._publish(battle)
        if advise and self.xo:
            self._advise(battle)
        return battle

    def _publish(self, battle: dict) -> None:
        with self.lock:
            self.battles = [b for b in self.battles if b["key"] != battle["key"]]
            self.battles.insert(0, battle)
            self.battles.sort(key=_newest_first)  # a late debrief of an old battle keeps its place
            del self.battles[HISTORY_LIMIT:]
            clients = list(self.clients)
        for q in clients:
            q.put(("battle", battle))

    def _update(self, key: str, **changes) -> None:
        """Change fields of a battle already shown, in place, and push it again."""
        with self.lock:
            battle = next((b for b in self.battles if b["key"] == key), None)
            if battle is None:
                return
            battle.update(changes)
            clients = list(self.clients)
        for q in clients:
            q.put(("battle", battle))

    def _advise(self, battle: dict) -> None:
        key = battle["key"]
        with self.lock:
            ticket = self._xo_ticket.get(key, 0) + 1
            self._xo_ticket[key] = ticket
        snapshot = json.loads(json.dumps(battle))  # the model reads a copy; the card may be rebuilt meanwhile

        def run():
            try:
                xo = {"state": "ready", **brief(snapshot, self.xo)}
            except XOUnavailable as exc:
                xo = {"state": "off", "reason": str(exc)}
            except Exception as exc:  # never let the XO take the feed down
                xo = {"state": "off", "reason": f"XO error: {exc!r}"}
            if self._xo_ticket.get(key) == ticket:
                self._update(key, xo=xo)

        threading.Thread(target=run, daemon=True).start()

    def error(self, message: str) -> None:
        self.last_error = message
        self.push_status()

    def push_status(self) -> None:
        self._push("status", self.status())

    def _push(self, kind: str, data) -> None:
        with self.lock:
            clients = list(self.clients)
        for q in clients:
            q.put((kind, data))

    def status(self) -> dict:
        return {
            "watching": str(self.replays_dir),
            "battles": len(self.battles),
            "error": self.last_error,
            "xo": bool(self.xo),
            "voice": self.voice,
            "in_battle": self.in_battle(),
            "game": self.coach.game if self.coach else None,
            "coaching": self.coach.pending() if self.coach else 0,
        }

    def set_aar(self, key: str, report: dict) -> None:
        """An after-action report (or its progress) for a battle on the page."""
        self._update(key, aar=report)

    def set_report(self, report: dict | None) -> None:
        """A new session report: kept, and shown between battles."""
        self.report = report
        self._push("report", report)

    def newest(self) -> dict | None:
        with self.lock:
            return self.battles[0] if self.battles else None

    def in_battle(self) -> bool:
        return (self.replays_dir / ARENA_FILENAME).exists()

    def said(self, text: str) -> None:
        """A callout was spoken: show it on the page too."""
        with self.lock:
            clients = list(self.clients)
        for q in clients:
            q.put(("say", {"text": text, "at": int(time.time() * 1000)}))

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.lock:
            self.clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def seed_from_replays(self, count: int) -> None:
        """Show the most recent finished battles, so the page isn't empty before the next match.

        The newest gets an XO briefing too, unless a battle is loaded (then the GPU is the game's)."""
        replays = [p for p in sorted(self.replays_dir.glob("*.wowsreplay"), key=lambda p: (p.stat().st_mtime, p.name))
                   if p.name != LIVE_REPLAY]
        chosen = replays[-count:] if count > 0 else []
        in_battle = (self.replays_dir / ARENA_FILENAME).exists()
        for n, path in enumerate(chosen):
            try:
                roster = load_roster(path)
            except ArenaReadError:
                continue
            try:
                layout = layout_from_file(path) if mode_key(roster.scenario) else None
            except (OSError, ValueError):
                layout = None
            self.add_roster(roster, "replay", layout, advise=n == len(chosen) - 1 and not in_battle)
            if not in_battle:  # the first debrief reads the game's shell table: leave the CPU to the game
                self.debrief_replay(path, roster, new_aar=n == len(chosen) - 1)

    # ------------------------------------------------------------ a live battle

    def on_battle(self, roster: Roster) -> dict:
        """tempArenaInfo.json appeared: show the battle, brief it, then watch for its start."""
        self.push_status()  # in a battle now: the page swaps the session report for the threats
        battle = self.add_roster(roster, "live", advise=True)
        self.track_start(roster)
        return battle

    def track_start(self, roster: Roster) -> None:
        """Once the battle loads, read its clock (and, in PvP, caps and our spawn) from the live replay."""
        with self.lock:
            self._tracking += 1
            ticket = self._tracking
        threading.Thread(target=self._track, args=(roster, ticket), daemon=True).start()

    def _track(self, roster: Roster, ticket: int) -> None:
        arena = self.replays_dir / ARENA_FILENAME
        live = self.replays_dir / LIVE_REPLAY
        key = "|".join(roster.key)
        sided = bool(mode_key(roster.scenario))  # operations: clock only
        began = time.monotonic()
        clocked, why = False, "the live replay never appeared"
        while time.monotonic() - began < LAYOUT_GIVE_UP_SECONDS and ticket == self._tracking:
            time.sleep(LAYOUT_POLL_SECONDS)
            try:
                if not arena.exists():
                    if not clocked:
                        clock_log(f"no clock for {roster.map_name}: the battle ended first ({why})")
                    return  # the battle is over
                if not clocked:
                    # The game empties the live replay after a battle and reuses the file, so neither
                    # its creation nor its modified time (often stale while the game holds it open)
                    # marks this battle. Each packet carries the stream's clock: the newest one says
                    # how long ago the stream began. Only packet headers are read for this.
                    now = time.time()
                    elapsed = stream_time(live)
                    if elapsed is None:
                        why = "the live replay was still empty"
                        continue
                    if elapsed > now - arena.stat().st_mtime + FRESH_SECONDS:
                        why = "the live replay held an older battle"
                        continue
                    t0 = now - elapsed
                    self._update(key, clock_t0=int(t0 * 1000))
                    clocked = True
                    clock_log(f"clock started for {roster.map_name}: stream began "
                              f"{time.strftime('%H:%M:%S', time.localtime(t0))}")
                if not sided:
                    return
                layout = layout_from_file(live)
            except (OSError, ValueError):
                continue
            if not layout.complete or layout.spawn_center is None:
                continue
            if caps_in(roster.scenario) and not layout.caps and time.monotonic() - began < CAPS_GRACE_SECONDS:
                continue
            if ticket != self._tracking:
                return
            try:
                self.add_roster(roster, "live", layout, advise=True)
                learn(roster.map_name, roster.scenario, layout)
            except Exception as exc:  # keep the feed alive
                self.error(f"Could not read the battle start: {exc!r}")
            return
        if not clocked and ticket == self._tracking:
            clock_log(f"no clock for {roster.map_name}: {why}")

    # ------------------------------------------------------------ after a battle

    def learn_replay(self, path: Path) -> None:
        """A battle finished and its replay was written: learn its layout or operation, and debrief it."""
        self.push_status()
        try:
            roster = load_roster(path)
        except Exception as exc:  # a half-written or unusual replay: skip it
            print(f"Could not read {path.name}: {exc!r}", flush=True)
            return
        self._update("|".join(roster.key), source="replay")  # the battle is over: stop its clock
        try:
            if mode_key(roster.scenario):
                learn(roster.map_name, roster.scenario, layout_from_file(path))
            elif operations.is_scripted(roster):
                operations.learn(operations.run_from_file(path), ShipRegistry.load(), self.game_dir,
                                 key=path.name)
        except Exception as exc:  # an unusual stream: learn nothing, still debrief
            print(f"Could not learn from {path.name}: {exc!r}", flush=True)
        self.debrief_replay(path, roster)

    def debrief_replay(self, path: Path, roster: Roster, new_aar: bool = True) -> dict | None:
        """What damaged us in a finished battle: shown on its card, and kept as lessons for the ship.
        Then its after-action report: one already written is shown; otherwise (``new_aar``) the
        coach writes one when the GPU allows.

        Our own ship's damage, read after the battle is over (fair play: never during one)."""
        try:
            an = debrief.analyse_file(path, ShipRegistry.load(), self.game_dir, load_maps())
            card = an.card
            debrief.remember(card)
        except Exception as exc:  # an unusual replay: no debrief, nothing else affected
            print(f"Could not debrief {path.name}: {exc!r}", flush=True)
            return None
        key = "|".join(roster.key)
        with self.lock:
            shown = any(b["key"] == key for b in self.battles)
        if not shown:
            self.add_roster(roster, "replay")
        self._update(key, debrief=card)
        saved = aar.load(path.name)
        if saved and ("short" not in saved or "hitmap" not in saved):  # written before these: add them
            saved = self._add_short(path, an, key, saved)
        if saved:
            self._update(key, aar={**{k: v for k, v in saved.items() if k not in ("facts", "meta")},
                                   "score": scores.for_replay(path.name)})
            if self.coach and saved.get("upgrade"):
                self.coach.resume(key, saved)
        elif self.coach and new_aar:
            with self.lock:
                battle = next((b for b in self.battles if b["key"] == key), None)
                snapshot = json.loads(json.dumps(battle)) if battle else None  # with the XO's briefing
            threading.Thread(target=self.coach.after_battle, args=(key, an, snapshot), daemon=True).start()
        return card


    def _add_short(self, path: Path, an, key: str, saved: dict) -> dict:
        """An AAR saved before the short report or the hit map: add them, and drop the costs and lesson a
        clean battle was forced to have. Written back, so this happens once."""
        try:
            with self.lock:
                battle = next((b for b in self.battles if b["key"] == key), None)
            record = aar.build_facts(an, battle, ShipRegistry.load(), self.game_dir)
        except Exception as exc:
            print(f"Could not add the short report to {path.name}: {exc!r}", flush=True)
            return saved
        if "short" in saved:  # only the hit map is new
            saved = {**saved, "hitmap": record.get("hitmap")}
            aar.save(path.name, saved)
            return saved
        saved = {**saved, "short": record["short"], "hitmap": record.get("hitmap"),
                 "length": "long" if saved.get("model") else "short"}
        if record["short"]["clean"]:
            saved["cost"] = []
            if aar._clean_battle(record, record["facts"]):  # no goal missed either
                saved["lesson"] = ""
        aar.save(path.name, saved)
        return saved


# The page's files, read on each request (edits show on reload).
PAGE_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/feed.css": ("feed.css", "text/css; charset=utf-8"),
    "/feed.js": ("feed.js", "text/javascript; charset=utf-8"),
}
LOCAL_NAMES = ("127.0.0.1", "localhost", "[::1]")
# The page loads nothing from anywhere else: no other site's scripts, frames or connections.
SECURITY_HEADERS = {
    # Scripts only from the page's own feed.js: an injected inline script would not run. Styles keep inline
    # permission for the few style="" attributes the page builds.
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def local_request(host: str | None, origin: str | None, port: int) -> bool:
    """Only this PC's own page may read the feed. A web page elsewhere can point a name it controls at
    127.0.0.1 (DNS rebinding) and read the feed from the browser; its requests carry that name in Host,
    so anything but 127.0.0.1, localhost or [::1] on this port is refused. A cross-site Origin is too."""
    allowed = {f"{name}:{port}" for name in LOCAL_NAMES}
    if (host or "").strip().lower() not in allowed:
        return False
    return origin is None or origin.strip().lower() in {f"http://{h}" for h in allowed}


def make_handler(feed: Feed):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not local_request(self.headers.get("Host"), self.headers.get("Origin"), self.server.server_address[1]):
                self._send(HTTPStatus.FORBIDDEN, b"Forbidden: the feed answers only this PC's own page.", "text/plain")
                return
            path = self.path.split("?", 1)[0]
            if (page := PAGE_FILES.get(path)):
                self._send(HTTPStatus.OK, (WEB_DIR / page[0]).read_bytes(), page[1])
            elif path == "/api/battles":
                body = json.dumps({"status": feed.status(), "battles": feed.battles, "report": feed.report},
                                  ensure_ascii=False)
                self._send(HTTPStatus.OK, body.encode("utf-8"), "application/json; charset=utf-8")
            elif path == "/events":
                self._stream()
            elif (m := re.fullmatch(r"/maps/([A-Za-z0-9_]+)\.png", path)) and (MAP_IMAGE_DIR / f"{m.group(1)}.png").is_file():
                self._send(HTTPStatus.OK, (MAP_IMAGE_DIR / f"{m.group(1)}.png").read_bytes(), "image/png")
            else:
                self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")

        def _stream(self):
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = feed.subscribe()
            try:
                self._event("status", feed.status())
                while True:
                    try:
                        kind, data = q.get(timeout=KEEPALIVE_SECONDS)
                        self._event(kind, data)
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                feed.unsubscribe(q)

        def _event(self, kind: str, data) -> None:
            payload = json.dumps(data, ensure_ascii=False)
            self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode("utf-8"))
            self.wfile.flush()

    return Handler


def serve(feed: Feed, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(feed))
    server.daemon_threads = True
    return server
