"""Put text where the cursor is: clipboard + Ctrl+V, with the clipboard restored after.

Windows clipboard via ctypes. Handle types are declared explicitly because the default
ctypes restype is a 32-bit int, which truncates pointer-sized handles on 64-bit Python.
"""

import ctypes
import sys
import threading
import time
from ctypes import wintypes

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_WINDOWS = sys.platform == "win32"

if _WINDOWS:
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _u32.OpenClipboard.argtypes = [wintypes.HWND]
    _u32.OpenClipboard.restype = wintypes.BOOL
    _u32.CloseClipboard.restype = wintypes.BOOL
    _u32.EmptyClipboard.restype = wintypes.BOOL
    _u32.GetClipboardData.argtypes = [wintypes.UINT]
    _u32.GetClipboardData.restype = wintypes.HANDLE
    _u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _u32.SetClipboardData.restype = wintypes.HANDLE
    _k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _k32.GlobalAlloc.restype = wintypes.HGLOBAL
    _k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalLock.restype = wintypes.LPVOID
    _k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalUnlock.restype = wintypes.BOOL
    _k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalFree.restype = wintypes.HGLOBAL


def _open_clipboard(retries=6, delay=0.02) -> bool:
    """Another app can hold the clipboard open; a few short retries is enough."""
    for _ in range(retries):
        if _u32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def get_text():
    """Current clipboard text, or None. Non-text formats (images) are invisible here."""
    if not _WINDOWS or not _open_clipboard():
        return None
    try:
        handle = _u32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _k32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.c_wchar_p(ptr).value
        finally:
            _k32.GlobalUnlock(handle)
    finally:
        _u32.CloseClipboard()


def set_text(text: str) -> bool:
    if not _WINDOWS:
        return False
    # create_unicode_buffer adds the NUL and counts surrogate pairs as two wchars,
    # which len(text) does not - sizing this by hand truncates emoji.
    buf = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(buf)
    handle = _k32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        return False
    ptr = _k32.GlobalLock(handle)
    if not ptr:
        _k32.GlobalFree(handle)
        return False
    ctypes.memmove(ptr, buf, size)
    _k32.GlobalUnlock(handle)

    if not _open_clipboard():
        _k32.GlobalFree(handle)
        return False
    try:
        _u32.EmptyClipboard()
        if not _u32.SetClipboardData(CF_UNICODETEXT, handle):
            _k32.GlobalFree(handle)
            return False
        return True  # the clipboard owns the handle now; do not free it
    finally:
        _u32.CloseClipboard()


def _controller():
    from pynput.keyboard import Controller

    return Controller()


def tap_paste() -> None:
    from pynput.keyboard import Key

    keyboard = _controller()
    with keyboard.pressed(Key.ctrl):
        keyboard.press("v")
        keyboard.release("v")


def type_text(text: str) -> None:
    """Keystroke-by-keystroke fallback for apps that refuse pasted input."""
    _controller().type(text)


def insert(text: str, method: str = "paste", restore: bool = True) -> None:
    if not text:
        return
    if method == "type":
        type_text(text)
        return

    saved = get_text() if restore else None
    if not set_text(text):
        type_text(text)
        return
    time.sleep(0.03)  # let the target app see the new clipboard contents
    tap_paste()
    if saved is not None:
        threading.Timer(0.4, lambda: set_text(saved)).start()
