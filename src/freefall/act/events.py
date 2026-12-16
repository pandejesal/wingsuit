"""Command -> list of OS input events. Pure, so dry-run and tests see exactly
what live mode would post."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field

from ..commands import Command
from .keys import KEY_CODES, MODIFIERS, flags_for
from .mapping import Mapping


def _on_windows() -> bool:
    return sys.platform == "win32"


_VK_NAMES: dict[str, int] | None = None
_VK_TRIED = False


def _vk_for(key: str | None) -> int | None:
    """Windows virtual-key code for a canonical key name (lazy, guarded)."""
    global _VK_NAMES, _VK_TRIED
    if not _VK_TRIED:
        _VK_TRIED = True
        try:
            from .windows import VK_NAMES

            _VK_NAMES = VK_NAMES
        except Exception:
            _VK_NAMES = None
    if key is None or _VK_NAMES is None:
        return None
    return _VK_NAMES.get(key)


@dataclass
class OSEvent:
    kind: str  # mouse_move | mouse_down | mouse_up | mouse_drag | key_down | key_up | scroll | unicode | sleep
    x: float | None = None
    y: float | None = None
    button: str = "left"
    click_state: int = 1
    keycode: int | None = None
    key: str | None = None
    flags: int = 0
    text: str | None = None
    dx: int = 0
    dy: int = 0
    ms: int = 0

    def describe(self) -> str:
        win = _on_windows()
        if self.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag"}:
            extra = f" {self.button}" if self.kind != "mouse_move" else ""
            cs = f" n={self.click_state}" if self.kind in {"mouse_down", "mouse_up"} and self.click_state > 1 else ""
            # CG modifier flags are macOS-only; never print them on Windows.
            fl = "" if win else (f" flags=0x{self.flags:x}" if self.flags else "")
            where = "cursor" if self.x is None or self.y is None else f"{self.x:.1f},{self.y:.1f}"
            return f"{self.kind}({where}){extra}{cs}{fl}"
        if self.kind in {"key_down", "key_up"}:
            name = self.key or "?"
            if win:
                # Report the VK code SendInput will use, never the mac keycode.
                vk = _vk_for(self.key)
                code = f"=0x{vk:02x}" if vk is not None else ""
                return f"{self.kind}({name}{code})"
            fl = f" flags=0x{self.flags:x}" if self.flags else ""
            code = f"=0x{self.keycode:02x}" if self.keycode is not None else ""
            return f"{self.kind}({name}{code}){fl}"
        if self.kind == "scroll":
            where = "cursor" if self.x is None or self.y is None else f"{self.x:.1f},{self.y:.1f}"
            return f"scroll({where} dx={self.dx} dy={self.dy})"
        if self.kind == "unicode":
            t = self.text or ""
            return f"unicode({t[:40]!r}{'...' if len(t) > 40 else ''})"
        if self.kind == "sleep":
            return f"sleep({self.ms or 0}ms)"
        if self.kind == "open":
            return f"open({self.text!r})" if self.text else "open"
        return self.kind


_BUTTON_ORDER = ("left", "right", "middle")


def _ordered_buttons(buttons: set[str]) -> list[str]:
    known = [b for b in _BUTTON_ORDER if b in buttons]
    return known + sorted(b for b in buttons if b not in _BUTTON_ORDER)


@dataclass
class HeldState:
    keys: list[str] = field(default_factory=list)  # in press order
    buttons: set[str] = field(default_factory=set)  # every mouse button currently down

    @property
    def button(self) -> str | None:
        """Primary held button (drag direction), or None. Legacy accessor."""
        ordered = _ordered_buttons(self.buttons)
        return ordered[0] if ordered else None

    @button.setter
    def button(self, value: str | None) -> None:
        self.buttons = {value} if value else set()

    def hold_button(self, button: str) -> None:
        self.buttons.add(button)

    def release_button(self, button: str | None = None) -> None:
        if button is None:
            self.buttons.clear()
        else:
            self.buttons.discard(button)

    @property
    def modifiers(self) -> list[str]:
        return [k for k in self.keys if k in MODIFIERS]

    @property
    def flags(self) -> int:
        return flags_for(self.modifiers)

    def describe(self) -> str:
        parts = list(self.keys)
        parts += [f"mouse:{b}" for b in _ordered_buttons(self.buttons)]
        return ", ".join(parts) if parts else "none"


# Pixels per scroll "line" in the screenshot space the model sees.
SCROLL_PX_PER_LINE = 40
TYPE_CHUNK = 20  # CGEventKeyboardSetUnicodeString handles up to 20 UTF-16 units


def text_chunks(text: str, size: int = TYPE_CHUNK) -> list[str]:
    """Split text into chunks that never separate a UTF-16 surrogate pair.

    Python strings may carry astral characters as one code point (never split)
    or as explicit surrogate pairs (JSON escapes like \\ud83d\\ude00). A pair
    split across chunks is sanitized per-chunk on Windows into two U+FFFD
    (verified: corrupts the character live). A chunk may therefore exceed
    ``size`` by one unit.
    """
    chunks: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        end = min(i + size, n)
        if (
            0 < end < n
            and "\ud800" <= text[end - 1] <= "\udbff"
            and "\udc00" <= text[end] <= "\udfff"
        ):
            end += 1
        chunks.append(text[i:end])
        i = end
    return chunks


def plan_events(cmd: Command, mapping: Mapping | None, held: HeldState) -> list[OSEvent]:
    """Translate one command. Mutates `held` for hold/release."""
    a = cmd.args
    f = held.flags
    v = cmd.verb
    if v == "el_point":
        raise ValueError("el_point needs a client guide overlay (element table); it cannot be executed locally")
    if v in {"move", "click", "double", "scroll", "drag", "el_press", "el_type", "el_focus"} and mapping is None:
        raise ValueError("pointer command without a frame mapping")

    if v == "move":
        x, y = mapping.to_global(a["x"], a["y"])
        if held.buttons:  # moving with a held button is a drag
            return [OSEvent("mouse_drag", x, y, button=held.button or "left", flags=f)]
        return [OSEvent("mouse_move", x, y, flags=f)]

    if v in {"el_press", "el_type", "el_focus"}:
        center = element_center(a.get("element"))
        if center is None:
            raise ValueError(f"{v} needs an element snapshot with x/y/w/h from the command")
        el = a.get("element") or {}
        if v in {"el_press", "el_type"} and isinstance(el, dict) and el.get("enabled") is False:
            raise ValueError(f"{v} target element is disabled")
        gx, gy = mapping.to_global(*center)
        evs = [
            OSEvent("mouse_move", gx, gy, flags=f),
            OSEvent("mouse_down", gx, gy, button="left", flags=f),
            OSEvent("mouse_up", gx, gy, button="left", flags=f),
        ]
        if v == "el_type":
            text = a.get("text") or ""
            if not text:
                raise ValueError("el_type needs text to type")
            for chunk in text_chunks(text, TYPE_CHUNK):
                evs.append(OSEvent("unicode", text=chunk, flags=f))
        return evs

    if v in {"click", "double"}:
        x, y = mapping.to_global(a["x"], a["y"])
        button = a.get("button", "left")
        count = 2 if v == "double" else a.get("count", 1)
        evs = [OSEvent("mouse_move", x, y, flags=f)]
        for n in range(1, count + 1):
            evs.append(OSEvent("mouse_down", x, y, button=button, click_state=n, flags=f))
            evs.append(OSEvent("mouse_up", x, y, button=button, click_state=n, flags=f))
        return evs

    if v == "drag":
        x1, y1 = mapping.to_global(a["x1"], a["y1"])
        x2, y2 = mapping.to_global(a["x2"], a["y2"])
        evs = [OSEvent("mouse_move", x1, y1, flags=f), OSEvent("mouse_down", x1, y1, flags=f), OSEvent("sleep", ms=50)]
        steps = 8
        for i in range(1, steps + 1):
            evs.append(OSEvent("mouse_drag", x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, flags=f))
            evs.append(OSEvent("sleep", ms=12))
        evs.append(OSEvent("mouse_up", x2, y2, flags=f))
        return evs

    if v == "scroll":
        x, y = mapping.to_global(a["x"], a["y"])
        # Model gives pixel deltas in screenshot space (positive dy = content moves
        # down the page, i.e. scroll down). CGEvent line units: negative = down.
        lines_y = -round(a["dy"] / SCROLL_PX_PER_LINE) if a["dy"] else 0
        lines_x = -round(a["dx"] / SCROLL_PX_PER_LINE) if a["dx"] else 0
        if a["dy"] and lines_y == 0:
            lines_y = -1 if a["dy"] > 0 else 1
        if a["dx"] and lines_x == 0:
            lines_x = -1 if a["dx"] > 0 else 1
        return [OSEvent("mouse_move", x, y, flags=f), OSEvent("scroll", x, y, dx=lines_x, dy=lines_y, flags=f)]

    if v == "type":
        text = a["text"]
        return [OSEvent("unicode", text=chunk, flags=f) for chunk in text_chunks(text, TYPE_CHUNK)]

    if v == "press":
        keys = a["keys"]
        mods = [k for k in keys if k in MODIFIERS]
        mains = [k for k in keys if k not in MODIFIERS] or []
        flags = f | flags_for(mods)
        evs = []
        acc = f
        for m in mods:
            acc |= flags_for([m])
            evs.append(OSEvent("key_down", keycode=KEY_CODES[m], key=m, flags=acc))
        for k in mains:
            evs.append(OSEvent("key_down", keycode=KEY_CODES[k], key=k, flags=flags))
            evs.append(OSEvent("key_up", keycode=KEY_CODES[k], key=k, flags=flags))
        for m in reversed(mods):
            acc &= ~flags_for([m]) | f
            evs.append(OSEvent("key_up", keycode=KEY_CODES[m], key=m, flags=acc))
        return evs

    if v == "hold" and a["key"] == "mouse":
        button = a.get("button", "left")
        if button in held.buttons:
            return []
        held.hold_button(button)
        return [OSEvent("mouse_down", button=button, flags=f)]

    if v == "release" and a["key"] == "mouse":
        if not held.buttons:
            return []
        released = _ordered_buttons(held.buttons)
        held.release_button()
        return [OSEvent("mouse_up", button=b, flags=f) for b in released]

    if v == "hold":
        k = a["key"]
        if k in held.keys:
            return []
        held.keys.append(k)
        return [OSEvent("key_down", keycode=KEY_CODES[k], key=k, flags=held.flags)]

    if v == "release":
        k = a["key"]
        if k == "all":
            return release_all(held)
        if k not in held.keys:
            return []
        held.keys.remove(k)
        return [OSEvent("key_up", keycode=KEY_CODES[k], key=k, flags=held.flags)]

    if v == "wait":
        return [OSEvent("sleep", ms=a["ms"])]

    return []  # say, done, note, task, inspect: no OS input


def element_center(element) -> tuple[float, float] | None:
    """Center of an element snapshot ({x, y, w, h} in frame pixels), or None
    when the snapshot is missing or has no usable geometry."""
    if not isinstance(element, dict):
        return None
    vals: list[float] = []
    for k in ("x", "y", "w", "h"):
        val = element.get(k)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        vals.append(float(val))
    x, y, w, h = vals
    if w <= 0 or h <= 0:
        return None
    return x + w / 2, y + h / 2


def release_all(held: HeldState) -> list[OSEvent]:
    evs = []
    for b in _ordered_buttons(held.buttons):
        evs.append(OSEvent("mouse_up", button=b))
    held.release_button()
    while held.keys:
        k = held.keys.pop()
        evs.append(OSEvent("key_up", keycode=KEY_CODES.get(k), key=k, flags=held.flags))
    return evs
