"""Windows config discovery, error redaction, and env hardening.

Covers discovery_paths() (%APPDATA% first on win32, ~/.config back-compat),
redacted _checked errors, ConfigError wrapping of env coercion failures,
and load_config() honouring FREEFALL_CONFIG for bare callers.
"""

import os
import sys

import pytest

from freefall import config
from freefall.config import ConfigError, discovery_paths, load_config

win32_only = pytest.mark.skipif(sys.platform != "win32", reason="win32 discovery paths")


@pytest.fixture(autouse=True)
def _clean_freefall_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("FREEFALL_"):
            monkeypatch.delenv(name, raising=False)


def _fake_home(monkeypatch, tmp_path):
    """Point USERPROFILE (what Path.home() uses on win32) at a tmp home."""
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    return home


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --- discovery_paths -------------------------------------------------------


@win32_only
def test_discovery_paths_win32_appdata_first(monkeypatch, tmp_path):
    home = _fake_home(monkeypatch, tmp_path)
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    assert discovery_paths() == [
        appdata / "freefall" / "config.toml",
        home / ".config" / "freefall" / "config.toml",
    ]


@win32_only
def test_discovery_paths_appdata_falls_back_to_userprofile(monkeypatch, tmp_path):
    home = _fake_home(monkeypatch, tmp_path)
    monkeypatch.delenv("APPDATA", raising=False)
    paths = discovery_paths()
    assert paths[0] == home / "AppData" / "Roaming" / "freefall" / "config.toml"
    assert paths[1] == home / ".config" / "freefall" / "config.toml"


def test_discovery_paths_non_win32_unchanged(monkeypatch, tmp_path):
    home = _fake_home(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    assert discovery_paths() == [home / ".config" / "freefall" / "config.toml"]


@win32_only
def test_win32_trusted_configs_layer_in_discovery_order(monkeypatch, tmp_path):
    # Both trusted files apply; per the existing layering later paths
    # override earlier ones, so ~/.config wins over %APPDATA% on conflicts.
    home = _fake_home(monkeypatch, tmp_path)
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    _write(appdata / "freefall" / "config.toml", "max_turns = 11\nfps = 1.5\n")
    _write(home / ".config" / "freefall" / "config.toml", "max_turns = 22\nring_size = 3\n")
    monkeypatch.chdir(tmp_path)  # no ./freefall.toml here
    cfg = load_config()
    assert cfg.max_turns == 22  # later trusted path wins on conflict
    assert cfg.fps == 1.5  # %APPDATA% value still applies
    assert cfg.ring_size == 3  # ~/.config value applies


@win32_only
def test_win32_appdata_config_loaded_when_dotconfig_absent(monkeypatch, tmp_path):
    home = _fake_home(monkeypatch, tmp_path)
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    _write(appdata / "freefall" / "config.toml", "max_turns = 17\n")
    monkeypatch.chdir(tmp_path)
    assert load_config().max_turns == 17


# --- _checked redaction ----------------------------------------------------


def test_checked_error_redacts_offending_value(tmp_path):
    secret = "sk-live-9f8e7d6c5b4a3210supersecret"
    path = _write(tmp_path / "c.toml", f'max_turns = "{secret}"\n')
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert secret not in message
    assert secret[:8] not in message
    assert "max_turns" in message
    assert "str" in message  # type shown, content masked


def test_checked_error_redacts_list_contents(tmp_path):
    secret = "com-secret-bundle-id-123456789"
    path = _write(tmp_path / "c.toml", "exclude_bundle_ids = 42\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert secret not in message
    assert "exclude_bundle_ids" in message
    assert "int" in message


# --- env coercion failures ---------------------------------------------------


def test_env_int_coercion_failure_is_config_error_naming_var(monkeypatch, tmp_path):
    secret = "notanint-secretvalue123"
    monkeypatch.setenv("FREEFALL_MAX_TURNS", secret)
    path = _write(tmp_path / "empty.toml", "")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert "FREEFALL_MAX_TURNS" in message
    assert secret not in message
    assert "invalid literal" not in message  # no raw int() ValueError text


def test_env_float_coercion_failure_is_config_error_naming_var(monkeypatch, tmp_path):
    secret = "junkfloat-secretvalue456"
    monkeypatch.setenv("FREEFALL_FPS", secret)
    path = _write(tmp_path / "empty.toml", "")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert "FREEFALL_FPS" in message
    assert secret not in message


def test_env_int_coercion_still_works(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_MAX_TURNS", "4")
    path = _write(tmp_path / "empty.toml", "")
    assert load_config(path).max_turns == 4


# --- FREEFALL_CONFIG ---------------------------------------------------------


def test_load_config_honours_freefall_config_env(monkeypatch, tmp_path):
    selected = _write(tmp_path / "selected.toml", 'max_turns = 17\nprovider = "fake:demo"\n')
    monkeypatch.setenv("FREEFALL_CONFIG", str(selected))
    monkeypatch.chdir(tmp_path)  # no ./freefall.toml to discover
    cfg = load_config()  # bare call, like the MCP server
    assert cfg.max_turns == 17
    assert cfg.provider == "fake:demo"


def test_explicit_path_beats_freefall_config_env(monkeypatch, tmp_path):
    selected = _write(tmp_path / "selected.toml", "max_turns = 17\n")
    explicit = _write(tmp_path / "explicit.toml", "max_turns = 23\n")
    monkeypatch.setenv("FREEFALL_CONFIG", str(selected))
    assert load_config(explicit).max_turns == 23


def test_freefall_config_missing_file_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_CONFIG", str(tmp_path / "absent.toml"))
    with pytest.raises(ConfigError):
        load_config()
