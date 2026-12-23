"""Deliver editable text and one combined visual attachment on Windows."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
import os
from time import monotonic

from comtypes import COMError
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QMimeData, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication
import win32con
import win32gui
import win32process

from timeline import MARKER, compact_markers, key_for
from visuals import board


@dataclass(frozen=True)
class Editor:
    window: int
    pid: int
    element: tuple
    text_only: bool = False
    inline_image: bool = False


class _GUIThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move", wintypes.HWND), ("caret", wintypes.HWND),
                ("caret_rect", wintypes.RECT)]


def focused_child(window, thread):
    """Return the foreground thread's actual focus, not the window under the mouse."""
    info = _GUIThreadInfo(ctypes.sizeof(_GUIThreadInfo))
    if not ctypes.windll.user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return None
    if info.flags & 0x1E:  # moving, sizing, or in a menu
        raise ValueError("focus is not in the client")
    if not info.active:
        return None  # UI Automation can still have the focused editor.
    if info.active != window:
        raise ValueError("active window changed")
    if info.focus and info.focus != window and not win32gui.IsChild(window, info.focus):
        raise ValueError("focus outside foreground window")
    return info.focus


def native_editor(window, child):
    """Recognize native controls even when their accessibility provider is absent."""
    if not child:
        return None
    name = win32gui.GetClassName(child).lower()
    plain = name == "edit" or name.startswith("windowsforms10.edit.")
    rich = name.startswith(("richedit", "windowsforms10.richedit"))
    if not (plain or rich or name == "scintilla"):
        return None
    if not win32gui.IsWindowEnabled(child) or not win32gui.IsWindowVisible(child):
        raise ValueError("unavailable editor")

    def query(message):
        return win32gui.SendMessageTimeout(child, message, 0, 0, win32con.SMTO_ABORTIFHUNG, 60)[1]

    if name == "scintilla":
        if query(2140):  # SCI_GETREADONLY
            raise ValueError("read-only editor")
        plain = True
    else:
        style = win32gui.GetWindowLong(child, win32con.GWL_STYLE)
        if style & (win32con.ES_PASSWORD | win32con.ES_READONLY) or query(win32con.EM_GETPASSWORDCHAR):
            raise ValueError("protected editor")
        if rich:
            plain = win32gui.GetClassName(window).lower() == "notepad" or bool(
                query(win32con.WM_USER + 90) & 1)  # EM_GETTEXTMODE / TM_PLAINTEXT
    return Editor(window, win32process.GetWindowThreadProcessId(child)[1], ("hwnd", child), plain)


class Focus:
    """Only inspect the focused control's identity and editability, never its text."""

    def __init__(self):
        self.automation = None

    def _focused(self):
        if self.automation is None:
            import comtypes.client
            self.api = comtypes.client.GetModule("UIAutomationCore.dll")
            self.automation = comtypes.client.CreateObject(self.api.CUIAutomation,
                                                           interface=self.api.IUIAutomation)
        return self.automation.GetFocusedElement()

    def _text_state(self, control):
        """Some providers expose a caret and read-only bit but no ValuePattern."""
        readonly = None
        active = False
        try:
            pattern = control.GetCurrentPattern(self.api.UIA_TextPatternId)
            if pattern:
                text = pattern.QueryInterface(self.api.IUIAutomationTextPattern)
                readonly = text.DocumentRange.GetAttributeValue(self.api.UIA_IsReadOnlyAttributeId)
            pattern = control.GetCurrentPattern(self.api.UIA_TextPattern2Id)
            if pattern:
                active = bool(pattern.QueryInterface(self.api.IUIAutomationTextPattern2).GetCaretRange()[0])
        except (OSError, AttributeError, COMError):
            pass
        return readonly, active

    def _editor(self, hwnd, pid, child):
        native = native_editor(hwnd, child)
        try:
            control = self._focused()
        except (OSError, ImportError, COMError):
            return native
        if not control:
            return native
        if control.CurrentIsPassword or not control.CurrentIsEnabled:
            return None
        owner = control.CurrentProcessId
        handle = control.CurrentNativeWindowHandle
        if handle and handle != hwnd and not win32gui.IsChild(hwnd, handle):
            return None
        # WebView and hosted Windows controls can run in a child process.
        if owner != pid and not any(h and win32process.GetWindowThreadProcessId(h)[1] == owner
                                    for h in (child, handle)):
            return None
        api = self.api
        prop = control.GetCurrentPropertyValue
        state = prop(api.UIA_LegacyIAccessibleStatePropertyId) or 0
        if state & 0x20000040:  # STATE_SYSTEM_PROTECTED | STATE_SYSTEM_READONLY
            return None
        value = prop(api.UIA_IsValuePatternAvailablePropertyId)
        if value and prop(api.UIA_ValueIsReadOnlyPropertyId):
            return None
        if native:
            return native
        kind = control.CurrentControlType
        role = (control.CurrentAriaRole or "").lower()
        framework = control.CurrentFrameworkId
        name = (control.CurrentClassName or "").lower()
        edit = kind == api.UIA_EditControlTypeId
        document = kind == api.UIA_DocumentControlTypeId
        # The same ProseMirror surface is a textbox in T3 and a Group in QQ.
        # QQ reports an editable text range, but no active TextPattern2 caret.
        composer = framework in ("Chrome", "Edge", "Gecko") and "prosemirror" in name.split()
        legacy_text = prop(api.UIA_LegacyIAccessibleRolePropertyId) == 42  # ROLE_SYSTEM_TEXT
        # Chat boxes with a suggestion list, Antigravity's for one, call themselves a combobox.
        textbox = role in ("textbox", "searchbox") or legacy_text or (
            role == "combobox" and prop(api.UIA_IsTextEditPatternAvailablePropertyId))
        if not (edit or document or kind in (api.UIA_CustomControlTypeId, api.UIA_GroupControlTypeId,
                                             api.UIA_PaneControlTypeId, api.UIA_ComboBoxControlTypeId)):
            return None
        if name in ("termcontrol", "terminal", "consolewindowclass") or role in ("terminal", "log"):
            return None
        focused = control.CurrentHasKeyboardFocus
        if not (edit and focused and value):
            readonly, caret = self._text_state(control)
            if readonly is True or not (focused or caret):
                return None
            if not edit and not textbox:
                # A page can advertise a writable value even with the focus on
                # its body. Require actual editing support or an active text caret.
                if not (caret and readonly is False or
                        (document or composer) and prop(api.UIA_IsTextEditPatternAvailablePropertyId) and
                        (value or readonly is False)):
                    return None
            elif not (value or readonly is False or prop(api.UIA_IsTextEditPatternAvailablePropertyId)
                      or legacy_text and state & 4):  # focused, writable MSAA text
                return None
        rid = tuple(control.GetRuntimeId() or ())
        if not rid:
            return None
        plain = (name in ("qlineedit", "qplaintextedit", "scintilla") or role == "searchbox" or
                 framework in ("WPF", "XAML", "WinForm") and name in ("textbox", "textedit") or
                 "monaco-mouse-cursor-text" in name.split())
        return Editor(hwnd, owner, rid, plain, inline_image=name == "qtextedit")

    def current(self):
        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return None
            thread, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == os.getpid():
                return None
            child = focused_child(hwnd, thread)
            editor = self._editor(hwnd, pid, child)
            if (editor and hwnd == win32gui.GetForegroundWindow()
                    and child == focused_child(hwnd, thread)):
                return editor
        except Exception:
            # The window or its accessibility provider may disappear mid-query.
            return None


def parts(text, refs, rec):
    """Only two clipboard items at most, even when there are many references."""
    pics = [r for r in refs if r.index is not None and
            (r.token or rec.shots[r.index].pin is not None or r.label.strip() or not r.uncertain)]
    keys = {r.key: key_for(i) for i, r in enumerate(pics)}
    marked = MARKER.sub(lambda m: f"【{keys[m[1]]}】" if m[1] in keys else "", text)
    value = compact_markers(marked)
    payload = [value] if value else []
    if pics:
        selected = [replace(r, key=keys[r.key]) for r in pics]
        payload.append(board(None, selected, rec))
    return payload


def as_mime(part, *, inline_image=False):
    data = QMimeData()
    if isinstance(part, str):
        data.setText(part)
    else:
        raw = QByteArray()
        buf = QBuffer(raw)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        # Low compression keeps each lossless clipboard image quick to encode.
        if not part.save(buf, "PNG", 84):
            raise ValueError("图片编码失败")
        buf.close()
        data.setData("image/png", raw)
        data.setImageData(part)
        if inline_image:
            # Stock QTextEdit accepts images embedded in rich text, but
            # ignores a clipboard bitmap alone. Keep one paste operation.
            data.setHtml('<img src="data:image/png;base64,' + bytes(raw.toBase64()).decode("ascii") + '">')
    return data


class KeyboardInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("stamp", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class InputData(ctypes.Union):
    _fields_ = [("keyboard", KeyboardInput), ("padding", ctypes.c_ubyte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24))]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", InputData)]


def paste_once():
    # Submit a single Ctrl+V chord atomically. No app switching or Enter.
    keys = (Input * 4)()
    for event, vk, flags in zip(keys, (0x11, 0x56, 0x56, 0x11), (0, 0, 2, 2)):
        event.type = 1
        event.data.keyboard.vk = vk
        event.data.keyboard.flags = flags
    return ctypes.windll.user32.SendInput(4, keys, ctypes.sizeof(Input)) == 4


def keys_held():
    # Avoid adding Ctrl+V to a shortcut or mouse drag that is still held.
    return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 16, 17, 18, 91, 92))


class Inserter(QObject):
    finished = Signal(bool, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.focus = Focus()
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.advance)
        self.clear()

    def clear(self):
        self.timer.stop()
        self.active = False
        self.pending = []
        self.target = None
        self.sent = 0
        self.owned = False
        self.needs_image_editor = False
        self.dropped = False
        self.origin = None
        self.reason = ""

    def begin(self, target, payload, origin=None):
        self.clear()
        self.pending = list(payload)
        self.resume(target, origin)

    def resume(self, target, origin=None):
        self.target = target
        self.origin = origin
        self.active = True
        self.owned = False
        self.waiting_sequence = None
        self.needs_image_editor = False
        self.reason = ""
        self.deadline = monotonic() + 2
        self.advance()

    def finish(self, ok, reason=""):
        self.timer.stop()
        self.active = False
        self.reason = reason
        self.finished.emit(ok, self.sent)

    def _retry(self, reason):
        if monotonic() < self.deadline:
            self.timer.start(65)
        else:
            self.finish(False, reason)
        return False

    def _ready(self):
        # Alt and transient accessibility updates can briefly hide the editor.
        # Never follow focus into another window or replace an identified target.
        window = self.origin or (self.target.window if self.target else None)
        if not window:
            self.finish(False, "未检测到输入框")
            return False
        if keys_held():
            return self._retry("请松开快捷键")
        current = self.focus.current()
        if current is None:
            if win32gui.GetForegroundWindow() != window:
                self.finish(False, "输入窗口已切换")
                return False
            return self._retry("未检测到可编辑的输入框")
        if current.window != window or (self.target and current != self.target):
            self.finish(False, "输入焦点已切换")
            return False
        self.target = current
        return True

    def _stage(self, item):
        clip = QApplication.clipboard()
        mime = as_mime(item, inline_image=self.target.inline_image)
        # Encoding a large board may outlast the editor's focus.
        if not isinstance(item, str) and not self._ready():
            return False
        sequence = ctypes.windll.user32.GetClipboardSequenceNumber
        before = sequence()
        if ((self.waiting_sequence is not None and before != self.waiting_sequence)
                or (self.owned and not clip.ownsClipboard())):
            self.finish(False, "剪贴板已切换")
            return False
        clip.setMimeData(mime)
        if not clip.ownsClipboard():
            # Retry a busy clipboard only while its contents are unchanged.
            # Once Ctrl+V has been submitted we never retry that item.
            if sequence() != before:
                self.finish(False, "剪贴板已切换")
                return False
            self.waiting_sequence = before
            return self._retry("剪贴板被占用")
        self.waiting_sequence = None
        self.owned = True
        if not self._ready():
            return False
        if not clip.ownsClipboard():
            self.finish(False, "剪贴板已切换")
            return False
        return True

    def advance(self):
        if not self.active:
            return
        if not self.pending:
            self.finish(True)
            return
        if not self._ready():
            return
        try:
            item = self.pending[0]
            if self.target.text_only:
                if isinstance(item, str) and len(self.pending) > 1:
                    # The letters only make sense alongside the picture.
                    item = MARKER.sub("", item).strip()
                if not isinstance(item, str) or not item:
                    self.needs_image_editor = True
                    self.finish(False)
                    return
            if not self._stage(item):
                return
            if not paste_once():
                self.finish(False, "目标窗口没有接收粘贴快捷键")
                return
            self.pending.pop(0)
            if self.target.text_only:
                # Drop the optional image only once the text has been sent.
                self.dropped = bool(self.pending)
                self.pending.clear()
            self.sent += 1
            self.deadline = monotonic()+2
            # Electron and native editors read the clipboard asynchronously.
            self.timer.start(160 if isinstance(item, str) else 220)
        except Exception:
            self.finish(False, "填入过程被中断")
