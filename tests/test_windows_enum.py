"""SPEC C2: window enumeration (src/freefall/capture/windows_enum.py).

Unit tests run the pure listing rules and the DWM/GetWindowRect rect choice
against an injected fake Win32 api — no real window is ever assumed. The one
integration test asserts only the shape/types of a real listing.
"""
from __future__ import annotations

import sys

import pytest

from freefall.capture import windows_enum
from freefall.capture.windows_enum import RawWindow, _listable, find_window, list_windows


def win(
    hwnd=1,
    title="Notepad — notes.txt",
    pid=42,
    rect=(100, 50, 500, 350),
    getrect=None,
    dwm_ok=True,
    visible=True,
    minimized=False,
    cloaked=False,
):
    """One fake window spec for FakeApi."""
    return {
        "hwnd": hwnd,
        "title": title,
        "pid": pid,
        "rect": rect,
        "getrect": getrect if getrect is not None else rect,
        "dwm_ok": dwm_ok,
        "visible": visible,
        "minimized": minimized,
        "cloaked": cloaked,
    }


class FakeApi:
    """Injectable stand-in for the ctypes user32/dwmapi surface."""

    def __init__(self, windows):
        self._by_hwnd = {w["hwnd"]: w for w in windows}
        self._order = [w["hwnd"] for w in windows]
        self.window_rect_calls: list[int] = []
        self.title_calls: list[int] = []

    def enumerate_hwnds(self):
        return list(self._order)

    def is_visible(self, hwnd):
        return self._by_hwnd[hwnd]["visible"]

    def is_minimized(self, hwnd):
        return self._by_hwnd[hwnd]["minimized"]

    def get_title(self, hwnd):
        self.title_calls.append(hwnd)
        return self._by_hwnd[hwnd]["title"]

    def get_pid(self, hwnd):
        return self._by_hwnd[hwnd]["pid"]

    def is_cloaked(self, hwnd):
        return self._by_hwnd[hwnd]["cloaked"]

    def dwm_bounds(self, hwnd):
        w = self._by_hwnd[hwnd]
        return w["rect"] if w["dwm_ok"] else None

    def window_rect(self, hwnd):
        self.window_rect_calls.append(hwnd)
        return self._by_hwnd[hwnd]["getrect"]


# --- rect math + canonical bounds -------------------------------------------


def test_dwm_extended_bounds_are_canonical_and_window_rect_not_called():
    api = FakeApi([win(rect=(100, 50, 500, 350), getrect=(92, 42, 508, 358))])
    (w,) = list_windows(api=api)
    assert w["rect"] == {"left": 100, "top": 50, "right": 500, "bottom": 350}
    assert w["rect"]["right"] - w["rect"]["left"] == 400
    assert w["rect"]["bottom"] - w["rect"]["top"] == 300
    assert api.window_rect_calls == []


def test_falls_back_to_get_window_rect_only_when_dwm_fails():
    api = FakeApi([win(rect=(100, 50, 500, 350), getrect=(92, 42, 508, 358), dwm_ok=False)])
    (w,) = list_windows(api=api)
    assert w["rect"] == {"left": 92, "top": 42, "right": 508, "bottom": 358}
    assert api.window_rect_calls == [1]


def test_negative_origin_rect_is_preserved():
    api = FakeApi([win(rect=(-1920, 0, -1000, 1040))])
    (w,) = list_windows(api=api)
    assert w["rect"] == {"left": -1920, "top": 0, "right": -1000, "bottom": 1040}


def test_dwm_constants_match_spec():
    assert windows_enum.DWMWA_EXTENDED_FRAME_BOUNDS == 9
    assert windows_enum.DWMWA_CLOOKED == 14


# --- listing filters ---------------------------------------------------------


def test_cloaked_window_is_skipped():
    api = FakeApi([win(hwnd=1), win(hwnd=2, title="Other desktop app", cloaked=True)])
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]


def test_minimized_window_is_skipped_even_with_positive_rect():
    # Iconic placeholder rect, as Rust's `minimized` test window.
    api = FakeApi(
        [
            win(hwnd=1),
            win(hwnd=2, title="Minimized", rect=(-32000, -32000, -31840, -31972), minimized=True),
        ]
    )
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]


def test_invisible_window_is_skipped_without_further_queries():
    api = FakeApi([win(hwnd=1), win(hwnd=2, title="Hidden", visible=False)])
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]
    assert api.title_calls == [1]


@pytest.mark.parametrize("title", ["", "   "])
def test_empty_title_is_skipped(title):
    api = FakeApi([win(hwnd=1), win(hwnd=2, title=title)])
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]


def test_unidentified_pid_zero_is_skipped():
    api = FakeApi([win(hwnd=1), win(hwnd=2, title="Orphan", pid=0)])
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]


@pytest.mark.parametrize(
    "rect",
    [(100, 50, 100, 350), (100, 50, 500, 50), (500, 350, 100, 50)],
)
def test_degenerate_rect_is_skipped(rect):
    api = FakeApi([win(hwnd=1), win(hwnd=2, title="Degenerate", rect=rect)])
    assert [w["hwnd"] for w in list_windows(api=api)] == [1]


def test_listed_window_shape_and_z_order():
    api = FakeApi([win(hwnd=7, title="Front", pid=11), win(hwnd=3, title="Back", pid=12)])
    windows = list_windows(api=api)
    assert windows == [
        {
            "hwnd": 7,
            "title": "Front",
            "pid": 11,
            "rect": {"left": 100, "top": 50, "right": 500, "bottom": 350},
            "visible": True,
            "cloaked": False,
        },
        {
            "hwnd": 3,
            "title": "Back",
            "pid": 12,
            "rect": {"left": 100, "top": 50, "right": 500, "bottom": 350},
            "visible": True,
            "cloaked": False,
        },
    ]


def test_listable_pure_core_filters_raw_windows():
    raw = [
        RawWindow(hwnd=1, pid=42, title="Kept", bounds=(0, 0, 10, 10), visible=True, minimized=False, cloaked=False),
        RawWindow(hwnd=2, pid=42, title="Hidden", bounds=(0, 0, 10, 10), visible=False, minimized=False, cloaked=False),
        RawWindow(hwnd=3, pid=42, title="Cloaked", bounds=(0, 0, 10, 10), visible=True, minimized=False, cloaked=True),
        RawWindow(hwnd=4, pid=42, title="Iconic", bounds=(0, 0, 10, 10), visible=True, minimized=True, cloaked=False),
    ]
    assert [w["hwnd"] for w in _listable(raw)] == [1]


def test_ensure_dpi_aware_is_called_before_enumeration(monkeypatch):
    calls = []
    monkeypatch.setattr(windows_enum, "ensure_dpi_aware", lambda: calls.append(True))
    list_windows(api=FakeApi([win()]))
    assert calls == [True]


# --- find_window -------------------------------------------------------------


def _fake_windows():
    return list_windows(
        api=FakeApi(
            [
                win(hwnd=1, title="Notepad — notes.txt", pid=42),
                win(hwnd=2, title="Calculator", pid=43),
                win(hwnd=3, title="notepad++ — code", pid=42),
            ]
        )
    )


def test_find_window_by_title_substring_case_insensitive_first_match():
    windows = _fake_windows()
    assert find_window("NOTE", windows=windows)["hwnd"] == 1
    assert find_window("pad++", windows=windows)["hwnd"] == 3


def test_find_window_by_pid_first_match():
    windows = _fake_windows()
    assert find_window(pid=43, windows=windows)["hwnd"] == 2
    assert find_window(pid=42, windows=windows)["hwnd"] == 1


def test_find_window_both_filters_must_match():
    windows = _fake_windows()
    assert find_window("notepad", pid=42, windows=windows)["hwnd"] == 1
    assert find_window("calculator", pid=42, windows=windows) is None


def test_find_window_no_filters_returns_frontmost_and_no_match_returns_none():
    windows = _fake_windows()
    assert find_window(windows=windows)["hwnd"] == 1
    assert find_window("does not exist", windows=windows) is None
    assert find_window(pid=9999, windows=windows) is None
    assert find_window("x", windows=[]) is None


def test_find_window_enumerates_through_injected_api():
    api = FakeApi([win(hwnd=9, title="Target", pid=7)])
    assert find_window("target", api=api)["hwnd"] == 9


# --- platform behaviour ------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="real enumeration on Windows")
def test_non_windows_without_api_returns_empty():
    assert list_windows() == []
    assert find_window("anything") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only integration")
def test_real_listing_shape_only():
    windows = list_windows()
    assert isinstance(windows, list)
    for w in windows:
        assert set(w) == {"hwnd", "title", "pid", "rect", "visible", "cloaked"}
        assert isinstance(w["hwnd"], int)
        assert isinstance(w["title"], str) and w["title"].strip()
        assert isinstance(w["pid"], int) and w["pid"] > 0
        assert set(w["rect"]) == {"left", "top", "right", "bottom"}
        assert all(isinstance(v, int) for v in w["rect"].values())
        assert w["rect"]["right"] > w["rect"]["left"]
        assert w["rect"]["bottom"] > w["rect"]["top"]
        assert w["visible"] is True
        assert w["cloaked"] is False
