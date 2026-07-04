"""Pure text transforms: transplant GoatFilter alert sounds onto a NeverSink-style
filter without touching item visibility. No I/O in this module."""
from __future__ import annotations
import re
from dataclasses import dataclass

_BLOCK_START = re.compile(r"(?=^(?:Show|Hide)\b)", re.M)
_TYPE_TAG = re.compile(r"\$type->(\S+)")
_TIER_TAG = re.compile(r"\$tier->(\S+)")
_QUOTED = re.compile(r'"([^"]+)"')
_CUSTOM_SOUND = re.compile(r"^\s*(CustomAlertSound\b.*?)\s*$", re.M)


@dataclass(frozen=True)
class SoundRule:
    label: str        # human-readable, for the Discord report
    sound_line: str   # e.g. CustomAlertSound "kaching.mp3" 300


@dataclass(frozen=True)
class OverrideBlock:
    label: str                 # sorted, comma-joined BaseTypes
    text: str                  # the full donor block, stripped of trailing blank lines
    basetypes: frozenset[str]


def split_blocks(text: str) -> list[str]:
    """Split at every line starting with Show/Hide; lossless (join == original)."""
    return [b for b in _BLOCK_START.split(text) if b]


def _basetypes_of(block: str) -> frozenset[str]:
    values: set[str] = set()
    for line in block.split("\n"):
        if line.lstrip().startswith("BaseType"):
            values.update(_QUOTED.findall(line))
    return frozenset(values)


def _tags_of(block: str) -> tuple[str, str] | None:
    header = block.split("\n", 1)[0]
    ty, ti = _TYPE_TAG.search(header), _TIER_TAG.search(header)
    return (ty.group(1), ti.group(1)) if ty and ti else None


def donor_sound_map(text: str) -> dict[tuple[str, str], SoundRule]:
    rules: dict[tuple[str, str], SoundRule] = {}
    for block in split_blocks(text):
        if not block.startswith(("Show", "Hide")):
            continue
        m = _CUSTOM_SOUND.search(block)
        tags = _tags_of(block)
        if m and tags:
            rules[tags] = SoundRule(label=f"{tags[0]}/{tags[1]}", sound_line=m.group(1))
    return rules


def donor_override_blocks(text: str) -> list[OverrideBlock]:
    out: list[OverrideBlock] = []
    for block in split_blocks(text):
        if not block.startswith(("Show", "Hide")):
            continue
        if not _CUSTOM_SOUND.search(block) or _tags_of(block) is not None:
            continue
        base = _basetypes_of(block)
        if not base:
            continue
        out.append(OverrideBlock(label=", ".join(sorted(base)),
                                 text=block.rstrip("\n"), basetypes=base))
    return out


@dataclass
class TransplantResult:
    text: str
    applied: list[str]     # donor rule labels applied at least once (sorted)
    unmatched: list[str]   # donor rule labels that applied nowhere (sorted)


def _insert_sound(block: str, sound_line: str) -> str:
    """Drop PlayAlertSound* lines, add the custom sound after the last rule line
    (before trailing comments/blank lines so it stays visually inside the block)."""
    lines = [ln for ln in block.split("\n") if not ln.lstrip().startswith("PlayAlertSound")]
    last_rule = max(i for i, ln in enumerate(lines)
                    if ln.strip() and not ln.lstrip().startswith("#"))
    lines.insert(last_rule + 1, "\t" + sound_line)
    return "\n".join(lines)


def apply_sounds(target: str, rules: dict[tuple[str, str], SoundRule]) -> TransplantResult:
    applied: set[str] = set()
    out: list[str] = []
    for block in split_blocks(target):
        rule = rules.get(_tags_of(block)) if block.startswith("Show") else None
        if rule is None:
            out.append(block)
            continue
        if "CustomAlertSound" in block:          # already transplanted -> idempotent
            applied.add(rule.label)
            out.append(block)
            continue
        out.append(_insert_sound(block, rule.sound_line))
        applied.add(rule.label)
    all_labels = {r.label for r in rules.values()}
    return TransplantResult(text="".join(out), applied=sorted(applied),
                            unmatched=sorted(all_labels - applied))
