r"""
batteries.py -- charge of the keyboard and mouse paired to the panel host over
Bluetooth, for the control column (edged.py, GET /layout "batteries").

Windows only so far; elsewhere read_devices() finds nothing and the column
shows no battery rows. Windows keeps each Bluetooth LE device's last reported
battery level as a device property, the number its own Settings page shows, so
nothing here talks to a device or needs a package: cfgmgr32 through ctypes.

What a device is comes from the HID collections under it: any keyboard
collection makes it a keyboard (many keyboards carry a mouse collection too),
otherwise a mouse collection makes it a mouse, otherwise it is not listed.

A disconnected device keeps its old level in Windows, possibly for weeks, so
only connected ones report a percentage. Its HID collections go away with the
connection, so Batteries remembers which kinds it has seen: one that was there
and left shows as percent null ("-") rather than vanishing or going stale.
"""
from __future__ import annotations

import sys
import threading
import time

INTERVAL = 30.0  # seconds between reads; a level moves over hours, a disconnect should show soon
KINDS = ("keyboard", "mouse")  # the column's order


def kind_of(classes: set[str]) -> str | None:
    return next((k for k in KINDS if k.capitalize() in classes), None)


def summarize(devices: list[dict], seen: set[str]) -> list[dict]:
    """One row per kind: its connected device with the lowest level, or percent None when a
    kind seen before has none. Adds to `seen`."""
    rows = []
    for kind in KINDS:
        mine = [d for d in devices if d["kind"] == kind and d["percent"] is not None]
        if mine:
            seen.add(kind)
            low = min(mine, key=lambda d: d["percent"])
            rows.append({"kind": kind, "name": low["name"], "percent": low["percent"]})
        elif kind in seen:
            rows.append({"kind": kind, "name": "", "percent": None})
    return rows


if sys.platform == "win32":
    import ctypes
    import uuid
    from ctypes import wintypes

    class DEVPROPKEY(ctypes.Structure):
        _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", wintypes.ULONG)]

    def _key(guid: str, pid: int) -> DEVPROPKEY:
        return DEVPROPKEY((ctypes.c_ubyte * 16)(*uuid.UUID(guid).bytes_le), pid)

    NAME = _key("a45c254e-df1c-4efd-8020-67d146a850e0", 14)  # DEVPKEY_Device_FriendlyName
    CLASS = _key("a45c254e-df1c-4efd-8020-67d146a850e0", 9)  # DEVPKEY_Device_Class
    CONNECTED = _key("83da6326-97a6-4088-9453-a1923f573b29", 15)  # DEVPKEY_Device_IsConnected
    BATTERY = _key("104ea319-6ee2-4701-bd47-8ddbf425bbe5", 2)  # undocumented; the level Settings shows, a byte
    TYPE_BYTE, TYPE_BOOL, TYPE_STRING = 0x03, 0x11, 0x12
    FILTER = 0x1 | 0x100  # CM_GETIDLIST_FILTER_ENUMERATOR | _PRESENT

    _cm = ctypes.WinDLL("cfgmgr32")
    _cm.CM_Get_DevNode_PropertyW.argtypes = [wintypes.DWORD, ctypes.POINTER(DEVPROPKEY), ctypes.POINTER(wintypes.ULONG),
                                             ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]

    def _get(node: int, key: DEVPROPKEY):
        kind, size, buf = wintypes.ULONG(), wintypes.ULONG(1024), ctypes.create_string_buffer(1024)
        if _cm.CM_Get_DevNode_PropertyW(node, ctypes.byref(key), ctypes.byref(kind), buf, ctypes.byref(size), 0):
            return None
        raw = buf.raw[:size.value]
        if kind.value == TYPE_STRING:
            return raw.decode("utf-16-le").rstrip("\0").strip()
        if kind.value in (TYPE_BYTE, TYPE_BOOL) and raw:
            return raw[0]
        return None

    def _classes(node: int) -> set[str]:
        """Device classes of everything below node."""
        found, child = set(), wintypes.DWORD()
        rc = _cm.CM_Get_Child(ctypes.byref(child), wintypes.DWORD(node), 0)
        while rc == 0:
            found |= {_get(child.value, CLASS)} | _classes(child.value)
            rc = _cm.CM_Get_Sibling(ctypes.byref(child), wintypes.DWORD(child.value), 0)
        return found - {None}

    def read_devices() -> list[dict]:
        size = wintypes.ULONG()
        if _cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), "BTHLE", FILTER) or not size.value:
            return []
        buf = ctypes.create_unicode_buffer(size.value)
        if _cm.CM_Get_Device_ID_ListW("BTHLE", buf, size, FILTER):
            return []
        devices = []
        for device_id in filter(None, buf[:].split("\0")):
            node = wintypes.DWORD()
            if _cm.CM_Locate_DevNodeW(ctypes.byref(node), device_id, 0) or not _get(node.value, CONNECTED):
                continue
            kind, percent = kind_of(_classes(node.value)), _get(node.value, BATTERY)
            if kind:
                devices.append({"kind": kind, "name": _get(node.value, NAME) or "",
                                "percent": percent if percent is not None and percent <= 100 else None})
        return devices
else:
    def read_devices() -> list[dict]:
        return []


class Batteries:
    """The rows GET /layout returns, refreshed off the request path."""

    def __init__(self, log, read=read_devices):
        self.log, self.read = log, read
        self.seen: set[str] = set()
        self.rows: list[dict] = []
        self.error = ""

    def refresh(self) -> None:
        try:
            devices, error = self.read(), ""
        except Exception as exc:  # a decoration: never worth taking the column down for
            devices, error = [], repr(exc)
        if error and error != self.error:  # once per kind of failure, not every INTERVAL
            self.log(f"batteries: {error}")
        self.error = error
        self.rows = summarize(devices, self.seen)

    def run(self) -> None:
        while True:
            self.refresh()
            time.sleep(INTERVAL)

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="batteries").start()


if __name__ == "__main__":
    print(read_devices())
