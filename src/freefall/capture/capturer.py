"""Continuous change-gated capture loop on a background thread."""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Mapping
from typing import Callable

from PIL import Image

from .._win32 import ensure_dpi_aware
from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from .gate import ChangeGate, encode_jpeg
from .ring import FrameRing


def window_from_point(x: int, y: int) -> int | None:
    """Root top-level HWND at a physical-px point (Win32 ``WindowFromPoint``
    then ``GetAncestor(GA_ROOT)``).

    The ancestor step is required: WindowFromPoint returns the deepest child
    control under the point, so a literal comparison with a top-level target
    HWND would fail for every real window (verified live: Notepad's center
    point returns its edit child). The returned root is what C2 enumerates.

    Win32-guarded: returns ``None`` off Windows, which callers treat as
    occlusion-check failure (fail-closed: no frame). Injected checkers in
    tests replace this entirely and must return the ROOT hwnd too.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    GA_ROOT = 2
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, GA_ROOT)
    return int(root or hwnd)


# Private alias mirroring the module-default naming convention.
_default_window_from_point = window_from_point


class Capturer:
    """Grabs the chosen display at up to `fps`, keeps changed (or heartbeat)
    frames, encodes them to JPEG and pushes them into a FrameRing."""

    def __init__(
        self,
        backend,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing | None = None,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        gate: ChangeGate | None = None,
        on_frame: Callable[[Frame], None] | None = None,
        target_window_provider=None,
        window_from_point=None,
        **kwargs,
    ):
        # Alias spellings for the two injection points (primary names above).
        if target_window_provider is None:
            target_window_provider = kwargs.pop("window_provider", None)
            if target_window_provider is None:
                target_window_provider = kwargs.pop("target_provider", None)
        else:
            kwargs.pop("window_provider", None)
            kwargs.pop("target_provider", None)
        if window_from_point is None:
            window_from_point = kwargs.pop("topmost_at_point", None)
        else:
            kwargs.pop("topmost_at_point", None)
        if kwargs:
            raise TypeError(f"unexpected Capturer keyword(s): {', '.join(sorted(kwargs))}")
        self.backend = backend
        self.display = display
        self.clock = clock
        self.ring = ring or FrameRing()
        self.fps = fps
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self.gate = gate or ChangeGate()
        self.on_frame = on_frame
        # Window mode (SPEC C1): callable -> {"hwnd": int, "rect": {left, top,
        # right, bottom}} | plain rect dict | None. None/invalid/occluded =>
        # NO frame (fail-closed). ``window_from_point`` is an injectable
        # (x, y) -> hwnd|None checker; None means the Win32 default above.
        self.target_window_provider = target_window_provider
        self.window_provider = target_window_provider
        self.window_from_point = window_from_point
        self.topmost_at_point = window_from_point
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = {
            "grabs": 0,
            "kept": 0,
            "errors": 0,
            "grab_ms": 0.0,
            "encode_ms": 0.0,
            "no_window": 0,
            "invalid_window": 0,
            "occluded": 0,
        }
        self.last_error: str | None = None
        self.last_skip_reason: str | None = None

    def _provider(self):
        provider = getattr(self, "target_window_provider", None)
        if provider is None:
            provider = getattr(self, "window_provider", None)
        return provider

    def _skip(self, counter: str, reason: str) -> None:
        self.stats[counter] = self.stats.get(counter, 0) + 1
        self.last_skip_reason = reason
        self.last_error = reason

    def _resolve_window_target(self):
        """Fresh (>= per-grab) target parse; ``None`` => caller emits no frame.

        Returns ``(hwnd|None, left, top, right, bottom)``. Accepts the SPEC
        provider form ``{"hwnd": int, "rect": {left, top, right, bottom}}``
        (extra keys like C2's ``title``/``pid`` ignored), a plain
        ``{left, top, right, bottom}`` / ``{left, top, width, height}`` rect
        (no hwnd => no occlusion check possible), or a 4-sequence rect.
        Strict ints only; anything else is counted and yields no frame.
        """
        provider = self._provider()
        try:
            target = provider() if callable(provider) else provider
        except Exception as exc:
            self._skip("invalid_window", f"target window provider failed: {exc}")
            return None
        if target is None:
            self._skip("no_window", "no target window (provider returned None)")
            return None
        if not isinstance(target, Mapping):
            self._skip("invalid_window", f"target window must be a mapping, got {type(target).__name__}")
            return None
        hwnd = target.get("hwnd")
        if "hwnd" in target and (type(hwnd) is not int or hwnd <= 0):
            self._skip("invalid_window", f"target window hwnd must be a positive int, got {hwnd!r}")
            return None
        rect = target.get("rect", target)
        coords = None
        if isinstance(rect, Mapping):
            def _int(field):
                v = rect.get(field)
                return v if type(v) is int else None

            left, top = _int("left"), _int("top")
            if "right" in rect and "bottom" in rect:
                right, bottom = _int("right"), _int("bottom")
                if None not in (left, top, right, bottom):
                    coords = (left, top, right, bottom)
            elif "width" in rect and "height" in rect:
                width, height = _int("width"), _int("height")
                if None not in (left, top, width, height):
                    coords = (left, top, left + width, top + height)
        elif isinstance(rect, (tuple, list)) and len(rect) == 4 and all(type(v) is int for v in rect):
            coords = tuple(rect)
        if coords is None:
            self._skip("invalid_window", f"target window rect must be strict-int left/top/right/bottom: {rect!r}")
            return None
        left, top, right, bottom = coords
        if right <= left or bottom <= top:
            self._skip("invalid_window", f"target window rect is empty: {coords!r}")
            return None
        return hwnd, left, top, right, bottom

    def _occlusion_points(self, left: int, top: int, right: int, bottom: int) -> list[tuple[int, int]]:
        """Probe points for the occlusion check: the center, then 25% and 75%
        along the shorter axis (the other coordinate stays centered), each
        clamped inside the rect.

        Residual risk: point sampling can still miss an overlay that covers
        only part of the window between probes; per-window GraphicsCapture is
        the phase-2 fix (documented in WINDOWS.md).
        """
        width, height = right - left, bottom - top
        cx, cy = left + width // 2, top + height // 2
        points = [(cx, cy)]
        if width <= height:
            for x in (left + width // 4, left + (3 * width) // 4):
                points.append((min(max(x, left), right - 1), cy))
        else:
            for y in (top + height // 4, top + (3 * height) // 4):
                points.append((cx, min(max(y, top), bottom - 1)))
        return points

    def _is_topmost_at_center(self, hwnd: int, left: int, top: int, right: int, bottom: int) -> bool:
        """Occlusion check: every probe point must resolve to the target root.

        Multi-point (improvement #6): the rect center AND two inset points
        (25%/75% along the shorter axis, clamped inside the rect) must all
        return ``hwnd`` from the checker. Any mismatch, exception or non-int
        answer means NO frame (fail-closed, ``stats['occluded']``).

        Residual risk: the checker only samples three points, so an overlay
        covering part of the window between probes can still be missed;
        per-window GraphicsCapture is the phase-2 fix (WINDOWS.md).
        """
        checker = getattr(self, "window_from_point", None)
        if checker is None:
            checker = getattr(self, "topmost_at_point", None)
        for px, py in self._occlusion_points(left, top, right, bottom):
            try:
                found = checker(px, py) if checker is not None else window_from_point(px, py)
            except Exception as exc:
                self._skip("occluded", f"topmost-at-point check failed (fail-closed): {exc}")
                return False
            if isinstance(found, bool) or not isinstance(found, int) or int(found) != hwnd:
                self._skip(
                    "occluded",
                    f"target window {hwnd} is not topmost at ({px}, {py}); found {found!r}",
                )
                return False
        return True

    def capture_once(self) -> Frame | None:
        t = self.clock.now()
        display_for_frame = self.display
        window_hwnd = None
        window_rect = None
        if self._provider() is not None:
            resolved = self._resolve_window_target()
            if resolved is None:
                return None
            window_hwnd, wleft, wtop, wright, wbottom = resolved
            # M3 (security): window mode requires a real hwnd for the occlusion
            # check. A rect-only provider would otherwise skip it entirely and
            # could capture whatever covers the target. Fail closed instead.
            if window_hwnd is None:
                self._skip("invalid_window", "window provider gave no hwnd; occlusion cannot be checked")
                return None
            if not self._is_topmost_at_center(window_hwnd, wleft, wtop, wright, wbottom):
                return None
            wwidth, wheight = wright - wleft, wbottom - wtop
            window_rect = [wleft, wtop, wright, wbottom]
            display_for_frame = DisplayGeometry(
                display_id=0,
                x=float(wleft),
                y=float(wtop),
                width_pt=float(wwidth),
                height_pt=float(wheight),
                scale=1.0,
                is_main=False,
            )
            t0 = time.monotonic()
            grab_region = getattr(self.backend, "grab_region", None)
            if callable(grab_region):
                img: Image.Image = grab_region(
                    {"left": wleft, "top": wtop, "width": wwidth, "height": wheight},
                    self.max_edge,
                )
            else:
                img = self.backend.grab(display_for_frame, self.max_edge)
        else:
            t0 = time.monotonic()
            img = self.backend.grab(self.display, self.max_edge)
        t1 = time.monotonic()
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        if not keep:
            # The screen still matches the newest kept frame: record that so the
            # observation clock measures real staleness, not gate hold time.
            newest = self.ring.newest()
            if newest is not None:
                newest.meta["verified_t"] = t
            return None
        jpeg = encode_jpeg(img, self.jpeg_quality)
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        meta = {
            "grab_ms": self.stats["grab_ms"],
            "encode_ms": self.stats["encode_ms"],
            "backend": getattr(self.backend, "name", "unknown"),
        }
        if window_rect is not None:
            meta["window_hwnd"] = window_hwnd
            meta["window_rect"] = window_rect
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=display_for_frame,
            changed=changed,
            diff=round(score, 2),
            meta=meta,
        )
        self.ring.push(frame)
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        while not self._stop.is_set():
            start = time.monotonic()
            try:
                self.capture_once()
            except Exception as exc:  # keep capturing; surface the last error
                self.stats["errors"] += 1
                self.last_error = str(exc)
            elapsed = time.monotonic() - start
            self._stop.wait(max(0.0, period - elapsed))

    def start(self) -> "Capturer":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="freefall-capture", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
