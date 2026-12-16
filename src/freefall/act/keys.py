"""Key names -> macOS virtual key codes (ANSI layout) and modifier flags.

Pure data, no pyobjc import, so the parser and tests can use it anywhere.

Canonical ``backspace`` owns macOS code 51 / Windows VK 0x08. On win32 the
literal ``delete`` key normalizes to ``forwarddelete`` (VK 0x2E) so the two
never collapse; on macOS ``delete`` keeps its historical code 51. The safety
gate is untouched by this rename: its Windows confirm combo is keyed on
``forwarddelete`` and its macOS combos on ``delete``.

Shifted-symbol policy (chosen): REJECT. ``press``/``hold`` accept only base
(unshifted) keys and named keys. A shifted glyph such as ``!`` or ``@`` does
not parse to ``shift+1`` secretly -- ``normalize_key`` returns None and the
command parser rejects the line with feedback, so the model retries with an
explicit ``shift+1`` or a ``type "!"`` unicode line. Legacy exception: ``+``
itself is a base OEM key in KEY_CODES (same code as ``=``), so ``press +``
parses to ``["+"]``.

Left/right modifier spellings and underscore forms (``arrow_left``,
``caps_lock``, ``control_l``, ``shift_r``, ...) normalize here so every
platform sees the same canonical names. ``windows`` is an alias for the
canonical ``cmd`` (the Win key on win32); ``altgr`` is the right Alt.
"""
from __future__ import annotations

import sys

KEY_CODES: dict[str, int] = {
    # letters
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32,
    "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    # digits
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
    # punctuation
    "=": 24, "+": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44,
    ".": 47, "`": 50,
    # named keys ("backspace" is canonical for mac 51; "delete" keeps 51 on
    # macOS only -- win32 normalize_key rewrites it to "forwarddelete")
    "return": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "help": 114, "capslock": 57,
    # PC keys with no macOS equivalent get unused codes (the Windows backend
    # maps by name to VK codes; the mac code only feeds event keycode fields):
    # insert 127, printscreen 104, numlock 110, scrolllock 112, pause 108, menu 66.
    "insert": 127, "printscreen": 104, "numlock": 110, "scrolllock": 112,
    "pause": 108, "menu": 66,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    # Apple extended-keyboard F13-F20 codes; F21-F24 have no macOS code.
    "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79,
    "f19": 80, "f20": 90, "f21": 93, "f22": 94, "f23": 95, "f24": 102,
    # Keypad (macOS kVK_Keypad* codes; separator has no macOS equivalent).
    "numpad0": 82, "numpad1": 83, "numpad2": 84, "numpad3": 85, "numpad4": 86,
    "numpad5": 87, "numpad6": 88, "numpad7": 89, "numpad8": 91, "numpad9": 92,
    "numpadmultiply": 67, "numpadadd": 69, "numpaddivide": 75,
    "numpadsubtract": 78, "numpaddecimal": 65, "numpadenter": 76, "numpadseparator": 71,
    "volumeup": 72, "volumedown": 73, "mute": 74,
    # modifiers
    "cmd": 55, "shift": 56, "option": 58, "control": 59, "fn": 63,
    "rightcmd": 54, "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
}

ALIASES: dict[str, str] = {
    "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "windows": "cmd", "⌘": "cmd",
    "rightwin": "rightcmd", "rightalt": "rightoption", "rightctrl": "rightcontrol",
    "alt": "option", "opt": "option", "⌥": "option",
    "ctrl": "control", "ctl": "control", "⌃": "control",
    "⇧": "shift",
    "enter": "return", "ret": "return", "↩": "return",
    "esc": "escape",
    # Canonical "backspace" owns mac 51 / VK 0x08; "del" stays forward delete.
    "bksp": "backspace", "del": "forwarddelete",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "spacebar": "space", "minus": "-", "equal": "=", "equals": "=", "comma": ",",
    "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'",
    "backtick": "`", "grave": "`", "plus": "+",
    "caps": "capslock",
    "ins": "insert",
    "prtsc": "printscreen", "prtscr": "printscreen", "prt_scr": "printscreen",
    "snapshot": "printscreen", "sysrq": "printscreen",
    "numlk": "numlock", "scrlk": "scrolllock",
    "break": "pause", "pausebreak": "pause",
    "contextmenu": "menu", "apps": "menu", "menukey": "menu", "application": "menu",
    # Left modifiers canonicalize to the base (left) modifier; right spellings
    # to the right* canonicals. Underscore X11 forms included.
    "ctrlleft": "control", "controlleft": "control", "leftctrl": "control",
    "leftcontrol": "control", "control_l": "control", "ctrl_l": "control",
    "left_ctrl": "control", "left_control": "control",
    "ctrlright": "rightcontrol", "controlright": "rightcontrol",
    "right_ctrl": "rightcontrol", "right_control": "rightcontrol",
    "control_r": "rightcontrol", "ctrl_r": "rightcontrol",
    "shiftleft": "shift", "leftshift": "shift", "shift_l": "shift", "left_shift": "shift",
    "shiftright": "rightshift", "shift_r": "rightshift", "right_shift": "rightshift",
    "altleft": "option", "leftalt": "option", "alt_l": "option", "left_alt": "option",
    "optionleft": "option", "leftoption": "option", "option_l": "option", "left_option": "option",
    "altright": "rightoption", "alt_r": "rightoption", "right_alt": "rightoption",
    "optionright": "rightoption", "right_option": "rightoption", "option_r": "rightoption",
    # AltGr is the right Alt on Windows (macOS has no AltGr; rightoption is it).
    "altgr": "rightoption",
    "winleft": "cmd", "leftwin": "cmd", "windowsleft": "cmd", "leftwindows": "cmd",
    "cmdleft": "cmd", "leftcmd": "cmd", "commandleft": "cmd", "leftcommand": "cmd",
    "cmd_l": "cmd", "win_l": "cmd", "windows_l": "cmd",
    "meta_l": "cmd", "super_l": "cmd", "command_l": "cmd",
    "winright": "rightcmd", "windowsright": "rightcmd", "rightwindows": "rightcmd",
    "cmdright": "rightcmd", "commandright": "rightcmd", "rightcommand": "rightcmd",
    "cmd_r": "rightcmd", "win_r": "rightcmd", "windows_r": "rightcmd",
    "meta_r": "rightcmd", "super_r": "rightcmd", "command_r": "rightcmd",
    # Keypad operators (kp_* / keypad* spellings; digit forms added below).
    "kpadd": "numpadadd", "kp_add": "numpadadd", "kpplus": "numpadadd", "keypadadd": "numpadadd",
    "kpsubtract": "numpadsubtract", "kp_subtract": "numpadsubtract", "kpminus": "numpadsubtract",
    "keypadsubtract": "numpadsubtract",
    "kpmultiply": "numpadmultiply", "kp_multiply": "numpadmultiply", "kptimes": "numpadmultiply",
    "keypadmultiply": "numpadmultiply",
    "kpdivide": "numpaddivide", "kp_divide": "numpaddivide", "kpslash": "numpaddivide",
    "keypaddivide": "numpaddivide",
    "kpdecimal": "numpaddecimal", "kp_decimal": "numpaddecimal", "kpdot": "numpaddecimal",
    "kpperiod": "numpaddecimal", "keypaddecimal": "numpaddecimal",
    "kpenter": "numpadenter", "kp_enter": "numpadenter", "keypadenter": "numpadenter",
    "kpseparator": "numpadseparator", "kp_separator": "numpadseparator", "kpcomma": "numpadseparator",
}
for _d in "0123456789":
    ALIASES.setdefault(f"kp{_d}", f"numpad{_d}")
    ALIASES.setdefault(f"kp_{_d}", f"numpad{_d}")
    ALIASES.setdefault(f"keypad{_d}", f"numpad{_d}")
del _d

MODIFIER_FLAGS: dict[str, int] = {
    "shift": 0x00020000,
    "control": 0x00040000,
    "option": 0x00080000,
    "cmd": 0x00100000,
    "fn": 0x00800000,
    "rightshift": 0x00020000,
    "rightcontrol": 0x00040000,
    "rightoption": 0x00080000,
    "rightcmd": 0x00100000,
}

MODIFIERS = frozenset(MODIFIER_FLAGS)


def normalize_key(name: str) -> str | None:
    """Return the canonical key name, or None if unknown.

    Shifted glyphs (! @ # ... other than the base OEM "+") are unknown here
    by policy -- see the module docstring. Underscore spellings resolve by
    stripping "_" as a fallback (caps_lock -> capslock, arrow_left ->
    arrowleft -> left); explicit alias entries win first (control_l).
    """
    k = name.strip().lower()
    if not k:
        return None
    if len(k) == 1 and k in KEY_CODES:
        return k
    # Keep the internal Quartz names stable across platforms. On Windows
    # the literal Delete key is forward delete, while Backspace (mac 51)
    # remains its own canonical key (VK 0x08), never forwarddelete.
    if sys.platform == "win32" and k == "delete":
        return "forwarddelete"
    cand = ALIASES.get(k)
    if cand is None and "_" in k:
        flat = k.replace("_", "")
        cand = ALIASES.get(flat, flat)
    cand = cand or k
    if cand in KEY_CODES:
        return cand
    # One more hop for alias chains (e.g. an alias pointing at an alias).
    cand = ALIASES.get(cand, cand)
    return cand if cand in KEY_CODES else None


def parse_combo(combo: str) -> list[str] | None:
    """"cmd+shift+t" -> ["cmd", "shift", "t"]; None if any key is unknown."""
    text = combo.strip()
    if text == "+":
        return ["+"]  # `press +` alone: the OEM plus/equal base key
    parts = [p for p in text.replace(" ", "").split("+")]
    # "cmd++" means cmd and "+"; treat empty trailing part as "+"
    if parts and parts[-1] == "" and text.endswith("++"):
        parts = parts[:-2] + ["+"]
    keys: list[str] = []
    for p in parts:
        if not p:
            return None
        n = normalize_key(p)
        if n is None:
            return None
        keys.append(n)
    return keys or None


def flags_for(keys: list[str] | set[str]) -> int:
    f = 0
    for k in keys:
        f |= MODIFIER_FLAGS.get(k, 0)
    return f
