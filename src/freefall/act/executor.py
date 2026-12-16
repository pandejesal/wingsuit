"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from copy import deepcopy
from dataclasses import dataclass, field

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .keys import KEY_CODES
from .mapping import Mapping

log = logging.getLogger(__name__)

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}
_PLANNED_VERBS = INPUT_VERBS | ELEMENT_VERBS


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    injected: bool = False
    error: str | None = None


def _platform_key_set() -> set[str]:
    """Key names the live backend on this platform can actually post."""
    if sys.platform == "win32":
        try:
            from .windows import VK_NAMES

            return set(VK_NAMES)
        except Exception:
            return set(KEY_CODES) - {"fn"}
    return set(KEY_CODES)


def _unavailable_key(events: list[OSEvent]) -> str | None:
    """First key in `events` unavailable on this platform, or None.

    Runs at plan time, before anything is posted, in live and dry-run alike:
    the dry-run backend records events without ever rejecting a key, so the
    executor itself must catch e.g. `fn` on Windows.
    """
    available = _platform_key_set()
    for ev in events:
        if ev.kind in {"key_down", "key_up"} and ev.key and ev.key not in available:
            return ev.key
    return None


def _resolve_open_target(text: str) -> tuple[str | None, str | None]:
    """Resolve an `open` target: (target, error). A path-like target must
    exist; anything else is treated as an app/shell name for ShellExecute."""
    name = (text or "").strip()
    if not name:
        return None, "open needs an app or folder name"
    expanded = os.path.expandvars(os.path.expanduser(name))
    looks_like_path = (
        expanded != name
        or os.path.isabs(expanded)
        or "/" in name
        or "\\" in name
        or re.match(r"^[A-Za-z]:", name) is not None
        or name in {".", ".."}
    )
    if looks_like_path:
        if not os.path.exists(expanded):
            return None, (
                f"open {name!r}: no such file or folder at {expanded!r} "
                "— hint: give a full path to an existing app or folder"
            )
        return expanded, None
    if os.path.exists(expanded):
        return expanded, None
    return name, None


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False,
                 open_launcher=None):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.held = HeldState()
        self._open_launcher = open_launcher

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb == "el_point":
            # Guide showing belongs to a client overlay; never silently "succeed".
            res.error = "el_point needs a client guide overlay with an element table; the local executor cannot show it"
            res.posted_t = self.clock.now()
            return res
        if cmd.verb == "open":
            return self._execute_open(cmd, res)
        if cmd.verb not in _PLANNED_VERBS:
            res.posted_t = self.clock.now()
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = plan_events(cmd, mapping, deepcopy(self.held))
        except Exception as exc:
            res.error = str(exc)
            self.release_all()
            res.posted_t = self.clock.now()
            return res
        bad = _unavailable_key(res.events)
        if bad is not None:
            where = "Windows" if sys.platform == "win32" else "this platform"
            res.error = f"unavailable key on {where}: {bad!r}"
            res.events = []
            self.release_all()
            res.posted_t = self.clock.now()
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    def _execute_open(self, cmd: Command, res: ExecResult) -> ExecResult:
        if self.killswitch.stopped:
            res.error = "stopped by kill switch"
            res.posted_t = self.clock.now()
            return res
        text = cmd.args.get("text") or ""
        target, error = _resolve_open_target(text)
        if error is not None:
            res.error = error
            res.posted_t = self.clock.now()
            return res
        assert target is not None
        if not self.live:
            # Dry-run reports what would open; nothing is launched.
            log.info("dry-run: would open %r", target)
            res.events = [OSEvent("open", text=target)]
            res.posted_t = self.clock.now()
            return res
        if sys.platform != "win32":
            # Opening apps and folders is done by the Freefall app client.
            res.error = "open needs the Freefall app client"
            res.posted_t = self.clock.now()
            return res
        try:
            if self._open_launcher is not None:
                self._open_launcher(target)
            else:
                os.startfile(target)  # ShellExecute
        except Exception as exc:
            res.error = (
                f"could not open {text!r} ({target!r}): {exc} "
                "— hint: check the app name, or give a full path to the app or folder"
            )
            res.posted_t = self.clock.now()
            return res
        res.events = [OSEvent("open", text=target)]
        res.injected = True
        res.posted_t = self.clock.now()
        return res

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        for ev in res.events:
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                if self.live:
                    await asyncio.sleep(ev.ms / 1000.0)
                else:
                    # Record the sleep event only; dry-run never really waits.
                    self.backend.post(ev)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.buttons.add(ev.button)
            elif ev.kind == "mouse_up":
                self.held.buttons.discard(ev.button)
            prev = ev

    def release_all(self) -> list[OSEvent]:
        evs = release_all(self.held)
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                log.exception("release_all: failed to post %s", ev.describe())
        return evs
