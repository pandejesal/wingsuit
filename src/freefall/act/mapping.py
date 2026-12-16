"""Screenshot pixels <-> global display points. Pure math, unit tested.

The model sees a downscaled screenshot of one display (W x H pixels). CGEvent
wants Quartz global points: origin at the main display's top-left, Y down,
secondary displays offset by their bounds origin (which can be negative).
Retina is handled by mapping to points, never backing pixels. No Y flip is
needed because Quartz global space is already top-left based (AppKit's
NSScreen space is the bottom-left one).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Mapping as MappingABC

from ..types import DisplayGeometry, Frame


@dataclass(frozen=True)
class Mapping:
    shot_w: int
    shot_h: int
    origin_x: float
    origin_y: float
    width_pt: float
    height_pt: float
    display_id: int = 0

    @classmethod
    def for_frame(cls, frame: Frame) -> "Mapping":
        if frame.display is None and sys.platform == "win32":
            # No shot-pixel fallback on Windows: a frame without display
            # geometry would click at the wrong place on multi-monitor /
            # window-scoped captures. Fail loudly instead (use
            # for_window_rect for window-region frames).
            raise ValueError(
                "frame without display geometry on Windows: refusing shot-pixel fallback; "
                "stamp DisplayGeometry (or use Mapping.for_window_rect) at capture time"
            )
        d = frame.display or DisplayGeometry(0, 0.0, 0.0, float(frame.width), float(frame.height), 1.0)
        return cls(frame.width, frame.height, d.x, d.y, d.width_pt, d.height_pt, d.display_id)

    @classmethod
    def for_window_rect(cls, rect, shot_w: int, shot_h: int) -> "Mapping":
        """Mapping for a window-region frame (physical-px rect, downscaled shot).

        ``rect`` is a dict with int ``left``/``top``/``width``/``height`` (the
        canonical DWM rect from window enumeration) or a 4-sequence
        ``(left, top, width, height)``. ``shot_w``/``shot_h`` are the
        downscaled frame size the model sees. Invalid rects raise ValueError
        (fail-closed, mirroring window capture): no silent clipping/fallback.
        """
        if isinstance(rect, MappingABC):
            try:
                left, top, width, height = rect["left"], rect["top"], rect["width"], rect["height"]
            except KeyError as exc:
                raise ValueError(f"window rect missing key {exc.args[0]!r}") from exc
        else:
            try:
                left, top, width, height = rect
            except (TypeError, ValueError) as exc:
                raise ValueError(f"window rect must be a dict or 4-sequence, got {rect!r}") from exc
        for label, value in (("left", left), ("top", top), ("width", width), ("height", height),
                             ("shot_w", shot_w), ("shot_h", shot_h)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"window rect {label} must be int, got {value!r}")
        if width <= 0 or height <= 0 or shot_w <= 0 or shot_h <= 0:
            raise ValueError(
                f"window rect needs positive width/height and shot size, got "
                f"width={width} height={height} shot={shot_w}x{shot_h}"
            )
        return cls(shot_w, shot_h, float(left), float(top), float(width), float(height))

    def to_global(self, x: float, y: float) -> tuple[float, float]:
        x = min(max(x, 0), self.shot_w - 1)
        y = min(max(y, 0), self.shot_h - 1)
        gx = self.origin_x + (x + 0.5) * self.width_pt / self.shot_w
        gy = self.origin_y + (y + 0.5) * self.height_pt / self.shot_h
        return round(gx, 1), round(gy, 1)

    def to_shot(self, gx: float, gy: float) -> tuple[int, int] | None:
        """Global point -> screenshot pixel, or None if not on this display."""
        lx, ly = gx - self.origin_x, gy - self.origin_y
        if not (0 <= lx < self.width_pt and 0 <= ly < self.height_pt):
            return None
        return int(lx * self.shot_w / self.width_pt), int(ly * self.shot_h / self.height_pt)

    def scale_delta(self, dx: float, dy: float) -> tuple[float, float]:
        return dx * self.width_pt / self.shot_w, dy * self.height_pt / self.shot_h
