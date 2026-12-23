"""The capsule that listens, and short-lived pointer feedback that never takes a click."""

from collections import deque
import ctypes
from dataclasses import dataclass
from functools import lru_cache
from math import atan2, ceil, cos, exp, hypot, pi, sin
from time import perf_counter

import win32con
import win32gui
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication, QWidget

from appearance import NIGHT
from face import Face, INK, REACH, UP_RIGHT, VERMILION, bubble, eyes, pin, pin_spot
from jelly import Jelly
from timeline import places
from visuals import CENTER, arrow_badge, arrow_path, font, smooth, spline, stroke_path


FLOAT = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool |
         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
ROUND = Qt.PenCapStyle.RoundCap
LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


def exclude_overlay(window):
    """Keep PointCue overlays out of the captured desktop crops."""
    if QApplication.platformName() != "windows":
        return
    hwnd = ctypes.c_void_p(int(window.winId()))
    # WDA_EXCLUDEFROMCAPTURE. Only applied to our own floating controls.
    ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)


def restore_topmost(hwnd, force=False):
    """Check the actual hit target. WS_EX_TOPMOST can survive a lost Z-order."""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    if not force and win32gui.IsWindowVisible(hwnd):
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        hit = win32gui.WindowFromPoint(((left+right)//2, (top+bottom)//2))
        if hit == hwnd and win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST:
            return
    flags = (win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE |
             win32con.SWP_NOOWNERZORDER | win32con.SWP_SHOWWINDOW)
    win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)


def pen(color, width):
    p = QPen(QColor(color), width)
    p.setCapStyle(ROUND)
    p.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return p


def disk(p, x, y, r, color):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(x, y), r, r)


def clock_text(seconds):
    return f"{seconds//60}:{seconds%60:02d}"


def fade(color, amount):
    result = QColor(color)
    result.setAlphaF(result.alphaF()*max(0., min(1., amount)))
    return result


def settle(t):
    """Ease out with a slight overshoot, like something soft coming to rest."""
    t -= 1
    return 1+2.1*t**3+1.1*t**2


CATCH = QColor(0, 0, 0, 1)  # Barely there, so that a click just beside the capsule still lands on it.


def shadow(p, rect, radii, shade):
    tint, strength = shade
    p.setPen(Qt.PenStyle.NoPen)
    for d, alpha in ((7, 5), (6, 7), (5, 9), (4, 11), (3, 13), (2, 15), (1, 17)):
        p.fillPath(bubble(rect.adjusted(-d, 2-d, d, 2+d), [r+d for r in radii]),
                   fade(tint, alpha/255*strength))


@lru_cache(maxsize=64)
def resting_shadow(w, h, full, corners, shade, ratio):
    """A still capsule only turns its tip. Blend each shadow once, not on every frame. Corners come in quarters."""
    image = QPixmap(QSize(w+20, h+20)*ratio)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(QRectF(4, 4, w+12, h+12), CATCH)
        shadow(p, QRectF(10, 10, w, h), [full+(4.5-full)*c/4 for c in corners], shade)
    return image


def even_pace(rate):
    """Milliseconds between frames that each stay for the same number of refreshes, at 60 to 83 a second."""
    frame = 1000/max(50., rate)
    return round(frame*ceil(12/frame-.01))


def motion_enabled():
    if QApplication.platformName() != "windows":
        return True
    enabled = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


class CursorBadge(QWidget):
    """A microphone indicator, never a mouse target or part of a captured shot."""
    def __init__(self):
        super().__init__(None, FLOAT | Qt.WindowType.WindowTransparentForInput)
        for attr in (Qt.WidgetAttribute.WA_ShowWithoutActivating, Qt.WidgetAttribute.WA_TranslucentBackground,
                     Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            self.setAttribute(attr)
        self.setWindowTitle("PointCue · 录音中")
        self.theme = NIGHT
        self.readout = ""
        self.count = 0
        self.tool = ""
        exclude_overlay(self)

    def follow(self, pos, hud, tool=""):
        if hud.frameGeometry().adjusted(-18, -18, 18, 18).contains(pos):
            self.hide()
            return
        self.theme = hud.theme
        text = clock_text(hud.seconds) if hud.form == "cursor" else ""
        count = hud.mark_count if text else 0
        if (text, count, tool) != (self.readout, self.count, self.tool) or not self.isVisible():
            self.readout, self.count, self.tool = text, count, tool
            if text or tool:
                self.resize(24+(33 if text else 0)+(21 if count else 0)+(19 if tool else 0), 28)
            else:
                self.resize(18, 18)
            self.update()
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        bounds = screen.geometry()
        x = pos.x()+14 if pos.x()+14+self.width() < bounds.right() else pos.x()-14-self.width()
        y = pos.y()+18 if pos.y()+18+self.height() < bounds.bottom() else pos.y()-12-self.height()
        self.move(x, y)
        if not self.isVisible():
            self.show()

    def paintEvent(self, event):
        theme = self.theme
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not (self.readout or self.tool):
                body = pin(QPointF(9.6, 9.6), 5.2, QPointF(-1, -1))
                p.strokePath(body, pen("#E6FFFFFF", 2.6))
                p.fillPath(body, QColor(theme.red))
                return
            rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            body = bubble(rect, (3, 12, 12, 12))
            p.fillPath(body, QColor(theme.shell))
            p.strokePath(body, pen(theme.rim, 1))
            y = self.height()/2
            disk(p, 13, y, 3.1, theme.red)
            x = 22
            if self.readout:
                p.setPen(QColor(theme.onShell))
                p.setFont(font(12, True))
                p.drawText(QRectF(x, 0, 34, self.height()), LEFT, self.readout)
                x += 34
            if self.count:
                draw_count(p, QPointF(x+8, y+.5), 7, self.count, theme.mark)
                x += 21
            if self.tool:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(pen(theme.eye, 1.8))
                if self.tool == "arrow":
                    p.drawPath(arrow_path(QPointF(x+2, y+4.5), QPointF(x+11, y-4.5), 6))
                else:
                    p.drawEllipse(QPointF(x+6.5, y), 4.8, 4.8)


def draw_count(p, center, r, count, color, pop=1.):
    p.setPen(Qt.PenStyle.NoPen)
    p.fillPath(pin(center, r*pop, QPointF(-1, -1)), QColor(color))
    p.setPen(QColor("#FFFFFF"))
    p.setFont(font(round(r*1.5) if count < 10 else round(r*1.22), True))
    p.drawText(QRectF(center.x()-r, center.y()-r-.5, 2*r, 2*r), CENTER, str(min(count, 99)))


class Capsule(QWidget):
    """A small face at the edge of the desktop. Click for the main action, drag to move it."""

    clicked = Signal()
    menu_requested = Signal(QPoint)
    quit_requested = Signal()
    state_changed = Signal()
    peek_requested = Signal()
    IDLE = (50, 28)
    LIVE = (164, 38)
    MARGIN = 9
    BEAT = .04
    MOODS = {"done": "happy", "error": "flat"}

    def __init__(self):
        super().__init__(None, FLOAT)
        self.setWindowTitle("PointCue")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode = "idle"
        self.theme = NIGHT
        self.form = "compact"
        self.seconds = self.mark_count = self.shot_count = 0
        self.frames = []
        self.heard = False
        self.phase = "处理中"
        self.can_peek = False
        self.message = ""
        self.state_start = perf_counter()
        self.positioned = False
        self.pinned = False
        self.press = None
        self.dragging = False
        self.hover = False
        self.level = 0.
        self.target = 0.
        self.history = deque([0.] * 16, maxlen=16)
        self.last_sample = 0.
        self.face = Face()
        self.lively = True
        self.eye_from = 0.
        self.entering = False
        self.popped = 0.
        self.sway = [0., 0.]
        self.squash = [0., 0.]
        self.jelly = Jelly()
        self.tick = 0.
        self.anim = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.anim.timeout.connect(self.advance)
        self.life = QTimer(self, interval=33, timerType=Qt.TimerType.PreciseTimer)
        self.still = 0
        self.life.timeout.connect(self.breathe)
        self.back = QTimer(self, singleShot=True)
        self.back.timeout.connect(self.idle)
        self.locator = QTimer(self, singleShot=True, interval=2200)
        self.locator.timeout.connect(lambda: self.resize_for_state(animate=True))
        self.morph = QVariantAnimation(self)
        self.morph.setDuration(240)
        self.morph.setStartValue(0.)
        self.morph.setEndValue(1.)
        self.morph.valueChanged.connect(self.transition)
        self.morph.finished.connect(self.resize_for_state)
        self.blend = 1.
        self.origin_size = self.goal = self.IDLE
        self.resize(self.IDLE[0]+2*self.MARGIN, self.IDLE[1]+2*self.MARGIN)
        exclude_overlay(self)

    def place(self, screen=None, reset=False):
        if reset:
            self.pinned = False
        screen = screen or QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        rect = screen.availableGeometry()
        if not self.pinned or not QApplication.screenAt(self.frameGeometry().center()):
            self.move(rect.center().x()-self.width()//2, rect.bottom()-22-self.height())
        self.positioned = True

    def fit(self, center):
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        rect = screen.availableGeometry()
        self.move(max(rect.left(), min(rect.right()+1-self.width(), center.x()-self.width()//2)),
                  max(rect.top(), min(rect.bottom()+1-self.height(), center.y()-self.height()//2)))

    @property
    def status(self):
        return {"idle": "待机", "live": "录音中", "busy": self.phase}.get(self.mode, self.message)

    def meter(self, ms, level, shots):
        self.target = level
        self.heard |= level > .04
        seconds = ms//1000
        if seconds != self.seconds:
            self.seconds = seconds
            self.setAccessibleName(f"录音中 · 已用 {seconds} 秒")
        if len(shots) != self.shot_count:
            self.shot_count = len(shots)
            marked = [shots[group[-1]] for group in places(shots)]
            before, self.mark_count = self.mark_count, len(marked)
            if self.mark_count > before:
                self.popped = perf_counter()
                self.squash[1] += 5.2  # Swallowed.
            grown = bool(before) != bool(self.mark_count)
            if self.form == "timeline":
                if self.mark_count and (not self.frames or marked[-1].at != self.frames[-1][0]):
                    self.frames = [(s.at, s.image.scaled(144, 78, Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)) for s in marked[-5:] if s.image is not None]
                    grown = True
            if grown:
                self.resize_for_state(animate=True)

    def progress(self, text):
        self.phase = text
        self.setAccessibleName(text)
        self.state_changed.emit()

    def transition(self, amount):
        self.blend = amount
        self.update()

    def shell_size(self):
        f = settle(self.blend)
        return tuple(a+(b-a)*f for a, b in zip(self.origin_size, self.goal))

    def eye_x(self):
        """Eyes are one continuous object. They glide while the body opens around them."""
        centered = self.mode == "idle" and not self.locator.isActive()
        end = 0. if centered else -self.goal[0]/2+(24 if self.mode == "live" and self.form != "cursor" else 21)
        return self.eye_from+(end-self.eye_from)*settle(self.blend)

    @property
    def soft(self):
        return self.theme.material == "slime"

    def voiced(self, text):
        return dict(self.theme.voice).get(text, text)

    def words(self):
        if self.locator.isActive():
            return "在这里 · " + self.status
        return self.voiced(self.phase if self.mode == "busy" else self.message)

    def wobble(self, now):
        """Two damped springs. A jelly body arrives late, overshoots and settles."""
        dt, self.tick = min(.05, max(0., now-self.tick)), now
        if not self.soft or not self.lively:
            self.sway, self.squash = [0., 0.], [0., 0.]
            self.jelly.reset()
            return False
        busy = False
        for spring, goal, stiff, damp in ((self.sway, self.face.x*.20, 210., 9.5),
                                          (self.squash, -.05*min(1., self.level), 330., 11.)):
            for _ in range(4):
                spring[1] += (stiff*(goal-spring[0])-damp*spring[1])*dt/4
                spring[0] += spring[1]*dt/4
            spring[0] = max(-.32, min(.32, spring[0]))
            busy |= abs(spring[1]) > .03 or abs(goal-spring[0]) > .004
        # The eyes ride on the mass, so they bump into the side they look at and come back.
        rect = (QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()).availableGeometry()
        w, h = self.width()/2, self.height()/2
        busy |= self.jelly.advance(dt, *self.face.aim, (rect.left()+w, rect.top()+h, rect.right()+1-w, rect.bottom()+1-h))
        self.face.x, self.face.y = self.jelly.at
        self.face.corners = [max(0., min(1.2, c)) for c in self.jelly.corners]
        if self.jelly.place is not None:
            self.move(round(self.jelly.place[0]-w), round(self.jelly.place[1]-h))
        return busy

    def resize_for_state(self, animate=False):
        self.origin_size, self.eye_from = self.shell_size(), self.eye_x()
        self.morph.stop()
        extra = 24 if self.mark_count else 0
        if self.locator.isActive() or self.mode not in ("idle", "live"):
            reading = QFontMetrics(font(13, True)).horizontalAdvance(self.words())
            w, h = 56+reading+(26 if self.can_peek else 0), 36
        elif self.mode == "idle":
            w, h = self.IDLE
        elif self.form == "cursor":
            w, h = 100, 32
        elif self.form == "timeline":
            w, h = (self.LIVE[0]+extra+4+70*len(self.frames) if self.frames else 354), 50
        else:
            w, h = self.LIVE[0]+extra, self.LIVE[1]
        self.goal = w, h
        self.blend = 1.
        if animate and self.isVisible() and self.origin_size != self.goal and motion_enabled():
            # Use a fixed native canvas for the transition. Only the painted
            # silhouette moves, so individual frames cannot steal input focus.
            w, h = max(w, round(self.origin_size[0])), max(h, round(self.origin_size[1]))
            self.blend = 0.
            self.morph.start()
        else:
            self.entering = False
        center = self.frameGeometry().center()
        self.resize(w+2*self.MARGIN, h+2*self.MARGIN)
        self.jelly.drop()
        if self.positioned and self.pinned:
            self.fit(center + QPoint(1, 1))
        else:
            self.place()
        self.update()

    def ensure_visible(self, force=False):
        if self.press or QApplication.activePopupWidget() or QApplication.activeModalWidget():
            return
        if not any(s.availableGeometry().contains(self.frameGeometry().center()) for s in QApplication.screens()):
            self.place(reset=True)
        if self.isMinimized():
            self.showNormal()
        elif not self.isVisible():
            self.show()
        if QApplication.platformName() == "windows" and not self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            restore_topmost(int(self.winId()), force)

    def reveal(self):
        # Do not restart the capture, level history, or an existing result timer.
        self.place(reset=True)
        if self.mode in ("idle", "live", "busy"):
            self.locator.start()
            self.entering = True
            self.face.moved = perf_counter()
            self.resize_for_state(animate=True)
        self.ensure_visible(force=True)

    def state(self, mode, message="", timeout=0):
        self.back.stop()
        # Measure the old layout before its flags change. The eyes continue from there.
        self.origin_size, self.eye_from = self.shell_size(), self.eye_x()
        self.goal, self.blend = self.origin_size, 0.
        self.locator.stop()
        self.mode = mode
        self.can_peek = mode == "done"
        self.heard = False
        self.frames = []
        self.seconds = self.mark_count = self.shot_count = 0
        self.phase = "处理中"
        self.message = message
        self.state_start = perf_counter()
        self.last_sample = self.state_start
        self.level = self.target = 0.
        self.history = deque([0.] * 16, maxlen=16)
        self.entering = True
        self.lively = motion_enabled()
        self.squash[1] -= 3.4
        self.face.moved = self.state_start
        self.face.become(self.MOODS.get(mode, "open"), self.state_start)
        self.resize_for_state(animate=True)
        if mode in ("live", "busy"):
            self.life.stop()
            self.anim.start()
        else:
            self.anim.stop()
            self.life.start()
        hints = {
            "idle": "单击录制 · 拖动换位置 · 右键查看上次录制或退出",
            "live": "录音中 · 单击结束 · 右键取消",
            "busy": "在本机处理语音和指向",
            "ready": "点击复制 · 右键核对指向",
            "done": "单击核对结果 · 点箭头快速查看指向",
            "error": "点击查看详情",
        }
        self.setAccessibleName(message or hints[mode])
        self.setToolTip(hints[mode])
        self.ensure_visible(force=True)
        self.state_changed.emit()
        if timeout:
            self.back.start(timeout)

    def idle(self):
        self.state("idle")

    def watch(self, now):
        """Follow the pointer. Only its current position is read and nothing is kept."""
        pos = QCursor.pos()
        away = QPointF(pos-self.frameGeometry().center()) if self.lively else QPointF()
        if self.mode == "idle":
            asleep = self.face.moved and now-self.face.moved > Face.DOZE
            self.face.become("doze" if asleep and (pos.x(), pos.y()) == self.face.cursor else "open", now)
        reading = (now-self.state_start)/.95 if self.mode == "busy" and self.lively else None
        blinking = self.face.closing is not None
        moved = self.face.look(now, away, (pos.x(), pos.y()), reading)
        alive = self.wobble(now)
        if self.soft and self.lively:
            # The skin holds the mass short of where it looks, so the distance left says nothing here.
            return alive or blinking or self.face.closing is not None
        return alive or moved

    def breathe(self):
        """Redraw in step with the screen while anything moves. A still capsule only glances at the pointer."""
        if self.watch(perf_counter()):
            self.still = 0
            self.update()
        else:
            self.still += 1
        pace = 33 if self.still > 20 else even_pace(self.screen().refreshRate())
        if self.life.interval() != pace:
            self.life.setInterval(pace)

    def advance(self):
        now = perf_counter()
        # Attack faster than release. The bars are past microphone samples,
        # not a prerecorded animation that keeps pulsing in silence.
        self.level += (self.target-self.level)*(.52 if self.target > self.level else .16)
        if now-self.last_sample >= self.BEAT:
            self.history.append(self.level)
            self.last_sample = now
        self.watch(now)
        self.update()

    def paintEvent(self, event):
        theme, now = self.theme, perf_counter()
        # The one state that waits for the user is the one that lights up.
        calling = self.mode == "ready"
        body, ink = (theme.call, INK) if calling else (theme.shell, theme.onShell)
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            w, h = self.shell_size()
            p.translate(self.width()/2, self.height()/2)
            rect = QRectF(-w/2, -h/2, w, h)
            full = min(h/2, 19)
            radii = [full+(4.5-full)*c for c in self.face.corners]
            if self.blend < 1:
                p.fillRect(rect.adjusted(-6, -6, 6, 6), CATCH)
                shadow(p, rect, radii, theme.shade)
            else:
                corners = tuple(round(c*4) for c in self.face.corners)
                p.drawPixmap(QPointF(-w/2-10, -h/2-10), resting_shadow(*self.goal, full, corners, theme.shade,
                                                                       self.devicePixelRatioF()))
            shape = bubble(rect, radii)
            p.save()
            if self.soft:
                x, y = self.jelly.stretch
                far = hypot(x, y)
                if far > .004:
                    # Drawn out along the way it travels, and thinner across it.
                    far, turn = min(far, .26, 14/(w*abs(x/far)+h*abs(y/far))), atan2(y, x)*180/pi
                    p.rotate(turn)
                    p.scale(1+far, (1+far)**-.8)
                    p.rotate(-turn)
                top, right, bottom, left = self.jelly.skin
                shape = bubble(rect.adjusted(-left, -top, right, bottom), radii)
                # Lean and squash around the foot, so the body wobbles where it rests.
                press = self.squash[0]*(1. if w < 1.8*h else .5)
                p.translate(0, h/2)
                p.shear(-self.sway[0]*min(1., 1.4*h/w), 0)
                p.scale(1+press*min(.7, h/w), 1-press)
                p.translate(0, -h/2)
            p.fillPath(shape, QColor(body))
            edge = fade(theme.eye, .7) if self.hover and not calling else QColor(theme.rim)
            if edge.alpha():
                p.strokePath(bubble(rect.adjusted(.5, .5, -.5, -.5), radii), pen(edge, 1))
            self.draw_eyes(p, now, ink)
            p.restore()
            if self.blend < 1:
                p.setClipPath(shape)
            f = min(1., max(0., (self.blend-.30)/.55)) if self.entering else 1.
            p.setOpacity(f)
            p.translate(7*(1-f)**2, 0)
            left, right = -self.goal[0]/2, self.goal[0]/2
            if self.locator.isActive() or self.mode not in ("idle", "live"):
                p.setFont(font(13, True))
                p.setPen(QColor(ink))
                p.drawText(QRectF(left+41, -18, 300, 35), LEFT, self.words())
                if self.can_peek and not self.locator.isActive():
                    p.setPen(pen(fade(ink, .55), 1.7))
                    p.drawPolyline([QPointF(right-23, 2), QPointF(right-18.5, -2.5), QPointF(right-14, 2)])
            elif self.mode == "live":
                self.draw_live(p, left, right, now)

    def draw_eyes(self, p, now, ink):
        idle = self.mode == "idle" and not self.locator.isActive()
        unit = 10 if idle else 10.5
        if self.mode == "live":
            unit *= 1+.16*min(1., self.level)
        elif self.hover and idle:
            unit *= 1.14
        reach = (8.5, 3.2) if idle else (3.6, 3.4)
        color = {"ready": ink, "error": self.theme.amber}.get(self.mode, self.theme.eye)
        mood = self.face.mood
        if self.mode == "live" and self.seconds >= 3 and not self.heard:
            mood, color = "flat", self.theme.amber
        eyes(p, self.eye_x()+self.face.x*reach[0], self.face.y*reach[1], unit, color, mood, self.face.lid(now))

    def draw_live(self, p, left, right, now):
        theme, small = self.theme, self.form == "cursor"
        start, bars, pitch = (left+39, 9, 4.) if small else (left+46, 14, 4.3)
        if self.seconds >= 3 and not self.heard and not small:
            p.setFont(font(12, True))
            p.setPen(QColor(theme.amber))
            p.drawText(QRectF(start-3, -12, 68, 23), LEFT, self.voiced("没听到声音"))
        else:
            # Sound comes in on the right and runs into the face.
            flow = min(1., (now-self.last_sample)/self.BEAT)
            p.setPen(Qt.PenStyle.NoPen)
            for i, level in enumerate(list(self.history)[-bars-1:]):
                u = (i-flow)/(bars-1)
                if not -.04 <= u <= 1.04:
                    continue
                swell = .4+.6*sin(pi*max(0., min(1., u*.86+.08)))
                half = 1+(9 if small else 11.5)*swell*min(1., level)**.9
                x = start+u*(bars-1)*pitch
                p.setBrush(fade(theme.eye, .22+1.3*u))
                p.drawRoundedRect(QRectF(x-1.2, -half-1.2, 2.4, 2*half+2.4), 1.2, 1.2)
        x = right-15 if small else left+118
        if self.hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.red))
            p.drawRoundedRect(QRectF(x-4.5, -4.5, 9, 9), 2.4, 2.4)
        else:
            disk(p, x, 0, 3.2, fade(theme.red, .72+.28*cos((now-self.state_start)*6)))
        if small:
            return
        closing = self.seconds >= 80
        p.setFont(font(13, True))
        p.setPen(QColor(theme.amber if closing else theme.onShell))
        p.drawText(QRectF(left+126, -12, 36, 23), LEFT, f"-{90-self.seconds}s" if closing else clock_text(self.seconds))
        edge = left+self.LIVE[0]
        if self.mark_count:
            t = min(1., (now-self.popped)/.34)
            draw_count(p, QPointF(edge+4.5, .5), 8.6, self.mark_count, theme.mark, 1+.42*sin(pi*t)*(1-t))
            edge += 24
        if self.form != "timeline":
            return
        if not self.frames:
            p.setFont(font(12))
            p.setPen(fade(theme.onShell, .62))
            p.drawText(QRectF(edge+2, -14, 200, 27), LEFT, "Alt＋左键圈画，右键指向")
        for i, (ms, frame) in enumerate(self.frames):
            tile = QRectF(edge+i*70, -18, 62, 36)
            size = frame.size().scaled(tile.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            whole = QRectF(0, 0, size.width(), size.height())
            whole.moveCenter(tile.center())
            window = QPainterPath()
            window.addRoundedRect(tile, 7, 7)
            p.save()
            p.setClipPath(window, Qt.ClipOperation.IntersectClip)
            p.drawImage(whole, frame)
            p.fillRect(QRectF(tile.right()-28, tile.bottom()-15, 28, 15), QColor("#B4131715"))
            p.setFont(font(10, True))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(tile.right()-28, tile.bottom()-15, 28, 14), CENTER, clock_text(ms//1000))
            p.restore()

    def enterEvent(self, event):
        self.hover = True
        self.update()

    def leaveEvent(self, event):
        self.hover = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.jelly.drop()
            self.press = (event.globalPosition().toPoint(), self.frameGeometry().center(), self.mode)
            self.dragging = False

    def mouseMoveEvent(self, event):
        if self.press:
            delta = event.globalPosition().toPoint()-self.press[0]
            if self.dragging or delta.manhattanLength() > 5:
                self.dragging = self.pinned = True
                if self.soft and self.lively:
                    self.jelly.grab(QPointF(self.frameGeometry().center())+QPointF(.5, .5), QPointF(self.press[1]+delta))
                    self.still = 0
                    if self.life.isActive() and self.life.interval() > 20:
                        self.breathe()
                else:
                    self.fit(self.press[1]+delta)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(event.globalPosition().toPoint())
        elif self.press and event.button() == Qt.MouseButton.LeftButton:
            click = not self.dragging and self.mode == self.press[2]
            self.jelly.release()
            self.press = None
            if click:
                if self.can_peek and event.position().x() >= self.width()-self.MARGIN-32:
                    self.peek_requested.emit()
                else:
                    self.clicked.emit()

    def closeEvent(self, event):
        self.quit_requested.emit()
        event.accept()


def desktop_mapper(x, y):
    """Map the native stroke to Qt coordinates using the target monitor's DPI."""
    for screen in QApplication.screens():
        rect = screen.geometry()
        ratio = screen.devicePixelRatio()
        if (0 <= x-rect.x() < rect.width()*ratio and 0 <= y-rect.y() < rect.height()*ratio):
            break
    else:
        screen = QApplication.primaryScreen()
        rect, ratio = screen.geometry(), screen.devicePixelRatio()
    origin = QPointF(rect.topLeft())
    return lambda xy: origin + (QPointF(*xy)-origin)/ratio


def ribbon(points, widths):
    """One tapered outline for a whole stroke, so translucent joints never show up as beads."""
    sides = ([], [])
    for i, (pt, width) in enumerate(zip(points, widths)):
        along = points[min(len(points)-1, i+1)]-points[max(0, i-1)]
        out = QPointF(-along.y(), along.x())*(width/2/(hypot(along.x(), along.y()) or 1.))
        sides[0].append(pt+out)
        sides[1].append(pt-out)
    out = sides[0][-1]-points[-1]
    turn = atan2(out.y(), out.x())
    cap = [points[-1]+QPointF(cos(turn-pi*k/8), sin(turn-pi*k/8))*(widths[-1]/2) for k in range(1, 8)]
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    path.addPolygon(QPolygonF([*sides[0], *cap, *reversed(sides[1])]))
    path.closeSubpath()
    return path


@dataclass
class Mark:
    path: QPainterPath
    target: QPointF
    badge: QPointF
    tip: QPointF
    confirmed: bool
    area: bool
    born: float
    source: int | None = None
    initial: float = 1.

    def intensity(self, now):
        age = now-self.born
        if age < .15:
            # Extend a repeated mark from its current brightness without flashing.
            return self.initial+(1-self.initial)*max(0., age/.15)
        fading = max(0., min(1., (.85-age)/.5))
        return fading*fading*(3-2*fading)

    def opacity(self, now):
        return self.intensity(now) * (1. if self.confirmed else .55)

    def same_place(self, other):
        if self.area != other.area:
            return False
        delta = self.target-other.target
        if not self.area:
            return hypot(delta.x(), delta.y()) <= 6
        a, b = self.path.boundingRect(), other.path.boundingRect()
        return (abs(delta.x()) <= .35*min(a.width(), b.width()) and
                abs(delta.y()) <= .35*min(a.height(), b.height()))


class PointerFX(QWidget):
    """Paint short-lived motion samples in logical desktop coordinates."""

    FREE_LIFE = .17
    ALT_LIFE = .30
    PIN = 11

    def __init__(self):
        super().__init__(None, FLOAT | Qt.WindowType.WindowTransparentForInput)
        self.theme = NIGHT
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("PointCue · 指向")
        self.points = deque(maxlen=85)
        self.rings = deque(maxlen=8)
        self.marks = deque(maxlen=5)
        self.aim = None
        self.last_turn = None
        self.dirty = QRect()
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        exclude_overlay(self)

    def pulse(self, point, accent=False):
        self.rings.append((perf_counter(), QPointF(point), accent))
        self.wake()

    def begin_arrow(self, action):
        convert = desktop_mapper(*action.target)
        outline, (base, tip) = action.drawing()
        self.points.clear()
        self.last_turn = None
        self.rings.clear()
        self.aim = (stroke_path([convert(p) for p in outline]), convert(base), convert(tip))
        self.wake()

    def aim_at(self, pos):
        if self.aim:
            outline, base, _ = self.aim
            self.aim = outline, base, QPointF(pos)

    def feedback(self, shot):
        """Only acknowledge a real captured frame."""
        if shot is None or shot.image is None or shot.image.isNull():
            return
        action = shot.action
        if not shot.deliberate:
            return
        convert = desktop_mapper(shot.x, shot.y)
        target = convert((shot.x, shot.y))
        area = bool(action and action.kind in ("circle", "loop"))
        screen = QApplication.screenAt(target.toPoint()) or QApplication.primaryScreen()
        bounds = screen.geometry()
        path = QPainterPath()
        if shot.whole_window:
            corner = convert((shot.left, shot.top))
            end = convert((shot.left+shot.image.width(), shot.top+shot.image.height()))
            rect = QRectF(corner, end).adjusted(8, 8, -8, -8)
            arm = min(32., rect.width()/4, rect.height()/4)
            for x, dx in ((rect.left(), arm), (rect.right(), -arm)):
                for y, dy in ((rect.top(), arm), (rect.bottom(), -arm)):
                    path.moveTo(x+dx, y)
                    path.lineTo(x, y)
                    path.lineTo(x, y+dy)
            tip = rect.topRight()+QPointF(-7, 7)
            badge = tip+QPointF(-1, 1)*(REACH*self.PIN*2**-.5)
        else:
            coords, arrow = action.drawing() if action else ((), ())
            if arrow:
                path = stroke_path([convert(p) for p in coords])
                tip = convert(arrow[0])
                path.addPath(arrow_path(tip, target, 10))
                badge = arrow_badge(tip, target, self.PIN, bounds)
            elif coords:
                path = stroke_path([convert(p) for p in coords])
                tip = convert(coords[-1])
                badge = pin_spot(tip, path.boundingRect().center(), self.PIN, bounds)
            else:
                path.addEllipse(target, 10, 10)
                tip = target+UP_RIGHT*10
                badge = pin_spot(tip, target, self.PIN, bounds)
        now = perf_counter()
        mark = Mark(path, target, badge, tip, shot.explicit or shot.whole_window, area, now,
                    id(action) if action else None)
        if action and action.context is not None:
            for old in tuple(self.marks):
                if old.source == id(action.context):
                    self.marks.remove(old)
        for old in self.marks:
            if old.same_place(mark):
                if old.confirmed and not mark.confirmed:
                    return
                if old.confirmed == mark.confirmed and area:
                    old.initial = old.intensity(now)
                    old.born = now
                    old.source = mark.source
                    return
                self.marks.remove(old)
                break
        self.marks.append(mark)
        self.wake()

    @property
    def stroke(self):
        # Pending straight motion stays invisible, including during a ripple.
        if self.points and (self.points[-1][2] or self.last_turn is not None):
            return self.points
        return ()

    def trim(self, now):
        # Slow circles need more history to establish a bend than we paint.
        if not self.stroke:
            lifetime = .28
        else:
            lifetime = self.ALT_LIFE if self.points[-1][2] else self.FREE_LIFE
        while self.points and now-self.points[0][0] >= lifetime:
            self.points.popleft()
        if not self.points:
            self.last_turn = None

    def turning(self):
        # Use the live cursor history. The recorder cuts its own path after
        # each complete loop, even while the hand is still moving.
        if len(self.points) < 4:
            return False
        start, a, _ = self.points[0]
        end, c, _ = self.points[-1]
        if end-start < .06:
            return False
        mid = (start+end)/2
        b = min(self.points, key=lambda p: abs(p[0]-mid))[1]
        u, v = b-a, c-b
        cross = abs(u.x()*v.y()-u.y()*v.x())
        dot = abs(u.x()*v.x()+u.y()*v.y())
        # Require a clear bend to start, then tolerate flatter arcs.
        return cross > max(32, dot*(.50 if self.last_turn is None else .15))

    def straight_exit(self):
        # A fast tangent can travel far before the earlier bend ages out.
        # Test the last stretch only, allowing for cursor pixel rounding.
        tip = self.points[-1][1]
        for i in range(len(self.points)-3, -1, -1):
            line = self.points[i][1] - tip
            length = hypot(line.x(), line.y())
            if length >= 112:
                for j in range(i+1, len(self.points)-1):
                    v = self.points[j][1] - tip
                    if abs(line.x()*v.y()-line.y()*v.x()) > 1.25*length:
                        return False
                return True
        return False

    def follow(self, point, strong=False, now=None):
        now = perf_counter() if now is None else now
        pt = QPointF(point)
        if self.points:
            stamp, last, previous = self.points[-1]
            distance = hypot(pt.x()-last.x(), pt.y()-last.y())
            if strong == previous and distance < 1.5:
                return
            # A delayed frame spans more pixels at the same speed. Keep an
            # absolute cap so a teleport can never draw across the screen.
            limit = min(155, max(90 if strong else 58, 3800*(now-stamp)))
            if previous != strong or now-stamp > .09 or distance > limit:
                self.end_stroke()
        self.points.append((now, pt, strong))
        if not strong:
            self.trim(now)
            if self.last_turn is not None and self.straight_exit():
                self.end_stroke()
                return
            if self.turning():
                self.last_turn = now
            elif self.last_turn is None:
                return
            elif now-self.last_turn > .10:
                self.end_stroke()
                return
        if len(self.points) >= 2:
            self.wake()

    def wake(self):
        if not self.timer.isActive():
            self.timer.start()
            self.advance()

    def clear(self):
        self.rings.clear()
        self.marks.clear()
        self.end_stroke()

    def hide_layer(self):
        self.timer.stop()
        self.hide()
        self.dirty = QRect()

    def end_stroke(self):
        """Cut the path immediately, independently of a click ripple."""
        self.aim = None
        self.points.clear()
        self.last_turn = None
        if not self.rings and not self.marks:
            self.hide_layer()
        elif self.isVisible():
            self.advance()

    def advance(self):
        now = perf_counter()
        self.trim(now)
        while self.rings and now-self.rings[0][0] >= .44:
            self.rings.popleft()
        for mark in tuple(self.marks):
            if not mark.opacity(now):
                self.marks.remove(mark)
        if not self.rings and not self.marks and not self.aim and len(self.stroke) < 2:
            self.hide_layer()
            return
        entries = [*self.stroke, *self.rings]
        entries.extend((m.born, m.target, False) for m in self.marks)
        if self.aim:
            entries.append((now, self.aim[2], True))
        newest = max(entries, key=lambda p: p[0])[1]
        screen = QApplication.screenAt(newest.toPoint()) or QApplication.primaryScreen()
        pts = [pos for _, pos, _ in entries if screen.geometry().contains(pos.toPoint())]
        if not pts:
            self.clear()
            return
        for mark in self.marks:
            box = mark.path.boundingRect()
            pts.extend((box.topLeft(), box.bottomRight(), mark.badge))
        if self.aim:
            outline, base, tip = self.aim
            pts.extend((base, tip))
            if not outline.isEmpty():
                pts.extend((outline.boundingRect().topLeft(), outline.boundingRect().bottomRight()))
        left, top = min(p.x() for p in pts), min(p.y() for p in pts)
        right, bottom = max(p.x() for p in pts), max(p.y() for p in pts)
        needed = QRectF(left-39, top-39, right-left+78, bottom-top+78).toAlignedRect()
        # A moving layered window can carry the previous frame across the
        # desktop before repaint. Keep the origin fixed for the whole stroke.
        # Windows lowers the taskbar for a monitor-sized overlay, exposing
        # windows behind it on every pulse. Leave a narrow gap at the top
        # even at fractional DPI. Only the effect is clipped, never the input.
        bounds = screen.geometry().adjusted(0, 2, 0, 0)
        if self.geometry() != bounds:
            self.hide()
            self.dirty = QRect()
            self.setGeometry(bounds)
        if not self.isVisible():
            self.show()
        local = needed.intersected(bounds).translated(-bounds.topLeft())
        self.update(local.united(self.dirty))
        self.dirty = local

    def paintEvent(self, event):
        now = perf_counter()
        with QPainter(self) as p:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            p.fillRect(event.rect(), Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(-self.geometry().topLeft())
            for mark in self.marks:
                p.setOpacity(mark.opacity(now))
                self.draw_mark(p, mark, now)
            p.setOpacity(1.)
            if self.aim:
                outline, base, tip = self.aim
                live = QPainterPath(outline)
                live.addPath(arrow_path(base, tip, 11))
                p.strokePath(live, pen(fade(INK, .5), 4.6))
                p.strokePath(live, pen(self.theme.trail, 2.6))
            for run in self.trails(now):
                self.draw_trail(p, *run)
            for born, center, accent in self.rings:
                u = max(0., min(1., (now-born)/.44))
                radius = 4+19*(1-(1-u)**3)
                color = self.theme.trail if accent else VERMILION
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(pen(fade("#FFFFFF", .55*(1-u)**1.5), 4.6*(1-u)+.8))
                p.drawEllipse(center, radius, radius)
                p.setPen(pen(fade(color, (1-u)**1.1), 3.*(1-u)+.5))
                p.drawEllipse(center, radius, radius)
                disk(p, center.x(), center.y(), 4.2*(1-u)**2, fade(color, 1-u))

    def draw_mark(self, p, mark, now):
        if not mark.confirmed:
            p.strokePath(mark.path, pen(fade(INK, .5), 4.4))
            p.strokePath(mark.path, pen(self.theme.trail, 2.2))
            return
        # Same strokes as the exported picture, with a face until it gets a letter.
        p.strokePath(mark.path, pen("#FFFFFF", 6.2))
        p.strokePath(mark.path, pen(VERMILION, 3.6))
        t = min(1., (now-mark.born)/.3)
        scale = .35+.65*settle(t)
        center = mark.tip+(mark.badge-mark.tip)*scale
        r = self.PIN*scale
        body = pin(center, r, mark.tip-mark.badge)
        p.strokePath(body, pen("#FFFFFF", 2.6))
        p.fillPath(body, QColor(VERMILION))
        eyes(p, center.x(), center.y(), r*.82, "#FFFFFF", "happy" if t > .5 else "open", 1. if t > .5 else 1-1.6*t)

    def trails(self, now):
        """Cut the live samples wherever the pointer jumped or changed tools."""
        runs, previous = [], None
        for born, pt, strong in self.stroke:
            strength = max(0., 1-(now-born)/(self.ALT_LIFE if strong else self.FREE_LIFE))
            if strength > 0:
                if previous:
                    stamp, last, was = previous
                    gap = pt-last
                    if born-stamp >= .095 or hypot(gap.x(), gap.y()) >= 175 or strong != was:
                        previous = None
                if not previous:
                    runs.append(([], [], strong))
                runs[-1][0].append(pt)
                runs[-1][1].append(strength)
                previous = born, pt, strong
        return [run for run in runs if len(run[0]) > 1]

    def draw_trail(self, p, points, strengths, strong):
        points, strengths = spline(smooth(points, keep=True), strengths)
        # Thin out toward the tail instead of fading in steps.
        body = [(6. if strong else 4.2)*s**.75+.3 for s in strengths]
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(ribbon(points, [w*2.9 for w in body]), fade(self.theme.trail, .20 if strong else .13))
        p.fillPath(ribbon(points, [w+2. for w in body]), fade(INK, .42))
        p.fillPath(ribbon(points, body), fade(self.theme.trail, 1. if strong else .92))
