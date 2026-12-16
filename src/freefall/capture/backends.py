"""Screen grab backends. Each returns a PIL image already at the target size.

- ScreenCaptureKit (macOS 14+): SCScreenshotManager with an SCContentFilter
  that can exclude apps by bundle id. The GPU scales to the target size, so a
  5K display costs about the same as a 1280 px one.
- mss: portable fallback (CGWindowListCreateImage on macOS). Scales on CPU.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Mapping

from PIL import Image

from .._win32 import ensure_dpi_aware
from ..types import DisplayGeometry
from .gate import downscale, fit_size

try:
    from mss.exception import ScreenShotError
except Exception:  # mss missing: grab paths raise CaptureError before this is used
    class ScreenShotError(RuntimeError):  # type: ignore[no-redef]
        pass


class CaptureError(RuntimeError):
    pass


def _strict_int(value, field: str) -> int:
    """Require a real ``int`` (reject bool/float/str, even integral floats)."""
    if type(value) is not int:
        raise CaptureError(f"window rect {field} must be an int, got {type(value).__name__}: {value!r}")
    return value


def _validate_rect_wh(rect) -> dict:
    """Validate a ``{left, top, width, height}`` rect; return a clean copy."""
    if not isinstance(rect, Mapping):
        raise CaptureError(f"window rect must be a mapping with left/top/width/height, got {type(rect).__name__}")
    clean = {}
    for field in ("left", "top", "width", "height"):
        if field not in rect:
            raise CaptureError(f"window rect missing {field!r}")
        clean[field] = _strict_int(rect[field], field)
    if clean["width"] <= 0 or clean["height"] <= 0:
        raise CaptureError(f"window rect has zero/negative size: {clean}")
    return clean


def _parse_bounds(bounds) -> tuple[int, int, int, int]:
    """Parse virtual-screen bounds as (left, top, right, bottom) strict ints."""
    if isinstance(bounds, (tuple, list)):
        if len(bounds) != 4:
            raise CaptureError(f"virtual screen bounds must have 4 values, got {bounds!r}")
        vals = [_strict_int(v, f"bounds[{i}]") for i, v in enumerate(bounds)]
        left, top, right, bottom = vals
    elif isinstance(bounds, Mapping):
        if "right" in bounds and "bottom" in bounds:
            left = _strict_int(bounds.get("left"), "bounds.left")
            top = _strict_int(bounds.get("top"), "bounds.top")
            right = _strict_int(bounds.get("right"), "bounds.right")
            bottom = _strict_int(bounds.get("bottom"), "bounds.bottom")
        elif "width" in bounds and "height" in bounds:
            left = _strict_int(bounds.get("left"), "bounds.left")
            top = _strict_int(bounds.get("top"), "bounds.top")
            right = left + _strict_int(bounds.get("width"), "bounds.width")
            bottom = top + _strict_int(bounds.get("height"), "bounds.height")
        else:
            raise CaptureError(f"virtual screen bounds mapping needs left/top/right/bottom: {bounds!r}")
    else:
        raise CaptureError(f"virtual screen bounds must be a 4-tuple or mapping, got {type(bounds).__name__}")
    if right <= left or bottom <= top:
        raise CaptureError(f"virtual screen bounds are empty: left={left} top={top} right={right} bottom={bottom}")
    return left, top, right, bottom


def virtual_screen_bounds() -> tuple[int, int, int, int] | None:
    """Full virtual-screen rect (left, top, right, bottom) in physical px.

    Win32-guarded: returns ``None`` off Windows (callers must fail closed).
    """
    if sys.platform != "win32":
        return None
    ensure_dpi_aware()
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN / SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
    x = user32.GetSystemMetrics(76)
    y = user32.GetSystemMetrics(77)
    w = user32.GetSystemMetrics(78)
    h = user32.GetSystemMetrics(79)
    if w <= 0 or h <= 0:
        return None
    return x, y, x + w, y + h


# Back-compat alias for tests/callers that guess the private name.
_virtual_screen_bounds = virtual_screen_bounds


def _cgimage_to_pil(cgimage) -> Image.Image:
    import Quartz as Q

    w = Q.CGImageGetWidth(cgimage)
    h = Q.CGImageGetHeight(cgimage)
    bpr = Q.CGImageGetBytesPerRow(cgimage)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(cgimage))
    img = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
    return img.convert("RGB")


def _wait(fn, timeout: float = 5.0):
    """Call an ObjC API that takes a completion handler; block for its result."""
    done = threading.Event()
    box: dict = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(timeout):
        raise CaptureError("ScreenCaptureKit timed out")
    return box["args"]


class SCKBackend:
    name = "screencapturekit"

    def __init__(self, exclude_bundle_ids: list[str] | None = None, shows_cursor: bool = True):
        import ScreenCaptureKit  # noqa: F401  (import check)

        self.exclude = set(exclude_bundle_ids or [])
        self.shows_cursor = shows_cursor
        self._filter = None
        self._filter_display: int | None = None
        self._filter_at = 0.0

    def _content(self):
        import ScreenCaptureKit as SCK

        content, error = _wait(
            lambda h: SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                False, True, h
            )
        )
        if content is None:
            raise CaptureError(f"no shareable content (Screen Recording permission?): {error}")
        return content

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        if self._filter is not None and self._filter_display == display.display_id and now - self._filter_at < 5.0:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        apps = [a for a in content.applications() if a.bundleIdentifier() in self.exclude]
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            sc_display, apps, []
        )
        self._filter_display = display.display_id
        self._filter_at = now
        return self._filter

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        import ScreenCaptureKit as SCK

        filt = self._get_filter(display)
        w, h = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(self.shows_cursor)
        cfg.setScalesToFit_(True)
        image, error = _wait(
            lambda hnd: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(filt, cfg, hnd)
        )
        if image is None:
            raise CaptureError(f"capture failed: {error}")
        return _cgimage_to_pil(image)


class MSSBackend:
    name = "mss"

    def __init__(self) -> None:
        import mss

        # mss objects are thread-affine on Windows (capture runs on the
        # Capturer thread), so create one per grab instead of sharing it.
        self._mss = mss.MSS

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        with self._mss() as sct:
            shot = sct.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return downscale(img, max_edge)


class WindowMSSBackend:
    """mss grab of one window rect, fail-closed (SPEC C1).

    ``grab_region(rect, max_edge)`` takes ``{left, top, width, height}``
    physical-px ints. The rect must lie *fully* inside the virtual screen:
    empty/zero-size/partially-off-screen rects raise :class:`CaptureError`
    before any grab. It never clips and never falls back to a display grab
    (mss would black-pad off-screen rects, breaking rect<->frame 1:1 mapping).

    Injection points (tests use fakes only, never a real capture):
    - ``self._mss``: mss factory (callable returning a context manager with
      ``grab(region)``), mirroring :class:`MSSBackend`; assignable after
      construction or via ``mss_factory=`` / ``_mss=`` constructor kwargs.
      A ready-made instance with ``grab`` (and optionally ``__enter__``) is
      also accepted. A fresh instance is opened per grab: mss objects are
      thread-affine on Windows.
    - ``virtual_screen=``: bounds tuple/dict, or a callable returning either,
      for the containment check. ``None`` (default) uses
      :func:`virtual_screen_bounds` (Win32 GetSystemMetrics).
    """

    name = "mss-window"

    def __init__(
        self,
        rect: dict | None = None,
        *,
        mss_factory=None,
        _mss=None,
        virtual_screen=None,
        virtual_screen_bounds_provider=None,
        **kwargs,
    ) -> None:
        # Tolerate a couple of obvious alias kwarg spellings; reject the rest.
        if mss_factory is None:
            mss_factory = kwargs.pop("factory", None)
        if virtual_screen is None:
            virtual_screen = kwargs.pop("bounds", None)
        if kwargs:
            raise TypeError(f"unexpected WindowMSSBackend keyword(s): {', '.join(sorted(kwargs))}")
        self.rect = rect
        factory = _mss if _mss is not None else mss_factory
        if factory is None:
            try:
                import mss

                factory = mss.MSS
            except Exception:
                factory = None  # deferred: grab() raises CaptureError
        self._mss = factory
        if virtual_screen is None:
            virtual_screen = virtual_screen_bounds_provider
        self._virtual_screen = virtual_screen

    def _resolve_virtual_bounds(self) -> tuple[int, int, int, int]:
        source = self._virtual_screen
        try:
            bounds = virtual_screen_bounds() if source is None else (source() if callable(source) else source)
        except CaptureError:
            raise
        except Exception as exc:
            raise CaptureError(f"virtual screen bounds unavailable: {exc}") from exc
        if bounds is None:
            raise CaptureError(
                "virtual screen bounds unavailable; refusing window capture (fail-closed)"
            )
        return _parse_bounds(bounds)

    def _open_mss(self):
        factory = self._mss
        if factory is None:
            raise CaptureError("mss is unavailable; cannot capture window rect")
        if hasattr(factory, "grab"):
            return factory
        if callable(factory):
            return factory()
        raise CaptureError(f"injectable mss factory is not callable and has no grab(): {factory!r}")

    def grab_region(self, rect: dict, max_edge: int) -> Image.Image:
        ensure_dpi_aware()
        clean = _validate_rect_wh(rect)
        if type(max_edge) is not int or max_edge <= 0:
            raise CaptureError(f"max_edge must be a positive int, got {max_edge!r}")
        vleft, vtop, vright, vbottom = self._resolve_virtual_bounds()
        left, top = clean["left"], clean["top"]
        right, bottom = left + clean["width"], top + clean["height"]
        if left < vleft or top < vtop or right > vright or bottom > vbottom:
            raise CaptureError(
                f"window rect left={left} top={top} right={right} bottom={bottom} is not fully "
                f"inside virtual screen left={vleft} top={vtop} right={vright} bottom={vbottom}; "
                "refusing to clip/black-pad (fail-closed)"
            )
        try:
            sct = self._open_mss()
            if hasattr(sct, "__enter__"):
                with sct as entered:
                    shot = entered.grab(dict(clean))
            else:
                shot = sct.grab(dict(clean))
        except ScreenShotError as exc:
            raise CaptureError(f"mss window capture failed: {exc}") from exc
        try:
            size = tuple(shot.size)
        except Exception as exc:
            raise CaptureError(f"mss shot has no usable size: {exc}") from exc
        if size != (clean["width"], clean["height"]):
            raise CaptureError(
                f"mss shot size {size} does not match window rect "
                f"{clean['width']}x{clean['height']}; refusing mismatched frame (fail-closed)"
            )
        try:
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception as exc:
            raise CaptureError(f"mss shot pixels unusable: {exc}") from exc
        return downscale(img, max_edge)

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        """Capturer adapter: grab ``self.rect``; never fall back to ``display``."""
        if self.rect is None:
            raise CaptureError(
                "mss-window backend has no window rect set; refusing to fall back to a display grab"
            )
        return self.grab_region(self.rect, max_edge)


def make_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None, rect: dict | None = None):
    errors = []
    if prefer == "mss-window":
        if sys.platform == "win32" and exclude_bundle_ids:
            raise CaptureError("--exclude-app requires macOS. Windows captures the entire selected display.")
        return WindowMSSBackend(rect=rect)
    if sys.platform == "win32":
        if exclude_bundle_ids:
            raise CaptureError("--exclude-app requires macOS. Windows captures the entire selected display.")
        if prefer in ("sck", "screencapturekit"):
            raise CaptureError("sck is macOS-only; use --capture-backend mss on Windows")
        if prefer == "auto":
            prefer = "mss"
    if prefer in ("auto", "sck", "screencapturekit"):
        try:
            return SCKBackend(exclude_bundle_ids)
        except Exception as exc:  # pyobjc missing or macOS < 14
            errors.append(f"sck: {exc}")
    if prefer in ("auto", "mss"):
        try:
            return MSSBackend()
        except Exception as exc:
            errors.append(f"mss: {exc}")
    raise CaptureError("; ".join(errors) or f"unknown capture backend {prefer}")
