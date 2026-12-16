"""Listen-only OS input monitor: real user input interrupts the agent, Esc x2 kills.

macOS uses a CGEvent tap (kCGEventTapOptionListenOnly); Windows uses
WH_KEYBOARD_LL / WH_MOUSE_LL hooks. Neither modifies or blocks events. Our own
injected events carry OUR_TAG and are ignored. On macOS the tap needs Input
Monitoring permission; without it the tap cannot be created and we warn instead.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch

if sys.platform == "win32":
    # Single source for the injected-event tag on Windows (LOW-1): the hook
    # in interrupt_win and the SendInput backend in act/windows.py use the
    # same constant from _win32. macOS keeps the Quartz tag.
    from .._win32 import OUR_TAG
else:
    from .quartz import OUR_TAG

ESC_KEYCODE = 0x1B if sys.platform == "win32" else 53
_MOUSE_MOVE_IDLE_S = 1.0  # a mouse_move burst re-notifies after this idle gap


class UserInputMonitor:
    def __init__(
        self,
        killswitch: KillSwitch,
        on_user_input: Callable[[str], None] | None = None,
        on_kill: Callable[[], None] | None = None,
    ):
        self.killswitch = killswitch
        self.on_user_input = on_user_input
        self.on_kill = on_kill
        self.last_user_input: float | None = None  # time.monotonic
        self.user_events = 0
        self.error: str | None = None
        self._loop = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hook_thread_id: int | None = None  # win32 hook thread (interrupt_win)
        self._esc_down = False  # Esc physically held: autorepeat is not a new press
        self._mouse_move_active = False  # inside a coalesced mouse_move burst

    # Exposed for tests: feed a synthetic event description.
    def handle(self, kind: str, keycode: int | None, tagged: bool, now: float | None = None) -> None:
        """Shared listen-only event logic for both platforms.

        Tagged (our own injected) events are ignored entirely. Esc counts
        toward Esc x2 only on a fresh key-down: a key-down while Esc is
        already down is autorepeat and never triggers; a real key-up must
        intervene. mouse_move always refreshes the activity timestamp but
        calls on_user_input/user_events only on entering a move burst
        (after a non-move event or >= _MOUSE_MOVE_IDLE_S idle), so a mouse
        sweep cannot flood subscribers per event.
        """
        if tagged:
            return
        now = time.monotonic() if now is None else now
        if kind == "mouse_move":
            transition = (
                not self._mouse_move_active
                or self.last_user_input is None
                or now - self.last_user_input >= _MOUSE_MOVE_IDLE_S
            )
            self.last_user_input = now
            if transition:
                self._mouse_move_active = True
                self.user_events += 1
                if self.on_user_input:
                    self.on_user_input(kind)
            return
        self._mouse_move_active = False
        if kind == "key_up":
            if keycode == ESC_KEYCODE:
                self._esc_down = False
            return
        if kind == "key_down" and keycode == ESC_KEYCODE:
            if self._esc_down:
                # Autorepeat while held: refresh activity, but this is not a
                # new press — no Esc x2 count, no re-notification.
                self.last_user_input = now
                return
            self._esc_down = True
            if self.killswitch.on_escape(now) and self.on_kill:
                self.on_kill()
                return
        self.last_user_input = now
        self.user_events += 1
        if self.on_user_input:
            self.on_user_input(kind)

    def idle_for(self) -> float:
        if self.last_user_input is None:
            return float("inf")
        return time.monotonic() - self.last_user_input

    def _run(self) -> None:
        if sys.platform == "win32":
            try:
                from .interrupt_win import run_hook

                run_hook(self)
            except Exception as exc:
                self.error = f"Windows input monitor failed: {exc}"
                if self._ready.is_set():
                    self.killswitch.trigger(self.error)
                self._ready.set()
            return
        self._run_quartz()

    def _run_quartz(self) -> None:
        try:
            import Quartz as Q
        except Exception as exc:
            self.error = f"pyobjc Quartz unavailable: {exc}"
            self._ready.set()
            return
        kinds = {
            Q.kCGEventKeyDown: "key_down",
            Q.kCGEventKeyUp: "key_up",
            Q.kCGEventLeftMouseDown: "mouse_down",
            Q.kCGEventRightMouseDown: "mouse_down",
            Q.kCGEventOtherMouseDown: "mouse_down",
            Q.kCGEventScrollWheel: "scroll",
            Q.kCGEventMouseMoved: "mouse_move",
            Q.kCGEventLeftMouseDragged: "mouse_drag",
        }
        mask = 0
        for t in kinds:
            mask |= Q.CGEventMaskBit(t)
        holder: dict = {}

        def callback(proxy, etype, event, refcon):
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                if holder.get("tap") is not None:
                    Q.CGEventTapEnable(holder["tap"], True)
                return event
            kind = kinds.get(etype)
            if kind:
                tagged = Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == OUR_TAG
                keycode = (
                    Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
                    if kind in ("key_down", "key_up")
                    else None
                )
                try:
                    self.handle(kind, keycode, tagged)
                except Exception:
                    pass
            return event

        tap = Q.CGEventTapCreate(
            Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, callback, None
        )
        if tap is None:
            self.error = "could not create event tap (grant Input Monitoring to your terminal app)"
            self._ready.set()
            return
        holder["tap"] = tap
        src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._loop = Q.CFRunLoopGetCurrent()
        Q.CFRunLoopAddSource(self._loop, src, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self._ready.set()
        Q.CFRunLoopRun()

    def start(self) -> "UserInputMonitor":
        """Start the tap thread. Safe to call again after stop() (restart).

        A second start while the thread is alive is a no-op (no leaked
        second hook thread). A fresh start clears stale _ready/error and
        per-run state (hook thread id, Esc-down, move burst, activity), so
        a restarted monitor never inherits a previous run's failure — note
        _ready is cleared before the new thread runs, so each start waits
        on its own thread's readiness. Does not reset the KillSwitch;
        re-arming it is the caller's explicit reset point.
        """
        if self._thread is not None and self._thread.is_alive():
            return self
        self._ready.clear()
        self.error = None
        self._hook_thread_id = None
        self._esc_down = False
        self._mouse_move_active = False
        self.last_user_input = None
        self.user_events = 0
        self._loop = None
        self._thread = threading.Thread(target=self._run, name="freefall-input-tap", daemon=True)
        self._thread.start()
        if not self._ready.wait(2.0):
            self.error = "input monitor startup timed out"
        return self

    def stop(self) -> None:
        if sys.platform == "win32":
            from .interrupt_win import stop_hook

            stop_hook(self)
            return
        if self._loop is not None:
            import Quartz as Q

            Q.CFRunLoopStop(self._loop)
            self._loop = None
