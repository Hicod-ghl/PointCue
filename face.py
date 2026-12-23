"""PointCue's one shape. A speech bubble that narrows to a pointer, with two voice bars for eyes.

The logo, the floating capsule and every letter on a screenshot are drawn from here.
"""
from math import acos, atan2, cos, degrees, exp, hypot, pi, sin
from random import uniform

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

INK, MINT, VERMILION = "#131715", "#74F0C2", "#EE4D2A"
APEX = 1.5      # where the two sides would meet, in radii from the centre
REACH = 1.425   # where the softened tip actually ends
UP_RIGHT = QPointF(2**-.5, -2**-.5)


def pin(center, r, toward):
    """A round body whose tip lies `REACH * r` from the centre, in the direction of `toward`."""
    angle, open_ = atan2(toward.y(), toward.x()), acos(1/APEX)

    def rim(a):
        return center + QPointF(cos(a), sin(a))*r

    apex = center + QPointF(cos(angle), sin(angle))*APEX*r
    u, v = rim(angle-open_), rim(angle+open_)
    soft = .2/(APEX**2-1)**.5
    path = QPainterPath(v)
    path.lineTo(apex+(v-apex)*soft)
    path.quadTo(apex, apex+(u-apex)*soft)
    path.lineTo(u)
    path.arcTo(QRectF(center.x()-r, center.y()-r, 2*r, 2*r), -degrees(angle-open_), 360-2*degrees(open_))
    path.closeSubpath()
    return path


def pin_spot(anchor, inside, r, bounds):
    """Centre of a pin that touches `anchor` and leaves whatever is `inside` the stroke visible."""
    away = anchor-inside
    base = atan2(away.y(), away.x()) if hypot(away.x(), away.y()) > .5 else -pi/4
    room = QRectF(bounds).adjusted(r+2, r+2, -r-2, -r-2)
    for turn in (0, .5, -.5, 1., -1., 1.6, -1.6, 2.3, -2.3, pi):
        spot = anchor + QPointF(cos(base+turn), sin(base+turn))*REACH*r
        if room.contains(spot):
            return spot
    return QPointF(max(room.left(), min(room.right(), anchor.x())),
                   max(room.top(), min(room.bottom(), anchor.y())))


def bubble(rect, radii):
    """The same shape stretched into a capsule. Radii run clockwise from the top left."""
    x, y, w, h = rect.getRect()
    tl, tr, br, bl = radii
    path = QPainterPath(QPointF(x+tl, y))
    for left, top, r, start in ((x+w-2*tr, y, tr, 90), (x+w-2*br, y+h-2*br, br, 0),
                                (x, y+h-2*bl, bl, 270), (x, y, tl, 180)):
        path.arcTo(QRectF(left, top, 2*r, 2*r), start, -90)
    path.closeSubpath()
    return path


def eyes(p, x, y, unit, color, mood="open", lid=1.):
    """`unit` is the height of an open eye. Closed moods are single strokes of the same weight."""
    ink = QColor(color)
    if mood == "open":
        wide, tall = unit*.44*(1.3-.3*lid), max(unit*.27, unit*lid)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        for side in (-1, 1):
            r = min(wide, tall)/2
            p.drawRoundedRect(QRectF(x+side*unit*.46-wide/2, y-tall/2, wide, tall), r, r)
        return
    half, rise = {"happy": (.33, .40), "doze": (.29, -.24), "flat": (.24, 0.)}[mood]
    half, rise = half*unit, rise*unit*max(.25, lid)
    for side in (-1, 1):
        cx, foot = x+side*unit*.56, y+rise*.5
        curve = QPainterPath(QPointF(cx-half, foot))
        curve.cubicTo(cx-half*.62, foot-rise*1.32, cx+half*.62, foot-rise*1.32, cx+half, foot)
        p.strokePath(curve, QPen(ink, unit*.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))


class Face:
    """Where it looks, which way it leans and whether it is awake. Still when nothing happens."""
    BLINK = .17
    DOZE = 25.

    def __init__(self):
        self.mood, self.waiting = "open", None
        self.x = self.y = 0.
        self.corners = [1., 0., 0., 0.]
        self.closing = None
        self.next_blink = 0.
        self.clock = None
        self.cursor, self.moved = None, 0.

    def become(self, mood, now):
        """Change the expression behind a blink, never in plain sight."""
        if mood != (self.waiting or self.mood):
            self.waiting = mood
            self.closing = now

    def lid(self, now):
        if self.closing is None:
            return 1.
        t = (now-self.closing)/self.BLINK
        return max(.08, 1-t/.38) if t < .38 else min(1., .08+(t-.38)/.62)

    @property
    def dozing(self):
        return self.mood == "doze" and self.closing is None

    def look(self, now, away, cursor=None, reading=None):
        """Advance one step toward the pointer. Returns whether a repaint is worthwhile."""
        dt = min(.1, now-self.clock) if self.clock is not None else .1
        self.clock = now
        if cursor != self.cursor or not self.moved:
            self.cursor, self.moved = cursor, now
        far = hypot(away.x(), away.y())
        if reading is not None:
            # Three short stops along a line, then back to its start.
            t = reading % 1.
            step = min(2, int(t/.27)) if t < .81 else 2-3*(t-.81)/.19
            tx, ty, weights = max(-1., step-1), .55, (1., 0., 0., 0.)
        elif far < 1 or self.dozing:
            tx, ty, weights = 0., 0., (1., 0., 0., 0.)
        else:
            tx, ty = away.x()/(abs(away.x())+170), away.y()/(abs(away.y())+170)
            ux, uy = away.x()/far, away.y()/far
            weights = [max(0., min(1., (ux*a+uy*b)*2.2-.75)) for a, b in
                       ((-.707, -.707), (.707, -.707), (.707, .707), (-.707, .707))]
        ease = 1-exp(-dt*(30 if reading is not None else 13))
        self.aim = (tx, ty), weights
        change = abs(tx-self.x)+abs(ty-self.y)+sum(abs(a-b) for a, b in zip(weights, self.corners))
        self.x += (tx-self.x)*ease
        self.y += (ty-self.y)*ease
        self.corners = [a+(b-a)*(1-exp(-dt*9)) for a, b in zip(self.corners, weights)]
        blinking = self.closing is not None
        if blinking:
            t = (now-self.closing)/self.BLINK
            if t >= .38 and self.waiting:
                self.mood, self.waiting = self.waiting, None
            if t >= 1:
                self.closing = None
                self.next_blink = now+uniform(2.6, 6.8)
        elif self.mood == "open" and now >= self.next_blink:
            self.closing = now
            blinking = True
        return blinking or change > .02


def mascot(p, size, body, eye, mood="open"):
    """Fit the logo in a square. Eyes sit toward the tip, so it reads as looking and not as Pause."""
    r = size/2.01
    c = size-r
    p.setPen(Qt.PenStyle.NoPen)
    p.fillPath(pin(QPointF(c, c), r, QPointF(-1, -1)), QColor(body))
    if size > 40 or mood != "open":
        eyes(p, size*.465, size*.485, size*.27, eye, mood)
        return
    # Whole pixels keep both eyes equally sharp in the taskbar and the tray.
    w, h = max(2, round(size*.118)), round(size*.29)
    left, top = round(size*.455-1.5*w), round(size*.475-h/2)
    p.setBrush(QColor(eye))
    for x in (left, left+2*w):
        p.drawRoundedRect(QRectF(x, top, w, h), w/2, w/2)


def logo(body=MINT, eye=INK, mood="open"):
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            mascot(p, size, body, eye, mood)
        icon.addPixmap(image)
    return icon
