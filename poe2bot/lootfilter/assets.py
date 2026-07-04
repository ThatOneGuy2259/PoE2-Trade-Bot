from __future__ import annotations
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent.parent / "assets" / "goatfilter"
DONOR_FILENAME = "GoonerWithSounds.filter"


def load_donor_text() -> str:
    return (ASSET_DIR / DONOR_FILENAME).read_text(encoding="utf-8")


def mp3_paths() -> list[Path]:
    return sorted(ASSET_DIR.glob("*.mp3"))
