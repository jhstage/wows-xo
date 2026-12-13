"""Settings: config.toml at the project root, then environment variables, then auto-detection."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.toml"
DATA_DIR = PROJECT_ROOT / "data"
KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge" / "ships"
SAMPLES_DIR = PROJECT_ROOT / "samples"

DEFAULT_STEAM_GAME_DIR = Path(r"C:\Program Files (x86)\Steam\steamapps\common\World of Warships")


@dataclass
class Config:
    replays_dir: Path | None
    wg_app_id: str | None
    realm: str
    llm_enabled: bool = True
    llm_briefing: bool = True  # the pre-battle briefing (during play); false: the model only writes reports
    llm_model: str = "gemma4:e4b"  # anything while the game is running
    llm_report_model: str = "auto"  # after-action and session reports once the game is closed; auto: see coach.py
    llm_url: str = "http://127.0.0.1:11434"
    llm_provider: str = "ollama"  # "ollama", or "openai" for any OpenAI-compatible server (LM Studio, llama.cpp...)
    llm_api_key: str = ""  # only for servers that want one (WOWS_LLM_API_KEY works too)
    llm_allow_remote: bool = False  # send battle facts to a model server on another machine
    # After-action reports: "short" (three measured lines, no model), "long" (the model's full report),
    # or "short-then-long" (short while the game runs, the full report once it's closed).
    coaching: str = "short-then-long"
    voice: bool = False  # spoken callouts (voice.py)
    voice_volume: int = 60  # 0-100
    voice_rate: int = 1  # -10 (slow) to 10 (fast)
    voice_name: str = ""  # part of an installed voice's name, e.g. "Zira"; empty: Windows' default
    voice_device: str = ""  # part of an output device's name, e.g. "Headset"; empty: Windows' default, per line
    voice_phases: tuple[int, ...] = (8,)  # PvP: "about N minutes left" at each of these
    voice_engine: str = "windows"  # "windows" (SAPI) or "neural" (neural.py: Kokoro, needs talk-setup)
    voice_style: str = ""  # the neural voice, e.g. "bm_george" (British male); empty: neural.DEFAULT_STYLE
    voice_radio: bool = True  # the neural voice through a ship's-radio filter
    talk_key: str = ""  # push-to-talk key (talk.py), e.g. "XBUTTON2"; empty: talk off
    talk_mic: str = ""  # part of a microphone's name; empty: Windows' default


COACHING = ("short", "long", "short-then-long")


def _provider(raw: dict) -> str:
    v = str(raw.get("llm_provider") or os.environ.get("WOWS_LLM_PROVIDER") or "ollama").strip().lower()
    if v not in ("ollama", "openai"):
        print(f"llm_provider = {v!r} isn't ollama or openai: using ollama", flush=True)
        return "ollama"
    return v


def _coaching(value: str | None) -> str:
    v = str(value or "short-then-long").strip().lower()
    if v not in COACHING:
        print(f"coaching = {value!r} isn't one of {', '.join(COACHING)}: using short-then-long", flush=True)
        return "short-then-long"
    return v


def _game_dir_from_registry() -> Path | None:
    """Find the install folder from the Windows uninstall entries (Steam or WGC)."""
    try:
        import winreg
    except ImportError:
        return None
    keys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, path in keys:
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as sub:
                        name = winreg.QueryValueEx(sub, "DisplayName")[0]
                        if "World of Warships" not in name:
                            continue
                        loc = winreg.QueryValueEx(sub, "InstallLocation")[0]
                        if loc and Path(loc).is_dir():
                            return Path(loc)
                except OSError:
                    continue
    return None


def detect_replays_dir() -> Path | None:
    for game_dir in (_game_dir_from_registry(), DEFAULT_STEAM_GAME_DIR):
        if game_dir and (game_dir / "replays").is_dir():
            return game_dir / "replays"
    return None


def load_config(path: Path = CONFIG_PATH) -> Config:
    raw: dict = {}
    if path.is_file():
        with path.open("rb") as fh:
            raw = tomllib.load(fh)

    replays = raw.get("replays_dir") or os.environ.get("WOWS_REPLAYS_DIR")
    replays_dir = Path(replays) if replays else detect_replays_dir()

    return Config(
        replays_dir=replays_dir,
        wg_app_id=raw.get("wg_app_id") or os.environ.get("WOWS_APP_ID") or None,
        realm=(raw.get("realm") or os.environ.get("WOWS_REALM") or "na").lower(),
        llm_enabled=bool(raw.get("llm_enabled", True)),
        llm_briefing=bool(raw.get("llm_briefing", True)),
        llm_model=raw.get("llm_model") or os.environ.get("WOWS_LLM_MODEL") or "gemma4:e4b",
        llm_report_model=raw.get("llm_report_model") or os.environ.get("WOWS_LLM_REPORT_MODEL") or "auto",
        llm_url=raw.get("llm_url") or os.environ.get("WOWS_LLM_URL") or (
            "http://127.0.0.1:1234/v1" if _provider(raw) == "openai" else "http://127.0.0.1:11434"),
        llm_provider=_provider(raw),
        llm_api_key=str(raw.get("llm_api_key") or os.environ.get("WOWS_LLM_API_KEY") or ""),
        llm_allow_remote=bool(raw.get("llm_allow_remote", False)),
        coaching=_coaching(raw.get("coaching") or os.environ.get("WOWS_COACHING")),
        voice=bool(raw.get("voice", False)),
        voice_volume=int(raw.get("voice_volume", 60)),
        voice_rate=int(raw.get("voice_rate", 1)),
        voice_name=str(raw.get("voice_name") or ""),
        voice_device=str(raw.get("voice_device") or ""),
        voice_phases=tuple(int(m) for m in raw.get("voice_phases", [8])),
        voice_engine="neural" if str(raw.get("voice_engine") or "").lower() == "neural" else "windows",
        voice_style=str(raw.get("voice_style") or ""),
        voice_radio=bool(raw.get("voice_radio", True)),
        talk_key=str(raw.get("talk_key") or ""),
        talk_mic=str(raw.get("talk_mic") or ""),
    )
