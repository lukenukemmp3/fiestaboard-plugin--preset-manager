"""Preset Manager – presets with a fixed layout and slots.

Flow:
    1. POST /v1/plugins/preset_manager/receive  {"key": "...", "vars": [...], "colors": [...]}
       → renders immediately and stores the result (survives restarts)
    2. POST /v1/boards/primary/message          {"plugin_id": "preset_manager"}

Layout syntax: see the legend in the settings form (manifest.json).
Lists and mappings come from the Library Manager plugin
(``<data>/library_manager/lists.json`` and ``mappings.json``).
Pixelart: receive {"art": "<id>"} or {"art": "random", "category": "…"}.
Only the ID is stored; the variant for the board's device is picked when the
board renders (Library Manager may hold the same ID once per device).
Other plugins read ``<data>/preset_manager/presets.json``.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.board_chars import characters_to_message
from src.paths import get_data_dir
from src.plugins.base import Option, OptionsRequest, OptionsUnavailable, PluginBase, PluginResult

logger = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════════════
# Messages
# ═════════════════════════════════════════════════════════════════════════════

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "rows_too_many": "{rows} rows, at most {max} allowed",
        "one_open_slot": "Row {r}: only one slot without width per row",
        "no_room": "Row {r}: no room for slot [{slot}]",
        "too_wide": "Row {r}: {used} tiles, at most {max} allowed",
        "zero_width": "Row {r}: slot with width 0",
        "dup_slot": "Row {r}: the same slot appears twice in one row",
        "unknown_color": "Unknown colour: {c}",
        "list_missing": "List '{id}' not found (is Library Manager enabled and saved?)",
        "list_empty": "List '{id}' is empty",
        "map_missing": "Mapping '{id}' not found (is Library Manager enabled and saved?)",
        "preset_invalid": "Preset {i}: invalid",
        "invalid_key": "{label}: invalid key (lowercase letters, digits, - and _)",
        "dup_key": "{label}: key is used twice",
        "unknown_device": "{label}: unknown device {device}",
        "bad_icon": "{label}: LaMetric icon must be a number without leading letter, e.g. 2867",
        "unknown_mode": "{label}: unknown mapping mode {mode}",
        "bad_mappings": "{label}: mappings must be a list",
        "expected_payload": 'Expected: {{"key": "<preset>", "vars": [...], "colors": [...]}}',
        "vars_list": "vars must be a list",
        "unknown_preset": "Unknown preset: {key}",
        "layout_of": "Layout of '{key}': {err}",
        "no_state": "No preset received yet (send one via receive)",
        "wrong_size": "Preset '{key}' is for {rows}×{cols}, board is {brows}×{bcols}",
        "opt_all": "All mappings",
        "opt_entries": "{n} entries",
        "opt_unavailable": "Library Manager has no mappings yet (installed, enabled and saved?)",
        "art_library": "Library Manager has no Pixelart yet (installed, enabled and saved?)",
        "art_missing": "Pixelart '{id}' not found",
        "art_none": "No Pixelart matches (category '{category}')",
        "art_none_device": "No Pixelart for {device} matches (category '{category}')",
        "art_no_variant": "Pixelart '{id}' does not exist for {device}",
        "art_device": "Pixelart is not supported on this board ({device})",
        "art_payload": 'Expected: {{"art": "<id>"}} or {{"art": "random", "category": "…", "exclude": [...]}}',
    },
    "de": {
        "rows_too_many": "{rows} Zeilen, erlaubt sind {max}",
        "one_open_slot": "Zeile {r}: nur ein Slot ohne Breite pro Zeile",
        "no_room": "Zeile {r}: kein Platz für Slot [{slot}]",
        "too_wide": "Zeile {r}: {used} Kacheln, erlaubt sind {max}",
        "zero_width": "Zeile {r}: Slot mit Breite 0",
        "dup_slot": "Zeile {r}: derselbe Slot mehrfach in einer Zeile",
        "unknown_color": "Unbekannte Farbe: {c}",
        "list_missing": "Liste „{id}“ nicht gefunden (Library Manager aktiv und gespeichert?)",
        "list_empty": "Liste „{id}“ ist leer",
        "map_missing": "Mapping „{id}“ nicht gefunden (Library Manager aktiv und gespeichert?)",
        "preset_invalid": "Preset {i}: ungültig",
        "invalid_key": "{label}: Key ungültig (Kleinbuchstaben, Ziffern, - und _)",
        "dup_key": "{label}: Key doppelt",
        "unknown_device": "{label}: unbekanntes Gerät {device}",
        "bad_icon": "{label}: LaMetric-Icon muss eine Zahl ohne vorangestellten Buchstaben sein, z. B. 2867",
        "unknown_mode": "{label}: unbekannter Mapping-Modus {mode}",
        "bad_mappings": "{label}: Mappings müssen eine Liste sein",
        "expected_payload": 'Erwartet: {{"key": "<preset>", "vars": [...], "colors": [...]}}',
        "vars_list": "vars muss eine Liste sein",
        "unknown_preset": "Unbekanntes Preset: {key}",
        "layout_of": "Layout von „{key}“: {err}",
        "no_state": "Noch kein Preset per receive empfangen",
        "wrong_size": "Preset „{key}“ ist für {rows}×{cols}, Board hat {brows}×{bcols}",
        "opt_all": "Alle Mappings",
        "opt_entries": "{n} Einträge",
        "opt_unavailable": "Library Manager hat noch keine Mappings (installiert, aktiv und gespeichert?)",
        "art_library": "Library Manager hat noch keine Pixelart (installiert, aktiv und gespeichert?)",
        "art_missing": "Pixelart „{id}“ nicht gefunden",
        "art_none": "Keine passende Pixelart (Kategorie „{category}“)",
        "art_none_device": "Keine passende Pixelart für {device} (Kategorie „{category}“)",
        "art_no_variant": "Pixelart „{id}“ gibt es nicht für {device}",
        "art_device": "Pixelart wird auf diesem Board nicht unterstützt ({device})",
        "art_payload": 'Erwartet: {{"art": "<id>"}} oder {{"art": "random", "category": "…", "exclude": [...]}}',
    },
}


def tr(lang: str, msg_id: str, /, **params: Any) -> str:
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(msg_id) or MESSAGES["en"][msg_id]).format(**params)


def lang_of(config: dict[str, Any]) -> str:
    lang = str(config.get("language") or "en")
    return lang if lang in MESSAGES else "en"


class LocalizedError(ValueError):
    """Error that carries a message id so it can be shown in the configured language."""

    def __init__(self, msg_id: str, **params: Any):
        self.msg_id = msg_id
        self.params = params
        super().__init__(tr("en", msg_id, **params))

    def text(self, lang: str) -> str:
        return tr(lang, self.msg_id, **self.params)


class LayoutError(LocalizedError):
    pass


def err_text(exc: Exception, lang: str) -> str:
    return exc.text(lang) if isinstance(exc, LocalizedError) else str(exc)


# ═════════════════════════════════════════════════════════════════════════════
# Render core (deliberately free of FiestaBoard dependencies)
# ═════════════════════════════════════════════════════════════════════════════

DEVICES: dict[str, tuple[int, int]] = {
    "vestaboard_flagship": (6, 22),
    "vestaboard_note": (3, 15),
    "lametric_time": (1, 9),
}
# Devices whose slots are centred unless the layout says otherwise (the clock centres).
CENTRED_DEVICES = {"lametric_time"}
# A LaMetric icon: i<id> (static), a<id> (animated) or the bare id (static).
ICON_RE = re.compile(r"^\s*([ia]?)(\d+)\s*$", re.IGNORECASE)


def lametric_icon(raw: Any) -> str | None:
    """'2867' / 'i2867' / 'A1234' → '2867' / '2867' / '1234'; '' → None.

    Only the number is kept: the clock finds the icon itself, static or animated
    (with a leading i/a it shows nothing for some icons).

    Raises:
        ValueError: anything else.
    """
    if raw is None or str(raw).strip() == "":
        return None
    m = ICON_RE.match(str(raw))
    if m is None:
        raise ValueError(raw)
    return m.group(2)

COLOR_NAMES = {
    "red": 63, "orange": 64, "yellow": 65, "green": 66, "blue": 67,
    "violet": 68, "purple": 68, "white": 69, "black": 70, "filled": 71,
    "blank": 0,
}
ELLIPSIS = "..."
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAPPING_MODES = ("value", "all")
ALL_MAPPINGS = "*"

# Characters the board can display (♥/❤/° = code 62)
ALLOWED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890 !@#$()-+&=;:'\"%,./?❤")

# Layout tokens: fixed colour | colour placeholder | slot | any single character
TOKEN_RE = re.compile(
    r"(?P<color>\{(?:6[3-9]|7[01]|red|orange|yellow|green|blue|violet|purple|white|black|filled)\})"
    r"|(?P<pcolor>\[P(?P<pidx>[1-6])\])"
    r"|(?P<slot>\[(?P<snum>[1-9]\d?)(?::(?P<swidth>\d*))?(?::(?P<salign>[lcr]))?\])"
    r"|(?P<char>.)",
    re.IGNORECASE,
)
LIST_RE = re.compile(r"^\s*\[list:([a-z0-9][a-z0-9_-]*)((?:\|[^\]]*)?)\]\s*$")
MAP_RE = re.compile(r"^\s*\[map:([a-z0-9][a-z0-9_-]*)\|([^\]]*)\]\s*$")
PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")


@dataclass
class Segment:
    kind: str  # "fixed" | "pcolor" | "slot"
    text: str = ""  # for fixed: output text (1 tile), otherwise empty
    pidx: int = 0
    slot: int = 0
    width: int = 0
    align: str = "l"


@dataclass
class Layout:
    rows: list[list[Segment]] = field(default_factory=list)
    # slot number → list of (row, segment) in reading order
    slots: dict[int, list[tuple[int, Segment]]] = field(default_factory=dict)


# Transliteration, upper and lower case
_TRANSLIT_LOWER = {
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    "ø": "o", "å": "a", "æ": "ae",
    "á": "a", "à": "a", "â": "a", "ã": "a",
    "é": "e", "è": "e", "ê": "e", "ë": "e",
    "í": "i", "ì": "i", "î": "i", "ï": "i",
    "ó": "o", "ò": "o", "ô": "o", "õ": "o",
    "ú": "u", "ù": "u", "û": "u",
    "ñ": "n", "ç": "c", "š": "s", "ś": "s",
    "ć": "c", "č": "c", "ž": "z", "ź": "z",
    "ł": "l", "ý": "y",
}
TRANSLIT = {**_TRANSLIT_LOWER, "ẞ": "ss"}
for _k, _v in _TRANSLIT_LOWER.items():
    if len(_k.upper()) == 1:
        TRANSLIT[_k.upper()] = _v


def normalize(text: str) -> str:
    """Text → displayable characters (transliteration, <3, upper case, filter)."""
    text = str(text).replace("<3", "❤").replace("♥", "❤").replace("°", "❤")
    text = "".join(TRANSLIT.get(c, c) for c in text).upper()
    return "".join(c for c in text if c in ALLOWED or c == "\n")


def parse_layout(raw: str, rows: int, cols: int, default_align: str = "l") -> Layout:
    lines = (raw or "").replace("\r\n", "\n").split("\n")
    while lines and lines[-1] == "" and len(lines) > rows:
        lines.pop()
    if len(lines) > rows:
        raise LayoutError("rows_too_many", rows=len(lines), max=rows)
    lines += [""] * (rows - len(lines))

    layout = Layout()
    for r, line in enumerate(lines):
        segs: list[Segment] = []
        open_slot: Segment | None = None
        for m in TOKEN_RE.finditer(line):
            if m.group("color"):
                segs.append(Segment("fixed", text=m.group("color").lower()))
            elif m.group("pcolor"):
                segs.append(Segment("pcolor", pidx=int(m.group("pidx"))))
            elif m.group("slot"):
                width = int(m.group("swidth")) if m.group("swidth") else 0
                seg = Segment("slot", slot=int(m.group("snum")), width=width, align=(m.group("salign") or default_align).lower())
                if width == 0:
                    if open_slot is not None:
                        raise LayoutError("one_open_slot", r=r + 1)
                    open_slot = seg
                segs.append(seg)
            else:
                ch = normalize(m.group("char"))
                for c in ch or " ":  # Ä → AE takes 2 tiles, unknown → blank
                    segs.append(Segment("fixed", text=c))
        used = sum(1 if s.kind != "slot" else s.width for s in segs)
        if open_slot is not None:
            if used >= cols:
                raise LayoutError("no_room", r=r + 1, slot=open_slot.slot)
            open_slot.width = cols - used
            used = cols
        if used > cols:
            raise LayoutError("too_wide", r=r + 1, used=used, max=cols)
        if any(s.kind == "slot" and s.width < 1 for s in segs):
            raise LayoutError("zero_width", r=r + 1)
        nums = [s.slot for s in segs if s.kind == "slot"]
        if len(nums) != len(set(nums)):
            raise LayoutError("dup_slot", r=r + 1)
        layout.rows.append(segs)
        for s in segs:
            if s.kind == "slot":
                layout.slots.setdefault(s.slot, []).append((r, s))
    return layout


def parse_colors(raw: Any) -> list[int]:
    """'yellow, 63' or ['yellow', 63] → [65, 63]."""
    if raw is None or raw == "":
        return []
    items = raw if isinstance(raw, list) else str(raw).split(",")
    out = []
    for item in items:
        s = str(item).strip().lower()
        if not s:
            continue
        if s in COLOR_NAMES:
            out.append(COLOR_NAMES[s])
        elif s.isdigit() and (int(s) == 0 or 63 <= int(s) <= 71):
            out.append(int(s))
        else:
            raise LocalizedError("unknown_color", c=item)
    return out


def fit(text: str, width: int) -> str:
    """Shorten: from 4 tiles with '...', below that a hard cut."""
    if len(text) <= width:
        return text
    if width < 4:
        return text[:width]
    return text[: width - len(ELLIPSIS)] + ELLIPSIS


def align(text: str, width: int, mode: str) -> str:
    pad = width - len(text)
    if mode == "r":
        return " " * pad + text
    if mode == "c":
        left = pad // 2
        return " " * left + text + " " * (pad - left)
    return text + " " * pad


def wrap_block(text: str, widths: list[int]) -> list[str]:
    """Wrap across several rows; paragraphs via \\n; overflow → '...' in the last row."""
    paragraphs = [" ".join(p.split()) for p in text.split("\n")]
    while paragraphs and paragraphs[-1] == "":
        paragraphs.pop()
    out: list[str] = []
    for p_i, para in enumerate(paragraphs):
        words = para.split(" ") if para else []
        line = ""
        if not words and len(out) < len(widths):
            out.append("")
        while words:
            if len(out) == len(widths):
                break
            w = widths[len(out)]
            word = words[0]
            cand = f"{line} {word}" if line else word
            if len(cand) <= w:
                line = cand
                words.pop(0)
            elif not line:
                out.append(word[:w])
                words[0] = word[w:]
            else:
                out.append(line)
                line = ""
        if line and len(out) < len(widths):
            out.append(line)
            line = ""
        rest = " ".join(([line] if line else []) + words + paragraphs[p_i + 1 :]).strip()
        if len(out) >= len(widths):
            if rest:  # overflow → last row ends with an ellipsis
                out[-1] = fit(f"{out[-1]} {rest}", widths[-1])
            return out[: len(widths)]
    return out[: len(widths)]


def single_line(text: str, width: int) -> str:
    return fit(" ".join(text.split()), width)


# --- Lists and mappings ---------------------------------------------------------


def norm_key(key: str) -> str:
    """Same rule as Library Manager: case-insensitive, surplus whitespace ignored."""
    return " ".join(str(key).split()).casefold()


@dataclass
class MappingTable:
    name: str
    pairs: list[tuple[str, str]]
    lookup: dict[str, str]


def make_tables(raw: list[dict[str, Any]]) -> dict[str, MappingTable]:
    tables: dict[str, MappingTable] = {}
    for m in raw:
        pairs = [(str(k), str(v)) for k, v in m.get("entries") or []]
        lookup: dict[str, str] = {}
        for k, v in pairs:
            lookup.setdefault(norm_key(k), v)
        tables[m["id"]] = MappingTable(str(m.get("name") or m["id"]), pairs, lookup)
    return tables


class Mapper:
    """Automatic mapping for one preset: selected tables, whole value or every occurrence."""

    def __init__(self, tables: dict[str, MappingTable], selected: list[str], mode: str):
        ids = list(tables) if ALL_MAPPINGS in selected else [s for s in selected if s in tables]
        self.lookup: dict[str, str] = {}
        originals: list[str] = []
        for tid in ids:  # first selected mapping wins on duplicate keys
            for k, v in tables[tid].pairs:
                nk = norm_key(k)
                if nk and nk not in self.lookup:
                    self.lookup[nk] = v
                    originals.append(k)
        self.mode = mode if mode in MAPPING_MODES else "value"
        self.pattern: re.Pattern[str] | None = None
        if self.mode == "all" and originals:
            parts = [
                r"(?<!\w)" + r"\s+".join(re.escape(w) for w in k.split()) + r"(?!\w)"
                for k in sorted(originals, key=lambda k: len(" ".join(k.split())), reverse=True)
            ]
            self.pattern = re.compile("|".join(parts), re.IGNORECASE)

    def apply(self, value: str) -> str:
        if not self.lookup:
            return value
        if self.mode == "value":
            return self.lookup.get(norm_key(value), value)
        if self.pattern is None:
            return value
        return self.pattern.sub(lambda m: self.lookup.get(norm_key(m.group(0)), m.group(0)), value)


def expand_list(m: re.Match, lists: dict[str, list[str]] | None) -> str:
    """'[list:id|a|b]' → random entry with {1}=a, {2}=b."""
    lid = m.group(1)
    if lists is None or lid not in lists:
        raise LocalizedError("list_missing", id=lid)
    entries = lists[lid]
    if not entries:
        raise LocalizedError("list_empty", id=lid)
    args = m.group(2).split("|")[1:] if m.group(2) else []
    entry = random.choice(entries)

    def repl(pm: re.Match) -> str:
        i = int(pm.group(1)) - 1
        return args[i] if 0 <= i < len(args) else ""

    return PLACEHOLDER_RE.sub(repl, entry)


def make_resolver(
    lists: dict[str, list[str]] | None,
    tables: dict[str, MappingTable] | None,
    mapper: Mapper | None = None,
) -> Callable[[str], str]:
    """Value → text: [list:…], [map:…] or automatic mapping (in that order)."""

    def resolve(value: str) -> str:
        m = LIST_RE.match(value)
        if m:
            return expand_list(m, lists)
        m = MAP_RE.match(value)
        if m:
            mid, key = m.group(1), m.group(2).strip()
            if tables is None or mid not in tables:
                raise LocalizedError("map_missing", id=mid)
            return tables[mid].lookup.get(norm_key(key), key)
        return mapper.apply(value) if mapper else value

    return resolve


def render(
    layout: Layout,
    values: list[str],
    colors: list[int],
    center: bool,
    resolve: Callable[[str], str] | None = None,
) -> list[str]:
    """Layout + values → board rows in FiestaBoard markup."""
    filled: dict[tuple[int, int], str] = {}  # (row, slot) → finished text
    for num, occurrences in layout.slots.items():
        raw = values[num - 1] if num - 1 < len(values) else ""
        raw = (resolve(str(raw)) if resolve else str(raw)).replace("\\n", "\n")
        text = normalize(raw)
        if len(occurrences) == 1:
            row, seg = occurrences[0]
            filled[(row, num)] = align(single_line(text, seg.width), seg.width, seg.align)
            continue
        widths = [seg.width for _, seg in occurrences]
        lines = wrap_block(text, widths)
        if center:
            lines = [""] * ((len(widths) - len(lines)) // 2) + lines
        for i, (row, seg) in enumerate(occurrences):
            part = lines[i] if i < len(lines) else ""
            filled[(row, num)] = align(part[: seg.width], seg.width, seg.align)

    out = []
    for r, segs in enumerate(layout.rows):
        parts = []
        for s in segs:
            if s.kind == "fixed":
                parts.append(s.text)
            elif s.kind == "pcolor":
                code = colors[(s.pidx - 1) % len(colors)] if colors else 0
                parts.append(f"{{{code}}}" if code else " ")
            else:
                parts.append(filled[(r, s.slot)])
        out.append("".join(parts))
    return out


# ═════════════════════════════════════════════════════════════════════════════
# Plugin
# ═════════════════════════════════════════════════════════════════════════════

PLUGIN_ID = "preset_manager"
LIBRARY_ID = "library_manager"
DEFAULT_DEVICE = "vestaboard_flagship"
# BoardContext.device_type → device model id used in Library Manager's Pixelart
BOARD_DEVICES = {"flagship": "vestaboard_flagship", "note": "vestaboard_note"}
# Devices that have Pixelart (a pixelart request goes to these)
ART_DEVICES = list(BOARD_DEVICES.values())
DEVICE_LABELS = {
    "vestaboard_flagship": "Vestaboard Flagship",
    "vestaboard_note": "Vestaboard Note",
    "lametric_time": "LaMetric TIME",
}


def default_align(device: str) -> str:
    return "c" if device in CENTRED_DEVICES else "l"


def data_dir() -> Path:
    return get_data_dir() / PLUGIN_ID


def state_path() -> Path:
    return data_dir() / "state.json"


def load_states(raw: Any) -> tuple[dict[str, dict[str, Any]], str | None]:
    """state.json → (state per device, device received last).

    Since 0.5.5 the file is {"devices": {<device>: state}, "last": <device>}; an older file
    holds one state, which is taken as its device's (pixelart: every Vestaboard's).
    """
    if not isinstance(raw, dict):
        return {}, None
    if isinstance(raw.get("devices"), dict):
        states = {d: s for d, s in raw["devices"].items() if d in DEVICES and isinstance(s, dict)}
        last = raw.get("last")
        return states, last if last in states else None
    if not raw.get("lines") and raw.get("type") != "pixelart":
        return {}, None
    devices = [raw["device"]] if raw.get("device") in DEVICES else ART_DEVICES
    return {d: dict(raw) for d in devices}, devices[0]


def load_shown(raw: Any) -> dict[str, dict[str, Any]]:
    """state.json → what each board showed last (since 0.5.7, key "boards")."""
    boards = raw.get("boards") if isinstance(raw, dict) else None
    if not isinstance(boards, dict):
        return {}
    return {str(k): v for k, v in boards.items() if isinstance(v, dict)}


def board_identity(board: Any) -> dict[str, str]:
    """Board key plus, where the board object has them, its API id and name."""
    ident = {"board_key": str(getattr(board, "key", "") or "")}
    for attr in ("id", "name"):
        value = getattr(board, attr, None)
        if value not in (None, ""):
            ident[f"board_{attr}"] = str(value)
    return ident


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_library(name: str) -> dict[str, Any] | None:
    try:
        return json.loads((get_data_dir() / LIBRARY_ID / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_lists() -> dict[str, list[str]] | None:
    """Lists from Library Manager or None."""
    data = _read_library("lists.json")
    try:
        return {x["id"]: list(x.get("entries") or []) for x in data["lists"]} if data else None
    except (KeyError, TypeError):
        return None


def load_pixelart() -> list[dict[str, Any]] | None:
    """Pixelart from Library Manager or None."""
    data = _read_library("pixelart.json")
    try:
        return [a for a in data["pixelart"] if isinstance(a, dict) and a.get("id")] if data else None
    except (KeyError, TypeError):
        return None


def art_pool(arts: list[dict[str, Any]], category: str, skip: set[str], device: str | None = None) -> list[dict[str, Any]]:
    """Pixelart matching category/exclude (and device, if given)."""
    return [
        a for a in arts
        if (device is None or a.get("device") == device)
        and a["id"] not in skip
        and (not category or category in (a.get("categories") or []))
    ]


def art_lines(codes: list[list[int]]) -> list[str]:
    """Character codes → board rows in FiestaBoard markup."""
    return [characters_to_message([row]) for row in codes]


def load_mappings() -> dict[str, MappingTable] | None:
    """Mappings from Library Manager or None."""
    data = _read_library("mappings.json")
    try:
        return make_tables(data["mappings"]) if data else None
    except (KeyError, TypeError, ValueError):
        return None


def _icon_or_none(raw: Any) -> str | None:
    try:
        return lametric_icon(raw)
    except ValueError:
        return None


class PresetManagerPlugin(PluginBase):
    def __init__(self, manifest: dict[str, Any]):
        super().__init__(manifest)
        self._lock = threading.Lock()
        self._states: dict[str, dict[str, Any]] = {}  # device → last preset / art request
        self._last: str | None = None  # device received last (for requests without a board)
        self._picks: dict[str, str] = {}  # board key → art ID drawn for {"art": "random"}
        self._shown: dict[str, dict[str, Any]] = {}  # board key → what this board showed last
        try:
            raw = json.loads(state_path().read_text(encoding="utf-8"))
            self._states, self._last = load_states(raw)
            self._shown = load_shown(raw)
        except (OSError, ValueError):
            pass

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def lang(self) -> str:
        return lang_of(self.config)

    # --- Configuration --------------------------------------------------------

    def _presets(self, config: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
        result = {}
        for p in (config if config is not None else self.config).get("presets") or []:
            if isinstance(p, dict) and isinstance(p.get("key"), str):
                result.setdefault(p["key"].strip(), p)
        return result

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        errors = list(super().validate_config(config) or [])
        lang = lang_of(config)
        seen: set[str] = set()
        for i, p in enumerate(config.get("presets") or [], start=1):
            if not isinstance(p, dict):
                errors.append(tr(lang, "preset_invalid", i=i))
                continue
            key = str(p.get("key") or "").strip()
            label = f"Preset '{key}'" if key else f"Preset {i}"
            if not KEY_RE.match(key):
                errors.append(tr(lang, "invalid_key", label=label))
            elif key in seen:
                errors.append(tr(lang, "dup_key", label=label))
            seen.add(key)
            mode = p.get("mapping_mode") or "value"
            if mode not in MAPPING_MODES:
                errors.append(tr(lang, "unknown_mode", label=label, mode=mode))
            if p.get("mappings") is not None and not isinstance(p.get("mappings"), list):
                errors.append(tr(lang, "bad_mappings", label=label))
            device = p.get("device") or DEFAULT_DEVICE
            if device not in DEVICES:
                errors.append(tr(lang, "unknown_device", label=label, device=device))
                continue
            try:
                parse_layout(p.get("layout") or "", *DEVICES[device], default_align(device))
            except LayoutError as exc:
                errors.append(f"{label}: {exc.text(lang)}")
            try:
                lametric_icon(p.get("lametric_icon"))
            except ValueError:
                errors.append(tr(lang, "bad_icon", label=label))
            try:
                parse_colors(p.get("colors"))
            except LocalizedError as exc:
                errors.append(f"{label}: {exc.text(lang)}")
        return errors

    def on_config_change(self, old_config: dict[str, Any], new_config: dict[str, Any]) -> None:
        super().on_config_change(old_config, new_config)
        try:
            write_json(
                data_dir() / "presets.json",
                {
                    "version": 1,
                    "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "presets": list(self._presets(new_config).values()),
                },
            )
        except OSError as exc:
            logger.error("%s: could not write presets.json: %s", PLUGIN_ID, exc)

    # --- Mapping picker -------------------------------------------------------

    def get_options(self, request: OptionsRequest) -> list[Option]:
        if request.options_id != "mappings":
            raise NotImplementedError(request.options_id)
        tables = load_mappings()
        if not tables:
            raise OptionsUnavailable(tr(self.lang, "opt_unavailable"))
        options = [Option(value=ALL_MAPPINGS, label=tr(self.lang, "opt_all"))]
        for tid, table in tables.items():
            options.append(
                Option(value=tid, label=table.name, description=f"{tid} · {tr(self.lang, 'opt_entries', n=len(table.pairs))}")
            )
        return options

    # --- receive --------------------------------------------------------------

    def receive_payload(self, payload: dict[str, Any], headers: dict[str, str], raw_body: bytes = b"") -> None:
        if "art" in payload:
            self._receive_art(payload)
            return
        lang = self.lang
        key = payload.get("key")
        values = payload.get("vars", [])
        if not isinstance(key, str):
            raise ValueError(tr(lang, "expected_payload"))
        if not isinstance(values, list):
            raise ValueError(tr(lang, "vars_list"))
        preset = self._presets().get(key.strip())
        if preset is None:
            raise ValueError(tr(lang, "unknown_preset", key=key))

        device = preset.get("device") or DEFAULT_DEVICE
        rows, cols = DEVICES[device]
        tables = load_mappings()
        selected = [str(s) for s in preset.get("mappings") or []]
        mapper = Mapper(tables, selected, preset.get("mapping_mode") or "value") if tables and selected else None
        try:
            layout = parse_layout(preset.get("layout") or "", rows, cols, default_align(device))
            colors = parse_colors(payload["colors"]) if payload.get("colors") else parse_colors(preset.get("colors"))
            lines = render(
                layout,
                ["" if v is None else str(v) for v in values],
                colors,
                bool(preset.get("center_vertically", True)),
                make_resolver(load_lists(), tables, mapper),
            )
        except LayoutError as exc:
            raise ValueError(tr(lang, "layout_of", key=key, err=exc.text(lang))) from exc
        except LocalizedError as exc:
            raise ValueError(exc.text(lang)) from exc

        self._store(
            [device],
            {
                "type": "preset",
                "key": key.strip(),
                "name": str(preset.get("name") or key.strip()),
                "device": device,
                "vars": values,
                "colors": colors,
                "lines": lines,
                "icon": _icon_or_none(preset.get("lametric_icon")),
            }
        )

    def _receive_art(self, payload: dict[str, Any]) -> None:
        """{"art": "<id>"} or {"art": "random", "category": "…", "exclude": [...]}.

        Only checks that something matches and stores the request; the variant
        for the board's device is picked in fetch_data.
        """
        lang = self.lang
        wanted = payload.get("art")
        exclude = payload.get("exclude") or []
        if not isinstance(wanted, str) or not wanted.strip() or not isinstance(exclude, list):
            raise ValueError(tr(lang, "art_payload"))
        arts = load_pixelart()
        if not arts:
            raise ValueError(tr(lang, "art_library"))
        wanted = wanted.strip()
        if wanted.lower() == "random":
            category = str(payload.get("category") or "").strip().lower()
            skip = sorted({str(e).strip() for e in exclude})
            if not art_pool(arts, category, set(skip)):
                raise ValueError(tr(lang, "art_none", category=category))
            state = {"type": "pixelart", "art": "random", "key": "random", "name": "random",
                     "category": category, "exclude": skip}
        else:
            art = next((a for a in arts if a["id"] == wanted), None)
            if art is None:
                raise ValueError(tr(lang, "art_missing", id=wanted))
            state = {"type": "pixelart", "art": art["id"], "key": art["id"], "name": str(art.get("name") or art["id"])}
        with self._lock:
            self._picks = {}
        self._store(ART_DEVICES, state)

    def _store(self, devices: list[str], state: dict[str, Any]) -> None:
        """*state* becomes the current content of *devices*; the other devices keep theirs."""
        state["timestamp"] = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock:
            for device in devices:
                self._states[device] = {**state, "device": device} if state.get("type") == "pixelart" else state
            self._last = devices[0]
        self._save()
        self.clear_cache()
        logger.info("%s: rendered %s %s", PLUGIN_ID, state.get("type"), state.get("key"))

    def _save(self) -> None:
        with self._lock:
            payload = {"last": self._last, "devices": dict(self._states), "boards": dict(self._shown)}
        try:
            write_json(state_path(), payload)
        except OSError as exc:
            logger.error("%s: could not save state: %s", PLUGIN_ID, exc)

    def _remember_shown(self, shown: dict[str, Any]) -> None:
        """Note what the current board shows; saved only when it changed."""
        ident = board_identity(self.board)
        entry = {**ident, **{k: shown.get(k, "") for k in ("type", "key", "name", "timestamp")}}
        with self._lock:
            old = self._shown.get(ident["board_key"])
            if old is not None and all(old.get(k) == v for k, v in entry.items()):
                return
            entry["shown_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            self._shown[ident["board_key"]] = entry
        self._save()

    # --- Display --------------------------------------------------------------

    def _resolve_art(self, state: dict[str, Any]) -> dict[str, Any]:
        """Stored art request → variant for the board's device (random: drawn once per board)."""
        lang = self.lang
        board = self.board
        if board is None:
            device, board_key = DEFAULT_DEVICE, "default"
        else:
            device = BOARD_DEVICES.get(board.device_type)
            board_key = str(board.key)
            if device is None:
                raise ValueError(tr(lang, "art_device", device=board.device_type))
        label = DEVICE_LABELS.get(device, device)
        arts = load_pixelart()
        if not arts:
            raise ValueError(tr(lang, "art_library"))
        wanted = state["art"]
        if wanted == "random":
            with self._lock:
                picked = self._picks.get(board_key)
                if board is None and picked is None and self._picks:
                    # No board (e.g. GET /v1/plugins/preset_manager/data): report the latest
                    # pick instead of drawing a new one, so callers learn what is shown.
                    picked = next(reversed(self._picks.values()))
            art = next((a for a in arts if a["id"] == picked and a.get("device") == device), None)
            if art is None:
                pool = art_pool(arts, state.get("category") or "", set(state.get("exclude") or []), device)
                if not pool:
                    raise ValueError(tr(lang, "art_none_device", device=label, category=state.get("category") or ""))
                art = random.choice(pool)
                with self._lock:
                    self._picks[board_key] = art["id"]
        else:
            art = next((a for a in arts if a["id"] == wanted and a.get("device") == device), None)
            if art is None:
                raise ValueError(tr(lang, "art_no_variant", id=wanted, device=label))
        return {
            **state,
            "key": art["id"],
            "name": str(art.get("name") or art["id"]),
            "device": device,
            "lines": art_lines(art["codes"]),
        }

    def _board_device(self) -> str | None:
        """The board's device model: Vestaboard by type, others by display model or size."""
        board = self.board
        device = BOARD_DEVICES.get(board.device_type)
        if device:
            return device
        model = getattr(getattr(board, "display", None), "device_model", None)
        if model in DEVICES:
            return model
        return next((d for d, size in DEVICES.items() if size == (board.rows, board.cols)), None)

    def fetch_data(self) -> PluginResult:
        with self._lock:
            if self.board is None:
                device = self._last
            else:
                device = self._board_device()
                if device is None:  # unknown board: show the latest, the size check explains
                    device = self._last
            state = dict(self._states[device]) if device in self._states else None
        if not state:
            return PluginResult(available=False, error=tr(self.lang, "no_state"))
        if state.get("type") == "pixelart" and "art" in state:
            try:
                state = self._resolve_art(state)
            except ValueError as exc:
                return PluginResult(available=False, error=str(exc))
        rows, cols = DEVICES.get(state.get("device"), DEVICES[DEFAULT_DEVICE])
        if self.board is not None and (self.board.rows, self.board.cols) != (rows, cols):
            return PluginResult(
                available=False,
                error=tr(
                    self.lang, "wrong_size", key=state["key"], rows=rows, cols=cols,
                    brows=self.board.rows, bcols=self.board.cols,
                ),
            )
        data = {
            "type": state.get("type", "preset"),
            "key": state["key"],
            "name": state.get("name", state["key"]),
            "timestamp": state.get("timestamp", ""),
            "icon": state.get("icon") or "",
        }
        if self.board is not None:
            self._remember_shown(data)
        else:
            with self._lock:
                data["boards"] = [dict(v) for v in self._shown.values()]
        return PluginResult(
            available=True,
            data=data,
            formatted_lines=list(state["lines"]),
        )
