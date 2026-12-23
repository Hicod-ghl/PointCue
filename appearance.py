"""Two palettes, one meaning each. Mint is PointCue itself. Vermilion is anything you marked."""
import ctypes
from dataclasses import dataclass
from string import Template

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Theme:
    title: str
    dark: bool
    base: str
    panel: str
    soft: str
    line: str
    ink: str
    muted: str
    subtle: str
    accent: str
    tint: str
    primary: str
    primaryHover: str
    onPrimary: str
    mark: str
    markSoft: str
    markInk: str
    alert: str
    alertBg: str
    wave: str
    # The controls that float over other people's windows.
    shell: str
    onShell: str
    rim: str
    eye: str
    red: str
    amber: str
    trail: str = "#74F0C2"
    # A theme may also change what the capsule is made of, and how it speaks.
    material: str = "bubble"
    call: str = "#74F0C2"
    voice: tuple = ()
    # Tint and strength of the shadow under the controls that float.
    shade: tuple = ("#030907", 1.)


NIGHT = Theme("深色", True, "#141816", "#1C2220", "#252C29", "#303835",
              "#EFF4F1", "#9AA8A2", "#56625D", "#74F0C2", "#1F3B31",
              "#74F0C2", "#98F7D5", "#0D1C16", "#EE4D2A", "#40251D", "#FF9276",
              "#FFC65E", "#3B3120", "#4B5752",
              "#131715", "#F1F6F3", "#2EFFFFFF", "#74F0C2", "#FF5B3D", "#FFC65E")
DAY = Theme("浅色", False, "#F5F7F5", "#FFFFFF", "#E8ECE9", "#DCE2DE",
            "#141816", "#61706A", "#A6B2AC", "#0B7F5C", "#D6F5E8",
            "#141816", "#2B3531", "#FFFFFF", "#E8482A", "#FCE1D9", "#BE3A1D",
            "#8D5300", "#FFEDCB", "#B7C3BD",
            "#FFFFFF", "#141816", "#26131715", "#131715", "#E8482A", "#A86200")
# A homage to a certain reincarnated slime. The body borrows its blue, the window its black coat
# and navy lining, a waiting capsule its golden eyes. Marks stay vermilion so pictures mean the same to every reader.
SLIME = Theme("史莱姆", True, "#12161F", "#1A2130", "#243048", "#30405E",
              "#EAF5FB", "#94A9C4", "#50627F", "#A5D8F6", "#21405F",
              "#A5D8F6", "#CCE9F6", "#14264A", "#EE4D2A", "#40251D", "#FF9276",
              "#F0CB5A", "#3A3322", "#4B5D7C",
              "#A5D8F6", "#17305E", "#00FFFFFF", "#17305E", "#E23F1F", "#7A5200", "#A5D8F6",
              "slime", "#F2CF63",
              (("识别中", "解析中"), ("处理中", "解析中"), ("已填入", "告。已填入"), ("只填了文字", "告。只填了文字"), ("已复制图文", "告。已复制图文"),
               ("已复制文字", "告。已复制文字"), ("点击填入", "问。点此填入？"), ("点击继续", "问。继续填入？"),
               ("点击复制", "问。点此复制？"), ("麦克风不可用", "告。麦克风不可用"), ("没听到声音", "告。无声")),
              ("#1C3F6E", .5))
THEMES = {"night": NIGHT, "day": DAY, "slime": SLIME}
MODES = {"compact": "轻巧胶囊", "cursor": "光标跟随", "timeline": "时间线"}

# Noto Sans SC ships with Windows 11. It has no 600 instance, so use 500 and 700 only.
FAMILIES = ["Noto Sans SC", "Microsoft YaHei UI"]


def look(widget):
    return getattr(widget.window(), "theme", NIGHT)


def stylesheet(theme):
    return _SHEET.substitute(vars(theme), families=", ".join(f'"{name}"' for name in FAMILIES))


def dress_window(widget, theme, popup=False, plain=False):
    """Match the native caption, border and corners to the surface below them."""
    if QApplication.platformName() != "windows":
        return

    def paint(attribute, value):
        value = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(widget.winId())), attribute,
                                                   ctypes.byref(value), 4)

    def bgr(color):
        c = QColor(color)
        return c.red() | c.green() << 8 | c.blue() << 16

    paint(20, int(theme.dark))
    paint(34, bgr(theme.line))
    if popup:
        paint(33, 2)
    else:
        paint(35, bgr(theme.base))
        paint(36, bgr(theme.muted))
    if plain:
        # The header already carries the logo and name. Alt+Tab and the taskbar keep both.
        options = (ctypes.c_uint*2)(3, 3)
        ctypes.windll.uxtheme.SetWindowThemeAttribute(ctypes.c_void_p(int(widget.winId())), 1, options, 8)


_SHEET = Template("""
QWidget { font-family: $families; color: $ink; font-size: 13px; }
QMenu { background: $panel; color: $ink; padding: 7px; border: none; }
QMenu::item { padding: 8px 30px 8px 28px; border-radius: 7px; }
QMenu::item:selected { background: $soft; }
QMenu::item:disabled { color: $muted; }
QMenu::separator { height: 1px; background: $line; margin: 6px 12px; }
QToolTip { background: #131715; color: #F1F6F3; border: none; padding: 7px 9px; }
QWidget#root, QDialog { background: $base; }
QFrame#bar, QFrame#foot, QFrame#reading, QFrame#stage { background: $base; border: none; }
QFrame#playback { background: $panel; border: none; border-radius: 14px; }
QFrame#hair { background: $line; border: none; }
QLabel { background: transparent; }
QLabel#brand { font-size: 17px; font-weight: 700; }
QLabel#title { font-size: 13px; font-weight: 500; }
QLabel#small, QLabel#tag { color: $muted; font-size: 12px; }
QLabel#clock { color: $muted; font-size: 12px; }
QLabel#empty { color: $muted; font-size: 14px; }
QFrame#panel { background: $panel; border: none; }
QFrame#card { background: transparent; border: none; }
QPushButton { background: $soft; font-weight: 500; border: none; padding: 0 15px; border-radius: 10px; min-height: 36px; }
QPushButton:hover { background: $line; }
QPushButton:disabled { color: $subtle; }
QPushButton#main { color: $onPrimary; background: $primary; min-height: 40px; padding: 0 22px; }
QPushButton#main:hover { background: $primaryHover; }
QPushButton#main:disabled { background: $soft; color: $subtle; }
QPushButton#link, QPushButton#tool, QPushButton#danger { background: transparent; color: $muted; padding: 0 9px; min-height: 30px; border-radius: 8px; font-weight: 500; }
QPushButton#link:hover, QPushButton#tool:hover { background: $soft; color: $ink; }
QPushButton#tool:checked { background: $soft; }
QPushButton#danger:hover { color: $markInk; background: $markSoft; }
QPushButton#approve { background: $alertBg; color: $alert; padding: 0 12px; min-height: 28px; border-radius: 8px; }
QPushButton#play { background: $primary; min-height: 40px; padding: 0; border-radius: 20px; }
QPushButton#play:hover { background: $primaryHover; }
QPushButton#play:disabled { background: $soft; }
QPlainTextEdit { background: transparent; border: none; font-weight: 500; selection-background-color: $tint; selection-color: $ink; }
QLineEdit { background: transparent; border: none; border-radius: 7px; padding: 3px 5px; min-height: 24px; font-size: 16px; font-weight: 500; selection-background-color: $tint; selection-color: $ink; }
QLineEdit:hover, QLineEdit:focus { background: $soft; }
QScrollArea, QWidget#grid { background: transparent; border: none; }
QScrollBar { border: 0; background: transparent; }
QScrollBar:vertical { width: 6px; }
QScrollBar:horizontal { height: 6px; }
QScrollBar::handle { background: $subtle; border-radius: 3px; min-height: 25px; min-width: 25px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar { border: none; background: transparent; }
QProgressBar::chunk { background: $accent; }
""")
