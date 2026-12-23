"""Render PointCue's own widgets with the synthetic demo. No screen, mic or clipboard access."""
from collections import deque
from math import cos, pi, sin
from pathlib import Path
import random
import subprocess
import sys
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import Qt, QPoint, QPointF, QRect, QRectF
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from appearance import THEMES, MODES
from face import mascot, INK, MINT
from main import Window
from timeline import classify
from visuals import board, tutorial_panel
from widgets import STYLE, paint_tile

OUT = ROOT / "previews"
FPS = 60
WAVE = [.02, .19, .61, .24, .14, .12, .26, .56, .87, .47, .18, .11, .43, .72, .38, .3]


def render(widget, scale=2.):
    image = QImage(widget.size()*scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image)
    return image


def rest(hud):
    """Skip to the end of a transition, with the eyes open and looking up to the left."""
    hud.morph.stop()
    hud.blend = 1.
    hud.resize_for_state()
    hud.face.mood, hud.face.waiting = hud.face.waiting or hud.face.mood, None
    hud.face.closing = None
    hud.face.x, hud.face.y, hud.face.corners = -.6, -.6, [1., 0., 0., 0.]


def gallery(ui):
    hud = ui.hud
    for theme in THEMES:
        ui.apply_theme(theme)
        QApplication.processEvents()
        render(ui).save(str(OUT/f"{theme}.png"))
        strips = []
        for state in ("idle", *MODES, "busy", "done", "ready", "error"):
            ui.set_form(state if state in MODES else "compact")
            text = {"done": "已填入", "ready": "点击填入", "error": "麦克风不可用"}.get(state, "")
            hud.state("live" if state in MODES else state, text)
            if state in MODES:
                hud.meter(3200, .43, ui.rec.shots)
                hud.history = deque(WAVE, maxlen=16)
            if state == "busy":
                hud.progress("识别中")
            hud.anim.stop()
            hud.life.stop()
            rest(hud)
            strips.append(render(hud, 3.))
        sheet = QImage(1500, 540, QImage.Format.Format_RGB32)
        sheet.fill(QColor("#DCE3DF" if theme == "night" else "#39433F"))
        with QPainter(sheet) as p:
            x, y = 24, 24
            for im in strips:
                im.setDevicePixelRatio(1)
                if x+im.width() > 1480:
                    x, y = 24, y+166
                p.drawImage(x, y+(160-im.height())//2, im)
                x += im.width()+14
        sheet.save(str(OUT/f"{theme}-capsule.png"))
        ui.quick_review(False)
        QApplication.processEvents()
        render(ui.peek).save(str(OUT/f"{theme}-peek.png"))
        ui.peek.hide()
    logo = QImage(512, 512, QImage.Format.Format_ARGB32_Premultiplied)
    logo.fill(Qt.GlobalColor.transparent)
    with QPainter(logo) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        mascot(p, 512, MINT, INK)
    logo.save(str(OUT/"logo.png"))
    ui.apply_theme("night")
    ui.set_form("compact")
    board(ui.edit.toPlainText(), ui.refs, ui.rec).save(str(ROOT/"sample.png"))
    ui.pick(0)
    ui.seek_to(900, True)
    ui.cards[0].prev.finish_wipe()
    render(ui, 1.5).save(str(ROOT/"timeline.png"))
    ui.finish_play()


class Stage:
    """A made-up desktop. The capsule and the ink are the real widgets, driven by a script."""
    SIZE, SCALE = (1280, 720), 1.5
    PANELS = QRectF(76, 96, 552, 293), QRectF(652, 96, 552, 293)
    BUTTON, SLOT = QPointF(76+487*.8625, 96+259*.8625), QPointF(652+501*.8625, 96+177*.8625)
    HOME = QPointF(640, 590)

    def __init__(self):
        self.back = QImage(1920, 1080, QImage.Format.Format_RGB32)
        self.back.fill(QColor("#E3E9E6"))
        with QPainter(self.back) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.scale(self.SCALE, self.SCALE)
            for tile, source in zip(self.PANELS, (True, False)):
                paint_tile(p, tutorial_panel(source), tile, 14)
        self.arrow = QPainterPath(QPointF(0, 0))
        for x, y in ((0, 17), (4, 13.3), (6.7, 19.4), (9.4, 18.2), (6.8, 12.4), (12, 12.2)):
            self.arrow.lineTo(x, y)
        self.arrow.closeSubpath()

    def pointer(self, t):
        """Wander, circle the button, travel, click the slot, then leave."""
        def ease(a, b, u):
            u = max(0., min(1., u))
            u = u*u*(3-2*u)
            return a+(b-a)*u
        ring = self.BUTTON+QPointF(cos(-1.9)*106, sin(-1.9)*44)
        if t < 1.15:
            return ease(QPointF(1130, 560), QPointF(210, 520), t/1.0) if t < .75 else \
                ease(ease(QPointF(1130, 560), QPointF(210, 520), .75), ring, (t-.75)/.4)
        if t < 2.15:
            a = -1.9+(t-1.15)/1.0*2*pi*1.02
            return self.BUTTON+QPointF(cos(a)*106, sin(a)*44+1.5*sin(a*3))
        if t < 3.2:
            return ease(self.pointer(2.149), self.SLOT, (t-2.35)/.75)
        return self.SLOT if t < 4.6 else ease(self.SLOT, QPointF(700, 470), (t-4.6)/1.6)

    def frame(self, hud, fx, badge, at):
        image = self.back.copy()
        image.setDevicePixelRatio(self.SCALE)
        with QPainter(image) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            if fx.isVisible():
                # Only the part the widget itself would repaint.
                part = fx.dirty.intersected(QRect(0, 0, *self.SIZE))
                layer = QImage(part.size()*self.SCALE, QImage.Format.Format_ARGB32_Premultiplied)
                layer.setDevicePixelRatio(self.SCALE)
                layer.fill(Qt.GlobalColor.transparent)
                fx.render(layer, QPoint(0, 0), QRegion(part))
                p.drawImage(part.topLeft()+fx.geometry().topLeft(), layer)
            p.save()
            p.translate(at)
            p.scale(1.25, 1.25)
            p.fillPath(self.arrow, QColor("#111614"))
            p.strokePath(self.arrow, QPen(QColor("#FFFFFF"), 1.3))
            p.restore()
            if badge is not None:
                p.drawImage(at+QPointF(17, 22), render(badge, 3.))
            zoom = 2.4
            size = hud.size()*zoom
            p.drawImage(QRectF(self.HOME.x()-size.width()/2, self.HOME.y()-size.height()/2,
                               size.width(), size.height()), render(hud, zoom*self.SCALE))
        return image


def recording_proof(ui, theme="night"):
    # Use the real audio envelope. The recording, ASR and insertion events
    # are staged to demonstrate the native overlay without accessing an editor.
    hud, fx, rec, stage = ui.hud, ui.ink, ui.rec, Stage()
    ui.apply_theme(theme)
    movie = "recording.mp4" if theme == "night" else f"recording-{theme}.mp4"
    pcm = np.frombuffer(rec.audio, dtype="<i2").astype(np.float32)
    start, end = round(.9*FPS), round(.9*FPS)+round(rec.duration*FPS/1000)
    encoder = subprocess.Popen([
        "ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pixel_format", "bgra",
        "-video_size", "1920x1080", "-framerate", str(FPS), "-i", "-",
        "-i", str(ROOT/"tests"/"demo.wav"), "-af", "adelay=900,apad", "-shortest",
        "-c:v", "libx264", "-preset", "veryfast", "-threads", "4", "-pix_fmt", "yuv420p", "-crf", "16",
        "-c:a", "aac", "-movflags", "+faststart", str(OUT/movie)], stdin=subprocess.PIPE)
    random.seed(4)
    try:
        with patch("floating.perf_counter") as now, patch("floating.motion_enabled", return_value=True), \
             patch("floating.QCursor.pos") as cursor:
            now.return_value = 10.
            cursor.return_value = QPoint(600, 600)
            hud.idle()
            rest(hud)
            changed, marks, stroke = 0, 0, []
            for i in range(end+190):
                now.return_value = 10+i/FPS
                t = i/FPS
                at = stage.pointer(t)
                cursor.return_value = hud.frameGeometry().center()+(at-stage.HOME).toPoint()
                before = hud.mode
                if i == start:
                    hud.state("live")
                if start <= i < end:
                    n = i-start
                    samples = pcm[n*rec.rate//FPS:(n+1)*rec.rate//FPS]
                    level = min(1., (float(np.mean(samples**2))**.5/5200)**.6) if len(samples) else 0.
                    hud.meter(int(1000*n/FPS), level, rec.shots[:marks])
                if i == end:
                    hud.state("busy")
                    hud.progress("识别中")
                if i == end+44:
                    hud.progress("填入中")
                if i == end+62:
                    hud.state("done", "已填入")
                if i == end+140:
                    hud.idle()
                changed = i if hud.mode != before else changed
                if hud.morph.state() == hud.morph.State.Running:
                    hud.morph.setCurrentTime(round(1000*(i-changed)/FPS))
                (hud.advance if hud.mode in ("live", "busy") else hud.breathe)()
                if 1.15 <= t < 2.15:
                    fx.follow(at.toPoint(), True)
                    stroke.append((round(t*1000), at))
                elif stroke:
                    # Confirm the stroke the way a captured frame would.
                    ratio = QApplication.primaryScreen().devicePixelRatio()
                    action = classify([(ms, round(q.x()*ratio), round(q.y()*ratio)) for ms, q in stroke], True)
                    shot = rec.shots[0]
                    kept = shot.action, shot.x, shot.y
                    shot.action, (shot.x, shot.y) = action, action.target
                    fx.end_stroke()
                    fx.feedback(shot)
                    shot.action, shot.x, shot.y = kept
                    stroke, marks, changed = [], 1, i
                if i == round(3.3*FPS):
                    fx.pulse(stage.SLOT.toPoint())
                fx.advance()
                badge = None
                if hud.mode == "live":
                    ui.badge.follow(QPoint(300, 300), hud, "circle" if stroke else "")
                    badge = ui.badge
                frame = stage.frame(hud, fx, badge, at)
                encoder.stdin.write(frame.constBits())
    finally:
        encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError("Unable to encode the motion proof")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    ui = Window(False)
    # No hotkeys are registered in this off-screen fixture.
    ui.f8 = True
    ui.hint()
    for widget in (ui, ui.hud, ui.ink, ui.peek, ui.badge):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    ui.resize(1080, 760)
    ui.show()
    QApplication.processEvents()
    if "video" not in sys.argv[1:]:
        gallery(ui)
    if "stills" not in sys.argv[1:]:
        for theme in [a for a in sys.argv[1:] if a in THEMES] or ["night", "slime"]:
            recording_proof(ui, theme)
    ui.close()
