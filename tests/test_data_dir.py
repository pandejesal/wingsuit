"""~/.freefall holds the brain's control socket, so it must stay private (0700)."""

import sys

import pytest

from freefall.server import socket_path
from freefall.tasks import TaskStore

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX 0700 directory modes are not enforced on Windows (profile ACLs instead)",
)


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    # Path.home() reads HOME on POSIX but USERPROFILE on Windows; set both so
    # the fixture redirects home on either platform.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@_POSIX_ONLY
def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert mode(home / ".freefall") == 0o700


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    suffix = "control-8765.json" if sys.platform == "win32" else "control-8765.sock"
    assert socket_path(8765) == home / ".freefall" / suffix


@_POSIX_ONLY
def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".freefall").mkdir(mode=0o755)
    (home / ".freefall").chmod(0o755)
    socket_path(8765)
    assert mode(home / ".freefall") == 0o700


@_POSIX_ONLY
@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".freefall").mkdir()
    (home / ".freefall").chmod(unsafe)
    with pytest.raises(PermissionError):
        socket_path(8765)
    assert mode(home / ".freefall") == unsafe
