"""Prompt files live in app/prompts/*.md (plain text). Loaded once; a missing file fails at start-up."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"


@lru_cache(maxsize=None)
def load(name: str) -> str:
    path = PROMPT_DIR / f"{name}.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise RuntimeError(f"Prompt file missing: {path} ({e})") from e


def load_all() -> None:
    """Called at start-up so a missing or unreadable prompt file stops the app immediately."""
    for name in ("answer", "answer_reminder", "rerank", "intent"):
        load(name)
