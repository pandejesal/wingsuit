"""Windows global shortcuts in background mode (grammar audit, I-LOOP).

Mirrors test_windows_policy.py: the platform is monkeypatched by replacing
the loop module's ``sys`` with a namespace carrying only ``platform``, so
these probes run on any host. Written chord names go through the real
parser, whose aliases canonicalize win->cmd, alt->option, ctrl->control,
esc->escape (act/keys.py).
"""
import asyncio
from types import SimpleNamespace

import pytest

from freefall.brain import loop
from freefall.brain.loop import MAC_GLOBAL_COMBOS, WINDOWS_GLOBAL_COMBOS, global_shortcut
from freefall.commands import parse_line

from test_brain import make


@pytest.fixture
def win32(monkeypatch):
    monkeypatch.setattr(loop, "sys", SimpleNamespace(platform="win32"))


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(loop, "sys", SimpleNamespace(platform="darwin"))


def press(combo):
    return parse_line(f"press {combo}", width=100, height=100)


def test_platform_combo_sets():
    assert {"option", "tab"} in WINDOWS_GLOBAL_COMBOS  # alt+tab
    assert {"cmd"} in WINDOWS_GLOBAL_COMBOS  # win alone
    assert {"cmd", "tab"} in WINDOWS_GLOBAL_COMBOS  # win+tab
    assert {"control", "escape"} in WINDOWS_GLOBAL_COMBOS  # ctrl+esc
    assert {"cmd", "space"} in MAC_GLOBAL_COMBOS
    assert {"cmd", "option", "space"} in MAC_GLOBAL_COMBOS
    assert {"control", "space"} in MAC_GLOBAL_COMBOS
    assert {"cmd", "tab"} in MAC_GLOBAL_COMBOS
    assert {"cmd", "shift", "tab"} in MAC_GLOBAL_COMBOS


@pytest.mark.parametrize("combo", [
    "alt+tab", "win", "win+tab", "ctrl+esc",
    "rightwin", "rightwin+tab", "rightalt+tab", "rightctrl+esc",
])
def test_windows_global_shortcuts(win32, combo):
    assert global_shortcut(press(combo))


@pytest.mark.parametrize("combo", [
    "ctrl+l", "ctrl+t", "ctrl+a", "tab", "escape", "space",
    "alt+f4", "win+l", "win+r",
    # macOS globals are not globals on Windows
    "cmd+space", "control+space", "cmd+shift+tab",
])
def test_windows_app_shortcuts_are_not_global(win32, combo):
    assert not global_shortcut(press(combo))


@pytest.mark.parametrize("combo", [
    "cmd+space", "cmd+option+space", "control+space", "cmd+tab", "cmd+shift+tab",
    "rightcmd+tab",
])
def test_mac_global_shortcuts_unchanged(darwin, combo):
    assert global_shortcut(press(combo))


@pytest.mark.parametrize("combo", [
    # win+tab is excluded: it canonicalizes to cmd+tab, a macOS global too.
    "alt+tab", "win", "ctrl+esc", "cmd+l", "space",
])
def test_mac_platform_does_not_refuse_windows_combos(darwin, combo):
    assert not global_shortcut(press(combo))


def test_non_press_is_never_global(win32):
    assert not global_shortcut(parse_line('type "win"', width=100, height=100))


def _feedback_line(ctx):
    return next(line for line in ctx.splitlines() if line.startswith("Feedback: "))


def test_windows_background_refusal_feedback(win32):
    scripts = ['press win\ntype "should not land"\n', 'done "ok"\n']
    brain, provider, backend, _ = make(
        scripts, background=True, app_response_timeout_s=0.05, early_done_threshold=None)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("open Notepad"))
    assert backend.posted == []
    assert result.status == "done" and result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    fb = _feedback_line(ctx2)
    assert "refused: in Background mode" in fb
    assert "Start" in fb and "alt+tab" in fb and "win+tab" in fb and "ctrl+esc" in fb
    assert "Spotlight" not in fb and "cmd+" not in fb
    assert 'open "App Name"' in fb
    assert "(skipped: an earlier line was refused)" in ctx2


def test_mac_background_refusal_feedback_unchanged(darwin):
    scripts = ['press cmd+space\ntype "should not land"\n', 'done "ok"\n']
    brain, provider, backend, _ = make(
        scripts, background=True, app_response_timeout_s=0.05, early_done_threshold=None)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("open Safari"))
    assert backend.posted == []
    assert result.status == "done" and result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    fb = _feedback_line(ctx2)
    assert "Spotlight (cmd+space)" in fb and "app switcher (cmd+tab)" in fb
    assert "Start menu" not in fb and "alt+tab" not in fb
    assert 'open "App Name"' in fb
