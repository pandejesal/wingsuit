"""T1/T2/T3 local-live (WINDOWS-FORK-SPEC): env opt-in, confirm fast-deny,
expected_seq, status/observe fields. Fakes only: the live backend and the
input monitor are always injected fakes, so no real input is ever posted."""

import asyncio
import sys
from io import BytesIO

import pytest
from PIL import Image

from freefall.config import Config
from freefall.server.session import Session

# A shortcut that triggers the real platform's confirmation rule.
DELETE = "press shift+delete" if sys.platform == "win32" else "press cmd+delete"


def _jpeg():
    buf = BytesIO()
    Image.new("RGB", (128, 96), "white").save(buf, "JPEG")
    return buf.getvalue()


class FakeBackend:
    """Records posts instead of injecting input."""

    name = "fake-live"

    def __init__(self):
        self.posted = []

    def post(self, ev):
        self.posted.append(ev)


class FakeMonitor:
    """Same contract as UserInputMonitor: start()/stop()/error/killswitch."""

    instances = []
    fail = False

    def __init__(self, killswitch, on_user_input=None, on_kill=None):
        self.killswitch = killswitch
        self.on_user_input = on_user_input
        self.on_kill = on_kill
        self.error = None
        self.started = False
        self.stopped = False
        FakeMonitor.instances.append(self)

    def start(self):
        self.started = True
        if FakeMonitor.fail:
            self.error = "fake monitor could not install"
        return self

    def stop(self):
        self.stopped = True


def _fake_capture(monkeypatch, calls=None):
    """Local capture autostart pushes exactly one 128x96 frame, no real grab."""
    from freefall.capture.capturer import Capturer
    from freefall.types import DisplayGeometry, Frame

    display = DisplayGeometry(1, 0, 0, 128, 96, 1)

    class CapBackend:
        name = "fake-capture"

        def grab(self, display_, max_edge):
            raise AssertionError("tests must never grab the real screen")

    def make_backend(*args, **kwargs):
        if calls is not None:
            calls.append(args)
        return CapBackend()

    def fake_start(self):
        if self.ring.newest() is None:
            self.ring.push(Frame(_jpeg(), 128, 96, 0.0, display=display))
        return self

    monkeypatch.setattr("freefall.capture.backends.make_backend", make_backend)
    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr(Capturer, "start", fake_start)


def _arm_fakes(monkeypatch):
    """Inject the fake live backend + monitor; return (backend, make_calls)."""
    backend = FakeBackend()
    make_calls = []
    FakeMonitor.instances = []
    FakeMonitor.fail = False

    def make_input_backend(live=False):
        make_calls.append(live)
        return backend

    monkeypatch.setattr("freefall.act.backend.make_input_backend", make_input_backend)
    monkeypatch.setattr("freefall.act.interrupt.UserInputMonitor", FakeMonitor)
    return backend, make_calls


def _session():
    return Session(Config(provider="fake", decider="fake", stt="fake:search"))


def test_default_off_never_posts(monkeypatch):
    monkeypatch.delenv("FREEFALL_LOCAL_LIVE", raising=False)
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, make_calls = _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            assert s.local and not s.local_live_requested and not s.local_live
            assert s.modes == {"dry-run"}
            with pytest.raises(ValueError):
                await s.call("set_mode", mode="background")
            result = await s.call("act", lines=["click 10 10"])
            assert result == ["click 10 10 (ok, simulated)"]
            # The live factory was never called and nothing was posted to it.
            assert make_calls == [] and backend.posted == []
            assert FakeMonitor.instances == []
            from freefall.act.quartz import DryRunBackend

            assert isinstance(s.brain().executor.backend, DryRunBackend)
        finally:
            s.tasks.close()

    asyncio.run(run())


def test_optin_posts_only_to_fake(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, make_calls = _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            assert s.modes == {"dry-run", "background", "guide"}
            assert "drive" not in s.modes
            assert not s.local_live  # not armed until a posting mode is entered
            assert await s.call("set_mode", mode="background") == {"mode": "background"}
            assert s.local_live and make_calls == [True]
            monitor = FakeMonitor.instances[-1]
            assert monitor.started and not monitor.stopped
            assert s.brain().executor.backend is backend
            assert s.brain().executor.live is True
            result = await s.call("act", lines=["click 10 10", "press space"])
            assert result == ["click 10 10 (ok)", "press space (ok)"]
            assert backend.posted  # every post went to the fake, nowhere else
            # Leaving posting modes disarms and stops the monitor.
            await s.call("set_mode", mode="dry-run")
            assert not s.local_live and monitor.stopped
            assert backend.posted  # unchanged count checked below via dry act
            backend.posted.clear()
            await s.call("act", lines=["click 10 10"])
            assert backend.posted == []
        finally:
            await s.close()

    asyncio.run(run())


def test_drive_needs_drive_env(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            with pytest.raises(ValueError):
                await s.call("set_mode", mode="drive")
            assert s.mode == "dry-run" and not s.local_live
        finally:
            await s.close()

    asyncio.run(run())

    # With the drive env too, drive arms (env is the local consent).
    monkeypatch.setenv("FREEFALL_LOCAL_DRIVE", "1")
    backend, _ = _arm_fakes(monkeypatch)

    async def run_drive():
        s = _session()
        try:
            assert "drive" in s.modes
            await s.call("set_mode", mode="drive")
            assert s.local_live
            assert await s.call("act", lines=["click 10 10"]) == ["click 10 10 (ok)"]
            assert backend.posted
        finally:
            await s.close()

    asyncio.run(run_drive())


def test_confirm_without_index_denies_fast(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, _ = _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            await s.call("set_mode", mode="background")
            loop = asyncio.get_running_loop()
            start = loop.time()
            # No 60s hang: an unconfirmed confirm-line denies immediately.
            result = await asyncio.wait_for(s.call("act", lines=[DELETE]), 5)
            assert loop.time() - start < 5
            assert "denied" in result[0] and "not confirmed" in result[0]
            assert backend.posted == []
            # Naming a different index does not confirm line 0.
            result = await s.call("act", lines=[DELETE], confirmed=[1])
            assert "denied" in result[0] and backend.posted == []
            # The pre-confirmed index passes and posts (to the fake only).
            # The earlier denies stopped the kill switch; the new batch's
            # reset point must clear it for this to run.
            result = await s.call("act", lines=[DELETE], confirmed=[0])
            assert result == [f"{DELETE} (ok)"]
            assert backend.posted
        finally:
            await s.close()

    asyncio.run(run())


def test_expected_seq_and_line_cap(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, _ = _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            await s.call("set_mode", mode="background")
            with pytest.raises(ValueError, match="stale frame"):
                await s.call("act", lines=["click 10 10"], expected_seq=999)
            assert backend.posted == []
            seq = s.ring.newest().seq
            result = await s.call("act", lines=["click 10 10"], expected_seq=seq)
            assert result == ["click 10 10 (ok)"] and backend.posted
            backend.posted.clear()
            with pytest.raises(ValueError, match="too many lines"):
                await s.call("act", lines=["click 10 10"] * 21)
            assert backend.posted == []
            with pytest.raises(ValueError):
                await s.call("act", lines=["click 10 10"], confirmed=["0"])
        finally:
            await s.close()

    asyncio.run(run())


def test_monitor_failure_fails_closed(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, _ = _arm_fakes(monkeypatch)
    FakeMonitor.fail = True
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            with pytest.raises(ValueError, match="user-input monitor"):
                await s.call("set_mode", mode="background")
            assert s.mode == "dry-run" and not s.local_live
            monitor = FakeMonitor.instances[-1]
            assert monitor.started and monitor.stopped  # cleaned up on failure
            result = await s.call("act", lines=["click 10 10"])
            assert result == ["click 10 10 (ok, simulated)"]
            assert backend.posted == []  # discarded live backend never posted
        finally:
            await s.close()

    asyncio.run(run())


def test_status_starts_no_capture(monkeypatch):
    monkeypatch.delenv("FREEFALL_LOCAL_LIVE", raising=False)
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    calls = []
    _fake_capture(monkeypatch, calls)

    async def run():
        s = _session()
        try:
            status = await s.call("status")
            assert status == {"mode": "dry-run", "local": True, "busy": False}
            assert s.capture is None and calls == []
            job = asyncio.create_task(asyncio.sleep(30))
            s.job = job
            try:
                assert (await s.call("status"))["busy"] is True
            finally:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            assert s.capture is None and calls == []
        finally:
            s.tasks.close()

    asyncio.run(run())


def test_observe_additive_fields(monkeypatch):
    monkeypatch.setenv("FREEFALL_LOCAL_LIVE", "1")
    monkeypatch.delenv("FREEFALL_LOCAL_DRIVE", raising=False)
    backend, _ = _arm_fakes(monkeypatch)
    _fake_capture(monkeypatch)

    async def run():
        s = _session()
        try:
            data = await s.call("observe")
            assert data["width"] == 128 and data["height"] == 96
            assert data["local"] is True and data["backend"] == "dry-run"
            assert data["mode"] == "dry-run" and data["seq"] >= 1 and data["jpeg"]
            await s.call("set_mode", mode="background")
            data = await s.call("observe")
            assert data["backend"] == "windows-live" and data["mode"] == "background"
        finally:
            await s.close()

    asyncio.run(run())
