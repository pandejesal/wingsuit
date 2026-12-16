"""Top-level window enumeration via Win32 (ctypes user32 + dwmapi).

SPEC contract C2. Coordinates are physical virtual-screen pixels: the process
is made per-monitor DPI-aware (``.._win32.ensure_dpi_aware``) so rects here,
rects from UIA, and capture regions agree on every monitor.

The canonical rect is the DWM extended frame bounds
(``DWMWA_EXTENDED_FRAME_BOUNDS``) — the visible frame, excluding the ~8px
invisible resize borders ``GetWindowRect`` includes on Windows 10+. This ONE
rect definition feeds window-region capture (C1) and the UIA ``region``
parameter (C3). ``GetWindowRect`` is used only when the DWM call fails.
Mirrors ``clients/windows/src/wnd.rs`` (``sys::enumerate`` / ``bounds`` /
``cloaked`` / ``pid``).

Listing rules (pure core in ``_listable``): visible, not cloaked
(``DWMWA_CLOOKED`` — on another virtual desktop, or a suspended Store app),
not minimized (its rect is the off-screen iconic placeholder, useless for
capture), non-empty title, identifiable pid, positive-size rect. Order is
z-order (front first), matching ``EnumWindows``.

Store/UWP ``ax_root`` (CoreWindow child) attribution from ``wnd.rs`` is a
documented v1 limitation — not done here.

The Win32 layer is injectable: ``list_windows(api=...)`` accepts any object
implementing the ``_Win32Api`` surface, which is how the unit tests run the
filters/rect math with fakes on any OS. With no injected api on a
non-Windows platform, ``list_windows()`` returns ``[]`` (mirrors the Rust
non-Windows ``enumerate``).
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Iterable, Protocol

from .._win32 import ensure_dpi_aware

__all__ = [
    "DWMWA_CLOOKED",
    "DWMWA_EXTENDED_FRAME_BOUNDS",
    "RawWindow",
    "find_window",
    "list_windows",
]

# DWMWINDOWATTRIBUTE values (dwmapi.h).
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOOKED = 14

S_OK = 0


@dataclass(frozen=True)
class RawWindow:
    """A top-level window as Win32 reports it (the Rust ``RawWindow``)."""

    hwnd: int
    pid: int
    title: str
    # Visible frame (DWM extended frame bounds, else the window rect):
    # left, top, right, bottom.
    bounds: tuple[int, int, int, int]
    visible: bool
    minimized: bool
    # Hidden by DWM: on another virtual desktop, or a suspended Store app.
    cloaked: bool


class _Win32Api(Protocol):
    """Injectable Win32 surface used by `_enumerate_raw` (fakes in tests)."""

    def enumerate_hwnds(self) -> Iterable[int]:
        """Top-level window handles in z-order (front first)."""
        ...

    def is_visible(self, hwnd: int) -> bool:
        ...

    def is_minimized(self, hwnd: int) -> bool:
        ...

    def get_title(self, hwnd: int) -> str:
        ...

    def get_pid(self, hwnd: int) -> int:
        ...

    def is_cloaked(self, hwnd: int) -> bool:
        ...

    def dwm_bounds(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Extended frame bounds, or None when the DWM call fails."""
        ...

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        """GetWindowRect bounds (fallback only)."""
        ...


def _rect_dict(bounds: tuple[int, int, int, int]) -> dict[str, int]:
    left, top, right, bottom = bounds
    return {"left": int(left), "top": int(top), "right": int(right), "bottom": int(bottom)}


def _listable(raw: Iterable[RawWindow]) -> list[dict]:
    """The windows to list: visible, uncloaked, on-screen, titled, owned.

    A window whose process cannot be identified (pid 0: exited, or the
    lookup failed) is left out — it can never be a capture target. A
    minimized window is left out (documented divergence from listing it
    flagged off-screen, as Rust does: this contract has no on-screen flag,
    and its rect is the iconic placeholder at (-32000, -32000)).
    """
    out: list[dict] = []
    for w in raw:
        if not w.visible or w.cloaked or w.minimized:
            continue
        if not w.title or not w.title.strip():
            continue
        if w.pid == 0:
            continue
        left, top, right, bottom = w.bounds
        if right - left <= 0 or bottom - top <= 0:
            continue
        out.append(
            {
                "hwnd": int(w.hwnd),
                "title": w.title,
                "pid": int(w.pid),
                "rect": _rect_dict(w.bounds),
                "visible": True,
                "cloaked": False,
            }
        )
    return out


def _enumerate_raw(api: _Win32Api) -> list[RawWindow]:
    """Read every visible top-level window (Rust `sys::enumerate`)."""
    out: list[RawWindow] = []
    for hwnd in api.enumerate_hwnds():
        hwnd = int(hwnd)
        if not api.is_visible(hwnd):
            continue
        # DWM extended frame bounds are canonical; GetWindowRect only when
        # the DWM call failed (Rust `bounds` resets and falls back likewise).
        dwm_bounds = api.dwm_bounds(hwnd)
        bounds = dwm_bounds if dwm_bounds is not None else api.window_rect(hwnd)
        out.append(
            RawWindow(
                hwnd=hwnd,
                pid=api.get_pid(hwnd),
                title=api.get_title(hwnd),
                bounds=bounds,
                visible=True,
                minimized=api.is_minimized(hwnd),
                cloaked=api.is_cloaked(hwnd),
            )
        )
    return out


_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _CtypesApi:
    """Real user32 + dwmapi bindings. Constructed only on Windows."""

    def __init__(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        u = self._user32
        u.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        d = self._dwmapi
        d.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        d.DwmGetWindowAttribute.restype = ctypes.c_long  # HRESULT

    def enumerate_hwnds(self) -> list[int]:
        found: list[int] = []

        def collect(hwnd, _lparam):
            found.append(int(hwnd))
            return True

        # Keep a reference to the callback for the duration of the call.
        callback = _ENUMPROC(collect)
        self._user32.EnumWindows(callback, 0)
        return found

    def is_visible(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindowVisible(hwnd))

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self._user32.IsIconic(hwnd))

    def get_title(self, hwnd: int) -> str:
        length = self._user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def get_pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def is_cloaked(self, hwnd: int) -> bool:
        value = ctypes.c_uint32(0)
        hr = self._dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOOKED,
            ctypes.cast(ctypes.byref(value), ctypes.c_void_p),
            ctypes.sizeof(value),
        )
        return hr == S_OK and value.value != 0

    def dwm_bounds(self, hwnd: int) -> tuple[int, int, int, int] | None:
        rect = wintypes.RECT()
        hr = self._dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.cast(ctypes.byref(rect), ctypes.c_void_p),
            ctypes.sizeof(rect),
        )
        if hr != S_OK:
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        self._user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return (rect.left, rect.top, rect.right, rect.bottom)


def _default_api() -> _Win32Api | None:
    if sys.platform != "win32":
        return None
    return _CtypesApi()


def list_windows(api: _Win32Api | None = None) -> list[dict]:
    """Visible top-level windows in z-order (front first).

    Each entry: ``{hwnd, title, pid, rect:{left, top, right, bottom},
    visible, cloaked}`` where ``rect`` is the canonical DWM extended frame
    bounds (physical px). Cloaked, minimized, invisible, empty-titled,
    unowned (pid 0) and degenerate-rect windows are skipped. Returns ``[]``
    off Windows when no api is injected.
    """
    ensure_dpi_aware()
    if api is None:
        api = _default_api()
        if api is None:
            return []
    return _listable(_enumerate_raw(api))


def find_window(
    title_substr: str | None = None,
    pid: int | None = None,
    *,
    windows: list[dict] | None = None,
    api: _Win32Api | None = None,
) -> dict | None:
    """First listed window matching the filters (z-order), or None.

    ``title_substr`` is a case-insensitive substring match on the title;
    ``pid`` is an exact match. Both given ⇒ both must match. Neither given
    ⇒ the frontmost listed window.
    """
    if windows is None:
        windows = list_windows(api=api)
    needle = title_substr.casefold() if title_substr is not None else None
    for w in windows:
        if pid is not None and w["pid"] != pid:
            continue
        if needle is not None and needle not in w["title"].casefold():
            continue
        return w
    return None
