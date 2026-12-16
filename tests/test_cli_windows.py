"""Windows CLI contract (SPEC cli audit F1-F9): doctor honesty, exit hygiene,
serve/mcp flags, window scoping fail-closed, and the demo rc==0 regression.

Never --live, never real input: fakes and dry-run only.
"""
import asyncio
import os
import subprocess
import sys
import types as _types

import pytest

from freefall import cli
from freefall.config import Config

KEY_ENVS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
            "OPENROUTER_API_KEY", "TYPESAFE_API_KEY")


def _clear_keys(monkeypatch):
    for name in KEY_ENVS:
        monkeypatch.delenv(name, raising=False)


def _tmp_cfg(tmp_path, **kw):
    return Config(data_dir=str(tmp_path), runs_dir=str(tmp_path), **kw)


# --------------------------------------------------------------------- doctor
def test_doctor_input_injection_fix_and_blocking(monkeypatch):
    _clear_keys(monkeypatch)
    perms = [("Screen capture", "ok", ""), ("Input injection", "limited", ""),
             ("Microphone", "absent (optional)", "")]
    fixes = cli.doctor_fixes(perms, {"openrouter"}, set(), Config(provider="fake:demo", decider="local"))
    assert len(fixes) == 1
    assert "Run as administrator" in fixes[0] and "elevated" in fixes[0]
    assert cli._perm_blocking("Input injection", "limited")
    assert not cli._perm_blocking("Microphone", "absent (optional)")
    assert not cli._perm_blocking("Screen capture", "ok")


def _doctor_setup(monkeypatch, perms):
    from freefall.capture import displays
    from freefall.types import DisplayGeometry

    monkeypatch.setattr(cli, "_perm_checks", lambda: perms)
    monkeypatch.setattr(displays, "list_displays",
                        lambda: [DisplayGeometry(1, 0, 0, 1920, 1080, 1, True)])
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))

    async def no_servers(cfg):
        return [("ollama", "not running (http://localhost:11434/v1)")]

    monkeypatch.setattr(cli, "_local_servers", no_servers)
    monkeypatch.setattr(cli, "pointer_check", lambda cfg: ("off", None))
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda cfg: ("not found", None))
    monkeypatch.setattr(cli, "_port_open", lambda host, port: False)
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: Config(provider="fake:demo", decider="local"))
    return cli.build_parser().parse_args(["doctor"])


def test_doctor_limited_input_suppresses_all_good_but_exits_zero(monkeypatch, capsys):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    perms = [("Screen capture", "ok", "probe"), ("Input injection", "limited", "--live"),
             ("Microphone", "absent (optional)", "")]
    args = _doctor_setup(monkeypatch, perms)
    assert cli.cmd_doctor(args) == 0  # documented: doctor stays advisory, exit 0
    out = capsys.readouterr().out
    assert "All good" not in out
    assert "Run as administrator" in out


def test_doctor_all_ok_still_says_all_good(monkeypatch, capsys):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    perms = [("Screen capture", "ok", "probe"), ("Input injection", "ok", "--live"),
             ("Microphone", "absent (optional)", "")]
    args = _doctor_setup(monkeypatch, perms)
    assert cli.cmd_doctor(args) == 0
    assert "All good" in capsys.readouterr().out


def test_microphone_row_honest_when_sounddevice_absent(monkeypatch):
    monkeypatch.setattr(cli, "_capture_probe_windows", lambda: ("ok", "probe"))
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # `import sounddevice` now fails
    rows = cli._perm_checks_windows()
    mic = [r for r in rows if r[0] == "Microphone"][0]
    assert mic[1] == "absent (optional)"
    assert "freefall[voice]" in mic[2]
    assert not cli._perm_blocking(*mic[:2])


def test_capture_probe_ok_and_failure(monkeypatch):
    from PIL import Image

    from freefall.capture import backends, displays
    from freefall.types import DisplayGeometry

    monkeypatch.setattr(displays, "list_displays",
                        lambda: [DisplayGeometry(1, 0, 0, 800, 600, 1, True)])

    class Good:
        name = "mss"

        def grab(self, display, max_edge):
            return Image.new("RGB", (320, 240), "white")

    monkeypatch.setattr(backends, "make_backend", lambda *a, **k: Good())
    status, why = cli._capture_probe_windows()
    assert status == "ok" and "320x240" in why

    class Bad:
        name = "mss"

        def grab(self, display, max_edge):
            raise RuntimeError("boom")

    monkeypatch.setattr(backends, "make_backend", lambda *a, **k: Bad())
    status, why = cli._capture_probe_windows()
    assert status.startswith("ERROR") and "boom" in why


def test_doctor_config_files_via_discovery_paths(tmp_path, monkeypatch):
    from freefall import config

    found = tmp_path / "config.toml"
    found.write_text("")
    missing = tmp_path / "absent.toml"
    monkeypatch.setattr(config, "discovery_paths", lambda: [found, missing])
    assert cli._doctor_config_files(_types.SimpleNamespace(config=None)) == [str(found)]


def test_doctor_config_files_explicit_first(tmp_path, monkeypatch):
    from freefall import config

    explicit = tmp_path / "mine.toml"
    other = tmp_path / "other.toml"
    explicit.write_text("")
    other.write_text("")
    monkeypatch.setattr(config, "discovery_paths", lambda: [other])
    assert cli._doctor_config_files(_types.SimpleNamespace(config=str(explicit))) == [str(explicit), str(other)]


# --------------------------------------------------------------- exit hygiene
def test_provider_setup_failure_is_clean_exit_2(monkeypatch, tmp_path, capsys):
    def boom(spec, cfg):
        raise ValueError(f"unknown provider {spec}")

    monkeypatch.setattr("freefall.providers.get_provider", boom)
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: _tmp_cfg(
        tmp_path, provider="bogus:x", decider="local"))
    assert cli.main(["run", "--text", "hi", "--no-tap"]) == 2
    captured = capsys.readouterr()
    assert "cannot set up provider/decider" in captured.out
    assert "Traceback" not in captured.out + captured.err


def test_decider_setup_failure_is_clean_exit_2(monkeypatch, tmp_path, capsys):
    def boom(spec, cfg):
        raise RuntimeError("decider exploded")

    monkeypatch.setattr("freefall.decide.get_decider", boom)
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: _tmp_cfg(
        tmp_path, provider="fake:demo", decider="local"))
    assert cli.main(["run", "--text", "hi", "--no-tap"]) == 2
    captured = capsys.readouterr()
    assert "cannot set up provider/decider" in captured.out
    assert "Traceback" not in captured.out + captured.err


def test_mcp_valueerror_is_clean_exit_2(monkeypatch, capsys):
    def boom(http):
        raise ValueError("MCP HTTP requires 127.0.0.1")

    monkeypatch.setattr("freefall.mcp.run", boom)
    assert cli.main(["mcp", "--http", "0.0.0.0:8766"]) == 2
    captured = capsys.readouterr()
    assert "MCP HTTP requires" in captured.err
    assert "Traceback" not in captured.err


def test_mcp_config_sets_freefall_config_env(monkeypatch):
    seen = {}
    monkeypatch.setattr("freefall.mcp.run", lambda http: seen.update(env=os.environ.get("FREEFALL_CONFIG")))
    previous = os.environ.pop("FREEFALL_CONFIG", None)  # cmd_mcp writes os.environ directly
    try:
        assert cli.main(["mcp", "--config", r"C:\tmp\ff.toml"]) == 0
        assert seen["env"] == r"C:\tmp\ff.toml"
    finally:
        os.environ.pop("FREEFALL_CONFIG", None)
        if previous is not None:
            os.environ["FREEFALL_CONFIG"] = previous


def test_live_confirm_keyboardinterrupt_exits_130(monkeypatch, capsys):
    def interrupt(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert cli.main(["run", "--live", "--provider", "openai:gpt-test", "--text", "hi"]) == 130
    assert "aborted (Ctrl+C)" in capsys.readouterr().out


def test_monitor_error_grace_recheck():
    class Monitor:
        error = None

    monitor = Monitor()

    async def late_failure():
        async def fail_soon():
            await asyncio.sleep(0.05)
            monitor.error = "hook died"

        task = asyncio.create_task(fail_soon())
        got = await cli._monitor_error_after_grace(monitor, grace_s=0.2)
        await task
        return got

    assert asyncio.run(late_failure()) == "hook died"

    class EarlyMonitor:
        error = "already failed"

    assert asyncio.run(cli._monitor_error_after_grace(EarlyMonitor(), grace_s=0.01)) == "already failed"


def test_display_clamp_note(monkeypatch):
    from freefall.capture import displays
    from freefall.types import DisplayGeometry

    display = DisplayGeometry(1, 0, 0, 800, 600, 1, True)
    monkeypatch.setattr(displays, "list_displays", lambda: [display])
    note = cli._display_clamp_note(5, display)
    assert note and "--display 5" in note and "only 1" in note
    assert cli._display_clamp_note(1, display) is None
    assert cli._display_clamp_note(0, display) is None


# ------------------------------------------------------------- serve / mcp flags
def test_serve_notes_win32_plain_speaks_powershell(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.delenv("FREEFALL_APP_KEYS", raising=False)
    monkeypatch.setattr(cli, "sys", _types.SimpleNamespace(platform="win32"))
    note = cli.serve_notes(Config(provider="openrouter:x/y", decider="local"))[0]
    assert "$env:OPENROUTER_API_KEY" in note
    assert "Keychain" not in note and "Freefall.app" not in note and "export " not in note
    monkeypatch.setenv("OPENROUTER_API_KEY", "x" * 8)
    note = cli.serve_notes(Config(provider="openrouter:x/y", decider="local"))[0]
    assert note.endswith("from this environment") and "Keychain" not in note


def test_serve_parser_key_env_and_window_flags(monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: Config())
    args = cli.build_parser().parse_args(
        ["serve", "--key-env", "anthropic=MY_CLAUDE_KEY", "--window-title", "Notes"])
    assert args.key_env == ["anthropic=MY_CLAUDE_KEY"] and args.window_title == "Notes"
    cfg = cli._config_from_args(args)
    assert cfg.key_envs["anthropic"][0] == "MY_CLAUDE_KEY"


def test_parser_offers_mss_window_and_window_flags():
    parser = cli.build_parser()
    run = parser.parse_args(["run", "--window-title", "Notes", "--target-app", "notepad"])
    assert run.window_title == "Notes" and run.target_app == "notepad"
    mcp = parser.parse_args(["mcp", "--config", "x.toml", "--target-app", "notepad"])
    assert mcp.config == "x.toml" and mcp.target_app == "notepad"
    with pytest.raises(SystemExit):
        parser.parse_args(["run", "--capture-backend", "nope"])


# -------------------------------------------------------------- window scoping
WIN = {"hwnd": 42, "title": "Notepad - notes", "pid": 7,
       "rect": {"left": 10, "top": 20, "right": 410, "bottom": 320}, "visible": True, "cloaked": False}


def _fake_enum(monkeypatch, win):
    mod = _types.ModuleType("freefall.capture.windows_enum")
    mod.find_window = lambda title_substr=None, pid=None, **_kw: win
    monkeypatch.setitem(sys.modules, "freefall.capture.windows_enum", mod)
    import freefall.capture as cap_pkg

    monkeypatch.setattr(cap_pkg, "windows_enum", mod, raising=False)
    return mod


def test_resolve_target_window_ok(monkeypatch):
    _fake_enum(monkeypatch, WIN)
    rect, err = cli._resolve_target_window("notes")
    assert err is None
    assert rect == {"left": 10, "top": 20, "width": 400, "height": 300}


def test_resolve_target_window_not_found_fails_closed(monkeypatch):
    _fake_enum(monkeypatch, None)
    rect, err = cli._resolve_target_window("no such window xyz")
    assert rect is None and "refusing whole-display capture" in err


def test_resolve_target_window_title_app_mismatch_fails_closed(monkeypatch):
    _fake_enum(monkeypatch, WIN)
    rect, err = cli._resolve_target_window("notes", "calculator")
    assert rect is None and "--target-app" in err


def test_target_window_provider_returns_copied_hwnd_rect(monkeypatch):
    _fake_enum(monkeypatch, WIN)
    provider = cli._target_window_provider("notes")
    target = provider()
    assert target["hwnd"] == 42 and target["rect"] == WIN["rect"]
    target["rect"]["left"] = -999
    assert WIN["rect"]["left"] == 10  # caller mutation cannot poison the enum result
    _fake_enum(monkeypatch, None)
    assert provider() is None


def test_capturer_target_kwargs_spelling():
    class NewCapturer:
        def __init__(self, backend, display, clock, ring=None, *, target_window_provider=None):
            pass

    class OldCapturer:
        def __init__(self, backend, display, clock, ring=None):
            pass

    marker = object()
    assert cli._capturer_target_kwargs(NewCapturer, marker) == {"target_window_provider": marker}
    assert cli._capturer_target_kwargs(OldCapturer, marker) == {}


def test_make_scoped_backend_passes_rect(monkeypatch):
    from freefall.capture import backends

    seen = {}

    def fake_make(prefer, exclude=None, rect=None):
        seen.update(prefer=prefer, rect=rect)
        return _types.SimpleNamespace(name="mss-window")

    monkeypatch.setattr(backends, "make_backend", fake_make)
    backend = cli._make_scoped_backend(["x"], {"left": 1, "top": 2, "width": 3, "height": 4})
    assert backend.name == "mss-window"
    assert seen == {"prefer": "mss-window", "rect": {"left": 1, "top": 2, "width": 3, "height": 4}}


def test_run_window_not_found_fails_closed(monkeypatch, tmp_path, capsys):
    from freefall.capture import displays
    from freefall.types import DisplayGeometry

    _fake_enum(monkeypatch, None)
    monkeypatch.setattr(displays, "list_displays",
                        lambda: [DisplayGeometry(1, 0, 0, 800, 600, 1, True)])
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: _tmp_cfg(
        tmp_path, provider="fake:demo", decider="local"))
    rc = cli.main(["run", "--text", "hi", "--window-title", "No Such Window XYZ"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "refusing whole-display capture" in out
    assert "whole-display 1" not in out  # never silently fell back to the display


def test_mcp_window_not_found_exits_2_before_start(monkeypatch, capsys):
    _fake_enum(monkeypatch, None)
    monkeypatch.setattr("freefall.mcp.run", lambda http: pytest.fail("MCP must not start"))
    assert cli.main(["mcp", "--window-title", "No Such Window XYZ"]) == 2
    assert "refusing whole-display capture" in capsys.readouterr().err


def test_serve_window_scoping_stashes_rect_on_cfg(monkeypatch, capsys):
    _fake_enum(monkeypatch, WIN)
    seen = {}

    async def fake_serve(host, port, cfg):
        seen.update(rect=getattr(cfg, "target_window_rect", None), title=getattr(cfg, "window_title", None))

    monkeypatch.setattr("freefall.server.serve", fake_serve)
    monkeypatch.setattr(cli, "load_config",
                        lambda *_a, **_k: Config(provider="fake:demo", decider="local"))
    assert cli.main(["serve", "--provider", "fake:demo", "--window-title", "notes"]) == 0
    out = capsys.readouterr().out
    assert "whole display until its session consumes" in out
    assert seen["title"] == "notes"
    assert seen["rect"] == {"left": 10, "top": 20, "width": 400, "height": 300}


def test_serve_window_not_found_exits_2(monkeypatch, capsys):
    _fake_enum(monkeypatch, None)

    async def must_not_run(*args, **kwargs):
        pytest.fail("serve must not start")

    monkeypatch.setattr("freefall.server.serve", must_not_run)
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: Config(provider="fake:demo", decider="local"))
    assert cli.main(["serve", "--provider", "fake:demo", "--window-title", "No Such Window XYZ"]) == 2
    assert "refusing whole-display capture" in capsys.readouterr().err


# ------------------------------------------------------- demo subprocess rc==0
def test_demo_subprocess_exits_zero(tmp_path):
    """Regression (SPEC baseline): the proven fake-provider dry-run demo
    printed success text but exited 1. It must exit 0, dry-run only."""
    env = dict(os.environ)
    env["FREEFALL_RUNS_DIR"] = str(tmp_path / "runs")
    env["FREEFALL_DATA_DIR"] = str(tmp_path / "data")
    result = subprocess.run(
        [sys.executable, "-m", "freefall.cli", "run", "--provider", "fake:demo",
         "--decider", "local", "--text", "show me a dry run"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "result: done" in result.stdout
    assert "dry-run (nothing is injected)" in result.stdout
    assert "Traceback" not in result.stderr
