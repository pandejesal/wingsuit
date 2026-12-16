"""Windows hardening for the act layer (I-ACT1).

Every backend here is a fake/recording backend: nothing posts real input,
and the `open` launcher is always injected or monkeypatched.
"""
from __future__ import annotations

import asyncio
import logging
import time

import pytest

from freefall.act import events as events_mod
from freefall.act.events import HeldState, OSEvent, plan_events, release_all
from freefall.act.executor import Executor
from freefall.act.mapping import Mapping
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.types import DisplayGeometry, Frame

RETINA = Mapping(shot_w=1280, shot_h=831, origin_x=0, origin_y=0, width_pt=1512, height_pt=982)
FRAME = Frame(b"", 100, 100, 0.0, display=DisplayGeometry(1, 0, 0, 100, 100, 1.0))
ELEMENT = {"n": 1, "role": "button", "x": 10, "y": 20, "w": 40, "h": 20}


def run(ex, line, frame=FRAME):
    return asyncio.run(ex.execute(parse_line(line), frame))


def run_open(ex, text):
    # Direct Command: a quoted grammar line would eat backslash escapes in a path.
    return asyncio.run(ex.execute(Command("open", {"text": str(text)}, f'open "{text}"'), None))


def fake_executor(live=False, **kw):
    backend = DryRunBackend()
    return Executor(backend, SessionClock(), live=live, **kw), backend


# --------------------------------------------------------------- describe()


@pytest.fixture(params=[True, False], ids=["win32", "mac"])
def forced_platform(monkeypatch, request):
    monkeypatch.setattr(events_mod, "_on_windows", lambda: request.param)
    return request.param


def test_describe_win32_prints_vk_hex_never_mac(forced_platform):
    ev = OSEvent("key_down", keycode=0, key="a", flags=0x00100000)  # mac code for "a" is 0
    text = ev.describe()
    if forced_platform:
        assert "=0x41" in text
        assert "flags=" not in text
        assert "=0x00" not in text
    else:
        assert "=0x00" in text  # mac output unchanged
        assert "flags=0x100000" in text


def test_describe_win32_unknown_key_omits_mac_code(forced_platform):
    if not forced_platform:
        pytest.skip("win32-branch formatting")
    ev = OSEvent("key_down", keycode=63, key="fn", flags=0x800000)
    text = ev.describe()
    assert "fn" in text and "=0x3f" not in text and "flags=" not in text


def test_describe_mouse_drops_cg_flags_on_win32(forced_platform):
    ev = OSEvent("mouse_down", 5, 6, button="left", flags=0x100000)
    if forced_platform:
        assert "flags=" not in ev.describe()
    else:
        assert "flags=0x100000" in ev.describe()


def test_describe_is_defensive_about_missing_fields(forced_platform):
    assert OSEvent("key_down").describe()
    assert OSEvent("key_up").describe()
    assert OSEvent("scroll").describe()
    assert OSEvent("mouse_down").describe()
    assert OSEvent("sleep").describe()


# ---------------------------------------------------- plan-time key checks


def test_unavailable_key_dry_run_is_error_not_raise():
    ex, backend = fake_executor(live=False)
    res = run(ex, "press fn", frame=None)  # if win32 host: fn has no VK code
    if res.error is not None:
        assert "fn" in res.error
        assert all(e.key != "fn" for e in backend.posted)
    else:
        pytest.skip("fn is available on this platform")


def test_unavailable_key_releases_held_input():
    ex, backend = fake_executor(live=False)
    res = run(ex, "hold cmd", frame=None)
    assert res.error is None and ex.held.keys == ["cmd"]
    res = run(ex, "press fn", frame=None)
    if res.error is None:
        pytest.skip("fn is available on this platform")
    assert "fn" in res.error  # an error result, not a raised exception
    assert ex.held.describe() == "none"  # held cmd released
    assert ("key_up", "cmd") in [(e.kind, e.key) for e in backend.posted]


def test_available_chord_still_executes_in_dry_run():
    ex, backend = fake_executor(live=False)
    res = run(ex, "press ctrl+a", frame=None)
    assert res.error is None
    assert [e.kind for e in backend.posted] == ["key_down", "key_down", "key_up", "key_up"]


# -------------------------------------------------------- per-button held set


def test_hold_right_click_left_release_mouse_leaves_nothing_held():
    ex, backend = fake_executor(live=False)
    assert run(ex, "hold mouse right").error is None
    assert ex.held.buttons == {"right"}
    assert run(ex, "click 50 50").error is None  # left click in between
    assert ex.held.buttons == {"right"}  # right-up must not be swallowed by the left click
    assert run(ex, "release mouse").error is None
    assert ex.held.buttons == set()
    assert ex.held.describe() == "none"
    ups = [e.button for e in backend.posted if e.kind == "mouse_up"]
    assert ups == ["left", "right"]  # the click's left-up, then the stranded right-up


def test_plan_level_per_button_release_and_release_all():
    held = HeldState()
    plan_events(parse_line("hold mouse right"), RETINA, held)
    plan_events(parse_line("click 10 10"), RETINA, held)
    evs = plan_events(parse_line("release mouse"), RETINA, held)
    assert [(e.kind, e.button) for e in evs] == [("mouse_up", "right")]
    assert held.buttons == set()

    plan_events(parse_line("hold mouse left"), RETINA, held)
    plan_events(parse_line("hold mouse right"), RETINA, held)
    assert held.buttons == {"left", "right"}
    assert {e.button for e in release_all(held) if e.kind == "mouse_up"} == {"left", "right"}
    assert held.describe() == "none"


def test_button_property_backward_compat():
    held = HeldState()
    held.button = "right"
    assert held.buttons == {"right"} and held.button == "right"
    held.button = None
    assert held.buttons == set() and held.button is None


# --------------------------------------------------------------------- open


def test_open_dry_run_reports_only_and_never_launches(tmp_path):
    calls = []
    ex, backend = fake_executor(live=False, open_launcher=calls.append)
    res = run(ex, 'open "Notepad"', frame=None)
    assert res.error is None and not res.injected
    assert calls == [] and backend.posted == []
    assert any("Notepad" in e.describe() for e in res.events)

    res = run_open(ex, tmp_path)
    assert res.error is None and calls == []


def test_open_missing_path_errors_with_hint(tmp_path):
    calls = []
    ex, _ = fake_executor(live=False, open_launcher=calls.append)
    res = run_open(ex, tmp_path / "nope-not-here")
    assert res.error is not None and "hint" in res.error
    assert calls == []


def test_open_live_uses_launcher_and_surfaces_failures(tmp_path):
    calls = []
    ex, _ = fake_executor(live=True, open_launcher=calls.append)
    res = run(ex, 'open "Notepad"', frame=None)
    if res.error is not None and "app client" in res.error:  # non-win32 live path
        pytest.skip("open resolution is win32-only live")
    assert res.error is None and res.injected
    assert calls == ["Notepad"]

    def boom(_target):
        raise OSError(2, "not found")

    ex, _ = fake_executor(live=True, open_launcher=boom)
    res = run(ex, 'open "NoSuchAppXYZ"', frame=None)
    assert res.error is not None and "hint" in res.error  # error result, not a raise

    calls.clear()
    ex, _ = fake_executor(live=True, open_launcher=calls.append)
    res = run_open(ex, tmp_path / "missing")
    assert res.error is not None and calls == []


def test_open_live_default_path_is_os_startfile(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("os.startfile", calls.append, raising=False)
    ex, _ = fake_executor(live=True)
    res = run_open(ex, tmp_path)
    if res.error is not None and "app client" in res.error:
        pytest.skip("not on win32")
    assert res.error is None
    assert calls == [str(tmp_path)]


# ------------------------------------------------------------ element verbs


def test_el_press_focus_type_act_on_snapshot_center():
    ex, backend = fake_executor(live=False)
    cmd = Command("el_press", {"el": 1, "element": dict(ELEMENT)}, "press #1")
    res = asyncio.run(ex.execute(cmd, FRAME))
    assert res.error is None
    kinds = [e.kind for e in res.events]
    assert kinds == ["mouse_move", "mouse_down", "mouse_up"]
    assert res.events[0].x == pytest.approx(30.5) and res.events[0].y == pytest.approx(30.5)

    cmd = Command("el_focus", {"el": 1, "element": dict(ELEMENT)}, "focus #1")
    res = asyncio.run(ex.execute(cmd, FRAME))
    assert res.error is None and [e.kind for e in res.events] == ["mouse_move", "mouse_down", "mouse_up"]

    cmd = Command("el_type", {"el": 1, "element": dict(ELEMENT), "text": "hello"}, 'type #1 "hello"')
    res = asyncio.run(ex.execute(cmd, FRAME))
    assert res.error is None
    assert [e.kind for e in res.events][-1] == "unicode"
    assert res.events[-1].text == "hello"
    assert backend.posted  # dry-run recorded the would-be events


def test_el_verbs_error_without_snapshot_or_frame():
    ex, backend = fake_executor(live=False)
    for verb, args in (
        ("el_press", {"el": 1}),
        ("el_focus", {"el": 1, "element": {"x": 1}}),
        ("el_type", {"el": 1, "element": dict(ELEMENT)}),  # no text
    ):
        res = asyncio.run(ex.execute(Command(verb, args, verb), FRAME))
        assert res.error is not None
    res = asyncio.run(ex.execute(Command("el_press", {"el": 1, "element": dict(ELEMENT)}, "press #1"), None))
    assert res.error is not None
    assert backend.posted == []


def test_el_point_is_an_explicit_error_never_silent_ok():
    ex, backend = fake_executor(live=False)
    cmd = Command("el_point", {"el": 1, "element": dict(ELEMENT), "label": "Go"}, "point #1")
    res = asyncio.run(ex.execute(cmd, FRAME))
    assert res.error is not None
    assert backend.posted == []
    with pytest.raises(ValueError, match="el_point"):
        plan_events(cmd, Mapping.for_frame(FRAME), HeldState())


# ------------------------------------------------- dry-run sleep / release_all


def test_dry_run_wait_records_sleep_without_waiting():
    ex, backend = fake_executor(live=False)
    started = time.monotonic()
    res = run(ex, "wait 5000", frame=None)
    elapsed = time.monotonic() - started
    assert res.error is None
    assert elapsed < 1.0
    assert [(e.kind, e.ms) for e in res.events] == [("sleep", 5000)]
    assert any(e.kind == "sleep" for e in backend.posted)  # recorded, not slept


def test_release_all_failures_are_logged_and_returned(caplog):
    class Flaky(DryRunBackend):
        def post(self, event):
            if event.kind == "key_up":
                raise RuntimeError("post failed")
            super().post(event)

    backend = Flaky()
    ex = Executor(backend, SessionClock(), live=False)
    run_hold = asyncio.run(ex.execute(parse_line("hold cmd"), None))
    assert run_hold.error is None and ex.held.keys == ["cmd"]
    with caplog.at_level(logging.WARNING, logger="freefall.act.executor"):
        evs = ex.release_all()
    assert [(e.kind, e.key) for e in evs] == [("key_up", "cmd")]  # still returned
    assert ex.held.describe() == "none"
    assert any("release_all" in r.message for r in caplog.records)
