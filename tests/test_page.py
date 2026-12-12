"""The feed page: its script parses, and nothing in it needs an inline script (the server's policy
refuses them)."""
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from wows_advisor.server import Feed, serve

WEB = Path(__file__).resolve().parents[1] / "src" / "wows_advisor" / "web"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js to parse the script")
def test_the_page_script_parses():
    result = subprocess.run(["node", "--check", str(WEB / "feed.js")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_the_page_has_no_inline_script():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<script\b[^>]*>", page):
        assert "src=" in tag, f"inline script: {tag}"
    script = (WEB / "feed.js").read_text(encoding="utf-8")
    for text in (page, script):  # handlers in markup, or in markup the script builds
        assert not re.search(r"""\son[a-z]+\s*=\s*["']""", text), "inline event handler"
        assert "javascript:" not in text
    assert not re.search(r"\beval\(|new Function\(", script)


def test_the_page_files_are_served_with_their_types(tmp_path):
    server = serve(Feed(tmp_path), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/", timeout=5)
        policy = page.headers["Content-Security-Policy"]
        assert re.search(r"script-src 'self';", policy)  # no 'unsafe-inline' for scripts
        html = page.read().decode("utf-8")
        for path, kind in (("/feed.js", "text/javascript"), ("/feed.css", "text/css")):
            assert path in html
            resp = urllib.request.urlopen(base + path, timeout=5)
            assert resp.headers["Content-Type"].startswith(kind) and resp.read()
    finally:
        server.shutdown()
        server.server_close()
