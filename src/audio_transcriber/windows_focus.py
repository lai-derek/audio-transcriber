"""Read focused-field metadata through Windows UI Automation on a worker thread."""

from __future__ import annotations

import ctypes
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

Pointer = ctypes.c_void_p
Int = ctypes.c_int
Long = ctypes.c_long
HRESULT = ctypes.c_int32

# ABI slots from the Windows SDK's UIAutomationClient.h, including IUnknown.
GET_FOCUSED_ELEMENT = 8
PUT_AUTO_SET_FOCUS = 59
PUT_CONNECTION_TIMEOUT = 61
PUT_TRANSACTION_TIMEOUT = 63
GET_RUNTIME_ID = 4
GET_CURRENT_PATTERN = 16
GET_PROCESS_ID = 20
GET_KEYBOARD_FOCUS = 26
GET_ENABLED = 28
GET_PASSWORD = 35
GET_VALUE_READ_ONLY = 5
GET_DOCUMENT_RANGE = 7
GET_ATTRIBUTE_VALUE = 9


class Variant(ctypes.Structure):
    _fields_ = [
        ("kind", wintypes.WORD),
        ("reserved", wintypes.WORD * 3),
        ("data", Pointer * 2),
    ]


@dataclass(frozen=True)
class FocusedField:
    pid: int
    editable: bool
    password: bool
    identity: str


def _vtable(pointer: Pointer, slot: int, result: Any, *types: Any) -> Any:
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(Pointer))).contents
    return ctypes.WINFUNCTYPE(result, Pointer, *types)(table[slot])


def _check(result: int) -> None:
    if result < 0:
        raise OSError(f"Windows could not check the focused field (0x{result & 0xFFFFFFFF:08X}).")


@contextmanager
def _release(pointer: Pointer) -> Iterator[Pointer]:
    try:
        yield pointer
    finally:
        if pointer:
            _vtable(pointer, 2, wintypes.ULONG)(pointer)


def _read_int(pointer: Pointer, slot: int) -> int:
    value = Int()
    _check(_vtable(pointer, slot, HRESULT, ctypes.POINTER(Int))(pointer, ctypes.byref(value)))
    return value.value


def _pattern(element: Pointer, pattern_id: int) -> Pointer:
    pointer = Pointer()
    _check(
        _vtable(element, GET_CURRENT_PATTERN, HRESULT, Int, ctypes.POINTER(Pointer))(
            element, pattern_id, ctypes.byref(pointer)
        )
    )
    return pointer


def _editable(element: Pointer, oleaut: Any) -> bool:
    with _release(_pattern(element, 10002)) as value:  # UIA_ValuePatternId
        if value:
            return _read_int(value, GET_VALUE_READ_ONLY) == 0
    with _release(_pattern(element, 10014)) as text:  # UIA_TextPatternId
        if not text:
            return False
        with _release(Pointer()) as document:
            _check(
                _vtable(text, GET_DOCUMENT_RANGE, HRESULT, ctypes.POINTER(Pointer))(
                    text, ctypes.byref(document)
                )
            )
            if not document:
                return False
            attribute = Variant()
            try:
                _check(
                    _vtable(document, GET_ATTRIBUTE_VALUE, HRESULT, Int, ctypes.POINTER(Variant))(
                        document,
                        40015,
                        ctypes.byref(attribute),  # UIA_IsReadOnlyAttributeId
                    )
                )
                # VT_BOOL and VARIANT_FALSE. Mixed and unsupported attributes aren't editable.
                return attribute.kind == 11 and (int(attribute.data[0] or 0) & 0xFFFF) == 0
            finally:
                oleaut.VariantClear(ctypes.byref(attribute))


def _runtime_id(element: Pointer, oleaut: Any) -> str:
    array = Pointer()
    _check(
        _vtable(element, GET_RUNTIME_ID, HRESULT, ctypes.POINTER(Pointer))(
            element, ctypes.byref(array)
        )
    )
    if not array:
        return ""
    try:
        lower, upper = Long(), Long()
        _check(oleaut.SafeArrayGetLBound(array, 1, ctypes.byref(lower)))
        _check(oleaut.SafeArrayGetUBound(array, 1, ctypes.byref(upper)))
        values = ctypes.POINTER(ctypes.c_int32)()
        _check(oleaut.SafeArrayAccessData(array, ctypes.byref(values)))
        try:
            return ".".join(str(values[i]) for i in range(upper.value - lower.value + 1))
        finally:
            oleaut.SafeArrayUnaccessData(array)
    finally:
        oleaut.SafeArrayDestroy(array)


def focused_field() -> FocusedField:
    """Query focus and editability, without fetching the text or changing focus."""
    ole = ctypes.WinDLL("ole32")
    oleaut = ctypes.WinDLL("oleaut32")
    _check(ole.CoInitializeEx(None, 0))  # A multithreaded apartment on the caller's thread.
    try:
        clsid = uuid.UUID("e22ad333-b25f-460c-83d0-0581107395c9").bytes_le  # CUIAutomation8
        iid = uuid.UUID("34723aff-0c9d-49d0-9896-7ab52df8cd8a").bytes_le  # IUIAutomation2
        with _release(Pointer()) as automation:
            _check(ole.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(automation)))
            for slot, value in (
                (PUT_AUTO_SET_FOCUS, 0),
                (PUT_CONNECTION_TIMEOUT, 500),
                (PUT_TRANSACTION_TIMEOUT, 1000),
            ):
                _check(_vtable(automation, slot, HRESULT, wintypes.DWORD)(automation, value))
            with _release(Pointer()) as element:
                _check(
                    _vtable(automation, GET_FOCUSED_ELEMENT, HRESULT, ctypes.POINTER(Pointer))(
                        automation, ctypes.byref(element)
                    )
                )
                if not element:
                    raise OSError("Windows did not report a focused field.")
                pid = _read_int(element, GET_PROCESS_ID)
                password = bool(_read_int(element, GET_PASSWORD))
                identity = _runtime_id(element, oleaut)
                editable = (
                    bool(identity)
                    and not password
                    and bool(_read_int(element, GET_KEYBOARD_FOCUS))
                    and bool(_read_int(element, GET_ENABLED))
                    and _editable(element, oleaut)
                )
                return FocusedField(pid, editable, password, identity)
    finally:
        ole.CoUninitialize()
