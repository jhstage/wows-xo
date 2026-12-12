"""Refuse a commit or a push that would carry the player's own data or personal details.

    python scripts/leak_scan.py --install     # put it in this clone's pre-commit and pre-push hooks
    python scripts/leak_scan.py --staged      # what the pre-commit hook runs
    python scripts/leak_scan.py --tree        # check every tracked file now

What it refuses:
- files that are the player's, not the app's: config.toml, data/ (but data/ships.json), samples/, replays,
  tempArenaInfo.json, and knowledge/lessons, layouts and operations (the lessons README is the app's);
- in any file's text or a commit message: a Windows user folder (C:\\Users\\<name>), an email address
  (no-reply ones and example.com aside), a Wargaming application ID in a setting, and every word listed
  in .git/info/private-words: your email, in-game name, app ID and the like, one per line. That file
  lives inside .git, so it is never committed itself.
- with `git config leakscan.identity true` (the public copy sets it), an author or committer email that
  is not a no-reply address.

Only lines a commit adds are checked, so what is already in history doesn't block new work. Nothing it
finds is printed: it names the file, line and rule, never the matched text.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN_PATHS = [
    (re.compile(r"(^|/)config\.toml$"), "local settings (config.toml)"),
    (re.compile(r"^data/(?!ships\.json$)"), "the player's data (data/)"),
    (re.compile(r"^samples/"), "arena samples (samples/)"),
    (re.compile(r"\.wowsreplay$|(^|/)tempArenaInfo\.json$"), "a replay"),
    (re.compile(r"^knowledge/lessons/(?!README\.md$)"), "the player's lessons"),
    (re.compile(r"^knowledge/(layouts|operations)/"), "learned from the player's replays"),
    (re.compile(r"(^|/)\.env$|\.pem$|\.key$"), "a secrets file"),
]
TEXT_RULES = [
    (re.compile(r"[A-Za-z]:(\\\\?|/)Users(\\\\?|/)(?!Public\b|<|\{|\$|%|name\b|you\b)[A-Za-z0-9._ -]+", re.I),
     "a Windows user folder"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@(?!(?:[a-z0-9-]+\.)*(?:example\.(?:com|org)|anthropic\.com|"
                r"users\.noreply\.github\.com|noreply\.github\.com)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"),
     "an email address"),
    (re.compile(r"(wg_app_id|application_id|WOWS_APP_ID)\s*[=:]\s*[\"']?[0-9a-f]{32}", re.I),
     "a Wargaming application ID"),
]
NOREPLY = re.compile(r"(noreply|no-reply)", re.I)
HOOK = """#!/bin/sh
# Installed by scripts/leak_scan.py: keeps the player's data and personal details out of git.
exec "{python}" "{script}" --{mode} "$@"
"""


def git(*args: str, data: str | None = None) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          input=data, check=True).stdout


def root() -> Path:
    return Path(git("rev-parse", "--show-toplevel").strip())


def private_words(repo: Path) -> list[str]:
    path = Path(git("rev-parse", "--git-path", "info/private-words").strip())
    path = path if path.is_absolute() else repo / path
    if not path.is_file():
        return []
    return [w.strip() for w in path.read_text(encoding="utf-8").splitlines()
            if w.strip() and not w.lstrip().startswith("#") and len(w.strip()) >= 3]


class Scan:
    def __init__(self, words: list[str]):
        self.words = [re.compile(re.escape(w), re.I) for w in words]
        self.problems: list[str] = []

    def path(self, path: str) -> None:
        for rule, why in FORBIDDEN_PATHS:
            if rule.search(path):
                self.problems.append(f"{path}: {why}")
                return

    def text(self, where: str, text: str, first_line: int = 1) -> None:
        for n, line in enumerate(text.splitlines(), first_line):
            for rule, why in TEXT_RULES:
                if rule.search(line):
                    self.problems.append(f"{where}:{n}: {why}")
            if any(w.search(line) for w in self.words):
                self.problems.append(f"{where}:{n}: a word from .git/info/private-words")

    def diff(self, patch: str) -> None:
        """The lines a diff adds, with their files and line numbers."""
        name, line = "?", 0
        for row in patch.splitlines():
            if row.startswith("+++ "):
                name = row[6:] if row.startswith("+++ b/") else row[4:]
            elif m := re.match(r"@@ -\S+ \+(\d+)", row):
                line = int(m.group(1))
            elif row.startswith("+") and not row.startswith("+++"):
                self.text(name, row[1:], line)
                line += 1
            elif not row.startswith("-"):
                line += 1

    def identity(self, who: str, email: str) -> None:
        if email and not NOREPLY.search(email):
            self.problems.append(f"{who} email is not a no-reply address (git config user.email)")


def check_identity() -> bool:
    try:
        return git("config", "--bool", "leakscan.identity").strip() == "true"
    except subprocess.CalledProcessError:
        return False


def staged(scan: Scan) -> None:
    for path in git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0"):
        if path:
            scan.path(path)
    scan.diff(git("diff", "--cached", "--no-color", "--unified=0", "--diff-filter=ACMR", "--text"))
    if check_identity():
        email = re.search(r"<([^>]*)>", git("var", "GIT_AUTHOR_IDENT"))
        scan.identity("author", email.group(1) if email else "")


def pushed(scan: Scan, stdin: str) -> None:
    """pre-push: every commit this push sends that the remote doesn't have."""
    zero = "0" * 40
    for row in stdin.splitlines():
        parts = row.split()
        if len(parts) != 4 or parts[1] == zero:
            continue
        local, remote = parts[1], parts[3]
        revs = [local, "--not", "--remotes"] if remote == zero else [f"{remote}..{local}"]
        for sha in git("rev-list", *revs).split():
            for path in git("diff-tree", "--root", "--no-commit-id", "-r", "--name-only", "--diff-filter=ACMR",
                            "-z", sha).split("\0"):
                if path:
                    scan.path(f"{sha[:7]} {path}")
            scan.diff(git("show", "--format=", "--no-color", "--unified=0", "--text", sha))
            scan.text(f"{sha[:7]} message", git("show", "-s", "--format=%B", sha))
            if check_identity():
                author, committer = git("show", "-s", "--format=%ae%n%ce", sha).splitlines()[:2]
                scan.identity(f"{sha[:7]} author", author)
                scan.identity(f"{sha[:7]} committer", committer)


def tree(scan: Scan, repo: Path) -> None:
    for path in git("ls-files", "-z").split("\0"):
        if not path:
            continue
        scan.path(path)
        f = repo / path
        if f.is_file():
            raw = f.read_bytes()
            if b"\0" not in raw[:8000]:
                scan.text(path, raw.decode("utf-8", errors="replace"))


def install(repo: Path) -> None:
    hooks = Path(git("rev-parse", "--git-path", "hooks").strip())
    hooks = hooks if hooks.is_absolute() else repo / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve().as_posix()
    python = Path(sys.executable).resolve().as_posix()
    for name, mode in (("pre-commit", "staged"), ("pre-push", "push")):
        (hooks / name).write_text(HOOK.format(python=python, script=script, mode=mode), encoding="utf-8", newline="\n")
    words = Path(git("rev-parse", "--git-path", "info/private-words").strip())
    words = words if words.is_absolute() else repo / words
    if not words.exists():
        words.parent.mkdir(parents=True, exist_ok=True)
        words.write_text("# One per line: your email, in-game name, app ID, real name... Never committed.\n",
                         encoding="utf-8")
    print(f"Installed the pre-commit and pre-push hooks. Put your own words in {words}.")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--install", action="store_true", help="install the hooks in this clone")
    g.add_argument("--staged", action="store_true", help="check what is staged (pre-commit)")
    g.add_argument("--push", nargs="*", metavar="ARG", help="check what a push sends (pre-push; reads stdin)")
    g.add_argument("--tree", action="store_true", help="check every tracked file")
    args = ap.parse_args(argv)
    repo = root()
    if args.install:
        install(repo)
        return 0
    scan = Scan(private_words(repo))
    if args.staged:
        staged(scan)
    elif args.push is not None:
        pushed(scan, sys.stdin.read())
    else:
        tree(scan, repo)
    if scan.problems:
        print("Leak scan: refused. Nothing personal may go into git:", file=sys.stderr)
        for p in dict.fromkeys(scan.problems):
            print(f"  {p}", file=sys.stderr)
        print("Unstage or edit those, then try again.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
