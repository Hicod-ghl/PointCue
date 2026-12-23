"""Windows microphone, crop and mouse input for the visible PointCue app."""

import ctypes
from ctypes import wintypes
from math import hypot
from pathlib import Path
import threading
from time import perf_counter

import numpy as np
from PySide6.QtCore import QAbstractNativeEventFilter, QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QPolygonF
import win32api
import win32con
import win32gui

from motion import Burst
from timeline import Action, Recording, Tracker, free_loop
from window_cue import broad_loop, covers_window, visible_region, window_at


class PointerSample(ctypes.Structure):
    _fields_ = [("ms", ctypes.c_uint64), ("x", ctypes.c_long), ("y", ctypes.c_long),
                ("phase", ctypes.c_long), ("alt", ctypes.c_long)]


class Pointer:
    SIDE_PRESS = 7
    DEBOUNCE_MS = 300

    def __init__(self, side_button=2):
        self.lib = ctypes.WinDLL(str(Path(__file__).with_name("PointCuePointer.dll")))
        self.buffer = (PointerSample * 512)()
        self.lib.readPointer.argtypes = (ctypes.POINTER(PointerSample), ctypes.c_uint)
        if not hasattr(self.lib, "setToggleButton"):
            raise OSError("请更新 PointCuePointer.dll 后使用录制侧键")
        self.lib.setToggleButton.argtypes = (ctypes.c_int,)
        self.lib.setToggleButton.restype = None
        self.set_side_button(side_button)
        self.clock = ctypes.windll.kernel32.GetTickCount64
        self.clock.restype = ctypes.c_uint64
        if not self.lib.startPointer():
            self.lib.stopPointer()
            raise OSError("无法启用鼠标快捷键")

    def poll(self):
        n = self.lib.readPointer(self.buffer, len(self.buffer))
        if not n:
            return []
        origin = perf_counter() - self.clock()/1000
        events = []
        for p in self.buffer[:n]:
            if p.phase == self.SIDE_PRESS:
                # A single tap can produce two complete down/up pairs. Use
                # hook time even if starting the microphone delayed this poll.
                if self.last_press_ms is not None and p.ms - self.last_press_ms < self.DEBOUNCE_MS:
                    continue
                self.last_press_ms = p.ms
            events.append((p.phase, bool(p.alt), origin+p.ms/1000, p.x, p.y))
        return events

    def recording(self, on):
        self.lib.setRecording(int(on))

    def set_side_button(self, button):
        self.lib.setToggleButton(button)
        self.last_press_ms = None

    def close(self):
        self.lib.stopPointer()


class Hotkeys(QAbstractNativeEventFilter):
    RECALL = 108

    def __init__(self, toggle, mark, recall):
        super().__init__()
        self.shortcuts = {
            8: (win32con.VK_F8, 0, toggle),
            9: (win32con.VK_F9, 0, mark),
            self.RECALL: (win32con.VK_F8, win32con.MOD_CONTROL | win32con.MOD_SHIFT, recall),
        }
        self.enabled = set()

    def register(self, key):
        if key not in self.enabled:
            vk, modifiers, _ = self.shortcuts[key]
            ok = ctypes.windll.user32.RegisterHotKey(None, key, 0x4000 | modifiers, vk)
            if ok:
                self.enabled.add(key)
        return key in self.enabled

    def remove(self, key):
        if key in self.enabled:
            ctypes.windll.user32.UnregisterHotKey(None, key)
            self.enabled.discard(key)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == win32con.WM_HOTKEY and msg.wParam in self.enabled:
                QTimer.singleShot(0, self.shortcuts[msg.wParam][2])
                return True, 0
        return False, 0


def copy_region(handle, left, top, width, height, visible=None):
    dest = win32gui.CreateCompatibleDC(handle)
    try:
        bitmap = win32gui.CreateCompatibleBitmap(handle, width, height)
        try:
            previous = win32gui.SelectObject(dest, bitmap)
            try:
                if visible is None:
                    win32gui.BitBlt(dest, 0, 0, width, height, handle, left, top, win32con.SRCCOPY)
                else:
                    win32gui.PatBlt(dest, 0, 0, width, height, win32con.BLACKNESS)
                    for rect in visible:
                        dx, dy = rect.x(), rect.y()
                        win32gui.BitBlt(dest, dx, dy, rect.width(), rect.height(),
                                        handle, left+dx, top+dy, win32con.SRCCOPY)
            finally:
                win32gui.SelectObject(dest, previous)
            image = QImage.fromHBITMAP(int(bitmap))
            if image.isNull():
                raise RuntimeError("无法读取局部画面")
            return image
        finally:
            win32gui.DeleteObject(bitmap)
    finally:
        win32gui.DeleteDC(dest)


def desktop_crop(left, top, width, height):
    handle = win32gui.GetDC(0)
    try:
        return copy_region(handle, left, top, width, height)
    finally:
        win32gui.ReleaseDC(0, handle)


def grab(x, y, bounds=None):
    mon = win32api.MonitorFromPoint((x, y), win32con.MONITOR_DEFAULTTONEAREST)
    l, t, r, b = win32api.GetMonitorInfo(mon)["Monitor"]
    w, h = min(640, r-l), min(340, b-t)
    if bounds:
        x1, y1, x2, y2 = bounds
        w, h = min(r-l, max(w, x2-x1+124)), min(b-t, max(h, y2-y1+114))
        x, y = (x1+x2)//2, (y1+y2)//2
    left, top = max(l, min(x-w//2, r-w)), max(t, min(y-h//2, b-h))
    # Copy only the crop, even on a multi-monitor desktop.
    return desktop_crop(left, top, w, h), left, top


def blacked_out(image):
    """Chrome and other windows painted by the GPU may hand out nothing but black through their own DC."""
    small = image.scaled(64, 36, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    rgb = np.frombuffer(small.convertToFormat(QImage.Format.Format_RGB32).constBits(), np.uint8).reshape(-1, 4)[:, :3]
    return (rgb.max(1) == 0).mean() > .6


def grab_window(area, x, y):
    """Only copy exposed rectangles, with a second visibility check after capture."""
    visible = visible_region(area)
    if visible.isEmpty():
        return None
    box = visible.boundingRect()
    left, top = box.x(), box.y()
    # A composited player requires displayed pixels. The mask is applied
    # before BitBlt and the area must still belong to the chosen window.
    if area.composited and area != window_at(x, y):
        return None

    def read(source):
        sx, sy = win32gui.ScreenToClient(source, (left, top)) if source else (left, top)
        handle = win32gui.GetDC(source)
        try:
            return copy_region(handle, sx, sy, box.width(), box.height(), visible.translated(-left, -top))
        finally:
            win32gui.ReleaseDC(source, handle)

    image = read(0 if area.composited else area.hwnd)
    # The screen shows what a black client area hides. Same exposed rectangles, same check afterwards.
    if not area.composited and area == window_at(x, y) and blacked_out(image):
        image = read(0)
    # Discard a frame if the target moved or something covered it mid-copy.
    if area != window_at(x, y) or visible != visible_region(area):
        return None
    return image, left, top


def changed(a, b):
    def signature(image):
        small = image.scaled(40, 22, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        gray = small.convertToFormat(QImage.Format.Format_Grayscale8)
        return np.frombuffer(gray.constBits(), np.uint8).astype(np.int16)
    return np.abs(signature(a) - signature(b)).mean() > 7


class Capture:
    def __init__(self, window_gestures=False, motion=False):
        self.rec = Recording()
        self.tracker = Tracker(self.rec, grab, changed)
        self.chunks = []
        self.done = threading.Event()
        self.level = 0
        self.stream = None
        self.origin = None
        self.dropout = False
        self.screens_failed = False
        self.free = []
        self.window_gestures = window_gestures
        self.last_window = None
        self.burst = Burst(lambda rect: desktop_crop(*rect.getRect())) if motion else None

    def end_burst(self):
        if self.burst:
            self.burst.finish()

    def watch_mark(self, shot):
        if self.burst:
            if shot is None or shot.whole_window:
                self.end_burst()
            else:
                self.burst.mark(shot, self.elapsed())
        return shot

    def start(self):
        import sounddevice as sd
        self.rec.rate = int(sd.query_devices(kind="input")["default_samplerate"])
        self.stream = sd.RawInputStream(samplerate=self.rec.rate, channels=1, dtype="int16",
                                        blocksize=0, callback=self.callback)
        self.start_time = perf_counter()
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            self.stream = None
            raise

    def callback(self, data, frames, clock, status):
        if self.origin is None:
            latency = clock.currentTime - clock.inputBufferAdcTime
            self.origin = perf_counter() - (latency if 0 <= latency < .5 else frames / self.rec.rate)
        self.chunks.append(bytes(data))
        self.dropout |= bool(status.input_overflow)
        signal = np.frombuffer(data, np.int16).astype(np.float32)
        self.level = min(1., (float(np.mean(signal**2))**.5 / 5200)**.6)

    def elapsed(self):
        return max(0, round((perf_counter() - (self.origin or self.start_time)) * 1000))

    def refine_region(self, action):
        """Only link to the last circle when the tip and the screen still match."""
        previous = next((s for s in reversed(self.rec.shots) if s.pin is not None), None)
        if not previous or not previous.action or not self.rec.actions:
            return None
        circle = previous.action
        if (circle is not self.rec.actions[-1] or circle.kind not in ("circle", "loop")
                or not (circle.alt or circle.kind == "loop") or not 0 <= action.start-circle.end <= 5000):
            return None
        outline = QPolygonF([QPointF(*p) for p in circle.drawing()[0]])
        if not outline.containsPoint(QPointF(*action.target), Qt.FillRule.WindingFill):
            return None
        frame = grab(*action.target, circle.bounds)
        image, left, top = frame
        if ((left, top) != (previous.left, previous.top) or image.size() != previous.image.size()
                or changed(previous.image, image)):
            return None
        action.kind = "circle_arrow"
        action.context = circle
        return frame

    @staticmethod
    def place_arrow(action, frame):
        # A right tap needs no aiming drag. Give it a short leader directed
        # into the image, with room for the label at screen edges.
        image, left, top = frame
        x, y = action.target
        x0, y0 = action.points[0][1:]
        if hypot(x0-x, y0-y) <= 12:
            dx = 70 if x-left < image.width()-82 else -70
            dy = -62 if y-top >= 74 else 62
            action.tail = x+dx, y+dy

    def window_gesture(self, points, closed, alt=False):
        """Return (handled, shot). A failed window grab must never fall back to the desktop."""
        if not self.window_gestures or self.rec.manual_only and not alt:
            return False, None
        if self.screens_failed or not closed and len(points) < 9:
            return False, None
        _, xs, ys = zip(*points)
        w, h = max(xs)-min(xs), max(ys)-min(ys)
        if max(w, h) < 300 or (closed and min(w, h) < 160):
            return False, None
        _, x, y = points[-1]
        try:
            area = window_at(x, y)
            if area is None:
                return closed, None
            if not covers_window(points, area.rect, closed):
                # A large circle straddling windows must not become a desktop crop.
                l, t, r, b = area.rect
                return closed and broad_loop(w/(r-l), h/(b-t)), None
            self.free.clear()
            if (self.rec.actions and self.rec.actions[-1].kind == "window"
                    and area == self.last_window and points[0][0]-self.rec.actions[-1].end < 700
                    and self.rec.shots and self.rec.shots[-1].action is self.rec.actions[-1]):
                self.rec.actions[-1].points.extend(points)
                self.rec.shots[-1].end = points[-1][0]
                return True, None
            frame = grab_window(area, x, y)
            if frame is None:
                return True, None
            self.last_window = area
            self.end_burst()
            return True, self.tracker.action(Action("window", list(points), alt), frame)
        except Exception as exc:
            self.free.clear()
            self.rec.notes.append(f"窗口标记不可用（{exc}）")
            return True, None

    def add_action(self, action, down_frame=None):
        self.free.clear()
        if (action.kind == "loop" or action.kind == "circle" and action.alt) and not self.screens_failed:
            handled, shot = self.window_gesture(action.points[:action.outline_count], True, action.alt)
            if handled:
                self.end_burst()
                return shot
        frame = None
        if not self.screens_failed and (not self.rec.manual_only or action.alt):
            try:
                if action.kind == "click" and down_frame is not None:
                    frame = down_frame
                elif action.kind == "arrow":
                    frame = self.refine_region(action)
                    if frame is None:
                        # Keep the words under the tip in view, even when the
                        # user started the arrow on the other side of the screen.
                        frame = grab(*action.target)
                    self.place_arrow(action, frame)
                else:
                    frame = grab(*action.target, action.bounds)
            except Exception as exc:
                self.rec.notes.append(f"动作截图不可用（{exc}）")
        return self.watch_mark(self.tracker.action(action, frame))

    def down_frame(self, x, y):
        if self.rec.manual_only:
            return None
        # Prefer the last stable image before the click changes the window.
        old = self.tracker.current
        if old and abs(old.x-x) <= 16 and abs(old.y-y) <= 16:
            return old.image, old.left, old.top
        try:
            return grab(x, y)
        except Exception:
            return None

    def detect_free_circle(self, t, x, y):
        # A stop or repositioning ends the previous gesture. Never join two
        # movements separated by a pause into an artificial closed shape.
        self.free = [p for p in self.free if t-p[0] <= 1800]
        if self.free and abs(x-self.free[-1][1])+abs(y-self.free[-1][2]) < 4:
            return
        if self.free and t-self.free[-1][0] > 180:
            self.free.clear()
        self.free.append((t, x, y))
        for i in reversed(range(len(self.free)-8)):
            points = self.free[i:]
            if t-points[0][0] >= 280 and free_loop(points):
                return self.add_action(Action("loop", points))
        if self.window_gestures:
            _, shot = self.window_gesture(self.free.copy(), False)
            return shot

    def tick(self, skip=False, mark=False):
        if self.origin is None or skip:
            self.end_burst()
            self.tracker.reset()
            self.free.clear()
        elif not self.screens_failed:
            try:
                t, (x, y) = self.elapsed(), win32api.GetCursorPos()
                if self.burst and not mark:
                    self.burst.tick(t)
                    active = self.burst.shot
                    if active:
                        # The moving image under a fixed pointer belongs to
                        # this mark, not to another passive hover reference.
                        px, py = active.action.points[-1][1:] if active.action else (active.x, active.y)
                        if hypot(px-x, py-y) <= 16:
                            self.rec.trace.append((t, x, y))
                            self.tracker.reset()
                            return None if self.rec.manual_only else self.detect_free_circle(t, x, y)
                if self.rec.manual_only and not mark:
                    self.rec.trace.append((t, x, y))
                    return
                shot = self.tracker.sample(t, x, y, pin=mark)
                if mark:
                    self.free.clear()
                    return self.watch_mark(shot)
                return self.detect_free_circle(t, x, y)
            except Exception as exc:
                self.screens_failed = True
                self.rec.notes.append(f"截图不可用（{exc}），语音仍可使用。")

    def finish(self):
        self.done.set()
        self.end_burst()
        if self.stream is not None:
            try:
                try:
                    self.stream.abort()
                finally:
                    self.stream.close()
            except Exception as exc:
                self.rec.notes.append(f"麦克风断开（{exc}），请核对录音。")
            finally:
                self.stream = None
        self.rec.audio = b"".join(self.chunks)
        self.chunks.clear()
        if self.dropout:
            self.rec.notes.append("麦克风有丢帧，请核对指向时间。")
        return self.rec
