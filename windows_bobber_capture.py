"""Read the visible client rectangle of the selected foreground Windows window."""

import ctypes
from ctypes import wintypes
from functools import lru_cache

import numpy as np


class BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32), ("width", ctypes.c_int32), ("height", ctypes.c_int32),
        ("planes", ctypes.c_uint16), ("bits", ctypes.c_uint16), ("compression", ctypes.c_uint32),
        ("image_size", ctypes.c_uint32), ("x_density", ctypes.c_int32), ("y_density", ctypes.c_int32),
        ("colors", ctypes.c_uint32), ("important_colors", ctypes.c_uint32),
    ]


@lru_cache(maxsize=1)
def _apis():
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    ptr, integer, boolean = ctypes.c_void_p, ctypes.c_int, wintypes.BOOL
    for func, args, result in (
        (user32.GetForegroundWindow, (), wintypes.HWND),
        (user32.SetThreadDpiAwarenessContext, (ptr,), ptr),
        (user32.GetClientRect, (wintypes.HWND, ctypes.POINTER(wintypes.RECT)), boolean),
        (user32.ClientToScreen, (wintypes.HWND, ctypes.POINTER(wintypes.POINT)), boolean),
        (user32.GetDC, (wintypes.HWND,), ptr),
        (user32.ReleaseDC, (wintypes.HWND, ptr), integer),
        (gdi32.CreateCompatibleDC, (ptr,), ptr),
        (gdi32.CreateDIBSection, (ptr, ctypes.POINTER(BitmapInfoHeader), ctypes.c_uint,
                                ctypes.POINTER(ptr), ptr, wintypes.DWORD), ptr),
        (gdi32.SelectObject, (ptr, ptr), ptr),
        (gdi32.BitBlt, (ptr, integer, integer, integer, integer, ptr, integer, integer, wintypes.DWORD), boolean),
        (gdi32.DeleteObject, (ptr,), boolean),
        (gdi32.DeleteDC, (ptr,), boolean),
    ):
        func.argtypes, func.restype = args, result
    return user32, gdi32


def capture_client(hwnd):
    """Return one RGB frame, or None if focus leaves the requested window."""
    user32, gdi32 = _apis()
    if user32.GetForegroundWindow() != hwnd:
        return None

    # Ask for physical device coordinates on this worker thread only.
    old_dpi = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        rect = wintypes.RECT()
        origin = wintypes.POINT(0, 0)
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError("Could not read the WoW window size for the bobber check.")
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise RuntimeError("Could not locate the WoW window for the bobber check.")
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width <= 0 or height <= 0 or width * height > 36_000_000:
            raise RuntimeError("The WoW window size is unsupported by the bobber check.")

        if user32.GetForegroundWindow() != hwnd:
            return None
        screen = user32.GetDC(None)
        if not screen:
            raise RuntimeError("Could not read the WoW window for the bobber check.")
        memory = bitmap = old_bitmap = None
        try:
            memory = gdi32.CreateCompatibleDC(screen)
            header = BitmapInfoHeader(ctypes.sizeof(BitmapInfoHeader), width, -height, 1, 32, 0)
            pixels = ctypes.c_void_p()
            bitmap = gdi32.CreateDIBSection(screen, ctypes.byref(header), 0, ctypes.byref(pixels), None, 0)
            if not memory or not bitmap or not pixels:
                raise RuntimeError("Could not allocate a frame for the bobber check.")
            old_bitmap = gdi32.SelectObject(memory, bitmap)
            if not old_bitmap or not gdi32.BitBlt(memory, 0, 0, width, height, screen,
                                                origin.x, origin.y, 0x00CC0020):  # SRCCOPY
                raise RuntimeError("Could not capture WoW. Try windowed or borderless mode.")
            if user32.GetForegroundWindow() != hwnd:
                return None
            raw = ctypes.string_at(pixels, width * height * 4)
            rgb = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)[:, :, 2::-1]
            return np.ascontiguousarray(rgb)
        finally:
            if old_bitmap:
                gdi32.SelectObject(memory, old_bitmap)
            if bitmap:
                gdi32.DeleteObject(bitmap)
            if memory:
                gdi32.DeleteDC(memory)
            user32.ReleaseDC(None, screen)
    finally:
        if old_dpi:
            user32.SetThreadDpiAwarenessContext(old_dpi)
