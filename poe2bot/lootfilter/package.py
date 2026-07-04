from __future__ import annotations
import functools
import io
import re
import zipfile
from .assets import mp3_paths

SOUNDS_ZIP_NAME = "GoatSounds-mp3s.zip"


def output_filename(filter_name: str, suffix: str = "GoatSounds") -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", filter_name).strip("-.")
    return f"{slug}_{suffix}.filter"


@functools.lru_cache(maxsize=1)
def sounds_zip_bytes() -> bytes:
    # mp3s are already compressed; ZIP_STORED avoids pointless deflate work.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for p in mp3_paths():
            z.write(p, arcname=p.name)
    return buf.getvalue()
