"""The public build's allowed list (the build script lives only in the private repo; skipped elsewhere)."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_public.py"
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="the build script isn't in this copy")


def _build():
    spec = importlib.util.spec_from_file_location("build_public", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _allowed(mod, rel: str) -> bool:
    return any(p.search(rel) for p in mod.ALLOWED)


def test_every_tracked_file_is_allowed_or_left_out():
    mod = _build()
    tracked = subprocess.run(["git", "ls-files"], cwd=SCRIPT.parents[1], capture_output=True, text=True,
                             check=True).stdout.splitlines()
    assert tracked
    assert [r for r in tracked if not _allowed(mod, r) and not any(p.search(r) for p in mod.LEAVE_OUT)] == []


@pytest.mark.parametrize("rel", [
    "config.toml", "data/wg_ships.json", "data/maps/x.png", "data/aar/x.json", "samples/x.wowsreplay",
    "knowledge/lessons/me.md", "knowledge/layouts/x.yaml", "knowledge/operations/x.yaml", ".env", "key.pem",
    "notes.txt", "src/wows_advisor/web/extra.js", "docs/private/plan.md", "tests/fixtures/x.wowsreplay",
])
def test_private_or_unknown_files_are_not_allowed(rel):
    assert not _allowed(_build(), rel)
