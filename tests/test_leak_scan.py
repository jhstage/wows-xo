import importlib.util
import io
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "leak_scan.py"
spec = importlib.util.spec_from_file_location("leak_scan", SCRIPT)
leak_scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leak_scan)


def git(repo, *args, data=None):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, input=data, check=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@users.noreply.github.com")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / ".git" / "info").mkdir(exist_ok=True)
    (tmp_path / ".git" / "info" / "private-words").write_text("# mine\nCaptainSecret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def stage(repo, path, text):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    git(repo, "add", "-f", path)


def run(argv, capsys):
    code = leak_scan.main(argv)
    return code, capsys.readouterr().err


def test_app_code_passes(repo, capsys):
    stage(repo, "src/app.py", 'print("hello")  # see docs at C:\\Users\\<you>\\wows\n')
    stage(repo, "knowledge/lessons/README.md", "Lessons go here.\n")
    stage(repo, "data/ships.json", "{}\n")
    assert run(["--staged"], capsys) == (0, "")


@pytest.mark.parametrize("path, text, why", [
    ("config.toml", "realm = 'na'\n", "config.toml"),
    ("data/aar/x.json", "{}\n", "data/"),
    ("knowledge/lessons/Shenyang.yaml", "x: 1\n", "lessons"),
    ("knowledge/operations/OP.yaml", "x: 1\n", "learned"),
    # The samples are split so this file doesn't trip the scan itself.
    ("notes.md", "my log is in C:\\Users\\" + "Owner\\Documents\n", "Windows user folder"),
    ("notes.md", "mail me at someone" + "@gmail.com\n", "email address"),
    ("config.example.toml", 'wg_app_id = "' + "0123456789abcdef" * 2 + '"\n', "application ID"),
    ("notes.md", "battle key 08.12|captainsecret|PXSC999\n", "private-words"),
])
def test_personal_things_are_refused_without_printing_them(repo, capsys, path, text, why):
    stage(repo, path, text)
    code, err = run(["--staged"], capsys)
    assert code == 1 and why in err
    assert "captainsecret" not in err.lower() and "gmail" not in err and "0123456789abcdef" not in err


def test_push_checks_new_commits_messages_and_identity(repo, capsys, monkeypatch):
    stage(repo, "a.py", "x = 1\n")
    git(repo, "commit", "-q", "-m", "first")
    stage(repo, "b.py", "y = 2\n")
    git(repo, "commit", "-q", "-m", "played as CaptainSecret tonight")
    head = git(repo, "rev-parse", "HEAD").strip()
    first = git(repo, "rev-parse", "HEAD~1").strip()
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"refs/heads/main {head} refs/heads/main {first}\n"))
    code, err = run(["--push"], capsys)
    assert code == 1 and "message" in err and "private-words" in err

    git(repo, "config", "user.email", "me" + "@realmail.net")
    git(repo, "commit", "-q", "--amend", "-m", "clean message", "--reset-author")
    head = git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"refs/heads/main {head} refs/heads/main {first}\n"))
    assert run(["--push"], capsys)[0] == 0  # identity is only checked where the repo asks for it
    git(repo, "config", "leakscan.identity", "true")
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"refs/heads/main {head} refs/heads/main {first}\n"))
    code, err = run(["--push"], capsys)
    assert code == 1 and "no-reply" in err and "realmail" not in err


def test_installed_hook_blocks_a_real_commit(repo):
    leak_scan.install(repo)
    stage(repo, "data/voice.log", "said things\n")
    result = subprocess.run(["git", "commit", "-q", "-m", "oops"], cwd=repo, capture_output=True, text=True)
    assert result.returncode != 0 and "data/voice.log" in result.stderr
    assert not subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=repo,
                              capture_output=True).stdout.strip()
