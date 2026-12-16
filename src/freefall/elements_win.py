"""UI Automation element tables for one Windows window (SPEC C3, amended).

Reads the target window's UIA tree through a dedicated COM worker thread
(raw ctypes only: no comtypes/win32com) and emits the wire format that
`elements.parse_table` accepts: dicts `{n, role, title?, label?, id?,
value?, enabled?, x, y, w, h}` in frame pixels, at most 150, sorted
enabled controls, disabled controls, then text/image, then (y, x), with
`n` assigned 1..N after filtering.

Privacy hard rule: `IsPassword` is read FIRST for every node. A secure
node is never named, never has its ValuePattern queried and is never
descended into. An `IsPassword` read failure on an editable role
(field/combobox/slider) fails CLOSED: the node is treated as secure.
A node whose ProcessId is not the target pid drops its whole subtree.

Structure: pure core (`_role`, `_to_frame`, `_reads_value`, `_collect`,
`_build_table`) over a duck-typed node/walker protocol, plus a COM
provider that lazy-loads `uiautomationcore.dll` inside the worker
thread. All failures degrade to partial/empty results and are logged
via `logging.debug` (stdout is the MCP pipe; only the `__main__`
diagnostics entry prints).

Diag: `python -m freefall.elements_win <title-substr>|<pid> [--raw]`
(`--raw` dumps the collected tree including SECURE nodes; values are
never printed in raw mode).
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ constants

MAX_ELEMENTS = 150
MAX_TEXT = 200
MAX_VISITED = 2000
MAX_DEPTH = 64
# Per-node sibling cap (L6): bounds ONE children() call; the global visited
# budget only ticks after it returns.
MAX_CHILDREN_PER_NODE = 400
_DEADLINE_CHECK_EVERY = 16

# UIA control type ids (clients/windows/src/uia.rs `control` module).
BUTTON = 50000
CHECK_BOX = 50002
COMBO_BOX = 50003
EDIT = 50004
HYPERLINK = 50005
IMAGE = 50006
LIST_ITEM = 50007
MENU_ITEM = 50011
RADIO_BUTTON = 50013
SLIDER = 50015
SPINNER = 50016
TAB_ITEM = 50019
TEXT = 50020
TREE_ITEM = 50024
DATA_ITEM = 50029
DOCUMENT = 50030
SPLIT_BUTTON = 50031
WINDOW = 50032

# Roles whose elements reach the wire, and their sort groups (mirror
# clients/core/src/privacy.rs `element_table`).
_CONTROLS = ("button", "field", "link", "tab", "menuitem", "cell", "row",
             "checkbox", "radio", "combobox", "slider")
_CONTENT = ("text", "image")

# UIA property / pattern ids (UIAutomationClient.h, SDK 10.0.26100.0).
UIA_VALUE_PATTERN_ID = 10002
UIA_BOUNDING_RECTANGLE_PROPERTY_ID = 30001
UIA_PROCESS_ID_PROPERTY_ID = 30002
UIA_CONTROL_TYPE_PROPERTY_ID = 30003
UIA_NAME_PROPERTY_ID = 30005
UIA_IS_ENABLED_PROPERTY_ID = 30010
UIA_AUTOMATION_ID_PROPERTY_ID = 30011
UIA_HELP_TEXT_PROPERTY_ID = 30013
UIA_IS_PASSWORD_PROPERTY_ID = 30019


# ------------------------------------------------------------------ pure core

def _role(control_type: int) -> str:
    """Control type id to wire role (verbatim port of uia.rs:94-113)."""
    if control_type in (BUTTON, SPLIT_BUTTON):
        return "button"
    if control_type in (EDIT, DOCUMENT):
        return "field"
    if control_type == HYPERLINK:
        return "link"
    if control_type == TAB_ITEM:
        return "tab"
    if control_type == MENU_ITEM:
        return "menuitem"
    if control_type == DATA_ITEM:
        return "cell"
    if control_type in (LIST_ITEM, TREE_ITEM):
        return "row"
    if control_type == CHECK_BOX:
        return "checkbox"
    if control_type == RADIO_BUTTON:
        return "radio"
    if control_type == COMBO_BOX:
        return "combobox"
    if control_type in (SLIDER, SPINNER):
        return "slider"
    if control_type == TEXT:
        return "text"
    if control_type == IMAGE:
        return "image"
    if control_type == WINDOW:
        return "window"
    return "group"


role = _role


def _reads_value(role: str) -> bool:
    """Roles whose ValuePattern value is read (uia.rs:17-19)."""
    return role in ("field", "combobox", "slider")


reads_value = _reads_value


def _round_half_away(x: float) -> int:
    """Rust `f64::round`: half away from zero (Python's round is banker's)."""
    import math

    return math.floor(x + 0.5) if x >= 0 else math.ceil(x - 0.5)


def _to_frame(rect, region, frame_size) -> tuple[int, int, int, int]:
    """Screen rect `[x, y, w, h]` to frame pixels (port of uia.rs:23-34).

    `region` is `(left, top, width, height)` in physical px; `frame_size`
    is the down-scaled frame `(w, h)`. Negatives are allowed."""
    rx, ry, rw, rh = (float(v) for v in rect)
    ox, oy, ow, oh = (float(v) for v in region)
    fw, fh = (int(v) for v in frame_size)
    if ow <= 0.0 or oh <= 0.0:
        return (0, 0, 0, 0)
    sx, sy = fw / ow, fh / oh
    return (
        _round_half_away((rx - ox) * sx),
        _round_half_away((ry - oy) * sy),
        _round_half_away(rw * sx),
        _round_half_away(rh * sy),
    )


to_frame = _to_frame


def _clip_value(v: str) -> str:
    """First MAX_TEXT characters (uia.rs `clip_value`)."""
    return v[:MAX_TEXT]


def _non_empty(s) -> str | None:
    """`s` when it is a string with non-whitespace content, else None."""
    if not isinstance(s, str) or not s.strip():
        return None
    return _clip_value(s)


@dataclass
class _Raw:
    """One collected node, before wire filtering/sorting/numbering."""

    role: str
    rect: tuple[int, int, int, int]
    title: str | None = None
    label: str | None = None
    id: str | None = None
    value: str | None = None
    enabled: bool = True
    secure: bool = False
    depth: int = 0


class _WalkTimeout(Exception):
    """Deadline hit mid-walk; `out` already holds the partial set."""


def _collect(root, target_pid, region, frame_size, deadline, out, now=time.monotonic):
    """Pre-order walk of `root`'s tree, appending `_Raw` nodes to `out`.

    Node protocol (duck-typed; the COM provider and test fakes both
    implement it): `control_type` (int, or None on read failure),
    `is_password` (bool, or None on read failure), `process_id` (int,
    0 on failure), `name`/`automation_id`/`help_text` (str, "" on
    failure), `is_enabled` (bool, False on failure), `rect` (screen
    `(x, y, w, h)`), `read_value()` (str | None) and `children()`.

    Privacy: `is_password` is read before name/value/children; secure
    nodes (or unreadable-password editable nodes) are recorded marked
    secure and never descended into. Pid mismatch drops the subtree.
    Raises `_WalkTimeout` when the monotonic deadline passes (checked
    every few nodes); `out` then holds everything collected so far."""
    visited = 0

    def visit(node, depth):
        nonlocal visited
        if visited >= MAX_VISITED:
            return
        visited += 1
        if visited % _DEADLINE_CHECK_EVERY == 0 and now() > deadline:
            raise _WalkTimeout

        control_type = node.control_type
        if control_type is None:
            return  # unreadable node: skip it and its subtree

        node_role = _role(int(control_type))

        # IsPassword FIRST: before name, value or children are touched.
        is_password = node.is_password
        if is_password is None:
            if _reads_value(node_role):
                secure = True  # fail CLOSED on editable roles
            else:
                secure = False
                logger.debug("uia: IsPassword unreadable on non-editable %s; assuming not secure", node_role)
        else:
            secure = bool(is_password)

        if secure:
            out.append(_Raw(role=node_role, rect=_to_frame(node.rect, region, frame_size),
                            secure=True, depth=depth))
            return  # never named, never valued, never descended

        if int(node.process_id) != int(target_pid):
            return  # another process's subtree: dropped whole

        raw = _Raw(
            role=node_role,
            rect=_to_frame(node.rect, region, frame_size),
            title=_non_empty(node.name),
            label=_non_empty(node.help_text),
            id=_non_empty(node.automation_id),
            enabled=bool(node.is_enabled),
            depth=depth,
        )
        if _reads_value(node_role):
            try:
                value = node.read_value()
            except Exception:
                logger.debug("uia: ValuePattern read failed", exc_info=True)
                value = None
            if value:
                clipped = _clip_value(value)
                if clipped:
                    raw.value = clipped
        out.append(raw)

        if depth < MAX_DEPTH:
            for child in node.children():
                if visited >= MAX_VISITED:
                    break
                visit(child, depth + 1)

    visit(root, 0)
    return out


def _build_table(raws, frame_size) -> list[dict]:
    """Filter, sort, cap and number collected nodes into wire dicts.

    Mirrors privacy.rs `element_table`: enabled controls, then disabled
    controls, then text/image, each by (y, x); centre must be inside
    the frame; at most MAX_ELEMENTS; `enabled` present only when False."""
    fw, fh = (int(v) for v in frame_size)
    if fw <= 0 or fh <= 0:
        return []

    def group(raw: _Raw) -> int | None:
        if raw.role in _CONTROLS:
            return 0 if raw.enabled else 1
        if raw.role in _CONTENT:
            return 2
        return None

    found: list[tuple[int, _Raw]] = []
    for raw in raws:
        if raw.secure:
            continue
        g = group(raw)
        x, y, w, h = raw.rect
        if g is None or w <= 0 or h <= 0:
            continue
        cx, cy = x + w // 2, y + h // 2
        if not (0 <= cx < fw and 0 <= cy < fh):
            continue
        found.append((g, raw))

    found.sort(key=lambda gr: (gr[0], gr[1].rect[1], gr[1].rect[0]))

    table: list[dict] = []
    for i, (_, raw) in enumerate(found[:MAX_ELEMENTS]):
        x, y, w, h = raw.rect
        el: dict = {"n": i + 1, "role": raw.role}
        if raw.title:
            el["title"] = raw.title
        if raw.label:
            el["label"] = raw.label
        if raw.id:
            el["id"] = raw.id
        if raw.value:
            el["value"] = raw.value
        if not raw.enabled:
            el["enabled"] = False
        el.update(x=int(x), y=int(y), w=int(w), h=int(h))
        table.append(el)
    return table


_element_table = _build_table


def _run_collect(hwnd, pid, region, frame_size, deadline_s, walker=None) -> list[_Raw]:
    """Collect raw nodes for `hwnd`.

    With a `walker` (test seam) the walk runs inline. Otherwise a
    daemon worker thread owns all COM: lazy `uiautomationcore.dll`
    load, `CoInitializeEx(MTA)`, `CoCreateInstance(CUIAutomation)`,
    `ElementFromHandle`, ControlViewWalker traversal. The caller
    joins with the deadline and takes a snapshot, so a hung COM call
    yields the partial set collected so far, never a blocked caller."""
    deadline_abs = time.monotonic() + max(float(deadline_s), 0.0)
    holder: list[_Raw] = []

    if walker is not None:
        try:
            root = walker.root(hwnd)
            if root is not None:
                _collect(root, pid, region, frame_size, deadline_abs, holder)
        except _WalkTimeout:
            logger.debug("uia: walk deadline hit; returning partial set")
        finally:
            try:
                walker.close()
            except Exception:
                logger.debug("uia: walker close failed", exc_info=True)
        return holder

    if sys.platform != "win32":
        logger.debug("uia: Windows-only provider on %s", sys.platform)
        return holder

    def work():
        provider = None
        try:
            provider = _ComProvider()
            root = provider.start(hwnd)  # None on any HRESULT failure
            if root is not None:
                _collect(root, pid, region, frame_size, deadline_abs, holder)
        except _WalkTimeout:
            logger.debug("uia: walk deadline hit; returning partial set")
        except Exception:
            logger.debug("uia: COM walk failed", exc_info=True)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception:
                    logger.debug("uia: COM provider close failed", exc_info=True)

    thread = threading.Thread(target=work, name="freefall-uia", daemon=True)
    thread.start()
    thread.join(timeout=max(float(deadline_s), 0.0))
    if thread.is_alive():
        logger.debug("uia: COM worker still running past deadline; returning partial set")
    return list(holder)


def list_elements(hwnd, pid, region, frame_size, *, deadline_s=2.0, walker=None) -> list[dict]:
    """Wire-format element table for one window (SPEC C3).

    `region` is the C2 canonical `(left, top, width, height)` in
    physical px; `frame_size` is the down-scaled frame `(w, h)`.
    Returns [] on any provider/root failure. `walker` is an injectable
    node source for tests (skips the COM worker thread); omit it in
    production."""
    try:
        region_t = tuple(float(v) for v in region)
        frame_t = (int(frame_size[0]), int(frame_size[1]))
        hwnd_i, pid_i = int(hwnd), int(pid)
    except (TypeError, ValueError, IndexError):
        logger.debug("uia: bad list_elements arguments")
        return []
    if len(region_t) != 4 or frame_t[0] <= 0 or frame_t[1] <= 0:
        logger.debug("uia: bad region/frame size")
        return []

    if walker is None:
        try:
            from ._win32 import ensure_dpi_aware

            ensure_dpi_aware()
        except Exception:
            logger.debug("uia: ensure_dpi_aware failed; continuing best-effort", exc_info=True)

    raws = _run_collect(hwnd_i, pid_i, region_t, frame_t, deadline_s, walker=walker)
    return _build_table(raws, frame_t)


# ------------------------------------------------------------------ COM provider
# GUIDs/vtable slots verified against SDK 10.0.26100.0
# (um/UIAutomationClient.h) and confirmed by the TASK ZERO spike
# (worker-thread ElementFromHandle on Notepad: root name/rect read OK).

class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16),
                ("d4", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    p1, p2, p3, p4, p5 = s.split("-")
    g = _GUID()
    g.d1, g.d2, g.d3 = int(p1, 16), int(p2, 16), int(p3, 16)
    for i, b in enumerate(bytes.fromhex(p4 + p5)):
        g.d4[i] = b
    return g


_CLSID_UIAUTOMATION = "FF48DBA4-60EF-4201-AA87-54103EEF594E"
_IID_IUIAUTOMATION = "30CBE57D-D9D0-452A-AB13-7AC5AC4825EE"
_IID_IUIAUTOMATION_VALUE_PATTERN = "A94CD8B1-0844-4CD6-9D2D-640537AB39E9"

_S_OK, _S_FALSE = 0, 1
_RPC_E_CHANGED_MODE = -2147417858  # 0x80010106
_COCTX_INPROC = 1  # CLSCTX_INPROC_SERVER

# IUnknown: QueryInterface 0, AddRef 1, Release 2.
# IUIAutomation (IUnknown + CompareElements 3, CompareRuntimeIds 4,
# GetRootElement 5, ElementFromHandle 6, ElementFromPoint 7,
# GetFocusedElement 8, ... get_ControlViewWalker 14,
# get_ControlViewCondition 18, CreateTrueCondition 21).
_SLOT_ELEMENT_FROM_HANDLE = 6
_SLOT_GET_CONTROL_VIEW_WALKER = 14
# IUIAutomationElement: SetFocus 3, GetRuntimeId 4, FindFirst 5,
# FindAll 6, FindFirstBuildCache 7, FindAllBuildCache 8,
# BuildUpdatedCache 9, GetCurrentPropertyValue 10, ...Ex 11,
# GetCachedPropertyValue 12, ...Ex 13, GetCurrentPatternAs 14,
# GetCachedPatternAs 15, GetCurrentPattern 16, GetCachedPattern 17,
# GetCachedParent 18, GetCachedChildren 19, get_CurrentProcessId 20,
# get_CurrentControlType 21, get_CurrentLocalizedControlType 22,
# get_CurrentName 23, ... get_CurrentIsEnabled 28,
# get_CurrentAutomationId 29, ... get_CurrentHelpText 31, ...
# get_CurrentIsPassword 35, ... get_CurrentBoundingRectangle 43.
_SLOT_GET_CURRENT_PATTERN_AS = 14
_SLOT_CURRENT_PROCESS_ID = 20
_SLOT_CURRENT_CONTROL_TYPE = 21
_SLOT_CURRENT_NAME = 23
_SLOT_CURRENT_IS_ENABLED = 28
_SLOT_CURRENT_AUTOMATION_ID = 29
_SLOT_CURRENT_HELP_TEXT = 31
_SLOT_CURRENT_IS_PASSWORD = 35
_SLOT_CURRENT_BOUNDING_RECTANGLE = 43
# IUIAutomationTreeWalker: GetParentElement 3, GetFirstChildElement 4,
# GetLastChildElement 5, GetNextSiblingElement 6, ...
_SLOT_GET_FIRST_CHILD = 4
_SLOT_GET_NEXT_SIBLING = 6
# IUIAutomationValuePattern: SetValue 3, get_CurrentValue 4.
_SLOT_VALUE_CURRENT_VALUE = 4


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


def _failed(hr: int) -> bool:
    return hr < 0


class _ComProvider:
    """Raw-ctypes IUIAutomation client. Worker-thread only: construct,
    use and close on the same thread that did CoInitializeEx."""

    def __init__(self):
        self._ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        self._oleaut = ctypes.WinDLL("oleaut32", use_last_error=True)
        self._owns_com = False
        self._automation = None
        self._walker = None
        self._nodes: list[_ComNode] = []
        self._closed = False

        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._ole32.CoInitializeEx.restype = ctypes.c_int32
        hr = self._ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        if hr in (_S_OK, _S_FALSE):
            self._owns_com = True
        elif hr == _RPC_E_CHANGED_MODE:
            self._owns_com = False  # another apartment; must not uninitialize
        else:
            raise RuntimeError(f"CoInitializeEx failed: {hr:#x}")

        # Lazy-load the UIA client DLL inside the worker (SPEC C3).
        self._uia_dll = ctypes.WinDLL("uiautomationcore.dll", use_last_error=True)

    # -- vcall plumbing -------------------------------------------------
    def call(self, ptr, slot, restype, *args):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
        fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[slot]
        fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *([ctypes.c_void_p] * len(args)))
        return fn_type(fn_addr)(ptr, *args)

    def release(self, ptr):
        if ptr:
            try:
                self.call(ptr, 2, ctypes.c_ulong)
            except Exception:
                logger.debug("uia: Release failed", exc_info=True)

    def read_bstr(self, ptr) -> str | None:
        if not ptr:
            return None
        try:
            nbytes = ctypes.c_uint32.from_address(ptr - 4).value
            text = ctypes.wstring_at(ptr, nbytes // 2) if nbytes else ""
            return text
        finally:
            self._oleaut.SysFreeString(ctypes.c_void_p(ptr))

    def wrap(self, ptr) -> "_ComNode":
        node = _ComNode(self, ptr)
        self._nodes.append(node)
        return node

    # -- lifecycle ------------------------------------------------------
    def start(self, hwnd):
        """Create IUIAutomation and the root element for `hwnd` (or None)."""
        clsid, iid = _guid(_CLSID_UIAUTOMATION), _guid(_IID_IUIAUTOMATION)
        ppv = ctypes.c_void_p()
        self._ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p,
                                                 ctypes.c_uint32, ctypes.POINTER(_GUID),
                                                 ctypes.POINTER(ctypes.c_void_p)]
        self._ole32.CoCreateInstance.restype = ctypes.c_int32
        hr = self._ole32.CoCreateInstance(ctypes.byref(clsid), None, _COCTX_INPROC,
                                          ctypes.byref(iid), ctypes.byref(ppv))
        if _failed(hr) or not ppv.value:
            logger.debug("uia: CoCreateInstance(CUIAutomation) failed: %#x", hr & 0xFFFFFFFF)
            return None
        self._automation = ppv.value

        walker = ctypes.c_void_p()
        hr = self.call(self._automation, _SLOT_GET_CONTROL_VIEW_WALKER, ctypes.c_int32,
                       ctypes.addressof(walker))
        if not _failed(hr) and walker.value:
            self._walker = walker.value
        else:
            logger.debug("uia: ControlViewWalker unavailable: %#x", hr & 0xFFFFFFFF)

        el = ctypes.c_void_p()
        hr = self.call(self._automation, _SLOT_ELEMENT_FROM_HANDLE, ctypes.c_int32,
                       int(hwnd), ctypes.addressof(el))
        if _failed(hr) or not el.value:
            logger.debug("uia: ElementFromHandle(%#x) failed: %#x", int(hwnd), hr & 0xFFFFFFFF)
            return None
        return self.wrap(el.value)

    def close(self):
        if self._closed:
            return
        self._closed = True
        for node in reversed(self._nodes):
            node.release()
        self._nodes.clear()
        if self._walker:
            self.release(self._walker)
            self._walker = None
        if self._automation:
            self.release(self._automation)
            self._automation = None
        if self._owns_com:
            # MTA teardown after cross-apartment UIA calls raises a
            # first-chance RPC_E_CALL_CANCELED SEH inside CoUninitialize
            # (verified release-order independent, spike variants A/B/C);
            # ctypes converts it and the call completes. Only visible
            # when the host enables faulthandler (e.g. pytest).
            self._ole32.CoUninitialize.argtypes = []
            self._ole32.CoUninitialize.restype = None
            try:
                self._ole32.CoUninitialize()
            except Exception:
                logger.debug("uia: CoUninitialize failed", exc_info=True)
            self._owns_com = False


class _ComNode:
    """One IUIAutomationElement behind the core's node protocol.

    Every getter degrades in place (None/False/""/zeros) exactly as the
    protocol promises, so `_collect` never sees an exception."""

    __slots__ = ("_prov", "_ptr", "_released")

    def __init__(self, prov: _ComProvider, ptr):
        self._prov = prov
        self._ptr = ptr
        self._released = False

    def release(self):
        if not self._released and self._ptr:
            self._released = True
            self._prov.release(self._ptr)
            self._ptr = None

    # -- scalar getters ---------------------------------------------------
    def _get_int(self, slot) -> int | None:
        out = ctypes.c_int32()
        hr = self._prov.call(self._ptr, slot, ctypes.c_int32, ctypes.addressof(out))
        return None if _failed(hr) else int(out.value)

    def _get_bool(self, slot) -> bool | None:
        out = ctypes.c_int32()
        hr = self._prov.call(self._ptr, slot, ctypes.c_int32, ctypes.addressof(out))
        return None if _failed(hr) else bool(out.value)

    def _get_str(self, slot) -> str:
        out = ctypes.c_void_p()
        hr = self._prov.call(self._ptr, slot, ctypes.c_int32, ctypes.addressof(out))
        if _failed(hr):
            return ""
        return self._prov.read_bstr(out.value) or ""

    @property
    def control_type(self):
        return self._get_int(_SLOT_CURRENT_CONTROL_TYPE)

    @property
    def process_id(self):
        v = self._get_int(_SLOT_CURRENT_PROCESS_ID)
        return 0 if v is None else v

    @property
    def is_password(self):
        return self._get_bool(_SLOT_CURRENT_IS_PASSWORD)  # None on failure

    @property
    def name(self):
        return self._get_str(_SLOT_CURRENT_NAME)

    @property
    def automation_id(self):
        return self._get_str(_SLOT_CURRENT_AUTOMATION_ID)

    @property
    def help_text(self):
        return self._get_str(_SLOT_CURRENT_HELP_TEXT)

    @property
    def is_enabled(self):
        return bool(self._get_bool(_SLOT_CURRENT_IS_ENABLED))

    @property
    def rect(self):
        out = _RECT()
        hr = self._prov.call(self._ptr, _SLOT_CURRENT_BOUNDING_RECTANGLE, ctypes.c_int32,
                             ctypes.addressof(out))
        if _failed(hr):
            return (0.0, 0.0, 0.0, 0.0)
        return (float(out.left), float(out.top),
                float(out.right - out.left), float(out.bottom - out.top))

    # -- patterns / tree --------------------------------------------------
    def read_value(self):
        prov = self._prov
        iid = _guid(_IID_IUIAUTOMATION_VALUE_PATTERN)
        pattern = ctypes.c_void_p()
        hr = prov.call(self._ptr, _SLOT_GET_CURRENT_PATTERN_AS, ctypes.c_int32,
                       UIA_VALUE_PATTERN_ID, ctypes.addressof(iid), ctypes.addressof(pattern))
        if _failed(hr) or not pattern.value:
            return None
        try:
            out = ctypes.c_void_p()
            hr = prov.call(pattern.value, _SLOT_VALUE_CURRENT_VALUE, ctypes.c_int32,
                           ctypes.addressof(out))
            if _failed(hr):
                return None
            return prov.read_bstr(out.value)
        finally:
            prov.release(pattern.value)

    def children(self):
        walker = self._prov._walker
        if walker is None or self._ptr is None:
            return []
        prov = self._prov
        out: list[_ComNode] = []
        child = ctypes.c_void_p()
        hr = prov.call(walker, _SLOT_GET_FIRST_CHILD, ctypes.c_int32,
                       self._ptr, ctypes.addressof(child))
        if _failed(hr) or not child.value:
            return out
        current = child.value
        # L6 (review): cap sibling enumeration here. _collect's visited budget
        # only ticks after children() returns, so an uncapped list would let a
        # pathological tree burn COM calls past the deadline inside one call.
        while current and len(out) < MAX_CHILDREN_PER_NODE:
            out.append(prov.wrap(current))
            nxt = ctypes.c_void_p()
            hr = prov.call(walker, _SLOT_GET_NEXT_SIBLING, ctypes.c_int32,
                           current, ctypes.addressof(nxt))
            if _failed(hr):
                break
            current = nxt.value
        return out


# ------------------------------------------------------------------ diag entry

def _window_region(hwnd) -> tuple[int, int, int, int]:
    """(left, top, width, height): DWM extended frame bounds, else
    GetWindowRect. Diag-only stand-in for C2's canonical rect."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class _R(ctypes.Structure):
        _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                    ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]

    r = _R()
    try:
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwm.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                              ctypes.c_void_p, ctypes.c_uint32]
        dwm.DwmGetWindowAttribute.restype = ctypes.c_int32
        if dwm.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 9, ctypes.byref(r),
                                     ctypes.sizeof(r)) != 0:
            raise OSError("DwmGetWindowAttribute failed")
    except Exception:
        if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
            return (0, 0, 0, 0)
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _enum_windows() -> list[dict]:
    """Visible top-level windows: {hwnd, pid, title, region}. Diag only;
    production callers pass hwnd/pid/region from C2 (`windows_enum`)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    found: list[dict] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_uint32()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        n = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, n + 1)
        found.append({"hwnd": int(hwnd), "pid": int(pid.value), "title": buf.value,
                      "region": _window_region(int(hwnd))})
        return True

    user32.EnumWindows(cb, None)
    return found


def _resolve_window(query: str) -> dict | None:
    """First visible window whose pid equals `query` (all digits) or
    whose title contains `query` (case-insensitive), in z-order."""
    windows = _enum_windows()
    if query.strip().isdigit():
        pid = int(query.strip())
        return next((w for w in windows if w["pid"] == pid), None)
    needle = query.casefold()
    return next((w for w in windows if needle in w["title"].casefold()), None)


def main(argv=None) -> int:
    """`python -m freefall.elements_win <title-substr|pid> [--raw]`."""
    import json

    args = list(sys.argv[1:] if argv is None else argv)
    raw = "--raw" in args
    query = next((a for a in args if not a.startswith("--")), None)
    if query is None or any(a.startswith("--") and a != "--raw" for a in args):
        print("usage: python -m freefall.elements_win <title-substr|pid> [--raw]", file=sys.stderr)
        return 2
    if sys.platform != "win32":
        print("UI Automation is only available on Windows", file=sys.stderr)
        return 1

    try:
        from ._win32 import ensure_dpi_aware

        ensure_dpi_aware()
    except Exception:
        pass

    target = _resolve_window(query)
    if target is None:
        print(f"no visible window matching {query!r}", file=sys.stderr)
        return 1
    region = target["region"]
    frame = (max(region[2], 0), max(region[3], 0))

    if raw:
        # Tree before the wire filter: every collected node with its
        # depth. Secure nodes show as SECURE (their name was never
        # read); values are never printed.
        raws = _run_collect(target["hwnd"], target["pid"], region, frame, 2.0)
        for node in raws:
            name = node.title or node.label or ""
            secure = " SECURE" if node.secure else ""
            print(f"{'  ' * node.depth}{node.role} {json.dumps(name, ensure_ascii=False)}{secure} @ {list(node.rect)}")
        return 0

    table = list_elements(target["hwnd"], target["pid"], region, frame)
    print(f"{target['title']!r} pid {target['pid']}: region {list(region)}, {len(table)} elements")
    for el in table:
        name = el.get("title") or el.get("label") or el.get("id") or ""
        value = f" = {json.dumps(el['value'], ensure_ascii=False)}" if el.get("value") else ""
        off = " (disabled)" if el.get("enabled") is False else ""
        print(f"#{el['n']:<4} {el['role']:<9} {json.dumps(name, ensure_ascii=False)}{value}{off}  @ {el['x']} {el['y']} {el['w']} {el['h']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
