"""Detect broad pointing gestures and limit their view to one visible client."""

import ctypes
from dataclasses import dataclass
import os

from PySide6.QtCore import QRect
from PySide6.QtGui import QRegion
import win32api
import win32con
import win32gui
import win32process


def broad_loop(width_fraction, height_fraction):
    small, large = sorted((width_fraction, height_fraction))
    return small >= .45 and large >= .60


def covers_window(points, rect, closed):
    """A large loop, or three alternating passes between opposite outer fifths."""
    if not points:
        return False
    l, t, r, b = rect
    if r <= l or b <= t:
        return False
    xs = [(x-l)/(r-l) for _, x, _ in points]
    ys = [(y-t)/(b-t) for _, _, y in points]
    if min(xs) < 0 or max(xs) >= 1 or min(ys) < 0 or max(ys) >= 1:
        return False
    if closed:
        return broad_loop(max(xs)-min(xs), max(ys)-min(ys))
    if len(points) < 9 or not 280 <= points[-1][0]-points[0][0] <= 1800:
        return False
    for i in range(1, len(points)):
        if (points[i][0]-points[i-1][0] > 180 or abs(xs[i]-xs[i-1]) > .52
                or abs(ys[i]-ys[i-1]) > .52):
            return False
    for axis in (xs, ys):
        side = passes = 0
        for value in axis:
            edge = -1 if value <= .20 else 1 if value >= .80 else 0
            if edge:
                if side and side != edge:
                    passes += 1
                side = edge
        if passes >= 3:
            return True
    return False


@dataclass(frozen=True)
class WindowArea:
    hwnd: int
    rect: tuple[int, int, int, int]  # physical pixels, right/bottom exclusive
    composited: bool = False


SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
         "SysShadow", "tooltips_class32", "#32768"}


def cloaked(hwnd):
    value = ctypes.c_ulong()
    # DWMWA_CLOAKED includes windows living on a different virtual desktop.
    ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14,
                                              ctypes.byref(value), ctypes.sizeof(value))
    return bool(value.value)


def window_at(x, y):
    hit = win32gui.WindowFromPoint((x, y))
    if not hit:
        return None
    hwnd = win32gui.GetAncestor(hit, win32con.GA_ROOT)
    if (not hwnd or hwnd == win32gui.GetDesktopWindow() or win32gui.GetClassName(hwnd) in SHELL
            or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
            or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd) or cloaked(hwnd)):
        return None
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    if style & win32con.WS_EX_TRANSPARENT:
        return None
    if style & win32con.WS_EX_LAYERED:
        _, alpha, flags = win32gui.GetLayeredWindowAttributes(hwnd)
        if flags != win32con.LWA_ALPHA or alpha != 255:
            return None
    monitor = win32api.MonitorFromPoint((x, y), win32con.MONITOR_DEFAULTTONEAREST)
    ml, mt, mr, mb = win32api.GetMonitorInfo(monitor)["Work"]
    l, t, r, b = win32gui.GetClientRect(hwnd)
    l, t = win32gui.ClientToScreen(hwnd, (l, t))
    r, b = win32gui.ClientToScreen(hwnd, (r, b))
    rect = max(ml, l), max(mt, t), min(mr, r), min(mb, b)
    if not (rect[0] <= x < rect[2] and rect[1] <= y < rect[3]):
        return None
    # Windows Media Player renders via DirectComposition. A client DC can
    # return a completely black bitmap even while the film is visible.
    composited = win32gui.GetClassName(hwnd) in ("ApplicationFrameWindow", "Windows.UI.Core.CoreWindow")
    return WindowArea(hwnd, rect, composited)


def visible_region(area):
    """Exclude windows above the target before reading any pixels."""
    l, t, r, b = area.rect
    clip = QRegion(l, t, r-l, b-t)
    # Avoid the desktop exposed at rounded window corners.
    for x in (l, r-20):
        for y in (t, b-20):
            clip -= QRegion(x, y, 20, 20)
    hwnd = area.hwnd
    visited = {hwnd}
    while hwnd := win32gui.GetWindow(hwnd, win32con.GW_HWNDPREV):
        if hwnd in visited:
            return QRegion()
        visited.add(hwnd)
        if (not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid() or cloaked(hwnd)):
            continue
        # PlayerPause temporarily presents the same player surface over itself.
        if area.composited and win32gui.GetClassName(hwnd) == "PointCue.PlayerPause.Hold":
            continue
        x, y, right, bottom = win32gui.GetWindowRect(hwnd)
        cover = QRect(x, y, right-x, bottom-y)
        if cover.intersects(clip.boundingRect()):
            clip -= QRegion(cover)
    return clip
