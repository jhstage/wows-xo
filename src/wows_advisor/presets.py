"""Which models to run, by graphics-card memory: the game needs the card while it runs.

Two jobs want a model: the pre-battle briefing (during play, next to the game, so it must be small and
fast) and the long after-action report (once the game is closed, so it can be bigger). The short report,
the drills and the night report are measured and need no model at all.

The model names are Ollama's tags; other servers (LM Studio, llama.cpp, vLLM) name the same models their
own way. Sizes are the downloads as Ollama has them. Only the 16 GB preset has been played with (an RTX
4080 SUPER); the others follow from the sizes. ``wows-advisor model-check`` says whether a model is good
enough on your own card.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    name: str
    min_gb: int  # graphics-card memory this preset needs
    settings: dict  # config.toml lines
    why: str


PRESETS = [
    Preset("measured only", 0, {"llm_enabled": False, "coaching": "short"},
           "No model: the short after-action report, the drills and the night report are all measured. "
           "No briefing from the XO; the threat list, types and waves still show."),
    Preset("reports after the game", 8,
           {"llm_model": "gemma4:e4b", "llm_briefing": False, "coaching": "short-then-long",
            "llm_report_model": "gemma4:e4b"},
           "gemma4:e4b (6 GB) doesn't fit beside the game on this card, so no briefing during play; it writes "
           "the long after-action reports once the game is closed."),
    Preset("small XO", 12,
           {"llm_model": "gemma4:e4b", "coaching": "short-then-long", "llm_report_model": "gemma4:e4b"},
           "gemma4:e4b (6 GB) briefs each battle beside the game (it may cost a few frames) and writes the "
           "long reports once the game is closed."),
    Preset("small XO, big reports", 16,
           {"llm_model": "gemma4:e4b", "coaching": "short-then-long", "llm_report_model": "gpt-oss:20b"},
           "gemma4:e4b briefs during play; gpt-oss:20b (13 GB) writes the long reports once the game is closed. "
           "The setup this was built and played on."),
    Preset("small XO, biggest reports", 24,
           {"llm_model": "gemma4:e4b", "coaching": "short-then-long", "llm_report_model": "gemma4:26b"},
           "gemma4:e4b briefs during play; gemma4:26b (17 GB) writes the long reports once the game is closed."),
]


def gpu_memory_gb() -> tuple[str, int] | None:
    """(card name, memory in GB) of the biggest NVIDIA card, from nvidia-smi; None if it can't be read."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    cards = []
    for line in out.splitlines():
        name, _, mib = line.rpartition(",")
        try:
            cards.append((name.strip(), round(int(mib.strip()) / 1024)))
        except ValueError:
            continue
    return max(cards, key=lambda c: c[1]) if cards else None


def recommend(gb: int | None) -> Preset:
    """The biggest preset the card can hold; measured only when the memory is unknown."""
    if gb is None:
        return PRESETS[0]
    return max((p for p in PRESETS if p.min_gb <= gb), key=lambda p: p.min_gb)


def toml(settings: dict) -> str:
    out = []
    for k, v in settings.items():
        out.append(f"{k} = {str(v).lower() if isinstance(v, bool) else repr(v)}")
    return "\n".join(out)
