"""MCP plumbing (Batch C): freefall_act confirmed/expected_seq forwarding,
stale-frame/line-cap error mapping, and the decider->local rewrite on the
MCP config path. All collaborators are fakes: no brain, no real input.
"""
import asyncio
import sys

import pytest

import freefall.mcp as mcp
from freefall.mcp import Bridge, _localize_decider_if_key_missing, build


class FakeBridge:
    """Records bridge.call(op, **args); optionally raises instead."""

    def __init__(self, result=None, error=None):
        self.result = ["ok"] if result is None else result
        self.error = error
        self.last = None

    async def call(self, op, **args):
        self.last = (op, args)
        if self.error is not None:
            raise self.error
        return self.result

    async def close(self):
        pass


def _texts(obj):
    """Flatten FastMCP call_tool results (content blocks / structured
    payload / plain values) into the strings they carry."""
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for value in obj.values():
            out.extend(_texts(value))
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            out.extend(_texts(value))
    else:
        text = getattr(obj, "text", None)
        if isinstance(text, str):
            out.append(text)
        else:
            out.append(str(obj))
    return out


def _call_act(bridge, arguments):
    server = build(bridge)
    return asyncio.run(server.call_tool("freefall_act", arguments))


def test_act_without_optional_args_forwards_lines_only():
    bridge = FakeBridge(result=["click 1 2 (ok)"])
    result = _call_act(bridge, {"lines": ["click 1 2"]})
    assert bridge.last == ("act", {"lines": ["click 1 2"]})
    assert any("click 1 2 (ok)" in t for t in _texts(result))


def test_act_forwards_confirmed_and_expected_seq():
    bridge = FakeBridge(result=["ok"])
    _call_act(
        bridge,
        {"lines": ["press Shift+Delete", "click 1 2"], "confirmed": [0], "expected_seq": 7},
    )
    assert bridge.last == (
        "act",
        {"lines": ["press Shift+Delete", "click 1 2"], "confirmed": [0], "expected_seq": 7},
    )


def test_act_forwards_confirmed_without_expected_seq():
    bridge = FakeBridge(result=["ok"])
    _call_act(bridge, {"lines": ["press Shift+Delete"], "confirmed": [0, 2]})
    assert bridge.last == ("act", {"lines": ["press Shift+Delete"], "confirmed": [0, 2]})


def test_act_forwards_expected_seq_without_confirmed():
    bridge = FakeBridge(result=["ok"])
    _call_act(bridge, {"lines": ["click 1 2"], "expected_seq": 3})
    assert bridge.last == ("act", {"lines": ["click 1 2"], "expected_seq": 3})


def test_act_stale_frame_maps_to_error_text_not_exception():
    bridge = FakeBridge(error=ValueError("stale frame: expected_seq 3 != current 5"))
    result = _call_act(bridge, {"lines": ["click 1 2"], "expected_seq": 3})
    joined = "\n".join(_texts(result))
    assert "stale frame" in joined and "expected_seq 3" in joined
    assert bridge.last == ("act", {"lines": ["click 1 2"], "expected_seq": 3})


def test_act_too_many_lines_maps_to_error_text_not_exception():
    bridge = FakeBridge(error=ValueError("too many lines (max 20)"))
    result = _call_act(bridge, {"lines": ["click 1 2"] * 21})
    joined = "\n".join(_texts(result))
    assert "too many lines (max 20)" in joined


def test_act_other_value_error_still_propagates():
    bridge = FakeBridge(error=ValueError("boom-other"))
    with pytest.raises(Exception) as excinfo:
        _call_act(bridge, {"lines": ["click 1 2"]})
    assert "boom-other" in str(excinfo.value)


class FakeCfg:
    def __init__(self, decider, key="secret"):
        self.decider = decider
        self._key = key

    def api_key(self, vendor):
        return self._key


def test_decider_rewrite_when_vendor_key_missing(capsys):
    cfg = FakeCfg("openai-decisions:gpt-5", key=None)
    _localize_decider_if_key_missing(cfg)
    assert cfg.decider == "local"
    err = capsys.readouterr().err
    assert "openai-decisions:gpt-5" in err and "local" in err


def test_decider_kept_when_vendor_key_present(capsys):
    cfg = FakeCfg("openai-decisions:gpt-5", key="sk-test")
    _localize_decider_if_key_missing(cfg)
    assert cfg.decider == "openai-decisions:gpt-5"
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("decider", ["local", "fake", "ollama:llama3"])
def test_decider_no_key_needed_vendors_unchanged(decider, capsys):
    cfg = FakeCfg(decider, key=None)
    _localize_decider_if_key_missing(cfg)
    assert cfg.decider == decider
    assert capsys.readouterr().err == ""


def test_decider_rewrite_guarded_when_key_lookup_raises(capsys):
    class RaisingCfg:
        decider = "openai-decisions:gpt-5"

        def api_key(self, vendor):
            raise RuntimeError("key store exploded")

    cfg = RaisingCfg()
    _localize_decider_if_key_missing(cfg)  # must not raise
    assert cfg.decider == "openai-decisions:gpt-5"
    assert capsys.readouterr().out == ""  # stdout is the MCP pipe


def test_decider_rewrite_on_mcp_bridge_config_path(monkeypatch, capsys):
    seen = {}

    class FakeSession:
        def __init__(self, cfg):
            seen["cfg"] = cfg

        async def call(self, op, **args):
            return {"op": op, "args": args}

        async def close(self):
            pass

    async def fake_open(path):
        return None

    monkeypatch.setattr(Bridge, "_open_windows", staticmethod(fake_open))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(mcp, "Session", FakeSession)
    cfg = FakeCfg("openai-decisions:gpt-5", key=None)
    monkeypatch.setattr(mcp, "load_config", lambda *a, **k: cfg)
    monkeypatch.delenv("FREEFALL_CONFIG", raising=False)

    bridge = Bridge()
    assert asyncio.run(bridge.call("tasks")) == {"op": "tasks", "args": {}}
    assert seen["cfg"] is cfg
    assert cfg.decider == "local"
    out, err = capsys.readouterr()
    assert out == ""
    assert "local" in err
