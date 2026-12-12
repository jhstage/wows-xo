"""Watch the replays folder: once per battle when tempArenaInfo.json appears, and once per
finished replay when the client writes it at the end of a battle."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .arena import ARENA_FILENAME, ArenaReadError, Roster, load_roster

SETTLE_SECONDS = 0.75  # the client writes the file in pieces; wait for writes to stop
REPLAY_SETTLE_SECONDS = 8.0  # a finished replay is written over a few seconds at battle end
REPLAY_FRESH_SECONDS = 600  # only replays written in the last 10 minutes count as just finished
LIVE_REPLAY = "temp.wowsreplay"
READ_ATTEMPTS = 5


class ArenaHandler(FileSystemEventHandler):
    def __init__(self, on_battle: Callable[[Roster], None], on_error: Callable[[str], None] = print):
        self.on_battle = on_battle
        self.on_error = on_error
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._last_key: tuple | None = None

    def _is_arena(self, event: FileSystemEvent) -> bool:
        path = getattr(event, "dest_path", "") or event.src_path
        return not event.is_directory and Path(path).name == ARENA_FILENAME

    def on_created(self, event: FileSystemEvent) -> None:
        if self._is_arena(event):
            self._schedule(Path(event.src_path))

    on_modified = on_created

    def on_moved(self, event: FileSystemEvent) -> None:
        if self._is_arena(event):
            self._schedule(Path(event.dest_path))

    def _schedule(self, path: Path) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(SETTLE_SECONDS, self.process, args=(path,))
            self._timer.daemon = True
            self._timer.start()

    def process(self, path: Path) -> None:
        roster = None
        for attempt in range(READ_ATTEMPTS):
            try:
                roster = load_roster(path)
                break
            except ArenaReadError as exc:
                if not path.exists():
                    return  # battle ended and the client removed the file
                if attempt == READ_ATTEMPTS - 1:
                    self.on_error(f"Could not read {path.name}: {exc}")
                    return
                time.sleep(0.5)
        if roster is None or roster.key == self._last_key:
            return
        self._last_key = roster.key
        try:
            self.on_battle(roster)
        except Exception as exc:  # keep watching even if one report fails
            self.on_error(f"Error building advice: {exc!r}")


class ReplayHandler(FileSystemEventHandler):
    """Calls ``on_replay(path)`` once a finished ``.wowsreplay`` stops changing."""

    def __init__(self, on_replay: Callable[[Path], None]):
        self.on_replay = on_replay
        self._timers: dict[Path, threading.Timer] = {}
        self._lock = threading.Lock()

    def _path(self, event: FileSystemEvent) -> Path | None:
        path = Path(getattr(event, "dest_path", "") or event.src_path)
        if event.is_directory or path.suffix.lower() != ".wowsreplay" or path.name == LIVE_REPLAY:
            return None
        try:  # an old replay that was only read or touched (a scan, a learn run) is not a battle that just ended
            if time.time() - path.stat().st_mtime > REPLAY_FRESH_SECONDS:
                return None
        except OSError:
            return None
        return path

    def on_created(self, event: FileSystemEvent) -> None:
        path = self._path(event)
        if path is None:
            return
        with self._lock:
            if path in self._timers:
                self._timers[path].cancel()
            timer = threading.Timer(REPLAY_SETTLE_SECONDS, self._fire, args=(path,))
            timer.daemon = True
            self._timers[path] = timer
            timer.start()

    on_modified = on_created
    on_moved = on_created

    def _fire(self, path: Path) -> None:
        with self._lock:
            self._timers.pop(path, None)
        if path.exists():
            self.on_replay(path)


def start(replays_dir: Path, on_battle: Callable[[Roster], None], on_error: Callable[[str], None] = print,
          on_replay: Callable[[Path], None] | None = None) -> Observer:
    """Start watching in the background and return the running observer (call .stop() to end)."""
    handler = ArenaHandler(on_battle, on_error)

    current = replays_dir / ARENA_FILENAME
    if current.exists():  # a battle is already loaded
        handler.process(current)

    observer = Observer()
    observer.daemon = True
    observer.schedule(handler, str(replays_dir), recursive=False)
    if on_replay:
        observer.schedule(ReplayHandler(on_replay), str(replays_dir), recursive=False)
    observer.start()
    return observer


def watch(replays_dir: Path, on_battle: Callable[[Roster], None], on_error: Callable[[str], None] = print) -> None:
    """Block and call ``on_battle`` for each battle that loads. Ctrl+C to stop."""
    observer = start(replays_dir, on_battle, on_error)
    try:
        while observer.is_alive():
            observer.join(1)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        observer.join()
