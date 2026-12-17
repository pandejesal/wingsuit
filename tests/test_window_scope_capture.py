"""Window-scoped local capture (#5) + multi-point occlusion (#6): fakes only.

Never grabs a real screen, never needs a real window, never posts input.
"""
from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from freefall.capture import backends, capturer as capturer_mod, windows_enum
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate, downscale
from freefall.config import Config
from freefall.server.session import Session
from freefall.types import DisplayGeometry

DISPLAY = DisplayGeometry(1, 0, 0, 800, 600, 1.0)
WIN_RECT = {"left": 100, "top": 50, "right": 300, "bottom": 150}
GRAB_RECT = {"left": 100, "top": 50, "width": 200, "height": 100}
WIN = {
    "hwnd": 42,
    "title": "Demo Note",
    "pid": 7,
    "rect": dict(WIN_RECT),
    "visible": True,
    "cloaked": False,
}
TARGET = {"hwnd": 42, "rect": dict(WIN_RECT)}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("FREEFALL_WINDOW_TITLE", raising=False)
    monkeypatch.delenv("FREEFALL_TARGET_APP", raising=False)


# ----------------------------------------------------------------- helpers


class FakeBackend:
    """Both capture adapters, recording calls; no real screen access."""

    name = "fake-capture"

    def __init__(self):
        self.grabs = []
        self.region_grabs = []

    def grab(self, display, max_edge):
        self.grabs.append((display, max_edge))
        size = (max(1, int(display.width_pt)), max(1, int(display.height_pt)))
        return downscale(Image.new("RGB", size, (10, 20, 30)), max_edge)

    def grab_region(self, rect, max_edge):
        self.region_grabs.append((dict(rect), max_edge))
        return downscale(Image.new("RGB", (rect["width"], rect["height"]), (10, 20, 30)), max_edge)


class FakeShot:
    def __init__(self, size):
        self.size = size
        self.bgra = bytes((1, 2, 3, 255)) * (size[0] * size[1])


class FakeMSS:
    """Injectable mss factory: a fresh context manager per grab."""

    def __init__(self):
        self.grabs = []

    def __call__(self):
        factory = self

        class _SCT:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def grab(self, region):
                factory.grabs.append(dict(region))
                return FakeShot((region["width"], region["height"]))

        return _SCT()


class FakeClock:
    def now(self):
        return 0.0


def _capturer(backend=None, provider=None, checker=None, max_edge=1280):
    return Capturer(
        backend or FakeBackend(),
        DISPLAY,
        FakeClock(),
        max_edge=max_edge,
        gate=ChangeGate(threshold=0.0, heartbeat_s=0.0),
        target_window_provider=provider,
        window_from_point=checker,
    )


def _install_window_lookup(monkeypatch, window=WIN):
    """Fake C2 enumeration; mutate state['window'] to simulate the window."""
    state = {"window": window}
    monkeypatch.setattr(
        windows_enum,
        "find_window",
        lambda title_substr=None, pid=None: state["window"],
    )
    monkeypatch.setattr(
        windows_enum,
        "list_windows",
        lambda: [state["window"]] if state["window"] is not None else [],
    )
    return state


def _install_capture_fakes(monkeypatch):
    """Fake backend factory, display and topmost checker for Session autostart."""
    backend = FakeBackend()
    make_calls = []
    checked = []

    def make_backend(prefer, exclude_bundle_ids=None, rect=None):
        make_calls.append(
            {
                "prefer": prefer,
                "exclude": exclude_bundle_ids,
                "rect": dict(rect) if isinstance(rect, dict) else None,
            }
        )
        return backend

    def fake_start(self):
        self.capture_once()
        return self

    monkeypatch.setattr(backends, "make_backend", make_backend)
    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: DISPLAY)
    monkeypatch.setattr(
        capturer_mod,
        "window_from_point",
        lambda x, y: checked.append((x, y)) or WIN["hwnd"],
    )
    monkeypatch.setattr(Capturer, "start", fake_start)
    return backend, make_calls, checked


def _session():
    return Session(Config(provider="fake", decider="fake", stt="fake:search"))


# ------------------------------------------- window-scoped local observe (#5)


def test_scoped_capture_uses_mss_window_with_rect(monkeypatch):
    monkeypatch.setenv("FREEFALL_WINDOW_TITLE", "Demo")
    _install_window_lookup(monkeypatch)
    backend, make_calls, checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            data = await s.call("observe")
            assert data["width"] == 200 and data["height"] == 100
            assert s.capture.target_window_provider is not None
        finally:
            await s.close()

    asyncio.run(run())
    assert make_calls == [{"prefer": "mss-window", "exclude": [], "rect": dict(GRAB_RECT)}]
    assert backend.region_grabs[0][0] == GRAB_RECT
    assert backend.grabs == []  # never a whole-display grab
    assert checked == [(200, 100), (150, 100), (250, 100), (200, 75), (200, 125)]


def test_target_window_rect_cfg_scopes_without_title(monkeypatch):
    _install_window_lookup(monkeypatch)
    backend, make_calls, _checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        s.cfg.target_window_rect = dict(WIN_RECT)
        try:
            await s.call("observe")
            assert s.capture.target_window_provider is not None
        finally:
            await s.close()

    asyncio.run(run())
    # Re-resolved by rect match against list_windows (no title/app needle).
    assert make_calls == [{"prefer": "mss-window", "exclude": [], "rect": dict(GRAB_RECT)}]
    assert backend.region_grabs and backend.grabs == []


def test_scoped_provider_gone_yields_no_frame(monkeypatch):
    monkeypatch.setenv("FREEFALL_WINDOW_TITLE", "Demo")
    state = _install_window_lookup(monkeypatch)
    backend, _make_calls, _checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            await s.call("observe")  # first frame while the window is present
            newest = s.ring.newest()
            state["window"] = None  # the window closed
            assert s.capture.capture_once() is None
            assert s.capture.stats["no_window"] == 1
            assert s.ring.newest() is newest  # no new frame
            assert len(backend.region_grabs) == 1  # no grab after it vanished
        finally:
            await s.close()

    asyncio.run(run())


def test_scoped_initial_missing_window_raises(monkeypatch):
    monkeypatch.setenv("FREEFALL_WINDOW_TITLE", "Ghost")
    _install_window_lookup(monkeypatch, window=None)
    _backend, make_calls, _checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            with pytest.raises(ValueError, match="no window matching"):
                await s.call("observe")
            assert s.capture is None  # fail closed: nothing started
        finally:
            await s.close()

    asyncio.run(run())
    assert make_calls == []


def test_scoped_lookup_unavailable_fails_closed(monkeypatch):
    """A build/platform without the Win32 enumerator: clear ValueError."""
    monkeypatch.setenv("FREEFALL_TARGET_APP", "Demo")
    monkeypatch.setattr(windows_enum, "find_window", None)
    _backend, make_calls, _checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            with pytest.raises(ValueError, match="window scoping failed"):
                await s.call("observe")
            assert s.capture is None
        finally:
            await s.close()

    asyncio.run(run())
    assert make_calls == []


def test_unscoped_capture_unchanged(monkeypatch):
    backend, make_calls, _checked = _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            await s.call("observe")
            assert s.capture.target_window_provider is None
        finally:
            await s.close()

    asyncio.run(run())
    assert make_calls == [{"prefer": "auto", "exclude": [], "rect": None}]
    assert backend.grabs and backend.region_grabs == []


def test_unscoped_never_consults_windows_enum(monkeypatch):
    """No scope requested: platforms lacking the Win32 enumerator are unaffected."""

    def boom(*_args, **_kwargs):
        raise AssertionError("windows_enum must not be consulted without a scope")

    monkeypatch.setattr(windows_enum, "find_window", boom)
    monkeypatch.setattr(windows_enum, "list_windows", boom)
    _install_capture_fakes(monkeypatch)

    async def run():
        s = _session()
        try:
            data = await s.call("observe")
            assert data["width"] == 800 and data["height"] == 600
        finally:
            await s.close()

    asyncio.run(run())


# ------------------------------------------------- multi-point occlusion (#6)


def test_occlusion_points_center_then_cross():
    cap = _capturer()
    # Cross of five samples: center first, then 25%/75% on each axis.
    assert cap._occlusion_points(100, 50, 300, 150) == [(200, 100), (150, 100), (250, 100), (200, 75), (200, 125)]
    assert cap._occlusion_points(0, 0, 100, 400) == [(50, 200), (25, 200), (75, 200), (50, 100), (50, 300)]
    # Tiny rect: every probe stays clamped inside [left, right-1] x [top, bottom-1].
    for x, y in cap._occlusion_points(5, 5, 6, 7):
        assert 5 <= x <= 5 and 5 <= y <= 6


def test_multi_point_occlusion_rejects_foreign_probe():
    calls = []

    def checker(x, y):
        calls.append((x, y))
        return 7 if (x, y) == (200, 125) else 42  # the 75% inset is covered

    backend = FakeBackend()
    cap = _capturer(backend=backend, provider=lambda: TARGET, checker=checker)
    assert cap.capture_once() is None
    assert calls == [(200, 100), (150, 100), (250, 100), (200, 75), (200, 125)]
    assert cap.stats["occluded"] == 1
    assert backend.region_grabs == []


def test_multi_point_occlusion_all_match_keeps_frame():
    calls = []

    def checker(x, y):
        calls.append((x, y))
        return 42

    cap = _capturer(provider=lambda: TARGET, checker=checker)
    frame = cap.capture_once()
    assert frame is not None
    assert calls == [(200, 100), (150, 100), (250, 100), (200, 75), (200, 125)]


def test_multi_point_checker_exception_at_inset_fails_closed():
    def checker(x, y):
        if (x, y) != (200, 100):
            raise RuntimeError("win32 gone")
        return 42

    cap = _capturer(provider=lambda: TARGET, checker=checker)
    assert cap.capture_once() is None
    assert cap.stats["occluded"] == 1


def test_window_backend_with_fake_mss_and_multi_point_checker(monkeypatch):
    monkeypatch.setattr(backends, "ensure_dpi_aware", lambda: None)
    fake = FakeMSS()
    backend = backends.WindowMSSBackend(
        mss_factory=fake, virtual_screen=(-200, -100, 1800, 900)
    )
    cap = _capturer(backend=backend, provider=lambda: TARGET, checker=lambda x, y: 42, max_edge=100)
    frame = cap.capture_once()
    assert frame is not None
    assert fake.grabs == [GRAB_RECT]
    assert frame.meta["backend"] == "mss-window"
