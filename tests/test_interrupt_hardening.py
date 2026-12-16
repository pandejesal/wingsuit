"""Interrupt-monitor hardening: synthetic event-streams only.

No real input is synthesized. The one real-hook test installs the Windows
hooks and immediately removes them (the self-terminating smoke style of
test_windows_hook.py); stop_hook failure paths use a fake user32.
"""
from __future__ import annotations

import sys
import threading

import pytest

from freefall.act.interrupt import ESC_KEYCODE, UserInputMonitor
from freefall.safety.killswitch import KillSwitch

win_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def _monitor():
    ks = KillSwitch()
    seen: list[str] = []
    killed: list[int] = []
    mon = UserInputMonitor(ks, on_user_input=seen.append, on_kill=lambda: killed.append(1))
    return ks, mon, seen, killed


# --- Esc autorepeat: a key-up must intervene between presses -----------------

def test_esc_autorepeat_pair_no_longer_stops():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.1)  # autorepeat
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.2)  # autorepeat
    assert not ks.stopped and killed == []
    assert seen == ["key_down"]  # only the real press notifies
    assert mon.last_user_input == 0.2  # autorepeat still refreshes activity
    # Release + repress within the window of the first press: stops.
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.3)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.4)
    assert ks.stopped and killed == [1]


def test_esc_up_esc_stops():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    assert not ks.stopped
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.1)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.2)
    assert ks.stopped and killed == [1]
    assert seen == ["key_down"]  # killing press returns before notifying


def test_esc_autorepeat_does_not_extend_window():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.4)  # autorepeat, ignored
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.5)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=1.5)  # >1 s after first press
    assert not ks.stopped and killed == []
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=1.6)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=1.8)  # within window of 1.5
    assert ks.stopped and killed == [1]


def test_non_esc_key_up_does_not_clear_esc_down():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    mon.handle("key_up", 65, tagged=False, now=0.1)  # some other key released
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.2)  # still autorepeat
    assert not ks.stopped and killed == []
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.3)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.4)
    assert ks.stopped and killed == [1]


def test_tagged_esc_events_do_not_touch_esc_state():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=True, now=0.0)  # our own injected Esc
    mon.handle("key_up", ESC_KEYCODE, tagged=True, now=0.05)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.1)  # first real press
    assert not ks.stopped and seen == ["key_down"]
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.15)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.2)
    assert ks.stopped and killed == [1]


def test_non_esc_key_down_still_notifies_key_up_alone_does_not():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", 65, tagged=False, now=0.0)
    assert seen == ["key_down"] and mon.user_events == 1
    mon.handle("key_up", 65, tagged=False, now=0.1)
    assert seen == ["key_down"] and mon.user_events == 1
    assert mon.last_user_input == 0.0


# --- mouse_move coalescing ----------------------------------------------------

def test_mouse_move_burst_coalesced_timestamp_only():
    ks, mon, seen, killed = _monitor()
    for t in (0.0, 0.01, 0.02, 0.03):
        mon.handle("mouse_move", None, tagged=False, now=t)
    assert seen == ["mouse_move"]  # one transition notification, not per-event
    assert mon.user_events == 1
    assert mon.last_user_input == 0.03  # every move still refreshes activity


def test_mouse_move_transition_after_other_event():
    ks, mon, seen, killed = _monitor()
    mon.handle("mouse_move", None, tagged=False, now=0.0)
    mon.handle("mouse_move", None, tagged=False, now=0.1)
    mon.handle("mouse_down", None, tagged=False, now=0.2)
    mon.handle("mouse_move", None, tagged=False, now=0.3)
    mon.handle("mouse_move", None, tagged=False, now=0.35)
    assert seen == ["mouse_move", "mouse_down", "mouse_move"]
    assert mon.user_events == 3
    assert mon.last_user_input == 0.35


def test_mouse_move_renotifies_after_idle_gap():
    ks, mon, seen, killed = _monitor()
    mon.handle("mouse_move", None, tagged=False, now=0.0)
    mon.handle("mouse_move", None, tagged=False, now=0.2)  # same burst
    assert seen == ["mouse_move"]
    mon.handle("mouse_move", None, tagged=False, now=5.0)  # new burst after idle
    assert seen == ["mouse_move", "mouse_move"]
    assert mon.user_events == 2


def test_tagged_mouse_move_fully_ignored():
    ks, mon, seen, killed = _monitor()
    mon.handle("mouse_move", None, tagged=True, now=0.0)
    assert mon.last_user_input is None and seen == [] and mon.user_events == 0
    mon.handle("mouse_move", None, tagged=False, now=0.1)
    assert seen == ["mouse_move"]  # tagged move did not start a burst


# --- KillSwitch.reset ---------------------------------------------------------

def test_killswitch_reset_clears_stopped_and_esc_history():
    ks = KillSwitch()
    assert not ks.on_escape(20.0)
    ks.reset()
    assert not ks.on_escape(20.1) and not ks.stopped  # would have triggered pre-reset
    assert ks.on_escape(20.2) and ks.stopped and ks.reason
    ks.reset()
    assert not ks.stopped and ks.reason is None
    assert not ks.on_escape(30.0)


def test_killswitch_reset_rearms_monitor_flow():
    ks, mon, seen, killed = _monitor()
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    ks.reset()  # T1 reset point (new task / set_mode) while Esc still held
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.1)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.2)
    assert not ks.stopped  # history cleared: this is a first press again
    mon.handle("key_up", ESC_KEYCODE, tagged=False, now=0.3)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.4)
    assert ks.stopped and killed == [1]


# --- start(): restart-safe, no double-start leak ------------------------------

def test_start_clears_stale_ready_error_and_state():
    ks, mon, seen, killed = _monitor()
    mon.error = "stale failure"
    mon._ready.set()
    mon._hook_thread_id = 999
    mon._esc_down = True
    mon._mouse_move_active = True
    mon.last_user_input = 123.0
    mon.user_events = 7
    entry: list[tuple] = []

    def fake_run():
        entry.append((mon.error, mon._ready.is_set(), mon._hook_thread_id, mon._esc_down))
        mon._ready.set()

    mon._run = fake_run  # instance attr: Thread calls it with no args
    mon.start()
    assert mon._thread is not None
    mon._thread.join(timeout=2.0)
    assert not mon._thread.is_alive()
    assert entry == [(None, False, None, False)]  # cleared before the thread ran
    assert mon.error is None and mon.last_user_input is None and mon.user_events == 0


def test_start_while_alive_is_noop_no_leaked_thread():
    ks, mon, seen, killed = _monitor()
    calls: list[int] = []
    mon._run = lambda: calls.append(1)  # noqa: E731 - fake run target
    release = threading.Event()

    def waiter():
        release.wait(timeout=5.0)

    t = threading.Thread(target=waiter, daemon=True)
    t.start()
    mon._thread = t
    try:
        assert mon.start() is mon
        assert mon._thread is t
        assert calls == []  # _run never re-entered: no second hook thread
    finally:
        release.set()
        t.join(timeout=2.0)
    assert not t.is_alive()


@win_only
def test_restart_cycle_real_hooks():
    """Self-terminating smoke (test_windows_hook style): no input synthesized."""
    mon = UserInputMonitor(KillSwitch())
    assert mon._hook_thread_id is None
    mon.start()
    first = mon._thread
    try:
        assert mon.error is None
        assert first is not None and first.is_alive()
        assert mon._hook_thread_id  # hook thread id installed
        mon.start()  # alive guard: same thread, no leak
        assert mon._thread is first
    finally:
        mon.stop()
    assert first is not None and not first.is_alive()
    assert mon._hook_thread_id is None
    mon.start()  # restart after stop uses a fresh thread
    try:
        assert mon.error is None
        assert mon._thread is not first and mon._thread is not None and mon._thread.is_alive()
    finally:
        mon.stop()
    assert mon._thread is not None and not mon._thread.is_alive()
    assert mon._hook_thread_id is None


# --- stop_hook(): honest, retryable -------------------------------------------

class _FakeThread:
    def __init__(self):
        self.alive = True
        self.join_calls: list = []

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.join_calls.append(timeout)


class _FakeUser32:
    def __init__(self, ok: bool):
        self.ok = ok
        self.posts: list[tuple] = []

    def PostThreadMessageW(self, tid, msg, wparam, lparam):
        self.posts.append((tid, msg, wparam, lparam))
        return self.ok


@win_only
def test_stop_hook_failure_surfaces_and_is_retryable(monkeypatch):
    from freefall.act import interrupt_win as I

    ks, mon, seen, killed = _monitor()
    mon._hook_thread_id = 4242
    fake_thread = _FakeThread()
    mon._thread = fake_thread  # type: ignore[assignment]

    # Phase 1: PostThreadMessageW fails -> error surfaced, id retained.
    fake = _FakeUser32(ok=False)
    monkeypatch.setattr(I, "_api", lambda: (fake, None))
    I.stop_hook(mon)
    assert fake.posts == [(4242, I.WM_QUIT, 0, 0)]
    assert mon._hook_thread_id == 4242
    assert mon.error and "WM_QUIT" in mon.error

    # Phase 2: post succeeds but the thread does not exit -> id retained.
    fake2 = _FakeUser32(ok=True)
    monkeypatch.setattr(I, "_api", lambda: (fake2, None))
    I.stop_hook(mon)
    assert fake2.posts == [(4242, I.WM_QUIT, 0, 0)]
    assert fake_thread.join_calls == [2.0]
    assert mon._hook_thread_id == 4242
    assert mon.error and "did not exit" in mon.error

    # Phase 3: retry succeeds once the thread is gone -> id + error cleared.
    fake_thread.alive = False
    fake3 = _FakeUser32(ok=True)
    monkeypatch.setattr(I, "_api", lambda: (fake3, None))
    I.stop_hook(mon)
    assert fake3.posts == [(4242, I.WM_QUIT, 0, 0)]
    assert mon._hook_thread_id is None
    assert mon.error is None


@win_only
def test_stop_hook_noop_without_hook_thread(monkeypatch):
    from freefall.act import interrupt_win as I

    def boom():
        raise AssertionError("_api must not be called without a hook thread id")

    monkeypatch.setattr(I, "_api", boom)
    ks, mon, seen, killed = _monitor()
    assert mon._hook_thread_id is None
    I.stop_hook(mon)  # must not raise, must not touch error
    assert mon.error is None


# --- Windows parser + tag single-source ---------------------------------------

@win_only
def test_key_up_event_parser():
    from freefall._win32 import OUR_TAG
    from freefall.act import interrupt_win as I

    info = I.KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, 0)
    assert I.key_up_event(I.WM_KEYUP, info) == ("key_up", 0x1B, False)
    assert I.key_up_event(I.WM_SYSKEYUP, info) == ("key_up", 0x1B, False)
    assert I.key_up_event(I.WM_KEYDOWN, info) is None
    assert I.key_event(I.WM_KEYUP, info) is None  # key-down-only contract kept
    info.dwExtraInfo = OUR_TAG
    assert I.key_up_event(I.WM_KEYUP, info) == ("key_up", 0x1B, True)


@win_only
def test_our_tag_single_source_on_win32():
    from freefall._win32 import OUR_TAG as win_tag
    from freefall.act import interrupt_win as I
    from freefall.act.interrupt import OUR_TAG as interrupt_tag

    assert interrupt_tag == win_tag == I.OUR_TAG
