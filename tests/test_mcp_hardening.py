"""MCP Bridge hardening: bounded replies, endpoint validation, stderr-only
fallback logging, and FREEFALL_CONFIG handling.

All endpoint/session collaborators are fakes: no real brain is contacted,
no real input is posted, and stdout stays clean (it is the MCP pipe).
"""
import asyncio
import json
import sys

import pytest

import freefall.mcp as mcp
from freefall.mcp import Bridge


class FakeWriter:
    def __init__(self):
        self.sent = []
        self.closed = False

    def write(self, data):
        self.sent.append(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeReader:
    def __init__(self, line=b"", hang=False):
        self.line = line
        self.hang = hang

    async def readline(self):
        if self.hang:
            await asyncio.Future()  # never completes; wait_for must cancel it
        return self.line


class FakeSession:
    instances = []

    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []
        self.closed = False
        FakeSession.instances.append(self)

    async def call(self, op, **args):
        self.calls.append((op, args))
        return {"op": op, "args": args}

    async def close(self):
        self.closed = True


def use_endpoint(monkeypatch, reader, writer, token="tok-123"):
    async def fake_open(path):
        return reader, writer, token

    monkeypatch.setattr(Bridge, "_open_windows", staticmethod(fake_open))
    # Bridge.call dispatches on sys.platform; force the Windows branch so
    # these fakes work on every test platform.
    monkeypatch.setattr(sys, "platform", "win32")


def local_bridge():
    FakeSession.instances.clear()
    bridge = Bridge()
    bridge.local = FakeSession("local-cfg")
    return bridge


def test_open_windows_rejects_bad_port_and_token(tmp_path):
    async def run():
        async def handler(reader, writer):
            writer.close()

        listener = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            port = listener.sockets[0].getsockname()[1]
            path = tmp_path / "control.json"

            def endpoint(payload):
                path.write_text(json.dumps(payload), encoding="utf-8")
                return path

            good = await Bridge._open_windows(endpoint({"port": port, "token": "tok-123"}))
            assert good is not None and good[2] == "tok-123"
            good[1].close()

            bad_ports = [0, -1, 65536, 100000, True, None, float(port), str(port), "x", [port]]
            for bad_port in bad_ports:
                assert await Bridge._open_windows(
                    endpoint({"port": bad_port, "token": "t"})
                ) is None, bad_port

            bad_tokens = [5, None, True, ["t"], {"t": 1}]
            for bad_token in bad_tokens:
                assert await Bridge._open_windows(
                    endpoint({"port": port, "token": bad_token})
                ) is None, bad_token

            for payload in ({"port": port}, {"token": "t"}, [], "endpoint", 5, None):
                assert await Bridge._open_windows(endpoint(payload)) is None, payload
            assert await Bridge._open_windows(tmp_path / "missing.json") is None
        finally:
            listener.close()
            await asyncio.wait_for(listener.wait_closed(), 5)

    asyncio.run(run())


def test_open_windows_valid_port_range_accepted(tmp_path):
    # A port inside 1..65535 that is actually listening connects; an
    # out-of-range port is rejected before any connection attempt.
    async def run():
        async def handler(reader, writer):
            data = await reader.readline()
            writer.write(b'{"offline": true}\n' if data else b"{}\n")
            await writer.drain()
            writer.close()

        listener = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            port = listener.sockets[0].getsockname()[1]
            assert 1 <= port <= 65535
            path = tmp_path / "control.json"
            path.write_text(json.dumps({"port": port, "token": "t"}), encoding="utf-8")
            reader, writer, token = await Bridge._open_windows(path)
            assert token == "t"
            writer.close()
        finally:
            listener.close()
            await asyncio.wait_for(listener.wait_closed(), 5)

    asyncio.run(run())


def test_call_times_out_to_local_with_fake_reader(monkeypatch, capsys):
    reader, writer = FakeReader(hang=True), FakeWriter()
    use_endpoint(monkeypatch, reader, writer, token="tok-secret")
    bridge = local_bridge()
    bridge.response_timeout_s = 0.05

    async def run():
        # Outer bound so a regression to an unbounded readline fails fast.
        return await asyncio.wait_for(bridge.call("tasks"), 5)

    assert asyncio.run(run()) == {"op": "tasks", "args": {}}
    assert bridge.local.calls == [("tasks", {})]
    assert writer.closed
    out, err = capsys.readouterr()
    assert out == ""  # stdout is the MCP pipe: never log there
    assert "no reply" in err and "tasks" in err
    assert "tok-secret" not in err


def test_call_unauthorized_falls_back_to_local_and_logs_stderr(monkeypatch, capsys):
    reader = FakeReader(b'{"error": "unauthorized"}\n')
    writer = FakeWriter()
    use_endpoint(monkeypatch, reader, writer, token="tok-secret")
    bridge = local_bridge()

    assert asyncio.run(bridge.call("tasks")) == {"op": "tasks", "args": {}}
    assert bridge.local.calls == [("tasks", {})]
    out, err = capsys.readouterr()
    assert out == ""
    assert "unauthorized" in err and "local" in err
    assert "tok-secret" not in err


def test_call_offline_falls_back_to_local_and_logs_stderr(monkeypatch, capsys):
    reader = FakeReader(b'{"offline": true}\n')
    writer = FakeWriter()
    use_endpoint(monkeypatch, reader, writer, token="tok-123")
    bridge = local_bridge()

    assert asyncio.run(bridge.call("tasks")) == {"op": "tasks", "args": {}}
    assert bridge.local.calls == [("tasks", {})]
    out, err = capsys.readouterr()
    assert out == ""
    assert "offline" in err and "local" in err


def test_call_value_still_returns_remote_value(monkeypatch, capsys):
    reader = FakeReader(b'{"value": [1, 2]}\n')
    writer = FakeWriter()
    use_endpoint(monkeypatch, reader, writer, token="tok-123")
    bridge = local_bridge()
    local = bridge.local

    assert asyncio.run(bridge.call("tasks")) == [1, 2]
    assert local.calls == [] and local.closed  # remote value closes local, as before
    sent = json.loads(writer.sent[0])
    assert sent == {"op": "tasks", "token": "tok-123"}
    out, err = capsys.readouterr()
    assert out == "" and err == ""


def test_call_remote_error_still_raises(monkeypatch):
    reader = FakeReader(b'{"error": "boom"}\n')
    writer = FakeWriter()
    use_endpoint(monkeypatch, reader, writer, token="tok-123")
    bridge = local_bridge()

    async def run():
        with pytest.raises(ValueError, match="boom"):
            await bridge.call("tasks")

    asyncio.run(run())
    assert bridge.local.calls == []


def _use_local_only(monkeypatch):
    async def fake_open(path):
        return None

    monkeypatch.setattr(Bridge, "_open_windows", staticmethod(fake_open))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(mcp, "Session", FakeSession)
    FakeSession.instances.clear()


def test_freefall_config_env_honored(monkeypatch, tmp_path):
    _use_local_only(monkeypatch)
    calls = []
    sentinel = object()

    def fake_load_config(*args, **kwargs):
        calls.append((args, kwargs))
        return sentinel

    monkeypatch.setattr(mcp, "load_config", fake_load_config)
    config_path = tmp_path / "custom.toml"
    monkeypatch.setenv("FREEFALL_CONFIG", str(config_path))

    bridge = Bridge()
    assert asyncio.run(bridge.call("tasks")) == {"op": "tasks", "args": {}}
    assert calls == [((str(config_path),), {})]
    assert FakeSession.instances[0].cfg is sentinel


def test_freefall_config_unset_uses_default_discovery(monkeypatch):
    _use_local_only(monkeypatch)
    calls = []
    sentinel = object()

    def fake_load_config(*args, **kwargs):
        calls.append((args, kwargs))
        return sentinel

    monkeypatch.setattr(mcp, "load_config", fake_load_config)
    monkeypatch.delenv("FREEFALL_CONFIG", raising=False)

    bridge = Bridge()
    assert asyncio.run(bridge.call("tasks")) == {"op": "tasks", "args": {}}
    # No positional path: default discovery, and zero-arg callables such as
    # the existing test_server fake keep working.
    assert calls == [((), {})]
    assert FakeSession.instances[0].cfg is sentinel


def test_server_docstring_documents_token_file_acl_assumption():
    from freefall import server

    doc = server.__doc__ or ""
    assert "ACL" in doc
    assert "no icacls" in doc
    assert "%USERPROFILE%" in doc
