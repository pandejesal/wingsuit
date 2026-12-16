"""Key alias/VK batch, backspace ownership, windows.py hardening, Mapping.

Fake dispatcher only: nothing here calls SendInput or posts real input.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from freefall.act import keys, mapping, windows
from freefall.act.events import HeldState, OSEvent, plan_events
from freefall.commands import Command, Rejected, parse_line
from freefall.safety import gate
from freefall.types import DisplayGeometry, Frame


@pytest.fixture(autouse=True)
def win32_keys(monkeypatch):
    """Most assertions here are win32 semantics; patch the platform views."""
    for module in (keys, gate):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setattr(windows, "time", SimpleNamespace(sleep=lambda _s: None))
    monkeypatch.setattr(windows, "ensure_dpi_aware", lambda: None)
    instance = windows.WindowsBackend.__new__(windows.WindowsBackend)
    instance._user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, mode: 30)
    instance._virtual_screen = lambda: (0, 0, 1920, 1080)
    sent: list = []
    instance._dispatch = sent.append
    return instance, sent


def signed32(value: int) -> int:
    return value - (1 << 32) if value >= (1 << 31) else value


# --- left/right + underscore aliases -------------------------------------

@pytest.mark.parametrize("alias,canonical", [
    ("ctrlleft", "control"), ("controlleft", "control"), ("leftctrl", "control"),
    ("leftcontrol", "control"), ("control_l", "control"), ("ctrl_l", "control"),
    ("left_ctrl", "control"), ("ctrlright", "rightcontrol"),
    ("controlright", "rightcontrol"), ("rightctrl", "rightcontrol"),
    ("control_r", "rightcontrol"), ("ctrl_r", "rightcontrol"),
    ("shiftleft", "shift"), ("leftshift", "shift"), ("shift_l", "shift"),
    ("shiftright", "rightshift"), ("shift_r", "rightshift"), ("rightshift", "rightshift"),
    ("altleft", "option"), ("leftalt", "option"), ("alt_l", "option"),
    ("altright", "rightoption"), ("alt_r", "rightoption"), ("rightalt", "rightoption"),
    ("winleft", "cmd"), ("leftwin", "cmd"), ("windowsleft", "cmd"), ("cmd_l", "cmd"),
    ("windows", "cmd"), ("winright", "rightcmd"), ("cmd_r", "rightcmd"),
    ("altgr", "rightoption"),
    ("arrow_left", "left"), ("arrow_right", "right"), ("arrow_up", "up"), ("arrow_down", "down"),
    ("caps_lock", "capslock"), ("page_up", "pageup"), ("page_down", "pagedown"),
    ("scroll_lock", "scrolllock"), ("num_lock", "numlock"), ("print_screen", "printscreen"),
])
def test_modifier_and_underscore_aliases(alias, canonical):
    assert keys.normalize_key(alias) == canonical
    assert keys.parse_combo(f"{alias}+a") == [canonical, "a"]


def test_windows_alias_is_cmd():
    assert keys.normalize_key("windows") == "cmd"
    assert keys.parse_combo("windows+r") == ["cmd", "r"]


# --- new named keys -------------------------------------------------------

@pytest.mark.parametrize("alias,canonical,vk", [
    ("insert", "insert", 0x2D), ("ins", "insert", 0x2D),
    ("printscreen", "printscreen", 0x2C), ("prtsc", "printscreen", 0x2C),
    ("numlock", "numlock", 0x90), ("scrolllock", "scrolllock", 0x91),
    ("pause", "pause", 0x13), ("break", "pause", 0x13),
    ("menu", "menu", 0x5D), ("contextmenu", "menu", 0x5D),
    ("f13", "f13", 0x7C), ("f24", "f24", 0x87),
    ("numpad0", "numpad0", 0x60), ("numpad9", "numpad9", 0x69),
    ("kp_0", "numpad0", 0x60), ("kp9", "numpad9", 0x69), ("kp_5", "numpad5", 0x65),
    ("kp_add", "numpadadd", 0x6B), ("kp_subtract", "numpadsubtract", 0x6D),
    ("kp_multiply", "numpadmultiply", 0x6A), ("kp_divide", "numpaddivide", 0x6F),
    ("kp_decimal", "numpaddecimal", 0x6E), ("kp_enter", "numpadenter", 0x0D),
    ("numpadenter", "numpadenter", 0x0D), ("altgr", "rightoption", 0xA5),
])
def test_new_keys_normalize_and_map_to_vk(alias, canonical, vk):
    assert keys.normalize_key(alias) == canonical
    assert windows.VK_NAMES[canonical] == vk
    assert canonical in keys.KEY_CODES  # plan_events indexes KEY_CODES by name


def test_every_canonical_key_but_fn_has_a_vk():
    # Coverage assertion (new-file style): events look names up in KEY_CODES
    # and the windows backend in VK_NAMES, so the sets must line up.
    assert set(keys.KEY_CODES) - set(windows.VK_NAMES) == {"fn"}


def test_new_keys_plan_without_keyerror():
    for name in ("insert", "printscreen", "numlock", "scrolllock", "pause", "menu",
                 "f13", "f24", "numpad5", "kp_enter", "numpadadd"):
        evs = plan_events(parse_line(f"press {name}"), None, HeldState())
        assert {e.key for e in evs} == {keys.normalize_key(name)}
        assert all(e.keycode == keys.KEY_CODES[e.key] for e in evs)


# --- canonical backspace --------------------------------------------------

def test_backspace_owns_mac51_and_vk08_on_win32():
    assert keys.normalize_key("backspace") == "backspace"
    assert keys.KEY_CODES["backspace"] == 51
    assert windows.VK_NAMES["backspace"] == 0x08
    assert keys.normalize_key("bksp") == "backspace"


def test_win32_delete_is_forwarddelete_not_backspace():
    assert keys.normalize_key("delete") == "forwarddelete"
    assert windows.VK_NAMES[keys.normalize_key("delete")] == 0x2E
    assert keys.normalize_key("del") == "forwarddelete"
    assert keys.parse_combo("shift+delete") == ["shift", "forwarddelete"]


def test_backspace_and_delete_plan_to_distinct_vks():
    for line, vk in (("press delete", 0x2E), ("press backspace", 0x08)):
        evs = plan_events(parse_line(line), None, HeldState())
        assert [windows.VK_NAMES[e.key] for e in evs] == [vk, vk]


def test_gate_confirm_intact_for_shift_delete_only():
    # Gate file untouched: shift+delete (forwarddelete on win32) confirms,
    # shift+backspace is ordinary editing and does not.
    verdict = gate.SafetyGate().rule_check(parse_line("press shift+delete"))
    assert verdict is not None and verdict.action == "confirm"
    assert gate.SafetyGate().rule_check(parse_line("press shift+backspace")) is None


def test_mac_delete_and_backspace_share_code_51(monkeypatch):
    monkeypatch.setattr(keys, "sys", SimpleNamespace(platform="darwin"))
    assert keys.normalize_key("delete") == "delete"
    assert keys.normalize_key("backspace") == "backspace"
    assert keys.KEY_CODES[keys.normalize_key("delete")] == 51


# --- shifted-symbol policy: REJECT (documented in keys.py) ----------------

@pytest.mark.parametrize("glyph", ["!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "~", "?"])
def test_shifted_glyphs_rejected(glyph):
    assert keys.normalize_key(glyph) is None
    assert keys.parse_combo(glyph) is None
    assert keys.parse_combo(f"shift+{glyph}") is None
    assert isinstance(parse_line(f"press {glyph}"), Rejected)


def test_explicit_shift_base_still_works():
    assert keys.parse_combo("shift+1") == ["shift", "1"]
    assert parse_line("press shift+1").args == {"keys": ["shift", "1"]}


# --- press + alone ---------------------------------------------------------

def test_press_plus_alone_works():
    assert keys.parse_combo("+") == ["+"]
    assert parse_line("press +").args == {"keys": ["+"]}
    evs = plan_events(parse_line("press +"), None, HeldState())
    assert [(e.kind, e.key) for e in evs] == [("key_down", "+"), ("key_up", "+")]
    assert keys.parse_combo("cmd++") == ["cmd", "+"]
    assert keys.parse_combo("cmd+plus") == ["cmd", "+"]


def test_press_plus_posts_oem_plus_vk(backend):
    b, sent = backend
    b.post(OSEvent("key_down", key="+"))
    assert sent[-1][0].ki.wVk == 0xBB


# --- backend: extended flags ------------------------------------------------

@pytest.mark.parametrize("key,vk", [
    ("insert", 0x2D), ("printscreen", 0x2C), ("numlock", 0x90), ("scrolllock", 0x91),
    ("pause", 0x13), ("menu", 0x5D), ("numpadenter", 0x0D), ("rightoption", 0xA5),
    ("forwarddelete", 0x2E), ("numpaddivide", 0x6F),
])
def test_extended_keys_carry_extended_flag(backend, key, vk):
    b, sent = backend
    b.post(OSEvent("key_down", key=key))
    inp = sent[-1][0]
    assert inp.ki.wVk == vk
    assert inp.ki.dwFlags & windows.KEYEVENTF_EXTENDEDKEY
    b.post(OSEvent("key_up", key=key))
    assert sent[-1][0].ki.dwFlags & windows.KEYEVENTF_EXTENDEDKEY
    assert sent[-1][0].ki.dwFlags & windows.KEYEVENTF_KEYUP


@pytest.mark.parametrize("key", ["return", "a", "f13", "numpad5", "backspace", "space"])
def test_plain_keys_have_no_extended_flag(backend, key):
    b, sent = backend
    b.post(OSEvent("key_down", key=key))
    assert not sent[-1][0].ki.dwFlags & windows.KEYEVENTF_EXTENDEDKEY


def test_kp_enter_end_to_end_distinct_from_return(backend):
    b, sent = backend
    for line in ("press kp_enter", "press return"):
        for e in plan_events(parse_line(line), None, HeldState()):
            b.post(e)
    assert sent[0][0].ki.wVk == 0x0D and sent[0][0].ki.dwFlags & windows.KEYEVENTF_EXTENDEDKEY
    assert sent[2][0].ki.wVk == 0x0D and not sent[2][0].ki.dwFlags & windows.KEYEVENTF_EXTENDEDKEY


def test_altgr_chord_plans_to_rightoption():
    evs = plan_events(parse_line("press altgr+a"), None, HeldState())
    assert [(e.kind, e.key) for e in evs] == [
        ("key_down", "rightoption"), ("key_down", "a"),
        ("key_up", "a"), ("key_up", "rightoption"),
    ]


def test_hold_new_key_via_alias():
    held = HeldState()
    cmd = Command("hold", {"key": keys.normalize_key("kp_5")}, "hold kp_5")
    evs = plan_events(cmd, None, held)
    assert evs[0].key == "numpad5" and held.keys == ["numpad5"]


# --- backend: wheel chunking -------------------------------------------------

def test_wheel_chunks_helper():
    assert windows._wheel_chunks(0) == []
    assert windows._wheel_chunks(1200) == [1200]
    assert windows._wheel_chunks(-1201) == [-1200, -1]
    assert windows._wheel_chunks(3000) == [1200, 1200, 600]


def test_scroll_chunks_at_1200_per_event(backend):
    b, sent = backend
    b.post(OSEvent("scroll", dy=25))  # CG line units: +25 -> WHEEL +3000 (see test_windows_input sign convention)
    assert [signed32(i.mi.mouseData) for i in sent[-1]] == [1200, 1200, 600]
    b.post(OSEvent("scroll", dy=-25))
    assert [signed32(i.mi.mouseData) for i in sent[-1]] == [-1200, -1200, -600]
    b.post(OSEvent("scroll", dx=-15))  # 15 lines right = HWHEEL +1800
    assert [signed32(i.mi.mouseData) for i in sent[-1]] == [1200, 600]
    b.post(OSEvent("scroll", dy=3))  # small scroll stays a single event
    assert [signed32(i.mi.mouseData) for i in sent[-1]] == [360]
    assert all(abs(signed32(i.mi.mouseData)) <= 1200 for batch in sent for i in batch)


# --- backend: unicode hardening ----------------------------------------------

def test_sanitize_unicode_text():
    dirty = "a\x00\ud800b\ud83d\ude00\udc00c"
    assert windows.sanitize_unicode_text(dirty) == "a\ufffdb\U0001F600\ufffdc"
    assert windows.sanitize_unicode_text("\x00\x00") == ""
    assert windows.sanitize_unicode_text("plain\U0001F600") == "plain\U0001F600"


def test_unicode_post_survives_lone_surrogates_and_nuls(backend):
    b, sent = backend
    b.post(OSEvent("unicode", text="x\x00\ud800\U0001F600"))
    units = [i.ki.wScan for i in sent[-1]]
    expected = windows.sanitize_unicode_text("x\x00\ud800\U0001F600").encode("utf-16-le")
    assert units[::2] == [expected[i] | (expected[i + 1] << 8) for i in range(0, len(expected), 2)]
    assert 0 not in units
    b.post(OSEvent("unicode", text="\x00"))  # sanitizes to nothing: dispatched empty, no crash
    assert sent[-1] == []


# --- backend: DPI entry point ---------------------------------------------------

def test_post_calls_ensure_dpi_aware(backend, monkeypatch):
    b, _sent = backend
    calls: list = []
    monkeypatch.setattr(windows, "ensure_dpi_aware", lambda: calls.append(1))
    b.post(OSEvent("mouse_move", 1, 2))
    b.post(OSEvent("key_down", key="a"))
    b.post(OSEvent("unicode", text="x"))
    assert len(calls) == 3


# --- Mapping --------------------------------------------------------------------

def test_for_window_rect_dict_and_tuple():
    rect = {"left": 100, "top": 50, "width": 800, "height": 600}
    m = mapping.Mapping.for_window_rect(rect, 400, 300)
    assert (m.origin_x, m.origin_y, m.width_pt, m.height_pt) == (100.0, 50.0, 800.0, 600.0)
    assert m.to_global(0, 0) == (101.0, 51.0)
    assert m.to_global(399, 299) == (899.0, 649.0)
    assert mapping.Mapping.for_window_rect((100, 50, 800, 600), 400, 300) == m


@pytest.mark.parametrize("rect,shot", [
    ({"left": 0, "top": 0, "width": 0, "height": 10}, (10, 10)),
    ({"left": 0, "top": 0, "width": 10}, (10, 10)),
    ({"left": 0, "top": 0, "width": True, "height": 10}, (10, 10)),
    ({"left": 0, "top": 0, "width": 10.5, "height": 10}, (10, 10)),
    ((0, 0, 10, 10), (0, 10)),
    ((0, 0, 10), (10, 10)),
    (None, (10, 10)),
])
def test_for_window_rect_rejects_bad_rects(rect, shot):
    with pytest.raises(ValueError):
        mapping.Mapping.for_window_rect(rect, *shot)


def test_for_frame_without_display_errors_on_win32(monkeypatch):
    monkeypatch.setattr(mapping, "sys", SimpleNamespace(platform="win32"))
    frame = Frame(b"", 100, 100, 0.0, display=None)
    with pytest.raises(ValueError, match="display geometry"):
        mapping.Mapping.for_frame(frame)


def test_for_frame_without_display_legacy_fallback_off_win32(monkeypatch):
    monkeypatch.setattr(mapping, "sys", SimpleNamespace(platform="darwin"))
    frame = Frame(b"", 100, 100, 0.0, display=None)
    m = mapping.Mapping.for_frame(frame)
    assert m.to_global(0, 0) == (0.5, 0.5)


def test_for_frame_with_display_on_win32():
    frame = Frame(b"", 500, 250, 0.0, display=DisplayGeometry(7, 100, 50, 1000, 500, 2.0))
    assert mapping.Mapping.for_frame(frame).to_global(250, 125) == (601.0, 301.0)
