"""Windows UIA elements (SPEC C3): pure core over a fake walker, plus a
Windows-only Notepad shape smoke. No real input is ever posted; the
fake walker is injected and the COM provider is only exercised
read-only against a live Notepad window (skipped off Windows)."""

import subprocess
import sys
import time

import pytest

from freefall import elements_win as ew
from freefall.elements import parse_table

PID = 4242
REGION = (0, 0, 400, 300)
FRAME = (400, 300)


class FakeNode:
    """Node-protocol fake. `read_value`/`children` count their calls and
    `name` counts reads, so privacy violations are observable."""

    def __init__(self, control_type, *, pid=PID, is_password=False, name="",
                 automation_id="", help_text="", is_enabled=True,
                 rect=(0, 0, 10, 10), value=None, kids=()):
        self.control_type = control_type
        self.process_id = pid
        self.is_password = is_password
        self._name = name
        self.name_reads = 0
        self.automation_id = automation_id
        self.help_text = help_text
        self.is_enabled = is_enabled
        self.rect = rect
        self._value = value
        self.value_calls = 0
        self._kids = list(kids)
        self.children_calls = 0

    @property
    def name(self):
        self.name_reads += 1
        return self._name

    def read_value(self):
        self.value_calls += 1
        return self._value

    def children(self):
        self.children_calls += 1
        return list(self._kids)


class FakeWalker:
    def __init__(self, root):
        self._root = root
        self.root_hwnd = None
        self.closed = False

    def root(self, hwnd):
        self.root_hwnd = hwnd
        return self._root

    def close(self):
        self.closed = True


def els(root, *, pid=PID, region=REGION, frame=FRAME, **kw):
    return ew.list_elements(0x1234, pid, region, frame, walker=FakeWalker(root), **kw)


def titles(table):
    return [e.get("title") for e in table]


# ------------------------------------------------------------------ pure core

def test_role_map_matches_uia_rs():
    assert ew._role(ew.BUTTON) == "button"
    assert ew._role(ew.SPLIT_BUTTON) == "button"
    assert ew._role(ew.EDIT) == "field"
    assert ew._role(ew.DOCUMENT) == "field"
    assert ew._role(ew.HYPERLINK) == "link"
    assert ew._role(ew.TAB_ITEM) == "tab"
    assert ew._role(ew.MENU_ITEM) == "menuitem"
    assert ew._role(ew.DATA_ITEM) == "cell"
    assert ew._role(ew.LIST_ITEM) == "row"
    assert ew._role(ew.TREE_ITEM) == "row"
    assert ew._role(ew.CHECK_BOX) == "checkbox"
    assert ew._role(ew.RADIO_BUTTON) == "radio"
    assert ew._role(ew.COMBO_BOX) == "combobox"
    assert ew._role(ew.SLIDER) == "slider"
    assert ew._role(ew.SPINNER) == "slider"
    assert ew._role(ew.TEXT) == "text"
    assert ew._role(ew.IMAGE) == "image"
    assert ew._role(ew.WINDOW) == "window"
    assert ew._role(12345) == "group"
    assert ew._reads_value("field") and ew._reads_value("combobox") and ew._reads_value("slider")
    assert not ew._reads_value("button") and not ew._reads_value("text")


def test_to_frame_matches_uia_rs():
    # Port of clients/windows/src/uia.rs `maps_screen_rects_into_frame_pixels`.
    region = (200.0, 100.0, 1000.0, 500.0)
    assert ew._to_frame((300.0, 200.0, 100.0, 40.0), region, (500, 250)) == (50, 50, 50, 20)
    assert ew._to_frame((200.0, 100.0, 1000.0, 500.0), region, (1000, 500)) == (0, 0, 1000, 500)
    assert ew._to_frame((0.0, 0.0, 10.0, 10.0), region, (1000, 500)) == (-200, -100, 10, 10)
    assert ew._to_frame((0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0), (10, 10)) == (0, 0, 0, 0)
    # Rust round(): halves go away from zero, not to even.
    assert ew._to_frame((0.5, -0.5, 1.5, -1.5), (0.0, 0.0, 1.0, 1.0), (1, 1)) == (1, -1, 2, -2)


# ------------------------------------------------------------------ privacy

def test_password_field_and_child_absent_value_never_queried():
    secret_child = FakeNode(ew.TEXT, name="inner", rect=(12, 52, 10, 10))
    pw = FakeNode(ew.EDIT, is_password=True, name="Password", value="hunter2",
                  rect=(10, 50, 200, 20), kids=[secret_child])
    user = FakeNode(ew.EDIT, name="User", value="alice", rect=(10, 10, 100, 20))
    ok = FakeNode(ew.BUTTON, name="OK", value="never-read", rect=(10, 80, 50, 20))
    root = FakeNode(ew.WINDOW, name="Sign in", rect=(0, 0, 400, 300),
                    kids=[user, pw, ok])

    table = els(root)

    assert titles(table) == ["User", "OK"]
    assert "hunter2" not in repr(table) and "inner" not in repr(table)
    assert pw.value_calls == 0            # ValuePattern never queried for secure
    assert pw.name_reads == 0             # Name never read for secure
    assert pw.children_calls == 0         # never descended
    assert secret_child.name_reads == 0
    # Non-secure field value IS read; button value is not (role gate).
    assert table[0]["value"] == "alice"
    assert "value" not in table[1] and ok.value_calls == 0


def test_unreadable_ispassword_fails_closed_on_editable_only():
    pw = FakeNode(ew.EDIT, is_password=None, name="Password", value="hunter2",
                  rect=(10, 50, 200, 20))
    btn = FakeNode(ew.BUTTON, is_password=None, name="OK", rect=(10, 80, 50, 20))
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=[pw, btn])

    table = els(root)

    assert titles(table) == ["OK"]        # editable node dropped fail-closed
    assert pw.value_calls == 0 and pw.name_reads == 0
    assert "hunter2" not in repr(table)


def test_pid_mismatch_drops_subtree():
    kid = FakeNode(ew.BUTTON, name="kid", rect=(0, 0, 10, 10))
    foreign = FakeNode(ew.BUTTON, pid=PID + 1, name="foreign", rect=(0, 0, 50, 20), kids=[kid])
    mine = FakeNode(ew.BUTTON, name="mine", rect=(0, 30, 50, 20))
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=[foreign, mine])

    table = els(root)

    assert titles(table) == ["mine"]
    assert foreign.children_calls == 0    # dropped before descending


# ------------------------------------------------------------------ table shape

def test_sort_cap_numbering_and_enabled_key():
    kids = [
        FakeNode(ew.TEXT, name="body", rect=(10, 200, 50, 10)),
        FakeNode(ew.BUTTON, name="late-disabled", is_enabled=False, rect=(10, 10, 50, 20)),
        FakeNode(ew.BUTTON, name="second", rect=(100, 30, 50, 20)),
        FakeNode(ew.BUTTON, name="first", rect=(10, 30, 50, 20)),
        FakeNode(ew.IMAGE, name="pic", rect=(10, 250, 50, 10)),
        FakeNode(ew.EDIT, name="early-field",
                 rect=(10, 0, 50, 20)),
        FakeNode(ew.BUTTON, name="offscreen", rect=(5000, 5000, 50, 20)),
        FakeNode(ew.BUTTON, name="zero-size", rect=(10, 100, 0, 20)),
    ]
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=kids)
    table = els(root)

    # enabled controls (y,x) -> disabled controls -> text/image (y,x)
    assert titles(table) == ["early-field", "first", "second", "late-disabled", "body", "pic"]
    assert [e["n"] for e in table] == list(range(1, len(table) + 1))
    assert table[3]["enabled"] is False
    assert all("enabled" not in e for i, e in enumerate(table) if i != 3)

    many = [FakeNode(ew.BUTTON, name=f"b{i}", rect=(i % 390, (i // 390) * 10, 5, 5))
            for i in range(200)]
    capped = els(FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=many),
                 region=(0, 0, 400, 3000), frame=(400, 3000))
    assert len(capped) == 150
    assert [e["n"] for e in capped] == list(range(1, 151))


def test_text_fields_clipped_and_wire_keys():
    node = FakeNode(ew.EDIT, name="n" * 300, automation_id="the-id",
                    help_text="help", value="v" * 300, rect=(0, 0, 100, 20))
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=[node])
    (el,) = els(root)
    assert el["role"] == "field"
    assert el["title"] == "n" * 200 and el["value"] == "v" * 200
    assert el["label"] == "help" and el["id"] == "the-id"
    assert all(type(el[k]) is int for k in ("x", "y", "w", "h", "n"))


def test_wire_round_trip_through_parse_table():
    kids = [
        FakeNode(ew.EDIT, name="User", value="alice", rect=(10, 10, 100, 20)),
        FakeNode(ew.BUTTON, name="OK", rect=(10, 40, 50, 20)),
        FakeNode(ew.BUTTON, name="Later", is_enabled=False, rect=(10, 70, 50, 20)),
        FakeNode(ew.TEXT, name="Welcome", rect=(10, 100, 80, 10)),
    ]
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=kids)
    table = els(root)
    # Scale the frame 2x: rects land in a different pixel space.
    scaled = ew.list_elements(1, PID, REGION, (800, 600), walker=FakeWalker(root))
    assert scaled[0]["x"] == 20 and scaled[0]["w"] == 200

    parsed = parse_table(dict(table="t1", frame_seq=1, frame=[400, 300], elements=table))
    assert len(parsed) == len(table)
    for el in table:
        kept = parsed.get(el["n"])
        assert kept["role"] == el["role"] and kept["x"] == el["x"]
        assert kept.get("value") == el.get("value")
        assert ("enabled" in kept) == (el.get("enabled") is False)


# ------------------------------------------------------------------ degradation

def test_degradation_skips_and_defaults():
    assert els(None) == []                                # no root
    unreadable = FakeNode(None, name="nope", kids=[FakeNode(ew.BUTTON, name="kid")])
    novalue = FakeNode(ew.EDIT, name="field", value=None, rect=(0, 0, 50, 20))
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=[unreadable, novalue])
    table = els(root)
    assert titles(table) == ["field"]                     # CT failure skips subtree
    assert "value" not in table[0]
    assert els(root, pid=PID + 99) == []                  # wrong pid: root drops
    assert ew.list_elements("bad", PID, REGION, FRAME, walker=FakeWalker(root)) == []
    assert ew.list_elements(1, PID, (0, 0, 0, 0), FRAME, walker=FakeWalker(root)) == []


def test_collect_budgets_depth_and_deadline():
    # Depth: chain of 100, only depths 0..64 are visited.
    node = FakeNode(ew.BUTTON, name="d100", rect=(0, 0, 10, 10))
    for d in range(99, -1, -1):
        node = FakeNode(ew.BUTTON, name=f"d{d}", rect=(0, 0, 10, 10), kids=[node])
    out = ew._collect(node, PID, REGION, FRAME, time.monotonic() + 60, [])
    got = [r.title for r in out]
    assert "d64" in got and "d65" not in got and len(out) == 65

    # Visited budget: 3000 siblings stop at 2000 visited (incl. root).
    kids = [FakeNode(ew.BUTTON, name=f"b{i}", rect=(0, 0, 5, 5)) for i in range(3000)]
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=kids)
    out = ew._collect(root, PID, REGION, FRAME, time.monotonic() + 60, [])
    assert len(out) == ew.MAX_VISITED

    # Deadline: fake clock advances per children() call; the walk stops
    # mid-tree and `out` keeps the partial set.
    clock = {"t": 0.0}

    def now():
        return clock["t"]

    class TickingNode(FakeNode):
        def children(self):
            clock["t"] += 1.0
            return super().children()

    kids = [TickingNode(ew.BUTTON, name=f"b{i}", rect=(0, 0, 5, 5)) for i in range(100)]
    root = FakeNode(ew.WINDOW, name="W", rect=(0, 0, 400, 300), kids=kids)
    out = []
    with pytest.raises(ew._WalkTimeout):
        ew._collect(root, PID, REGION, FRAME, deadline=10.0, out=out, now=now)
    assert 0 < len(out) < 101


# ------------------------------------------------------------------ diag smoke

def test_diag_usage(capsys):
    assert ew.main([]) == 2
    assert ew.main(["--bogus", "x"]) == 2
    assert "usage:" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="UIA provider is Windows-only")
def test_com_provider_bogus_hwnd_degrades_to_empty():
    # Real COM, read-only: an invalid handle fails fast to [].
    assert ew.list_elements(0xDEADBEEF, PID, REGION, FRAME, deadline_s=5.0) == []


@pytest.mark.skipif(sys.platform != "win32", reason="needs a live Notepad window")
def test_notepad_shape_smoke():
    import ctypes

    proc = subprocess.Popen(["notepad.exe"])
    hwnd = None
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and hwnd is None:
            target = ew._resolve_window(str(proc.pid))
            if target is None:
                time.sleep(0.25)
            else:
                hwnd = target["hwnd"]
        if hwnd is None:
            pytest.skip("Notepad window did not appear")
        target = ew._resolve_window(str(proc.pid))
        region = target["region"]
        frame = (max(region[2], 1), max(region[3], 1))
        table = ew.list_elements(hwnd, proc.pid, region, frame, deadline_s=5.0)
        assert isinstance(table, list) and len(table) <= 150
        for i, el in enumerate(table):
            assert el["n"] == i + 1
            assert isinstance(el["role"], str) and el["role"]
            assert all(type(el[k]) is int for k in ("x", "y", "w", "h"))
            assert el["w"] > 0 and el["h"] > 0
            assert ("enabled" in el) == (el.get("enabled") is False)
    finally:
        if hwnd:
            ctypes.WinDLL("user32").PostMessageW(hwnd, 0x0010, None, None)  # WM_CLOSE
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
