"""Non-activating review of a recording. Nothing is delivered on open or dismiss."""
from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QVBoxLayout, QWidget

from appearance import NIGHT, dress_window, look, stylesheet
from floating import FLOAT, exclude_overlay, restore_topmost
from visuals import box, letter
from widgets import Transcript, button, label, paint_tile, row, stamp, thumbnail, tool


class QuickReview(QFrame):
    adjust = Signal(int, int)
    apply = Signal(bool)
    review = Signal()

    def __init__(self):
        super().__init__(None, FLOAT)
        self.theme = NIGHT
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("PointCue · 快速核对")
        self.setObjectName("panel")
        self.setFixedWidth(440)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 14, 16, 16)
        v.setSpacing(12)
        h = row(v)
        self.title = label("")
        h.addWidget(self.title)
        h.addStretch()
        self.close_button = tool("close", "收起", self.hide)
        h.addWidget(self.close_button)
        self.text = Transcript()
        self.text.setReadOnly(True)
        self.text.document().setDocumentMargin(0)
        v.addWidget(self.text)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v.addWidget(self.scroll)
        h = row(v)
        h.addWidget(button("完整核对", lambda: self.review.emit(), "link"))
        h.addStretch()
        self.send = button("", self.commit, "main")
        h.addWidget(self.send)
        self.rows = []
        self.image_only = False
        self.dismiss = QTimer(self, singleShot=True, interval=1500)
        self.dismiss.timeout.connect(self.hide)
        exclude_overlay(self)

    def enterEvent(self, event):
        self.dismiss.stop()

    def leaveEvent(self, event):
        if self.image_only:
            self.dismiss.start()

    def commit(self):
        self.apply.emit(self.image_only)

    def present(self, hud, cards, text, image_only):
        self.dismiss.stop()
        self.theme = hud.theme
        self.setStyleSheet(stylesheet(self.theme))
        dress_window(self, self.theme, popup=True)
        self.image_only = image_only
        self.title.setText("请先删除输入框里的旧图" if image_only else "填入前看一眼")
        self.text.keys = {card.ref.key for card in cards}
        self.text.setPlainText(text)
        self.text.set_size(17)
        self.text.refresh()
        self.text.setFixedWidth(self.width()-36)
        self.text.setFixedHeight(min(118, round(self.text.lines())+4))
        self.text.setVisible(bool(text))
        self.send.setText("只重贴拼图" if image_only else "确认填入")
        self.send.setVisible(not image_only or any(card.ref.index is not None for card in cards))
        self.rows = []
        canvas = QWidget()
        canvas.setObjectName("grid")
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(6)
        for i, card in enumerate(cards):
            h = row(layout, 4)
            image = Tile(card.ref.key)
            h.addWidget(image)
            h.addSpacing(8)
            name = label("", "title")
            name.setMinimumWidth(10)
            name.setWordWrap(True)
            when = label("")
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addStretch()
            words.addWidget(name)
            words.addWidget(when)
            words.addStretch()
            h.addLayout(words, 1)
            for step, ico, title in ((-1, "left", "上一张"), (1, "right", "下一张")):
                b = tool(ico, title, lambda checked=False, n=i, d=step: self.adjust.emit(n, d), self.theme.muted)
                b.setEnabled(len(card.rec.shots)>1)
                h.addWidget(b)
            self.rows.append((image, name, when))
            self.refresh(i, card)
        layout.addStretch()
        self.scroll.setWidget(canvas)
        self.scroll.setFixedHeight(min(4, len(cards))*82-6 if cards else 0)
        self.scroll.setVisible(bool(cards))
        for item in self.findChildren(QWidget):
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.adjustSize()
        anchor = hud.frameGeometry()
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        bounds = screen.availableGeometry()
        x = max(bounds.left(), min(bounds.right()-self.width(), anchor.center().x()-self.width()//2))
        y = anchor.top()-self.height()-6
        if y < bounds.top():
            y = min(bounds.bottom()-self.height(), anchor.bottom()+6)
        self.move(QPoint(x, max(bounds.top(), y)))
        self.show()
        if QApplication.platformName() == "windows" and not self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            restore_topmost(int(self.winId()), True)

    def refresh(self, index, card):
        image, name, when = self.rows[index]
        ref = card.ref
        shot = card.rec.shots[ref.index] if ref.index is not None else None
        image.image = thumbnail(shot).scaled(
            image.size()*image.devicePixelRatioF(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation) if shot else None
        image.update()
        title = ref.label or ref.action_label or ref.token or "选择画面"
        name.setText(title[:22])
        when.setText(("待确认   " if ref.uncertain else "")+stamp(shot.at if shot else ref.time))
        name.setToolTip(title)


class Tile(QWidget):
    """One target as it will arrive, with its letter on the corner."""
    def __init__(self, key):
        super().__init__()
        self.key, self.image = key, None
        self.setFixedSize(126, 76)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            tile = QRectF(3, 3, 120, 70)
            if self.image is not None:
                paint_tile(p, self.image, tile, 9)
            else:
                box(p, *tile.getRect(), look(self).soft, 9)
            letter(p, self.key, QPointF(12.5, 12.5), 11, casing=1.6)
