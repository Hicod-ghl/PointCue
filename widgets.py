"""PointCue review controls. The transcript stays plain text throughout editing."""
from itertools import groupby

from PySide6.QtCore import QEasingCurve, QPointF, QRegularExpression, QRect, QRectF, QSize, Qt, Signal, QVariantAnimation
from PySide6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap, QSyntaxHighlighter,
                           QTextCharFormat, QTextCursor, QTextFormat, QTextOption)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QTextEdit, QToolTip, QVBoxLayout, QWidget)
import numpy as np

from appearance import NIGHT, dress_window, look, stylesheet
from face import INK, MINT, mascot, pin
from floating import motion_enabled
from timeline import MARKER
from visuals import CENTER, box, font, letter, marked, sequence_frame, sequence_image, write

STYLE = stylesheet(NIGHT)
MIDDLE = Qt.AlignmentFlag.AlignVCenter


# Small SVG glyphs keep the controls crisp across Windows display scales.
GLYPHS = {
    "record": '<circle cx="12" cy="12" r="6" fill="currentColor" stroke="none"/>',
    "palette": '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor"/>',
    "play": '<path d="M8.5 5.6v12.8l10-6.4z" fill="currentColor"/>',
    "pause": '<path d="M8.6 6.5v11M15.4 6.5v11" stroke-width="3.6"/>',
    "add": '<path d="M5.5 12h13M12 5.5v13"/>',
    "undo": '<path d="M5 9.5h9a5 5 0 0 1 0 10h-3M8.5 5.5l-4 4 4 4"/>',
    "settings": '<path d="M4 8h5m6 0h5M4 16h9m6 0h1"/><circle cx="12" cy="8" r="2.6"/><circle cx="16" cy="16" r="2.6"/>',
    "lock": '<rect x="5.5" y="10.5" width="13" height="9.5" rx="3"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
    "film": '<rect x="3.5" y="8" width="12" height="11" rx="2.5"/><path d="M8 4.5h9A3.5 3.5 0 0 1 20.5 8v7"/>',
    "trash": '<path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.5h9.4L17.500 7"/>',
    "left": '<path d="m14 6.500-5.500 5.500 5.500 5.500"/>',
    "right": '<path d="m10 6.500 5.500 5.500-5.500 5.500"/>',
    "close": '<path d="m7 7 10 10M7 17 17 7"/>',
    "expand": '<path d="M14 4.500h5.500V10M19 5l-5.500 5.500M10 19.500H4.500V14M5 19l5.500-5.500"/>',
}


def glyph(name, color="#61706A", size=18, weight=1.7):
    content = GLYPHS[name].replace("currentColor", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="{weight}" stroke-linecap="round" stroke-linejoin="round">{content}</svg>')
    pic = QPixmap(size*3, size*3)
    pic.fill(Qt.GlobalColor.transparent)
    with QPainter(pic) as painter:
        QSvgRenderer(svg.encode()).render(painter)
    pic.setDevicePixelRatio(3)
    return QIcon(pic)


def icon_for(item, name, role="muted"):
    item.setProperty("glyph", name)
    item.setProperty("ink", role)
    item.setIcon(glyph(name, getattr(look(item), role, role), 18))
    item.setIconSize(QSize(18, 18))


def tool(name, hint, callback, color="muted"):
    item = button("", callback, "tool")
    item.setToolTip(hint)
    item.setAccessibleName(hint)
    icon_for(item, name, color)
    item.setFixedSize(32, 32)
    return item


class Pin(QWidget):
    """The letter of one target, drawn exactly as it is on the screenshot."""
    def __init__(self, key, size=26):
        super().__init__()
        self.key = key
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = self.width()/2.01
            letter(p, self.key, QPointF(self.width()-r, self.height()-r), r)


class Logo(QWidget):
    """Drawn at the exact pixels of its screen, because a scaled bitmap leaves a ragged edge."""

    def __init__(self, size):
        super().__init__()
        self.setFixedSize(size, size)
        self.colors = MINT, INK

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(1/ratio, 1/ratio)
            mascot(p, self.width()*ratio, *self.colors)


class Tokens(QSyntaxHighlighter):
    """Set linked markers small and clear, so a pin takes the room of one word."""
    def __init__(self, edit):
        super().__init__(edit.document())
        self.edit = edit
        self.pattern = QRegularExpression(MARKER.pattern)

    def highlightBlock(self, text):
        found = self.pattern.globalMatch(text)
        while found.hasNext():
            token = found.next()
            if token.captured()[1:-1] in self.edit.keys:
                style = QTextCharFormat()
                style.setProperty(QTextFormat.Property.FontPixelSize, max(1, round(self.edit.size_px*.52)))
                style.setForeground(QColor(0, 0, 0, 0))
                # Highlighter offsets count UTF-16 units, exactly like the expression.
                self.setFormat(token.capturedStart(), token.capturedLength(), style)


class Transcript(QPlainTextEdit):
    """Show linked tokens as pins without putting formatting in the delivered text."""
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.keys = set()
        self.selected = ""
        self.size_px = 21
        self.pattern = QRegularExpression(MARKER.pattern)
        self.tokens = Tokens(self)
        self.shown = None
        self.textChanged.connect(self.refresh)
        self.setTabChangesFocus(True)
        self.setAccessibleName("口述指令")
        self.setPlaceholderText("在这里编辑口述内容…")

    def set_size(self, px):
        if px != self.size_px or not self.styleSheet():
            self.size_px = px
            self.setStyleSheet(f"font-size: {px}px;")
            self.refresh()

    def lines(self):
        """Visual height of the wrapped text in pixels."""
        self.document().setTextWidth(self.viewport().width())
        total, block = 0., self.document().begin()
        while block.isValid():
            total += self.blockBoundingRect(block).height()
            block = block.next()
        return total

    def refresh(self):
        look_now = (frozenset(self.keys), self.size_px)
        if look_now != self.shown:
            self.shown = look_now
            self.tokens.rehighlight()
        cursor = self.document().find(self.pattern)
        selections = []
        while not cursor.isNull():
            if cursor.selectedText()[1:-1] in self.keys:
                token = QTextEdit.ExtraSelection()
                token.cursor = cursor
                selections.append(token)
            cursor = self.document().find(self.pattern, cursor)
        self.setExtraSelections(selections)

    def paintEvent(self, event):
        super().paintEvent(event)
        theme = look(self)
        with QPainter(self.viewport()) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for token in self.extraSelections():
                cursor = token.cursor
                key = cursor.selectedText()[1:-1]
                start = QTextCursor(cursor)
                start.setPosition(cursor.selectionStart())
                a, b = self.cursorRect(start), self.cursorRect(cursor)
                if a.y() != b.y() or b.x() <= a.x():
                    continue
                r = self.size_px*.46
                center = QPointF((a.x()+b.x())/2, a.y()+self.fontMetrics().height()/2+r*.12)
                letter(p, key, center, r, casing=1.7 if key == self.selected else 0., edge=theme.ink)

    def keyPressEvent(self, event):
        # A pin is one thing to the eye, so one keystroke removes it.
        cursor = self.textCursor()
        if (event.key() == Qt.Key.Key_Backspace and not cursor.hasSelection() and not self.isReadOnly() and
                not event.modifiers()):
            for token in self.extraSelections():
                if token.cursor.selectionEnd() == cursor.position():
                    QTextCursor(token.cursor).removeSelectedText()
                    return
        super().keyPressEvent(event)

    def token_at(self, point):
        for token in self.extraSelections():
            c = token.cursor
            start = QTextCursor(c)
            start.setPosition(c.selectionStart())
            a, b = self.cursorRect(start), self.cursorRect(c)
            if a.y() == b.y() and QRect(a.x()-2, a.y(), b.x()-a.x()+4, self.fontMetrics().height()).contains(point):
                return c.selectedText()[1:-1]

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        link = self.token_at(event.position().toPoint())
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if link else Qt.CursorShape.IBeamCursor)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            key = self.token_at(event.position().toPoint())
            if key:
                self.picked.emit(key)


def label(text, name="small"):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(name)
    return item


def button(text, callback, name=""):
    item = QPushButton(text)
    item.setObjectName(name)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    item.clicked.connect(callback)
    return item


def row(layout, gap=10):
    h = QHBoxLayout()
    h.setSpacing(gap)
    layout.addLayout(h)
    return h


def stamp(ms):
    return f"{ms//60000}:{ms//1000%60:02d}.{ms//100%10}"


class Wave(QWidget):
    seek = Signal(int, bool)
    SIDE = 12

    def __init__(self):
        super().__init__()
        self.setFixedHeight(76)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.duration = 1
        self.values = []
        self.refs = []
        self.words = []
        self.actions = []
        self.runs = []
        self.owners = {}
        self.selected = ""
        self.pos = 0

    def load(self, rec, refs):
        self.duration, self.refs, self.pos = max(1, rec.duration), refs, 0
        self.actions = rec.actions
        self.words = rec.words
        self.remap(rec, refs)
        a = np.frombuffer(rec.audio, dtype="<i2").astype(np.float32)
        if len(a):
            size = max(1, len(a)//900)
            v = np.abs(a[:len(a)//size*size]).reshape(-1, size).max(1)
            self.values = (v / max(v.max(), 1)) ** .65
        else:
            self.values = []
        self.update()

    def remap(self, rec, refs):
        self.refs = refs
        self.owners = {id(rec.shots[i].action): r.key for r in refs for i in r.members
                       if rec.shots[i].action is not None}
        self.runs = []
        for key, actions in groupby(self.actions, key=lambda a: self.owners.get(id(a))):
            current = []
            for action in actions:
                if current and (not key or action.start-current[-1].end > 900):
                    self.runs.append((key, current))
                    current = []
                current.append(action)
            self.runs.append((key, current))
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.seek.emit(self.ms(event), False)

    def ms(self, event):
        ratio = (event.position().x() - self.SIDE) / max(1, self.width()-2*self.SIDE)
        return max(0, min(self.duration, round(self.duration*ratio)))

    def mouseMoveEvent(self, event):
        ms = self.ms(event)
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.seek.emit(ms, False)
        else:
            action = next((a for a in self.actions if a.start-55 <= ms <= a.end+55), None)
            key = self.owners.get(id(action), "")
            word = next((w for w in self.words if w.start <= ms <= w.end), None)
            text = f"{key}  {action.title}   {stamp(action.start)} – {stamp(action.end)}" if action else stamp(ms)
            if word:
                text += "   " + word.text
            QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.seek.emit(self.ms(event), True)

    def paintEvent(self, event):
        """One picture of the recording. Sound turns vermilion wherever you were pointing."""
        theme = look(self)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w, h = max(1, self.width()-2*self.SIDE), self.height()
            p.translate(self.SIDE, 0)
            scale = w/self.duration
            head = min(w, self.pos*scale)
            top, floor = 25, h-13
            middle, room = (top+floor)/2, floor-top
            spans = [(run[0].start*scale, run[-1].end*scale, key) for key, run in self.runs]
            for x in range(0, w, 5):
                level = float(self.values[int(x*len(self.values)/w)]) if len(self.values) else 0.
                tall = max(2.6, room*level)
                key = next((k for a, b, k in spans if k and a-2 <= x <= b+2), None)
                ink = QColor(theme.mark if key else theme.ink if x <= head and self.pos else theme.wave)
                if key and key != self.selected:
                    ink.setAlphaF(.5)
                box(p, x, middle-tall/2, 2.6, tall, ink, 1.3)
            for a, b, key in spans:
                # Anything recorded but not sent stays visible as a quiet tick.
                ink = QColor(theme.mark if key else theme.subtle)
                ink.setAlphaF(1. if key == self.selected and key else .5)
                box(p, a, h-7, max(3., b-a), 3, ink, 1.5)
            last = {}
            for ref in sorted(self.refs, key=lambda r: r.key == self.selected):
                for at in ref.mention_times or [ref.time]:
                    x = min(w, at*scale)
                    if abs(x-last.get(ref.key, -99)) < 18:
                        continue
                    last[ref.key] = x
                    letter(p, ref.key, QPointF(x, 10.5), 8.4, QPointF(0, 1), 1.6 if ref.key == self.selected else 0., theme.ink)
            box(p, head-1, top-4, 2, h-top+2, theme.ink, 1)
            word = next((q for q in self.words if q.start <= self.pos < q.end), None)
            if word and self.pos:
                p.setFont(font(12, True))
                wide = p.fontMetrics().horizontalAdvance(word.text)+14
                x = max(0, min(w-wide, head+6))
                box(p, x, h-21, wide, 20, theme.ink, 6)
                write(p, word.text, round(x), h-22, wide, 20, 12, theme.panel, True)


class Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.image = None
        self.previous = None
        self.wipe = QVariantAnimation(self)
        self.wipe.setDuration(225)
        self.wipe.setStartValue(0.)
        self.wipe.setEndValue(1.)
        self.wipe.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.wipe.valueChanged.connect(self.wipe_progress)
        self.wipe.finished.connect(self.finish_wipe)
        self.setMinimumHeight(75)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("单击放大画面")

    def switch_from(self, old):
        self.finish_wipe()
        if old is not None and self.image is not None and old.cacheKey() != self.image.cacheKey() and motion_enabled():
            self.previous = old
            self.fraction = 0.
            self.wipe.start()

    def wipe_progress(self, amount):
        self.fraction = amount
        self.update()

    def finish_wipe(self):
        self.wipe.stop()
        self.previous = None
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            if self.image is None:
                write(p, "还没有画面，从下方选一张", 0, 0, self.width(), self.height(), 14, look(self).muted)
                return
            if self.previous is not None:
                p.setOpacity(1-self.fraction)
                self.paint_rounded(p, self.previous)
                p.setOpacity(self.fraction)
            self.paint_rounded(p, self.image)

    def paint_rounded(self, p, image):
        # The picture is the surface. No mat, no grid, and only mild enlargement.
        limit = QSize(round(image.width()*1.35), round(image.height()*1.35)).boundedTo(self.size())
        size = image.size().scaled(limit, Qt.AspectRatioMode.KeepAspectRatio)
        dest = QRectF((self.width()-size.width())/2, (self.height()-size.height())/2, size.width(), size.height())
        path = QPainterPath()
        path.addRoundedRect(dest, 12, 12)
        p.save()
        p.setClipPath(path)
        p.drawImage(dest, image)
        p.restore()

    def enlarge(self):
        if self.image is None:
            return
        dialog = QDialog(self)
        dialog.theme = look(self)
        dialog.setWindowTitle("指向预览")
        v = QVBoxLayout(dialog)
        v.setContentsMargins(20, 14, 20, 20)
        pic = QLabel()
        size = self.screen().availableGeometry().adjusted(0, 0, -72, -120).size()
        image = self.image
        if image.width() > size.width() or image.height() > size.height():
            image = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        pic.setPixmap(QPixmap.fromImage(image))
        pic.setCursor(Qt.CursorShape.PointingHandCursor)
        pic.mousePressEvent = lambda event: dialog.accept()
        v.addWidget(pic)
        dress_window(dialog, dialog.theme)
        dialog.exec()
        dialog.deleteLater()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.enlarge()


def paint_image(painter, image, rect):
    size = image.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
    dest = QRect(0, 0, size.width(), size.height())
    dest.moveCenter(rect.center())
    painter.drawImage(dest, image)


def thumbnail(shot):
    """The part being pointed at, close enough to recognise at the size of a stamp."""
    image = shot.motion.frames[shot.motion.anchor][1] if shot.motion else shot.image if shot.whole_window else marked(shot, "")
    if shot.whole_window or shot.motion:
        return image
    x, y = shot.local
    area = QRectF(x-130, y-80, 260, 160)
    if shot.action and shot.action.kind != "click":
        coords, arrow = shot.action.drawing()
        for u, v in [*coords, *arrow[1:]]:
            area = area.united(QRectF(u-shot.left-34, v-shot.top-34, 68, 68))
    area = area.toAlignedRect()
    area.moveLeft(max(0, min(area.left(), image.width()-area.width())))
    area.moveTop(max(0, min(area.top(), image.height()-area.height())))
    return image.copy(area.intersected(image.rect()))


def paint_tile(p, image, rect, radius=8):
    """Fill a rounded tile. Crop the longer side instead of leaving bars."""
    size = image.size().scaled(rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
    whole = QRectF(0, 0, size.width(), size.height())
    whole.moveCenter(rect.center())
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    p.save()
    p.setClipPath(path)
    p.drawImage(whole, image)
    p.restore()


class RefItem(QAbstractButton):
    """A stable navigation target, independent of the frame being replayed."""
    def __init__(self, ref, rec):
        super().__init__()
        self.ref, self.rec = ref, rec
        self.thumb = (None, None)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(76)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def picture(self):
        if self.ref.index is None:
            return None
        if self.thumb[0] != self.ref.index:
            size = QSize(100, 62)*self.devicePixelRatioF()
            self.thumb = self.ref.index, thumbnail(self.rec.shots[self.ref.index]).scaled(
                size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        return self.thumb[1]

    def paintEvent(self, event):
        ref, w, theme = self.ref, self.width(), look(self)
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            if self.isChecked() or self.underMouse():
                ink = QColor(theme.soft)
                ink.setAlphaF(1. if self.isChecked() else .55)
                box(p, 0, 0, w, 76, ink, 14)
            tile = QRectF(9, 9, 92, 58)
            image = self.picture()
            if image is not None:
                paint_tile(p, image, tile)
            else:
                box(p, *tile.getRect(), theme.line, 8)
            letter(p, ref.key, QPointF(17, 17), 10.5, casing=1.6)
            x, room = 114, max(1, w-124)
            title = ref.label or ref.token or "未命名位置"
            p.setFont(font(14, True))
            write(p, p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, room),
                  x, 15, room, 24, 14, theme.ink, True, MIDDLE)
            detail = ("待确认" if ref.uncertain else ref.action_label or "停留") + "   " + stamp(ref.time)
            p.setFont(font(12))
            write(p, p.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight, room),
                  x, 38, room, 22, 12, theme.alert if ref.uncertain else theme.muted, False, MIDDLE)


class Filmstrip(QScrollArea):
    """Share one lazily painted strip across all targets, even for long recordings."""
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(74)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.tiles = []

    def load(self, shots):
        canvas = QWidget()
        canvas.setObjectName("grid")
        h = QHBoxLayout(canvas)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.tiles = []
        for i, shot in enumerate(shots):
            tile = FrameTile(shot)
            tile.clicked.connect(lambda checked=False, n=i: self.picked.emit(n))
            h.addWidget(tile)
            self.tiles.append(tile)
        canvas.setFixedSize(max(1, len(shots)*98-8), 68)
        self.setWidget(canvas)

    def select(self, ref):
        for i, tile in enumerate(self.tiles):
            tile.member = i in ref.members
            tile.setChecked(i == ref.index)
            tile.update()
        if ref.index is not None:
            self.ensureWidgetVisible(self.tiles[ref.index], 10, 0)

    def wheelEvent(self, event):
        bar = self.horizontalScrollBar()
        if bar.maximum() and event.angleDelta().y():
            bar.setValue(bar.value() - event.angleDelta().y())
            event.accept()
        else:
            super().wheelEvent(event)


class FrameTile(QAbstractButton):
    def __init__(self, shot):
        super().__init__()
        self.shot = shot
        self.member = False
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(90, 68)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("切换到 " + stamp(shot.at) + "  " + shot.label[:50])
        self.setAccessibleName(self.toolTip())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            active, theme = self.isChecked(), look(self)
            tile = QRectF(3, 3, 84, 46)
            if self.shot.image is not None:
                paint_tile(p, self.shot.image, tile, 7)
            else:
                box(p, *tile.getRect(), theme.soft, 7)
            if active or self.underMouse():
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(theme.accent if active else theme.subtle), 2))
                p.drawRoundedRect(tile.adjusted(-2, -2, 2, 2), 9, 9)
            if self.member or self.shot.pin is not None:
                body = pin(QPointF(12, 12), 4.6, QPointF(-1, -1))
                p.strokePath(body, QPen(QColor("#FFFFFF"), 2.4))
                p.fillPath(body, QColor(theme.mark if self.member else theme.muted))
            write(p, stamp(self.shot.at), 0, 50, 90, 16, 11, theme.ink if active else theme.muted, active)


class Card(QFrame):
    def __init__(self, ref, rec, remove, confirm, refs, regroup, frames):
        super().__init__()
        self.setObjectName("card")
        self.ref, self.rec, self.confirm = ref, rec, confirm
        self.refs, self.regroup = refs, regroup
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        h = row(v, 4)
        h.addWidget(Pin(ref.key))
        h.addSpacing(3)
        self.name = QLineEdit(ref.label)
        self.name.setMinimumWidth(90)
        self.name.setPlaceholderText("给这个位置命名")
        self.name.setToolTip("编辑画面名称，复制文字时会附带名称")
        self.name.textChanged.connect(self.relabel)
        h.addWidget(self.name, 1)
        self.title = label("")
        h.addWidget(self.title)
        self.time_label = label(stamp(ref.time), "clock")
        h.addSpacing(4)
        h.addWidget(self.time_label)
        h.addSpacing(8)
        self.check = button("确认", self.approve, "approve")
        self.check.setToolTip("确认当前指向  Enter")
        self.check.setVisible(ref.uncertain)
        h.addWidget(self.check)
        self.group = button("合并", self.group_menu, "link")
        h.addWidget(self.group)
        h.addWidget(tool("film", "换一张画面  ← →", frames))
        self.remove = tool("trash", "移除指向", lambda: remove(ref))
        h.addWidget(self.remove)
        self.prev = Preview()
        h.addWidget(tool("expand", "放大画面", self.prev.enlarge))
        v.addWidget(self.prev, 1)
        self.refresh()

    def group_menu(self):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        if len(self.ref.members) > 1:
            menu.addAction(f"拆成 {len(self.ref.members)} 个单独的指向",
                           lambda: self.regroup(self.ref, None))
            menu.addSeparator()
        for other in self.refs:
            if other is self.ref or other.index is None:
                continue
            detail = other.label or other.action_label or other.token
            item = menu.addAction(f"合并到【{other.key}】  {stamp(other.time)}   {detail[:22]}")
            item.triggered.connect(lambda checked=False, target=other: self.regroup(self.ref, target))
        dress_window(menu, look(self), popup=True)
        menu.popup(self.group.mapToGlobal(self.group.rect().bottomLeft()))

    def relabel(self, text):
        self.ref.label = text
        self.renamed.emit()

    renamed = Signal()

    def approve(self):
        if self.ref.index is not None or self.ref.label:
            self.ref.uncertain = False
            self.check.hide()
            self.confirm()

    def select(self, idx):
        self.ref.index = idx-1 if idx else None
        if self.ref.index not in self.ref.members:
            self.ref.members = [self.ref.index] if idx else []
        self.ref.uncertain = not idx
        self.check.setVisible(not idx)
        text = self.rec.shots[idx-1].label if idx else ""
        self.name.setText(text or (self.ref.label if len(self.ref.members) > 1 else ""))
        self.refresh()
        self.confirm()

    def refresh(self):
        i = self.ref.index
        self.ref.describe(self.rec.shots)
        n = len(self.ref.members)
        self.group.setText("合并 / 拆分" if n > 1 else "合并")
        self.group.setVisible(i is not None and (n > 1 or len(self.refs) > 1))
        self.time_label.setVisible(n < 2)
        if n > 1:
            times = [stamp(self.rec.shots[j].at) for j in self.ref.members]
            self.title.setToolTip("原始动作时间  " + "、".join(times))
        shot = self.rec.shots[i] if i is not None else None
        detail = f"连拍 {len(shot.motion.frames)} 帧" if shot and shot.motion else self.ref.action_label
        self.title.setText(detail or self.ref.token or "标记")
        self.last_frame = (i, None)
        self.prev.image = self.overview(shot) if shot else None
        self.prev.update()

    def overview(self, shot):
        return (sequence_image if shot.motion else marked)(shot, self.ref.key)

    def show_time(self, ms=None):
        if self.ref.index is None:
            return
        index = self.ref.index
        if ms is not None and len(self.ref.members) > 1:
            # Replay each member over its own crop, even when the user changed
            # the representative frame or the crops have different origins.
            index = next((i for i in reversed(self.ref.members) if self.rec.shots[i].start <= ms),
                         self.ref.members[0])
        shot = self.rec.shots[index]
        end = shot.motion.frames[-1][0] if shot.motion else shot.end
        self.highlight(ms is not None and shot.start <= ms <= max(shot.start+240, shot.end, end))
        if shot.motion or shot.action or len(self.ref.members) > 1:
            if ms is None:
                frame = None
            elif shot.motion:
                frame = sum(t <= ms for t, _ in shot.motion.frames)-1
            else:
                frame = None if ms >= shot.end else max(shot.start-1, ms)
            if (index, frame) != self.last_frame:
                if frame is None:
                    self.prev.image = self.overview(shot)
                elif shot.motion:
                    self.prev.image = (sequence_frame(shot, self.ref.key, frame) if frame >= 0
                                       else shot.motion.frames[0][1])
                else:
                    self.prev.image = marked(shot, self.ref.key, frame)
                self.prev.update()
                self.last_frame = (index, frame)

    def highlight(self, active):
        if bool(self.property("active")) != active:
            self.setProperty("active", active)
            self.style().unpolish(self)
            self.style().polish(self)
