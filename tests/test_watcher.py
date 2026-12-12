import shutil
import threading
from pathlib import Path

from wows_advisor.watcher import ArenaHandler

FIXTURES = Path(__file__).parent / "fixtures"


def test_handler_fires_once_per_battle(tmp_path):
    seen = []
    handler = ArenaHandler(seen.append, on_error=lambda msg: seen.append(msg))
    target = tmp_path / "tempArenaInfo.json"
    shutil.copy(FIXTURES / "arena_coop.json", target)

    handler.process(target)
    handler.process(target)  # the client often writes the same file several times
    assert len(seen) == 1 and seen[0].match_group == "cooperative"

    shutil.copy(FIXTURES / "arena_random.json", target)
    handler.process(target)
    assert len(seen) == 2 and seen[1].game_type == "RandomBattle"


def test_live_watch_picks_up_new_file(tmp_path):
    from watchdog.observers import Observer

    got = threading.Event()
    handler = ArenaHandler(lambda roster: got.set())
    observer = Observer()
    observer.schedule(handler, str(tmp_path))
    observer.start()
    try:
        shutil.copy(FIXTURES / "arena_random.json", tmp_path / "tempArenaInfo.json")
        assert got.wait(10), "watcher did not fire"
    finally:
        observer.stop()
        observer.join()


def test_old_replay_touched_is_not_a_finished_battle(tmp_path):
    import os
    import time

    from watchdog.events import FileModifiedEvent

    from wows_advisor.watcher import ReplayHandler

    old = tmp_path / "20261207_212715_PJSC209-Takahashi_16_OC_bees_to_honey.wowsreplay"
    new = tmp_path / "20261207_222836_PJSC209-Takahashi_r01_military_navigation.wowsreplay"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    hour_ago = time.time() - 3600
    os.utime(old, (hour_ago, hour_ago))
    handler = ReplayHandler(lambda p: None)
    assert handler._path(FileModifiedEvent(str(old))) is None
    assert handler._path(FileModifiedEvent(str(new))) == new
