"""Price-driven un-hiding: prepend Show blocks for hidden-but-valuable items.

Pure text module (no I/O), mirroring transplant.py. Strictly additive: it only
ever inserts new Show blocks; existing blocks are never modified, and generated
sections never contain Hide.
"""
from __future__ import annotations
import re
from dataclasses import dataclass
from .pricing import PricedItem
from .transplant import OVERRIDE_MARKER, TransplantResult, _is_unconditional, _references, split_blocks, transplant

PRICE_MARKER_PREFIX = "#=== Price overrides"
_RARITY_LINE = re.compile(r"^\s*Rarity\b(.*)$", re.M)

_STYLE_LINES = [
    '\tSetFontSize 40',
    '\tSetTextColor 255 255 255 255',
    '\tSetBorderColor 255 255 255 255',
    '\tSetBackgroundColor 120 20 20 255',
    '\tMinimapIcon 1 Yellow Star',
    '\tPlayEffect Yellow',
    '\tPlayAlertSound 2 300',
]
_MAX_BASETYPE_LINE = 1200   # conservative wrap; sibling blocks share the body


def _safe_name(n: str) -> bool:
    """True iff `n` can't break filter syntax: no quote, no newline/control char."""
    return '"' not in n and n.isprintable()


def price_marker(min_chaos: float) -> str:
    return f"#=== Price overrides (>={min_chaos:g}c) ==="


@dataclass
class UnhideResult:
    text: str
    added: list[PricedItem]      # chaos-descending
    skipped_shown: int           # >= threshold but already visibly shown


def _rarity_allows_unique(block: str) -> bool:
    m = _RARITY_LINE.search(block)
    return m is None or "Unique" in m.group(1)


def _block_is_unconditional_for(block: str, unique: bool) -> bool:
    if not unique:
        return _is_unconditional(block)
    # For unique-rarity scanning, a Rarity line that includes Unique is scoping,
    # not narrowing — strip it before the standard unconditional check.
    return _is_unconditional(_RARITY_LINE.sub("", block, count=1))


def _is_hidden(blocks: list[str], basetype: str, unique: bool) -> bool:
    """Hidden iff the first block that could match the item and references its
    BaseType is not an unconditional Show. Unreferenced -> falls to the strict
    filter's hide-everything fallback -> hidden."""
    for b in blocks:
        if not b.startswith(("Show", "Hide")):
            continue
        if unique and not _rarity_allows_unique(b):
            continue
        if _references(b, basetype):
            return not (b.startswith("Show") and _block_is_unconditional_for(b, unique))
    return True


def _blocks_for(names: list[str], unique: bool) -> list[str]:
    """One or more Show blocks covering `names`, wrapping long BaseType lines."""
    out, batch, length = [], [], 0
    def flush():
        if not batch:
            return
        lines = ["Show # goatbot price override"]
        if unique:
            lines.append("\tRarity Unique")
        lines.append('\tBaseType == ' + " ".join(f'"{n}"' for n in batch))
        lines.extend(_STYLE_LINES)
        out.append("\n".join(lines))
    for n in sorted(names):
        if not _safe_name(n):
            continue
        if length + len(n) > _MAX_BASETYPE_LINE:
            flush(); batch, length = [], 0
        batch.append(n); length += len(n) + 3
    flush()
    return out


def apply_price_overrides(text: str, items: list[PricedItem], min_chaos: float,
                          analyze: str | None = None) -> UnhideResult:
    if PRICE_MARKER_PREFIX in text:
        return UnhideResult(text=text, added=[], skipped_shown=0)
    base_blocks = split_blocks(analyze if analyze is not None else text)
    added, skipped = [], 0
    for it in items:
        if it.chaos < min_chaos:
            continue
        if _is_hidden(base_blocks, it.basetype, unique=(it.family == "uniques")):
            added.append(it)
        else:
            skipped += 1
    added.sort(key=lambda i: i.chaos, reverse=True)
    if not added:
        return UnhideResult(text=text, added=[], skipped_shown=skipped)
    blocks = (_blocks_for([i.basetype for i in added if i.family == "currency"], unique=False)
              + _blocks_for([i.basetype for i in added if i.family == "uniques"], unique=True))
    section = price_marker(min_chaos) + "\n" + "\n\n".join(blocks) + "\n\n"
    # Insert above the GoatSounds marker when present, else above the first block.
    if OVERRIDE_MARKER in text:
        pos = text.index(OVERRIDE_MARKER)
    else:
        pieces = split_blocks(text)
        first = next((i for i, b in enumerate(pieces)
                      if b.startswith(("Show", "Hide"))), len(pieces))
        pos = len("".join(pieces[:first]))
    return UnhideResult(text=text[:pos] + section + text[pos:],
                        added=added, skipped_shown=skipped)


def compose_filter(base: str, donor: str | None, items: list[PricedItem],
                   min_chaos: float) -> tuple[str, TransplantResult | None, UnhideResult]:
    """Layer the output filter: (optional) Goat sounds, then price overrides on top.

    Hidden-detection always runs against `base` so the report means "hidden in the
    original filter", regardless of what the sound transplant prepended."""
    sounds = transplant(base, donor) if donor is not None else None
    working = sounds.text if sounds is not None else base
    prices = apply_price_overrides(working, items, min_chaos, analyze=base)
    return prices.text, sounds, prices
