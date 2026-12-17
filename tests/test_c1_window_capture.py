"""SPEC C1 window-region capture: fake mss / fake provider only.

Never grabs a real screen, never needs a real window, never posts input.
The DPI helper is stubbed out so no real Win32 DPI state is touched either.
"""
from __future__ import annotations

import pytest
from PIL import Image

from freefall.capture import backends
from freefall.capture.backends import CaptureError, WindowMSSBackend
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate, downscale
from freefall.types import DisplayGeometry

# Injected virtual screen: deliberately has a negative origin (secondary
# monitor left/above the primary), like a real multi-monitor desktop.
VS = (-200, -100, 1800, 900)
RECT = {"left": 100, "top": 50, "width": 200, "height": 100}


@pytest.fixture(autouse=True)
def _stub_dpi(monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(backends, "ensure_dpi_aware", lambda: events.append("dpi"))
    return events


class FakeShot:
    def __init__(self, size, bgra):
        self.size = size
        self.bgra = bgra


class _FakeSCT:
    def __init__(self, factory):
        self._factory = factory

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def grab(self, region):
        self._factory.events.append("grab")
        self._factory.grabs.append(dict(region))
        if self._factory.error is not None:
            raise self._factory.error
        w, h = region["width"], region["height"]
        size = self._factory.size_override or (w, h)
        return FakeShot(size, bytes((30, 20, 10, 255)) * (w * h))


class FakeMSS:
    """Injectable mss factory: callable returning a per-grab context manager."""

    def __init__(self, *, size_override=None, error=None, events=None):
        self.size_override = size_override
        self.error = error
        self.events = events if events is not None else []
        self.instances = 0
        self.grabs = []

    def __call__(self):
        self.instances += 1
        return _FakeSCT(self)


def make_window_backend(fake=None, rect=None, **kw):
    fake = fake or FakeMSS(events=kw.pop("events", None))
    backend = WindowMSSBackend(rect, mss_factory=fake, virtual_screen=VS, **kw)
    return backend, fake


# ---------------------------------------------------------------- backends


def test_grab_region_happy_downscale_and_per_grab_instance(_stub_dpi):
    backend, fake = make_window_backend(events=_stub_dpi)
    img = backend.grab_region(dict(RECT), max_edge=50)
    assert img.size == (50, 25)  # downscaled via gate.fit_size/downscale
    assert fake.grabs == [RECT]
    backend.grab_region(dict(RECT), max_edge=50)
    assert fake.instances == 2  # fresh mss instance per grab (thread-affine)
    assert fake.grabs == [RECT, RECT]


def test_grab_region_full_size_when_under_cap():
    backend, fake = make_window_backend()
    img = backend.grab_region({"left": -50, "top": -20, "width": 10, "height": 8}, max_edge=1280)
    assert img.size == (10, 8)
    assert fake.grabs == [{"left": -50, "top": -20, "width": 10, "height": 8}]


def test_grab_region_calls_dpi_aware_before_grab(_stub_dpi):
    backend, _fake = make_window_backend(events=_stub_dpi)
    backend.grab_region(dict(RECT), max_edge=1280)
    assert _stub_dpi.index("dpi") < _stub_dpi.index("grab")


@pytest.mark.parametrize("field", ["left", "top", "width", "height"])
@pytest.mark.parametrize("bad", [True, 10.0, "10", None])
def test_grab_region_rejects_non_strict_ints(field, bad):
    backend, fake = make_window_backend()
    rect = dict(RECT)
    rect[field] = bad
    with pytest.raises(CaptureError):
        backend.grab_region(rect, max_edge=1280)
    assert fake.grabs == []  # validated before any grab


@pytest.mark.parametrize("rect", [
    {"left": 0, "top": 0, "width": 0, "height": 10},
    {"left": 0, "top": 0, "width": 10, "height": 0},
    {"left": 0, "top": 0, "width": -5, "height": 10},
    {"left": 0, "top": 0, "width": 10},           # missing height
    (0, 0, 10, 10),                                # not a mapping
    "rect",
])
def test_grab_region_rejects_empty_or_malformed_rects(rect):
    backend, fake = make_window_backend()
    with pytest.raises(CaptureError):
        backend.grab_region(rect, max_edge=1280)
    assert fake.grabs == []


@pytest.mark.parametrize("rect", [
    {"left": -201, "top": 0, "width": 10, "height": 10},     # spills left
    {"left": 0, "top": -101, "width": 10, "height": 10},     # spills top
    {"left": 1795, "top": 0, "width": 10, "height": 10},     # spills right
    {"left": 0, "top": 895, "width": 10, "height": 10},      # spills bottom
    {"left": 5000, "top": 5000, "width": 100, "height": 100},  # fully off-screen
])
def test_grab_region_requires_full_virtual_screen_containment(rect):
    backend, fake = make_window_backend()
    with pytest.raises(CaptureError, match="not fully inside virtual screen"):
        backend.grab_region(rect, max_edge=1280)
    assert fake.grabs == []  # never clipped / black-padded by falling through to mss


def test_grab_region_rect_exactly_on_virtual_screen_edge_is_ok():
    backend, fake = make_window_backend()
    img = backend.grab_region({"left": -200, "top": -100, "width": 2000, "height": 1000}, max_edge=1280)
    assert img.width <= 1280 and fake.grabs  # grabbed, not rejected


def test_virtual_screen_unavailable_or_invalid_fails_closed():
    backend, fake = make_window_backend()
    backend._virtual_screen = lambda: None
    with pytest.raises(CaptureError, match="bounds unavailable"):
        backend.grab_region(dict(RECT), max_edge=1280)
    backend._virtual_screen = (0.0, 0, 100, 100)  # float bound: strict-int reject
    with pytest.raises(CaptureError):
        backend.grab_region(dict(RECT), max_edge=1280)
    backend._virtual_screen = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(CaptureError, match="bounds unavailable"):
        backend.grab_region(dict(RECT), max_edge=1280)
    assert fake.grabs == []


def test_screenshot_error_wrapped_as_capture_error():
    mss = pytest.importorskip("mss")
    from mss.exception import ScreenShotError

    err = ScreenShotError("nope")
    backend, fake = make_window_backend(fake=FakeMSS(error=err))
    with pytest.raises(CaptureError) as excinfo:
        backend.grab_region(dict(RECT), max_edge=1280)
    assert excinfo.value.__cause__ is err
    assert fake.grabs == [RECT]  # grab attempted (rect itself was valid)


def test_shot_size_mismatch_rejected():
    backend, _fake = make_window_backend(fake=FakeMSS(size_override=(1, 1)))
    with pytest.raises(CaptureError, match="does not match"):
        backend.grab_region(dict(RECT), max_edge=1280)


def test_mss_injectable_via_attribute_assignment():
    backend = WindowMSSBackend(virtual_screen=VS)  # real mss class, never called
    fake = FakeMSS()
    backend._mss = fake
    img = backend.grab_region(dict(RECT), max_edge=1280)
    assert img.size == (200, 100)
    assert fake.grabs == [RECT]


def test_grab_adapter_raises_without_rect_never_falls_back():
    backend, fake = make_window_backend()
    display = DisplayGeometry(1, 0, 0, 1920, 1080, 1.0)
    with pytest.raises(CaptureError, match="no window rect"):
        backend.grab(display, max_edge=1280)
    assert fake.grabs == []


def test_grab_adapter_uses_stored_rect_ignoring_display():
    backend, fake = make_window_backend(rect=dict(RECT))
    display = DisplayGeometry(9, 0, 0, 10, 10, 1.0)  # display arg must be ignored
    img = backend.grab(display, max_edge=1280)
    assert img.size == (200, 100)
    assert fake.grabs == [RECT]


def test_make_backend_mss_window():
    backend = backends.make_backend("mss-window", rect=dict(RECT))
    assert isinstance(backend, WindowMSSBackend)
    assert backend.name == "mss-window"
    assert backend.rect == RECT
    fake = FakeMSS()
    backend._mss = fake
    backend._virtual_screen = VS
    assert backend.grab_region(dict(RECT), max_edge=1280).size == (200, 100)

    no_rect = backends.make_backend("mss-window")
    no_rect._mss = FakeMSS()
    with pytest.raises(CaptureError):
        no_rect.grab(DisplayGeometry(1, 0, 0, 800, 600, 1.0), max_edge=1280)


def test_make_backend_existing_names_unchanged():
    assert isinstance(backends.make_backend("mss"), backends.MSSBackend)
    with pytest.raises(CaptureError, match="unknown capture backend"):
        backends.make_backend("nope")


def test_virtual_screen_bounds_non_windows_returns_none(monkeypatch):
    monkeypatch.setattr(backends.sys, "platform", "linux")
    assert backends.virtual_screen_bounds() is None


# ---------------------------------------------------------------- capturer


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t


class FakeBackend:
    """Generic grab(display, max_edge) backend recording every call."""

    name = "fake"

    def __init__(self):
        self.grabs = []

    def grab(self, display, max_edge):
        self.grabs.append((display, max_edge))
        img = Image.new("RGB", (max(1, int(display.width_pt)), max(1, int(display.height_pt))), (200, 100, 50))
        return downscale(img, max_edge)


DISPLAY = DisplayGeometry(1, 0, 0, 800, 600, 1.0)
TARGET = {"hwnd": 42, "rect": {"left": 100, "top": 50, "right": 300, "bottom": 150}}


def make_capturer(backend=None, provider=None, checker=None, max_edge=1280):
    return Capturer(
        backend or FakeBackend(),
        DISPLAY,
        FakeClock(),
        max_edge=max_edge,
        gate=ChangeGate(threshold=0.0, heartbeat_s=0.0),
        target_window_provider=provider,
        window_from_point=checker,
    )


def test_capturer_no_provider_regression():
    backend = FakeBackend()
    cap = make_capturer(backend=backend)
    frame = cap.capture_once()
    assert frame is not None
    assert frame.display is DISPLAY
    assert backend.grabs[0][0] is DISPLAY
    assert cap.stats["grabs"] == 1 and cap.stats["kept"] == 1


def test_capturer_provider_none_no_frame_fail_closed():
    backend = FakeBackend()
    cap = make_capturer(backend=backend, provider=lambda: None, checker=lambda x, y: 42)
    assert cap.capture_once() is None
    assert backend.grabs == []
    assert cap.ring.newest() is None
    assert cap.stats["no_window"] == 1
    assert cap.stats["grabs"] == 0


def test_capturer_window_mode_stamps_synthetic_display():
    backend = FakeBackend()
    centers = []

    def checker(x, y):
        centers.append((x, y))
        return 42

    cap = make_capturer(backend=backend, provider=lambda: TARGET, checker=checker)
    frame = cap.capture_once()
    assert frame is not None
    # Center first, then the 25%/75% cross on both axes (multi-point occlusion).
    assert centers == [(200, 100), (150, 100), (250, 100), (200, 75), (200, 125)]
    assert frame.display.x == 100 and frame.display.y == 50
    assert frame.display.width_pt == 200 and frame.display.height_pt == 100
    assert frame.display.scale == 1.0
    assert frame.meta["window_hwnd"] == 42
    assert frame.meta["window_rect"] == [100, 50, 300, 150]
    # generic backend got the synthetic display
    assert backend.grabs[0][0].x == 100 and backend.grabs[0][0].width_pt == 200


def test_capturer_occluded_or_unknown_topmost_no_frame():
    for found in (7, None):
        backend = FakeBackend()
        cap = make_capturer(backend=backend, provider=lambda: TARGET, checker=lambda x, y, f=found: f)
        assert cap.capture_once() is None
        assert backend.grabs == []
        assert cap.stats["occluded"] == 1


def test_capturer_checker_exception_fails_closed():
    backend = FakeBackend()

    def boom(x, y):
        raise RuntimeError("win32 gone")

    cap = make_capturer(backend=backend, provider=lambda: TARGET, checker=boom)
    assert cap.capture_once() is None
    assert backend.grabs == []
    assert cap.stats["occluded"] == 1


@pytest.mark.parametrize("target", [
    {"hwnd": 42, "rect": {"left": 100, "top": 50, "right": 100, "bottom": 150}},   # zero width
    {"hwnd": 42, "rect": {"left": 100.0, "top": 50, "right": 300, "bottom": 150}},  # float
    {"hwnd": True, "rect": {"left": 100, "top": 50, "right": 300, "bottom": 150}},  # bool hwnd
    {"hwnd": 42},                                                                  # no rect
    {"hwnd": 42, "rect": {"left": 100, "top": 50, "right": 300}},                  # missing bottom
    "not-a-dict",
])
def test_capturer_malformed_target_no_frame(target):
    backend = FakeBackend()
    cap = make_capturer(backend=backend, provider=lambda: target, checker=lambda x, y: 42)
    assert cap.capture_once() is None
    assert backend.grabs == []
    assert cap.stats["invalid_window"] == 1


def test_capturer_provider_exception_no_frame():
    backend = FakeBackend()

    def bad_provider():
        raise RuntimeError("enum failed")

    cap = make_capturer(backend=backend, provider=bad_provider, checker=lambda x, y: 42)
    assert cap.capture_once() is None
    assert backend.grabs == []
    assert cap.stats["invalid_window"] == 1


def test_capturer_plain_rect_provider_without_hwnd():
    # M3 (security review): a rect-only provider has no hwnd, so the
    # topmost-at-center occlusion check cannot run. Window mode must fail
    # closed instead of silently capturing whatever covers the target.
    backend = FakeBackend()
    calls = []
    cap = make_capturer(
        backend=backend,
        provider=lambda: {"left": 10, "top": 20, "right": 110, "bottom": 70},
        checker=lambda x, y: calls.append((x, y)) or 999,
    )
    frame = cap.capture_once()
    assert frame is None
    assert calls == []
    assert backend.grabs == []
    assert cap.stats["invalid_window"] == 1


def test_capturer_provider_refreshed_each_grab_window_moves():
    backend = FakeBackend()
    targets = iter([
        {"hwnd": 1, "rect": {"left": 0, "top": 0, "right": 100, "bottom": 50}},
        {"hwnd": 1, "rect": {"left": 500, "top": 300, "right": 700, "bottom": 450}},
    ])
    cap = make_capturer(backend=backend, provider=lambda: next(targets), checker=lambda x, y: 1)
    f1 = cap.capture_once()
    f2 = cap.capture_once()
    assert (f1.display.x, f1.display.y) == (0, 0)
    assert (f2.display.x, f2.display.y) == (500, 300)
    assert backend.grabs[1][0].x == 500


def test_capturer_prefers_grab_region_when_backend_has_it():
    class BothBackend:
        name = "both"

        def __init__(self):
            self.region_calls = []
            self.grab_calls = []

        def grab_region(self, rect, max_edge):
            self.region_calls.append((rect, max_edge))
            return downscale(Image.new("RGB", (rect["width"], rect["height"]), (1, 2, 3)), max_edge)

        def grab(self, display, max_edge):
            self.grab_calls.append(display)
            return Image.new("RGB", (5, 5))

    backend = BothBackend()
    cap = make_capturer(backend=backend, provider=lambda: TARGET, checker=lambda x, y: 42)
    frame = cap.capture_once()
    assert frame is not None and frame.width == 200
    assert backend.region_calls == [({"left": 100, "top": 50, "width": 200, "height": 100}, 1280)]
    assert backend.grab_calls == []


def test_capturer_with_real_window_backend_and_fake_mss():
    """End-to-end wiring: provider -> occlusion -> grab_region -> synthetic frame."""
    fake = FakeMSS()
    backend = WindowMSSBackend(mss_factory=fake, virtual_screen=VS)
    cap = make_capturer(backend=backend, provider=lambda: TARGET, checker=lambda x, y: 42, max_edge=100)
    frame = cap.capture_once()
    assert frame is not None
    assert fake.grabs == [{"left": 100, "top": 50, "width": 200, "height": 100}]
    assert frame.display.x == 100 and frame.display.width_pt == 200 and frame.display.scale == 1.0
    assert (frame.width, frame.height) == (100, 50)  # backend downscaled to max_edge
    assert frame.meta["backend"] == "mss-window"


def test_default_window_from_point_non_windows_returns_none(monkeypatch):
    from freefall.capture import capturer as capmod

    monkeypatch.setattr(capmod.sys, "platform", "linux")
    assert capmod.window_from_point(10, 20) is None
