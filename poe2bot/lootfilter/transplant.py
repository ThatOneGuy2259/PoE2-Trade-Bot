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


OVERRIDE_MARKER = "#=== GoatSounds overrides ==="
_BASETYPE_LINE = re.compile(r"^(\s*BaseType\s*==?\s*).*$", re.M)

# First-token allow-list for an "unconditional" Show block: a Show block is
# unconditional only if every non-blank, non-comment line starts with one of
# these tokens. Anything else (StackSize, AreaLevel, ItemLevel, Rarity,
# Continue, ...) narrows which item instances the block actually shows.
_UNCONDITIONAL_TOKENS = frozenset({
    "Show", "Class", "BaseType", "SetFontSize", "SetTextColor", "SetBorderColor",
    "SetBackgroundColor", "PlayAlertSound", "PlayAlertSoundPositional", "PlayEffect",
    "MinimapIcon", "CustomAlertSound", "DisableDropSound", "EnableDropSound",
})


def _references(block: str, basetype: str) -> bool:
    """True if `block` references basetype, exact (BaseType ==) or soft
    (bare BaseType line, PoE substring match) per PoE filter syntax."""
    for line in block.split("\n"):
        stripped = line.lstrip()
        if not stripped.startswith("BaseType"):
            continue
        after = stripped[len("BaseType"):].lstrip()
        if after.startswith("=="):
            if basetype in _QUOTED.findall(line):
                return True
        else:
            # soft match: any quoted value on this line that is a substring
            # of the override's BaseType counts as a reference.
            if any(val in basetype for val in _QUOTED.findall(line)):
                return True
    return False


def _is_unconditional(block: str) -> bool:
    """True if every non-blank, non-comment line's first token is in the
    unconditional allow-list (rationale: if the first referencing block is
    an unconditional Show, the target already shows every instance of that
    BaseType, so an unconditional prepended Show can't change visibility)."""
    for line in block.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        token = stripped.split()[0]
        if token not in _UNCONDITIONAL_TOKENS:
            return False
    return True


def _first_verb(target_blocks: list[str], basetype: str) -> str | None:
    """'Show'/'Hide' of the first target block referencing basetype, else None.
    Keep only if that first reference is an unconditional Show."""
    for b in target_blocks:
        if not b.startswith(("Show", "Hide")):
            continue
        if _references(b, basetype):
            if b.startswith("Show") and _is_unconditional(b):
                return "Show"
            return "Hide"   # conditional Show or any Hide -> treat as non-keep
    return None


def _filter_override(ob: OverrideBlock, target_blocks: list[str]) -> str | None:
    """Override block text with only the BaseTypes the target unconditionally
    shows; None if empty."""
    kept = [bt for bt in sorted(ob.basetypes)
            if _first_verb(target_blocks, bt) == "Show"]
    if not kept:
        return None
    quoted = " ".join(f'"{bt}"' for bt in kept)
    return _BASETYPE_LINE.sub(lambda m: m.group(1) + quoted, ob.text, count=1)


def transplant(target: str, donor: str) -> TransplantResult:
    result = apply_sounds(target, donor_sound_map(donor))
    overrides = donor_override_blocks(donor)
    applied, unmatched = set(result.applied), set(result.unmatched)
    text = result.text
    if OVERRIDE_MARKER in text:                       # already prepended -> idempotent
        for ob in overrides:
            (applied if _CUSTOM_SOUND.search(ob.text).group(1) in text
             else unmatched).add(ob.label)
    else:
        target_blocks = split_blocks(target)
        kept_texts = []
        for ob in overrides:
            filtered = _filter_override(ob, target_blocks)
            if filtered is None:
                unmatched.add(ob.label)
            else:
                kept_texts.append(filtered)
                applied.add(ob.label)
        if kept_texts:
            section = OVERRIDE_MARKER + "\n" + "\n\n".join(kept_texts) + "\n\n"
            blocks = split_blocks(text)
            first = next((i for i, b in enumerate(blocks)
                          if b.startswith(("Show", "Hide"))), len(blocks))
            text = "".join(blocks[:first]) + section + "".join(blocks[first:])
    return TransplantResult(text=text, applied=sorted(applied), unmatched=sorted(unmatched))
