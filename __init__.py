"""Preset Manager – presets with a fixed layout and slots.

Flow:
    1. POST /v1/plugins/preset_manager/receive  {"key": "...", "vars": [...], "colors": [...]}
       → renders immediately and stores the result (survives restarts)
    2. POST /v1/boards/primary/message          {"plugin_id": "preset_manager"}

Layout syntax: see the legend in the settings form (manifest.json).
Other plugins read ``<data>/preset_manager/presets.json``.
Lists come from the Library Manager plugin (``<data>/library_manager/lists.json``).
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.paths import get_data_dir
from src.plugins.base import PluginBase, PluginResult

logger = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════════════
# Render core (deliberately free of FiestaBoard dependencies)
# ═════════════════════════════════════════════════════════════════════════════

DEVICES: dict[str, tuple[int, int]] = {
    "vestaboard_flagship": (6, 22),
}

COLOR_NAMES = {
    "red": 63, "orange": 64, "yellow": 65, "green": 66, "blue": 67,
    "violet": 68, "purple": 68, "white": 69, "black": 70, "filled": 71,
    "blank": 0,
}
ELLIPSIS = "..."
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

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
PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")


class LayoutError(ValueError):
    pass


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


def parse_layout(raw: str, rows: int, cols: int) -> Layout:
    lines = (raw or "").replace("\r\n", "\n").split("\n")
    while lines and lines[-1] == "" and len(lines) > rows:
        lines.pop()
    if len(lines) > rows:
        raise LayoutError(f"{len(lines)} rows, at most {rows} allowed")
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
                seg = Segment("slot", slot=int(m.group("snum")), width=width, align=(m.group("salign") or "l").lower())
                if width == 0:
                    if open_slot is not None:
                        raise LayoutError(f"Row {r + 1}: only one slot without width per row")
                    open_slot = seg
                segs.append(seg)
            else:
                ch = normalize(m.group("char"))
                for c in ch or " ":  # Ä → AE takes 2 tiles, unknown → blank
                    segs.append(Segment("fixed", text=c))
        used = sum(1 if s.kind != "slot" else s.width for s in segs)
        if open_slot is not None:
            if used >= cols:
                raise LayoutError(f"Row {r + 1}: no room for slot [{open_slot.slot}]")
            open_slot.width = cols - used
            used = cols
        if used > cols:
            raise LayoutError(f"Row {r + 1}: {used} tiles, at most {cols} allowed")
        if any(s.kind == "slot" and s.width < 1 for s in segs):
            raise LayoutError(f"Row {r + 1}: slot with width 0")
        nums = [s.slot for s in segs if s.kind == "slot"]
        if len(nums) != len(set(nums)):
            raise LayoutError(f"Row {r + 1}: the same slot appears twice in one row")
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
            raise ValueError(f"Unknown colour: {item}")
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


def expand_list(value: str, lists: dict[str, list[str]] | None) -> str:
    """'[list:id|a|b]' → random entry with {1}=a, {2}=b; otherwise unchanged."""
    m = LIST_RE.match(value)
    if not m:
        return value
    lid = m.group(1)
    if lists is None or lid not in lists:
        raise ValueError(f"List '{lid}' not found (is Library Manager enabled and saved?)")
    entries = lists[lid]
    if not entries:
        raise ValueError(f"List '{lid}' is empty")
    args = m.group(2).split("|")[1:] if m.group(2) else []
    entry = random.choice(entries)

    def repl(pm: re.Match) -> str:
        i = int(pm.group(1)) - 1
        return args[i] if 0 <= i < len(args) else ""

    return PLACEHOLDER_RE.sub(repl, entry)


def render(
    layout: Layout,
    values: list[str],
    colors: list[int],
    center: bool,
    lists: dict[str, list[str]] | None = None,
) -> list[str]:
    """Layout + values → board rows in FiestaBoard markup."""
    filled: dict[tuple[int, int], str] = {}  # (row, slot) → finished text
    for num, occurrences in layout.slots.items():
        raw = values[num - 1] if num - 1 < len(values) else ""
        raw = expand_list(str(raw), lists).replace("\\n", "\n")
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


def data_dir() -> Path:
    return get_data_dir() / PLUGIN_ID


def state_path() -> Path:
    return data_dir() / "state.json"


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_lists() -> dict[str, list[str]] | None:
    """Lists from Library Manager (<data>/library_manager/lists.json) or None."""
    try:
        data = json.loads((get_data_dir() / LIBRARY_ID / "lists.json").read_text(encoding="utf-8"))
        return {x["id"]: list(x.get("entries") or []) for x in data.get("lists", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class PresetManagerPlugin(PluginBase):
    def __init__(self, manifest: dict[str, Any]):
        super().__init__(manifest)
        self._lock = threading.Lock()
        self._state: dict[str, Any] | None = None
        try:
            self._state = json.loads(state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._state = None

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    # --- Configuration --------------------------------------------------------

    def _presets(self, config: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
        result = {}
        for p in (config if config is not None else self.config).get("presets") or []:
            if isinstance(p, dict) and isinstance(p.get("key"), str):
                result.setdefault(p["key"].strip(), p)
        return result

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        errors = list(super().validate_config(config) or [])
        seen: set[str] = set()
        for i, p in enumerate(config.get("presets") or [], start=1):
            if not isinstance(p, dict):
                errors.append(f"Preset {i}: invalid")
                continue
            key = str(p.get("key") or "").strip()
            label = f"Preset '{key}'" if key else f"Preset {i}"
            if not KEY_RE.match(key):
                errors.append(f"{label}: invalid key (lowercase letters, digits, - and _)")
            elif key in seen:
                errors.append(f"{label}: key is used twice")
            seen.add(key)
            device = p.get("device") or DEFAULT_DEVICE
            if device not in DEVICES:
                errors.append(f"{label}: unknown device {device}")
                continue
            try:
                parse_layout(p.get("layout") or "", *DEVICES[device])
            except LayoutError as exc:
                errors.append(f"{label}: {exc}")
            try:
                parse_colors(p.get("colors"))
            except ValueError as exc:
                errors.append(f"{label}: {exc}")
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

    # --- receive --------------------------------------------------------------

    def receive_payload(self, payload: dict[str, Any], headers: dict[str, str], raw_body: bytes = b"") -> None:
        key = payload.get("key")
        values = payload.get("vars", [])
        if not isinstance(key, str):
            raise ValueError('Expected: {"key": "<preset>", "vars": [...], "colors": [...]}')
        if not isinstance(values, list):
            raise ValueError("vars must be a list")
        preset = self._presets().get(key.strip())
        if preset is None:
            raise ValueError(f"Unknown preset: {key}")

        device = preset.get("device") or DEFAULT_DEVICE
        rows, cols = DEVICES[device]
        try:
            layout = parse_layout(preset.get("layout") or "", rows, cols)
            colors = parse_colors(payload["colors"]) if payload.get("colors") else parse_colors(preset.get("colors"))
            lines = render(
                layout,
                ["" if v is None else str(v) for v in values],
                colors,
                bool(preset.get("center_vertically", True)),
                load_lists(),
            )
        except LayoutError as exc:
            raise ValueError(f"Layout of '{key}': {exc}") from exc

        state = {
            "key": key.strip(),
            "device": device,
            "vars": values,
            "colors": colors,
            "lines": lines,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._state = state
        try:
            write_json(state_path(), state)
        except OSError as exc:
            logger.error("%s: could not save state: %s", PLUGIN_ID, exc)
        self.clear_cache()
        logger.info("%s: rendered %s", PLUGIN_ID, key)

    # --- Display --------------------------------------------------------------

    def fetch_data(self) -> PluginResult:
        with self._lock:
            state = dict(self._state) if self._state else None
        if not state:
            return PluginResult(available=False, error="No preset received yet (send one via receive)")
        rows, cols = DEVICES.get(state.get("device"), DEVICES[DEFAULT_DEVICE])
        if self.board is not None and (self.board.rows, self.board.cols) != (rows, cols):
            return PluginResult(
                available=False,
                error=f"Preset '{state['key']}' is for {rows}×{cols}, board is {self.board.rows}×{self.board.cols}",
            )
        return PluginResult(
            available=True,
            data={"key": state["key"], "timestamp": state.get("timestamp", "")},
            formatted_lines=list(state["lines"]),
        )
