"""PointCue · an editable, local voice-and-point input surface for Windows."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import sys
from time import perf_counter

import numpy as np
from PySide6.QtCore import QSettings, QTimer, Qt, Signal, QPoint
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMenu, QPushButton,
                               QMessageBox, QProgressBar, QScrollArea, QSizePolicy, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from capture import Capture, Hotkeys, Pointer
import win32gui
from recognition import LocalModels
from insertion import Inserter, parts
from timeline import MARKER, Reference, align, classify, key_for, merge_refs, prompt, split_ref
from visuals import board, demo, export
from widgets import (STYLE, Card, Filmstrip, Logo, RefItem, Transcript, Wave, button, glyph,
                     icon_for, label, row, stamp, tool)
from appearance import NIGHT, THEMES, MODES, dress_window, stylesheet
from face import INK, MINT, VERMILION, logo
from floating import Capsule, CursorBadge, PointerFX, desktop_mapper
from peek import QuickReview


class Window(QWidget):
    analyzed = Signal(object, str, object)
    progress = Signal(str)

    def __init__(self, hotkeys=True, initial=None):
        super().__init__()
        self.setWindowTitle("指述   ·   PointCue")
        self.setObjectName("root")
        self.theme = NIGHT
        self.form = "compact"
        self.setWindowIcon(logo())
        self.setMinimumSize(820, 570)
        self.resize(1080, min(760, QApplication.primaryScreen().availableGeometry().height()-65))
        self.capture = None
        self.busy = False
        self.cards = []
        self.items = []
        self.selected = -1
        self.history = []
        self.models = LocalModels()
        self.inserter = Inserter(self)
        self.inserter.finished.connect(self.inserted)
        self.target = None
        self.input_window = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-models")
        self.hud = Capsule()
        self.keys = Hotkeys(self.toggle, self.mark, self.hud.reveal)
        if hotkeys:
            QApplication.instance().installNativeEventFilter(self.keys)
        self.f8 = hotkeys and self.keys.register(8)
        self.recall_key = hotkeys and self.keys.register(Hotkeys.RECALL)
        self.ink = PointerFX()
        self.badge = CursorBadge()
        self.peek = QuickReview()
        if not hotkeys:
            for overlay in (self.badge, self.peek):
                overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.peek.adjust.connect(self.quick_adjust)
        self.peek.review.connect(self.raise_window)
        self.peek.apply.connect(self.quick_apply)
        self.hud.peek_requested.connect(self.quick_review)
        self.hud.clicked.connect(self.pill_click)
        self.hud.menu_requested.connect(self.popup)
        self.hud.quit_requested.connect(self.exit_app)
        self.hud.state_changed.connect(self.sync_tray)
        self.visibility_timer = QTimer(self, interval=900)
        self.visibility_timer.timeout.connect(self.hud.ensure_visible)
        self.menu = QMenu()
        # QMenu.clear() removes submenu actions but keeps the child menus alive.
        self.side_menu = QMenu("录制侧键", self.menu)
        self.delivery_menu = QMenu("录完后", self.menu)
        self.look_menu = QMenu("外观", self.menu)
        self.form_menu = QMenu("录制界面", self.menu)
        self.menu.aboutToShow.connect(self.build_menu)
        self.tray = None
        self.running = False
        self.closed = False
        self.problem = ""
        self.delivery = "click"
        self.manual_only = False
        self.window_gestures = False
        self.motion = False
        self.path = []
        self.arrow_at = None
        self.before = None
        self.pointer = None
        self.pointer_error = ""
        self.prefs = QSettings("PointCue", "PointCue")
        self.side_button = 1 if self.prefs.value("recordSide", 2, type=int) == 1 else 2
        self.mouse_timer = QTimer(self, interval=12, timerType=Qt.TimerType.PreciseTimer)
        self.mouse_timer.timeout.connect(self.poll_mouse)
        if hotkeys:
            try:
                self.pointer = Pointer(self.side_button)
                self.mouse_timer.start()
            except OSError as exc:
                self.pointer_error = str(exc)
        self.scrubbing = self.resume_after_seek = False
        self.frames_open = False
        self.sample = QTimer(self, interval=40, timerType=Qt.TimerType.PreciseTimer)
        self.sample.timeout.connect(self.tick)
        self.play_timer = QTimer(self, interval=33)
        self.play_timer.timeout.connect(self.sync_playback)
        self.reset_hint = QTimer(self, singleShot=True, interval=3200)
        self.reset_hint.timeout.connect(self.hint)
        self.progress.connect(self.processing)
        self.analyzed.connect(self.completed)
        self.build()
        self.apply_theme("night")
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(self.arm_insert)
        rec = initial if initial is not None else demo()
        self.display(rec, *align(rec))

    def start_shell(self):
        self.running = True
        self.delivery = self.prefs.value("deliveryV2", "paste")
        self.manual_only = self.prefs.value("manualOnly", False, type=bool)
        self.window_gestures = self.prefs.value("windowGestures", True, type=bool)
        self.motion = self.prefs.value("motion", True, type=bool)
        self.apply_theme(self.prefs.value("appearance", "night"))
        self.set_form(self.prefs.value("recordForm", "compact"))
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.tray.setContextMenu(self.menu)
            self.tray.activated.connect(self.tray_click)
            self.tray.show()
        self.hud.idle()
        self.visibility_timer.start()
        if self.pointer:
            self.pool.submit(self.models.load_speech)
        if self.pointer_error:
            self.hud.state("error", "请用 F8 录制" if self.f8 else "点击录制", 3500)
        QApplication.instance().aboutToQuit.connect(self.shutdown)

    def sync_tray(self):
        if self.tray is None:
            return
        body, eye, mood = {"live": (VERMILION, "#FFFFFF", "open"), "busy": ("#8CC4FF", INK, "open"),
                           "error": ("#FFC65E", INK, "flat"), "ready": ("#FFC65E", INK, "open"),
                           "done": (MINT, INK, "happy")}.get(self.hud.mode, (MINT, INK, "open"))
        if body == MINT:
            body, eye = self.brand.colors
        self.tray.setIcon(logo(body, eye, mood))
        hint = "单击找回浮窗" + (" · Ctrl+Shift+F8" if self.recall_key else "")
        self.tray.setToolTip(f"PointCue · {self.hud.status}\n{hint}")

    def tray_click(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.hud.reveal()

    def apply_theme(self, key):
        key = key if key in THEMES else "night"
        self.theme = THEMES[key]
        self.hud.theme = self.badge.theme = self.ink.theme = self.theme
        self.hud.resize_for_state()
        self.brand.colors = (self.theme.shell, self.theme.eye) if self.theme.material == "slime" else (MINT, INK)
        self.brand.update()
        self.setWindowIcon(logo(*self.brand.colors))
        self.peek.hide()
        self.lock.setPixmap(glyph("lock", self.theme.muted, 16).pixmap(16, 16))
        sheet = stylesheet(self.theme)
        self.setStyleSheet(sheet)
        for menu in (self.menu, self.side_menu, self.delivery_menu, self.look_menu, self.form_menu):
            menu.setStyleSheet(sheet)
            dress_window(menu, self.theme, popup=True)
        dress_window(self, self.theme, plain=True)
        for btn in self.findChildren(QPushButton):
            if btn.property("glyph"):
                icon_for(btn, btn.property("glyph"), btn.property("ink"))
        self.edit.refresh()
        self.sync_tray()
        self.hud.update()
        if self.running:
            self.prefs.setValue("appearance", key)

    def set_form(self, key):
        self.form = key if key in MODES else "compact"
        self.hud.form = self.form
        self.hud.resize_for_state()
        if self.running:
            self.prefs.setValue("recordForm", self.form)

    def popup(self, point):
        self.menu.popup(point)

    def build_menu(self):
        self.menu.clear()
        if self.capture:
            self.menu.addAction("结束录制", self.stop)
            self.menu.addAction("取消本次录制", self.cancel)
        elif self.inserter.active:
            self.menu.addAction("停止填入", self.cancel_insert)
        elif self.busy:
            self.menu.addAction("正在本机处理…").setEnabled(False)
        else:
            self.menu.addAction("开始录制", self.toggle)
            self.menu.addAction("查看示例" if self.rec.example else "核对上次录制", self.raise_window)
            if not self.rec.example:
                if not self.isVisible() and not self.inserter.pending:
                    self.menu.addAction("快速核对", lambda: self.quick_review())
                self.menu.addAction("填入文字和一张拼图…", self.arm_insert)
                self.menu.addAction("复制拼图", lambda: self.quick_copy("image"))
                self.menu.addAction("复制文字", lambda: self.quick_copy("text"))
            self.menu.addSeparator()
            manual = self.menu.addAction("仅手动标记（Alt 圈画 / F9）")
            manual.setCheckable(True)
            manual.setChecked(self.manual_only)
            manual.triggered.connect(self.set_manual_only)
            wide = self.menu.addAction("大圈或连续大幅往返标记当前窗口")
            wide.setCheckable(True)
            wide.setChecked(self.window_gestures)
            wide.triggered.connect(self.set_window_gestures)
            motion = self.menu.addAction("指向处有变化时自动连拍")
            motion.setCheckable(True)
            motion.setChecked(self.motion)
            motion.triggered.connect(self.set_motion)
            self.menu.addSeparator()
            if self.pointer:
                self.side_menu.clear()
                self.menu.addMenu(self.side_menu)
                for button, label in ((2, "前进键（鼠标 5）"), (1, "后退键（鼠标 4）")):
                    action = self.side_menu.addAction(label)
                    action.setCheckable(True)
                    action.setChecked(button == self.side_button)
                    action.triggered.connect(lambda checked, side=button: self.set_side_button(side))
            self.delivery_menu.clear()
            self.menu.addMenu(self.delivery_menu)
            for key, text in (("paste", "光标处填入文字，支持时附图"),
                              ("preview", "先预览再填入"),
                              ("auto", "只复制，图文合成一张图"),
                              ("click", "点击浮窗才复制"), ("text", "只复制文字")):
                act = self.delivery_menu.addAction(text)
                act.setCheckable(True)
                act.setChecked(key == self.delivery)
                act.triggered.connect(lambda checked, mode=key: self.set_delivery(mode))
            for menu, choices, selected, apply in (
                (self.form_menu, MODES, self.form, self.set_form),
                (self.look_menu, {k: t.title for k, t in THEMES.items()},
                 next(k for k, t in THEMES.items() if t is self.theme), self.apply_theme),
            ):
                menu.clear()
                self.menu.addMenu(menu)
                for key, text in choices.items():
                    act = menu.addAction(text)
                    act.setCheckable(True)
                    act.setChecked(key == selected)
                    act.triggered.connect(lambda checked, value=key, fn=apply: fn(value))
            if getattr(self.models, "model_name", ""):
                self.menu.addSeparator()
                self.menu.addAction("识别  ·  " + self.models.model_name).setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction("找回浮窗" + ("\tCtrl+Shift+F8" if self.recall_key else ""), self.hud.reveal)
        self.menu.addAction("退出 PointCue", self.exit_app)

    def set_side_button(self, button):
        self.pointer.set_side_button(button)
        self.side_button = button
        if self.running:
            self.prefs.setValue("recordSide", button)

    def set_delivery(self, mode):
        self.peek.hide()
        self.cancel_insert()
        self.delivery = mode
        if self.running:
            self.prefs.setValue("deliveryV2", mode)

    def set_manual_only(self, on):
        self.manual_only = bool(on)
        if self.running:
            self.prefs.setValue("manualOnly", self.manual_only)

    def set_window_gestures(self, on):
        self.window_gestures = bool(on)
        if self.running:
            self.prefs.setValue("windowGestures", self.window_gestures)

    def set_motion(self, on):
        self.motion = bool(on)
        if self.running:
            self.prefs.setValue("motion", self.motion)

    def pill_click(self):
        if self.capture:
            self.stop()
        elif self.inserter.active:
            self.cancel_insert()
        elif self.busy:
            return
        elif self.hud.mode == "ready" and self.inserter.pending:
            origin = win32gui.GetForegroundWindow()
            target = self.inserter.focus.current()
            self.hud.state("busy")
            self.inserter.resume(target, origin)
        elif self.hud.mode == "ready" and self.delivery == "preview":
            self.quick_review(False)
        elif self.hud.mode == "ready":
            self.quick_copy("auto")
        elif self.hud.mode == "error" and self.problem:
            QMessageBox.information(self.hud, "PointCue", self.problem)
            self.hud.idle()
        elif self.hud.mode in ("done", "error") and not self.rec.example:
            self.raise_window()
        else:
            self.toggle()

    def completed(self, rec, text, refs):
        if self.closed:
            return
        # Trim once on delivery from ASR. Keep word timings and later edits intact.
        if text.endswith(("。", ".")) and not text.endswith(".."):
            text = text[:-1].rstrip()
        self.display(rec, text, refs)
        if not text.strip() and not self.has_target():
            self.hud.state("error", "请核对录制", 5500)
        elif self.delivery == "paste":
            self.begin_insert(self.target, self.input_window)
        elif self.delivery == "preview":
            self.hud.state("ready", "查看后填入")
            self.quick_review(False)
        elif self.delivery == "click":
            self.hud.state("ready", "点击复制")
        else:
            self.quick_copy(self.delivery)

    def cancel_insert(self):
        self.inserter.clear()
        self.hud.idle()

    def arm_insert(self):
        if self.busy or self.capture:
            return
        self.peek.hide()
        self.finish_play()
        self.hide()
        self.begin_insert(None)

    def quick_review(self, image_only=None):
        if self.closed or self.busy or self.capture or self.inserter.active:
            return
        if image_only is None:
            image_only = True
        self.peek.present(self.hud, self.cards, self.edit.toPlainText(), image_only)

    def quick_adjust(self, index, step):
        if not self.rec.shots or not 0 <= index < len(self.cards):
            return
        self.select_ref(index)
        current = self.refs[index].index
        start = current if current is not None else -1 if step > 0 else 0
        self.choose_frame((start + step) % len(self.rec.shots))
        self.peek.refresh(index, self.cards[index])

    def quick_apply(self, image_only):
        if self.busy or self.capture or self.inserter.active:
            return
        self.peek.hide()
        origin = win32gui.GetForegroundWindow()
        target = self.inserter.focus.current()
        self.begin_insert(target, origin, image_only=image_only)

    def begin_insert(self, target, origin=None, *, image_only=False):
        try:
            payload = parts(self.edit.toPlainText(), self.refs, self.rec)
            if image_only:
                payload = [part for part in payload if not isinstance(part, str)]
        except (ValueError, MemoryError) as exc:
            self.problem = str(exc)
            self.hud.state("error", "请精简指向", 4500)
            return
        if not payload:
            self.hud.state("error", "没有可填入的内容", 3500)
            return
        self.hud.state("busy")
        self.hud.progress("填入中")
        self.inserter.begin(target, payload, origin)

    def inserted(self, ok, sent):
        if ok and self.inserter.dropped:
            self.hud.state("done", "只填了文字", 5000)
            self.hud.setToolTip("这个输入框不收图片。点浮窗打开核对窗口，可以复制拼图。")
        elif ok:
            self.hud.state("done", "已填入", 2100)
        elif self.inserter.needs_image_editor:
            self.hud.state("ready", "需要图文框")
            self.hud.setToolTip("还有一张拼图。先点可以粘贴图片的输入框，再点浮窗继续。")
        else:
            self.hud.state("ready", "点击继续" if sent else "点击填入")
            self.hud.setToolTip(self.inserter.reason + "。先把光标放到输入框，再点这里。只填入剩余内容，不发送。")

    def has_target(self):
        return any(r.index is not None and (r.token or self.rec.shots[r.index].pin is not None)
                   for r in self.refs)

    def quick_copy(self, mode):
        """Deliver only after a *new* recording or a user's explicit copy command."""
        text = self.edit.toPlainText().strip()
        try:
            if mode == "image" or mode == "auto" and self.has_target():
                image = board(text, self.refs, self.rec)
                QApplication.clipboard().setImage(image)
                message = "已复制图文"
            else:
                value = prompt(text, self.refs) if mode == "text" else MARKER.sub("", text)
                if not value:
                    self.hud.state("error", "请核对录制", 4500)
                    return
                QApplication.clipboard().setText(value)
                message = "已复制文字"
        except Exception as exc:
            self.problem = str(exc)
            self.hud.state("error", "复制失败", 4500)
            return
        self.hud.state("done", message, 2200)

    def build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        def bar(name, left, right):
            frame = QFrame()
            frame.setObjectName(name)
            h = QHBoxLayout(frame)
            h.setContentsMargins(left, 12, right, 12)
            h.setSpacing(8)
            root.addWidget(frame)
            self.bars.append(h)
            return h

        self.bars = []
        h = bar("bar", 24, 20)
        self.brand = Logo(30)
        h.addWidget(self.brand)
        h.addSpacing(3)
        h.addWidget(label("指述", "brand"))
        self.tag = label("", "tag")
        h.addSpacing(4)
        h.addWidget(self.tag)
        h.addStretch()
        self.lock = label("")
        self.lock.setToolTip("本机处理，录音和截图不会自动上传")
        h.addWidget(self.lock)
        h.addSpacing(6)
        self.appearance_button = tool("palette", "换一种外观", self.flip_theme)
        h.addWidget(self.appearance_button)
        self.options = tool("settings", "录制与填入设置", self.review_menu)
        h.addWidget(self.options)
        h.addSpacing(6)
        self.record = button("新录制", self.toggle, "record")
        icon_for(self.record, "record", "mark")
        self.record.setToolTip("鼠标侧键或 F8 开始录制，最长 90 秒")
        h.addWidget(self.record)

        # The picture leads, then the sentence as its caption, then the sound.
        self.workspace = QFrame()
        self.workspace.setObjectName("stage")
        root.addWidget(self.workspace, 1)
        h = QHBoxLayout(self.workspace)
        h.setContentsMargins(24, 2, 24, 0)
        h.setSpacing(22)
        dv = QVBoxLayout()
        dv.setSpacing(10)
        h.addLayout(dv, 1)
        self.stack = QStackedWidget()
        dv.addWidget(self.stack, 1)
        self.film = Filmstrip()
        self.film.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.film.picked.connect(self.choose_frame)
        self.rail = QWidget()
        strip = QHBoxLayout(self.rail)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        self.previous_frame = tool("left", "上一张  ←", lambda: self.step_frame(-1))
        self.next_frame = tool("right", "下一张  →", lambda: self.step_frame(1))
        strip.addStretch()
        strip.addWidget(self.previous_frame)
        strip.addWidget(self.film)
        strip.addWidget(self.next_frame)
        strip.addStretch()
        dv.addWidget(self.rail)

        self.nav = QWidget()
        self.nav.setFixedWidth(270)
        h.addWidget(self.nav)
        nv = QVBoxLayout(self.nav)
        nv.setContentsMargins(0, 0, 0, 0)
        nv.setSpacing(8)
        h = row(nv, 2)
        h.addSpacing(9)
        self.count = label("", "title")
        self.count.setFixedHeight(32)
        h.addWidget(self.count)
        h.addSpacing(8)
        self.note = label("")
        h.addWidget(self.note)
        h.addStretch()
        self.undo = tool("undo", "撤销调整  Ctrl+Z", self.undo_change)
        h.addWidget(self.undo)
        self.add = tool("add", "添加指向", self.add_ref)
        h.addWidget(self.add)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nv.addWidget(self.scroll, 1)

        self.reading = QFrame()
        self.reading.setObjectName("reading")
        root.addWidget(self.reading)
        v = QVBoxLayout(self.reading)
        v.setContentsMargins(24, 16, 24, 16)
        v.setSpacing(8)
        self.edit = Transcript()
        self.edit.document().setDocumentMargin(0)
        self.edit.picked.connect(self.pick_key)
        self.edit.textChanged.connect(self.fit_text)
        v.addWidget(self.edit, 1)
        h = row(v)
        self.add_text = button("添加指向", self.add_ref, "link")
        icon_for(self.add_text, "add")
        h.addWidget(self.add_text)
        h.addStretch()

        tray = QHBoxLayout()
        tray.setContentsMargins(24, 0, 24, 0)
        root.addLayout(tray)
        playback = QFrame()
        playback.setObjectName("playback")
        tray.addWidget(playback)
        h = QHBoxLayout(playback)
        h.setContentsMargins(16, 10, 20, 10)
        h.setSpacing(10)
        self.play = button("", self.toggle_play, "play")
        icon_for(self.play, "play", "onPrimary")
        self.play.setFixedSize(40, 40)
        self.play.setToolTip("播放或暂停  Space")
        self.play.setAccessibleName("播放或暂停")
        h.addWidget(self.play)
        self.wave = Wave()
        self.wave.seek.connect(self.seek_to)
        h.addWidget(self.wave, 1)
        self.clock = label("", "clock")
        self.clock.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.clock.setMinimumWidth(92)
        h.addWidget(self.clock)
        self.indicator = QProgressBar()
        self.indicator.setRange(0, 0)
        self.indicator.setFixedHeight(3)
        self.indicator.setTextVisible(False)
        root.addWidget(self.indicator)

        h = bar("foot", 18, 24)
        self.clear = tool("trash", "清除本次录制", self.discard)
        h.addWidget(self.clear)
        self.save = button("导出", self.save_to, "link")
        self.save.setToolTip("本地保存原始录音、指令、轨迹及选中的截图")
        h.addWidget(self.save)
        self.status = label("")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setWordWrap(True)
        h.addWidget(self.status, 1)
        self.copy_text = button("复制文字", self.copy_words)
        h.addWidget(self.copy_text)
        self.copy_image = button("复制拼图", self.copy_board)
        self.copy_image.setToolTip("把指令和圈注合成一张图")
        h.addWidget(self.copy_image)
        h.addSpacing(4)
        self.insert_button = button("填入图文", self.arm_insert, "main")
        self.insert_button.setToolTip("把光标放到目标输入框后点浮窗填入  Ctrl+Enter")
        h.addWidget(self.insert_button)
        self.controls = [self.reading, self.record, self.workspace, playback, self.clear, self.save,
                         self.copy_text, self.copy_image, self.insert_button]

    def flip_theme(self):
        keys = list(THEMES)
        self.apply_theme(keys[(keys.index(next(k for k in keys if THEMES[k] is self.theme))+1) % len(keys)])

    def review_menu(self):
        self.popup(self.options.mapToGlobal(QPoint(0, self.options.height()+4)))

    def fit_text(self):
        """Give the sentence the size it deserves, then leave the rest to the picture."""
        if not hasattr(self, "refs"):
            return
        n = len(MARKER.sub("*", self.edit.toPlainText()))
        self.edit.set_size(24 if n <= 40 else 21 if n <= 90 else 18 if n <= 200 else 16)
        if self.refs:
            low = round(self.edit.size_px*1.7)
            self.edit.setFixedHeight(max(low, min(round(self.height()*.27), round(self.edit.lines())+6)))
        else:
            self.edit.setMinimumHeight(76)
            self.edit.setMaximumHeight(16777215)
        self.film.setFixedWidth(min(max(96, len(self.film.tiles)*98-8), max(96, self.width()-430)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "wave"):
            return
        compact = self.height() < 650
        pad = 7 if compact else 12
        for bar in self.bars:
            left, _, right, _ = bar.getContentsMargins()
            bar.setContentsMargins(left, pad, right, pad)
        self.wave.setFixedHeight(64 if compact else 76)
        self.fit_text()
        # The transcript wraps only after this layout pass.
        QTimer.singleShot(0, self.fit_text)

    def set_busy(self, busy):
        self.busy = busy
        self.indicator.setVisible(busy)
        for control in self.controls:
            control.setEnabled(not busy)

    def display(self, rec, text, refs):
        self.peek.hide()
        self.rec, self.refs = rec, refs
        self.history.clear()
        self.set_busy(False)
        self.record.setText("新录制")
        self.edit.shown = None
        self.tag.setText("示例" if rec.example else
                         "已导入" if any(s.annotated for s in rec.shots) else "本次录制")
        self.edit.setPlainText(text)
        self.play.setEnabled(bool(rec.audio))
        self.clear.setVisible(not rec.example)
        self.film.load(rec.shots)
        self.wave.load(rec, refs)
        self.finish_play()
        self.rebuild()

    def raise_window(self):
        if self.capture or self.busy:
            return
        self.peek.hide()
        if self.inserter.pending:
            self.cancel_insert()
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if self.rec.notes:
            self.tell(self.rec.notes[0][:60])
            self.status.setToolTip("\n".join(self.rec.notes))

    def rebuild(self, preferred=None):
        child = QWidget()
        child.setObjectName("grid")
        grid = QVBoxLayout(child)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(2)
        while self.stack.count():
            old = self.stack.widget(0)
            self.stack.removeWidget(old)
            old.deleteLater()
        self.cards, self.items = [], []
        self.selected = -1
        for i, ref in enumerate(self.refs):
            card = Card(ref, self.rec, self.remove_ref, self.hint, self.refs, self.regroup, self.flip_frames)
            self.cards.append(card)
            self.stack.addWidget(card)
            for btn in card.findChildren(QPushButton):
                if btn.property("glyph"):
                    icon_for(btn, btn.property("glyph"), btn.property("ink"))
            item = RefItem(ref, self.rec)
            item.clicked.connect(lambda checked=False, idx=i: self.pick(idx))
            card.renamed.connect(item.update)
            self.items.append(item)
            grid.addWidget(item)
        grid.addStretch()
        previous = self.scroll.takeWidget()
        if previous is not None:
            previous.deleteLater()
        self.scroll.setWidget(child)
        self.workspace.setVisible(bool(self.refs))
        self.add_text.setVisible(not self.refs and bool(self.rec.shots))
        self.layout().setStretchFactor(self.reading, 0 if self.refs else 1)
        self.edit.keys = {r.key for r in self.refs}
        self.fit_text()
        self.add.setEnabled(bool(self.rec.shots))
        self.undo.setVisible(bool(self.history))
        if self.refs:
            index = next((i for i, r in enumerate(self.refs) if r.uncertain), 0)
            self.select_ref(index if preferred is None else min(preferred, len(self.refs)-1))
        else:
            self.edit.selected = self.wave.selected = ""
            self.edit.refresh()
        self.hint()

    def flip_frames(self):
        self.frames_open = self.rail.isHidden()
        self.rail.setVisible(self.frames_open)

    def select_ref(self, index):
        if not 0 <= index < len(self.refs):
            return
        self.selected = index
        self.stack.setCurrentIndex(index)
        for i, item in enumerate(self.items):
            item.setChecked(i == index)
        self.scroll.ensureWidgetVisible(self.items[index], 0, 4)
        ref = self.refs[index]
        self.edit.selected = self.wave.selected = ref.key
        self.edit.refresh()
        self.wave.update()
        self.film.select(ref)
        # Offer other frames at once when the match itself is in doubt.
        self.rail.setVisible(bool(self.rec.shots) and (self.frames_open or ref.uncertain))

    def pick_key(self, key):
        for i, ref in enumerate(self.refs):
            if ref.key == key:
                self.pick(i)
                break

    def pick(self, index):
        if not 0 <= index < len(self.cards):
            return
        self.pause()
        self.setFocus()
        old = self.cards[self.selected].prev.image
        ref = self.refs[index]
        self.paint_time(min(self.rec.duration, ref.time))
        self.select_ref(index)
        # Jumping via text should show the complete mark, even before its last sample.
        self.cards[index].show_time()
        self.cards[index].prev.switch_from(old)

    def choose_frame(self, index):
        if self.selected < 0 or not 0 <= index < len(self.rec.shots):
            return
        i = self.selected
        old = self.cards[i].prev.image
        if self.isVisible():
            self.setFocus()
        self.pause()
        if self.refs[i].index != index:
            self.remember()
            self.undo.show()
            self.cards[i].select(index+1)
        self.film.select(self.refs[i])
        self.cards[i].show_time()
        if self.isVisible():
            self.cards[i].prev.switch_from(old)
        self.wave.pos = min(self.rec.duration, self.rec.shots[index].at)
        self.update_clock()

    def step_frame(self, step):
        if self.selected >= 0:
            current = self.refs[self.selected].index
            self.choose_frame(0 if current is None else current+step)

    def keyPressEvent(self, event):
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        editing = isinstance(QApplication.focusWidget(), (Transcript, QLineEdit))
        if self.busy:
            return super().keyPressEvent(event)
        if key == Qt.Key.Key_Escape:
            self.close()
        elif ctrl and key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.arm_insert()
        elif editing:
            super().keyPressEvent(event)
        elif ctrl and key == Qt.Key.Key_Z:
            self.undo_change()
        elif key == Qt.Key.Key_Space and self.play.isEnabled():
            self.toggle_play()
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.pick(self.selected + (1 if key == Qt.Key.Key_Down else -1))
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step_frame(1 if key == Qt.Key.Key_Right else -1)
        elif self.selected >= 0 and key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.cards[self.selected].approve()
        elif self.selected >= 0 and key == Qt.Key.Key_Delete:
            self.remove_ref(self.refs[self.selected])
        elif self.selected >= 0 and key == Qt.Key.Key_M:
            self.cards[self.selected].group_menu()
        elif self.selected >= 0 and key == Qt.Key.Key_S and len(self.refs[self.selected].members)>1:
            self.regroup(self.refs[self.selected], None)
        else:
            super().keyPressEvent(event)

    def hint(self):
        self.wave.remap(self.rec, self.refs)
        n = sum(r.uncertain for r in self.refs)
        self.note.setText(f"{n} 待确认" if n else "")
        self.note.setStyleSheet("color:" + self.theme.alert if n else "")
        self.count.setText(f"{len(self.refs)} 处指向")
        self.insert_button.setText("填入图文" if self.refs else "填入文字")
        for item in self.items:
            ref = item.ref
            item.setAccessibleName(f"{ref.key} {ref.label or ref.token} {stamp(ref.time)}")
            item.setToolTip(item.accessibleName())
            item.update()
        if self.selected >= 0:
            self.film.select(self.refs[self.selected])
        if any(s.annotated for s in self.rec.shots):
            self.status.setText("来自旧版录制 · 拖动时间轴逐圈查看")
        else:
            self.status.setText("")
        if self.pointer_error:
            self.status.setText("鼠标快捷键不可用，可用录制按钮。")
            self.status.setToolTip(self.pointer_error)
        elif not self.f8 and not self.pointer:
            self.status.setText("F8 不可用，请点击按钮开始或结束。")

    def tell(self, text):
        self.status.setText(text)
        self.reset_hint.start()

    def remember(self):
        self.pause()
        self.history.append((self.edit.toPlainText(), deepcopy(self.refs)))
        self.history = self.history[-20:]

    def undo_change(self):
        if self.history:
            self.pause()
            text, self.refs = self.history.pop()
            self.edit.setPlainText(text)
            self.rebuild()

    def regroup(self, ref, target):
        self.remember()
        text = self.edit.toPlainText()
        if target is None:
            text = split_ref(text, self.refs, self.rec.shots, ref)
        else:
            text = merge_refs(text, self.refs, self.rec.shots, ref, target)
        self.edit.setPlainText(text)
        self.rebuild(self.refs.index(target) if target is not None else None)
        self.tell("已更新指向编号，原始轨迹保留在时间轴。")

    def remove_ref(self, ref):
        self.remember()
        self.refs.remove(ref)
        self.edit.setPlainText(self.edit.toPlainText().replace(f"【{ref.key}】", ""))
        self.rebuild()

    def add_ref(self):
        if not self.rec.shots:
            return
        self.remember()
        keys = {r.key for r in self.refs}
        key = next(key_for(i) for i in range(len(keys)+1) if key_for(i) not in keys)
        used = {i for r in self.refs for i in r.members}
        shots = self.rec.shots
        i = next((n for n in range(len(shots)) if n not in used), 0)
        self.refs.append(Reference(key, "", shots[i].at, i, True, shots[i].label))
        self.rebuild(len(self.refs)-1)
        self.tell(f"已添加【{key}】，可在指令中引用。")

    def discard(self):
        self.inserter.clear()
        self.finish_play()
        tutorial = demo()
        self.display(tutorial, *align(tutorial))
        self.hud.idle()
        self.tell("录制已从此窗口清除。")

    def toggle(self):
        if self.busy or self.inserter.active or QApplication.activeModalWidget() is not None:
            return
        if self.capture:
            self.stop()
            return
        self.peek.hide()
        self.finish_play()
        cap = Capture(window_gestures=self.window_gestures, motion=self.motion)
        cap.rec.manual_only = self.manual_only
        self.problem = ""
        try:
            cap.start()
        except Exception as exc:
            self.problem = f"请检查默认麦克风和 Windows 的麦克风权限。\n{exc}"
            self.hud.state("error", "麦克风不可用", 5000)
            return
        self.capture = cap
        self.inserter.clear()
        self.target = None
        self.input_window = None
        self.menu.hide()
        if self.pointer:
            self.pointer.recording(True)
        self.f9 = self.keys.register(9)
        self.hide()
        self.ink.clear()
        self.hud.state("live")
        self.sample.start()
        # Same worker as postprocessing. Model load and all but the last phrase overlap the user's speech.
        self.pool.submit(self.models.listen, cap)

    def poll_mouse(self):
        if not self.pointer:
            return
        for phase, alt, clock, x, y in self.pointer.poll():
            self.mouse_event(phase, alt, clock, x, y)
        if not self.capture:
            return
        pos = QCursor.pos()
        if self.running and not self.menu.isVisible():
            tool_name = "arrow" if self.arrow_at is not None else "circle" if self.path and self.with_alt else ""
            self.badge.follow(pos, self.hud, tool_name)
        else:
            self.badge.hide()
        if self.path and self.arrow_at is not None:
            self.ink.aim_at(pos)
        elif self.menu.isVisible() or self.hud.frameGeometry().contains(pos):
            if self.ink.points:
                self.ink.end_stroke()
        elif self.path and self.with_alt:
            self.ink.follow(pos, True)
        elif not self.path and not self.capture.rec.manual_only:
            self.ink.follow(pos)
        elif self.ink.points:
            self.ink.end_stroke()

    def mouse_event(self, phase, alt, clock, x, y):
        # A side-button press never starts a stroke or enters the timeline.
        if phase == Pointer.SIDE_PRESS:
            if not self.menu.isVisible():
                self.toggle()
            return
        if not self.capture:
            return
        # 5/6 bracket an independent Alt+right gesture during recording.
        if phase == 5 and (not alt or self.path):
            return
        if phase in (1, 5):
            if self.busy or QApplication.activeModalWidget() is not None or self.menu.isVisible():
                return
            if not alt:
                l, t, r, b = win32gui.GetWindowRect(int(self.hud.winId()))
                if l <= x < r and t <= y < b:
                    return
            self.capture.end_burst()
            self.with_alt = alt
            self.arrow_at = None
            self.before = None if alt else self.capture.down_frame(x, y)
            self.ink.end_stroke()
            if phase == 1:
                self.ink.pulse(desktop_mapper(x, y)((x, y)), alt)
            self.path = []
            self.capture.tracker.reset()
            self.capture.free.clear()
        elif not self.path:
            return
        cap = self.capture
        ms = max(0, round((clock-(cap.origin or cap.start_time))*1000))
        if self.path:
            ms = max(ms, self.path[-1][0])
        self.path.append((ms, x, y))
        if phase in (4, 5) and self.with_alt and self.arrow_at is None:
            self.arrow_at = len(self.path)-1
            self.ink.begin_arrow(classify(self.path, True, self.arrow_at))
        if phase not in (3, 6):
            return
        path, self.path = self.path, []
        frame, self.before = self.before, None
        action = classify(path, self.with_alt, self.arrow_at)
        self.arrow_at = None
        if action is None:
            cap.end_burst()
            self.ink.end_stroke()
            return
        cap.rec.trace.extend(path)
        shot = cap.add_action(action, frame)
        if action.alt:
            self.ink.feedback(shot)
        self.ink.end_stroke()

    def mark(self):
        if self.capture:
            cap = self.capture
            if not self.hud.frameGeometry().contains(QCursor.pos()) and cap.origin is not None:
                self.ink.feedback(cap.tick(mark=True))

    def tick(self):
        cap = self.capture
        if not cap:
            return
        t = cap.elapsed()
        if not self.path:
            shot = cap.tick(skip=self.menu.isVisible() or self.hud.frameGeometry().contains(QCursor.pos()))
            if shot is not None:
                self.ink.feedback(shot)
        elif cap.burst and self.with_alt and cap.origin is not None:
            _, x, y = self.path[0]
            _, u, v = self.path[-1]
            # Ignore a stationary Alt+left tap. Wait for a real stroke.
            if self.arrow_at is not None or (u-x)**2 + (v-y)**2 > 12**2 or cap.burst.area:
                cap.burst.stroke(t, x, y)
        self.hud.meter(t, cap.level, cap.rec.shots)
        try:
            active = cap.stream.active
        except Exception:
            active = False
        if not active:
            cap.rec.notes.append("麦克风已停止，保留了此前的录制。")
        if t >= 90000 or not active:
            self.stop()

    def end_capture(self):
        self.sample.stop()
        self.badge.hide()
        if self.pointer:
            self.pointer.recording(False)
        self.ink.clear()
        self.path.clear()
        self.arrow_at = None
        self.before = None
        self.keys.remove(9)
        cap, self.capture = self.capture, None
        return cap.finish()

    def cancel(self):
        if self.capture:
            self.end_capture()
            self.hud.idle()

    def stop(self):
        if not self.capture:
            return
        self.input_window = win32gui.GetForegroundWindow() if self.delivery == "paste" else None
        rec = self.end_capture()
        self.target = self.inserter.focus.current() if self.input_window else None
        self.hud.state("busy")
        self.set_busy(True)
        self.processing("正在准备本地模型…")
        self.pool.submit(self.analyze, rec)

    def processing(self, text):
        self.record.setText(text)
        self.reset_hint.stop()
        self.hud.setToolTip(text)
        if self.hud.mode == "busy":
            self.hud.progress("配图中" if "匹配" in text else "识别中" if "转写" in text else "准备中")

    def analyze(self, rec):
        try:
            text, refs = self.models.process(rec, self.progress.emit)
        except Exception as exc:
            rec.notes.append(f"处理失败（{exc}），已保留原始录音。")
            text, refs = align(rec)
        self.analyzed.emit(rec, text, refs)

    def toggle_play(self):
        if self.play_timer.isActive():
            self.pause()
        else:
            self.play_at(self.wave.pos if self.wave.pos < self.rec.duration else 0)

    def pause(self):
        if self.play_timer.isActive():
            import sounddevice as sd
            self.play_timer.stop()
            sd.stop()
        icon_for(self.play, "play", "onPrimary")

    def seek_to(self, ms, released):
        if not self.scrubbing:
            if self.selected >= 0:
                self.cards[self.selected].prev.finish_wipe()
            self.resume_after_seek = self.play_timer.isActive()
            self.pause()
            self.scrubbing = True
        self.paint_time(ms)
        if released:
            self.scrubbing = False
            if self.resume_after_seek and ms < self.rec.duration:
                self.play_at(ms)

    def play_at(self, ms):
        if not self.rec.audio:
            return
        import sounddevice as sd
        offset = int(ms*self.rec.rate/1000)
        try:
            sd.play(np.frombuffer(self.rec.audio, "<i2")[offset:], self.rec.rate)
        except Exception as exc:
            self.finish_play()
            QMessageBox.information(self, "无法播放录音", str(exc))
            return
        self.play_start = perf_counter()-ms/1000
        icon_for(self.play, "pause", "onPrimary")
        self.play_timer.start()
        self.sync_playback()

    def sync_playback(self):
        now = int((perf_counter()-self.play_start)*1000)
        if now >= self.rec.duration:
            self.finish_play()
            return
        self.paint_time(now)

    def paint_time(self, now):
        self.wave.pos = now
        self.update_clock()
        active = None
        for i, card in enumerate(self.cards):
            card.show_time(now)
            if card.property("active"):
                active = i
        if active is not None and active != self.selected:
            self.select_ref(active)

    def update_clock(self):
        self.clock.setText(f"{stamp(self.wave.pos)} / {stamp(self.rec.duration)}")
        self.wave.update()

    def finish_play(self):
        self.pause()
        self.scrubbing = False
        self.wave.pos = 0
        self.update_clock()
        for card in self.cards:
            card.show_time()

    def copy_words(self):
        text = prompt(self.edit.toPlainText(), self.refs)
        if not text:
            self.tell("请先填写指令。")
            return
        QApplication.clipboard().setText(text)
        if any(not r.label.strip() for r in self.refs):
            self.tell("已复制文字。未命名的位置建议用「复制图文」。")
        else:
            self.tell("已复制文字，切到输入框按 Ctrl + V。")

    def copy_board(self):
        try:
            image = board(self.edit.toPlainText(), self.refs, self.rec)
            QApplication.clipboard().setImage(image)
            self.tell("已复制一张带指令的图片，按 Ctrl + V 粘贴。")
        except Exception as exc:
            QMessageBox.warning(self, "无法复制图文", str(exc))

    def save_to(self):
        dest = QFileDialog.getExistingDirectory(self, "导出到新文件夹（含原始语音、轨迹和所选截图）")
        if not dest:
            return
        try:
            path = export(dest, self.rec, self.edit.toPlainText(), self.refs)
            self.tell(f"已导出到 {path.name}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def closeEvent(self, event):
        if self.running and not self.closed:
            self.finish_play()
            self.hide()
            event.ignore()
            return
        self.shutdown()
        event.accept()

    def exit_app(self):
        self.shutdown()
        QApplication.quit()

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.visibility_timer.stop()
        self.hud.locator.stop()
        self.hud.morph.stop()
        self.inserter.clear()
        self.mouse_timer.stop()
        if self.capture:
            self.end_capture()
        if self.pointer:
            self.pointer.close()
            self.pointer = None
        self.finish_play()
        self.hud.anim.stop()
        self.hud.life.stop()
        self.hud.back.stop()
        self.hud.hide()
        self.badge.hide()
        self.peek.hide()
        self.ink.clear()
        self.menu.hide()
        if self.tray:
            self.tray.hide()
        self.keys.remove(8)
        self.keys.remove(9)
        self.keys.remove(Hotkeys.RECALL)
        QApplication.instance().removeNativeEventFilter(self.keys)
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.models.close()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("PointCue")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    initial = None
    if len(sys.argv) >= 3 and sys.argv[1] == "--regroup":
        from legacy import read_v2
        initial = read_v2(sys.argv[2])
    window = Window(initial=initial)
    window.start_shell()
    from supervisor import track_ui
    track_ui(app)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
