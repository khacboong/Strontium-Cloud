"""Colors, icons and the style sheet. The icons are the ones the browser version uses."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from .config import config_dir

WEB = Path(__file__).parent.parent / "web"
ICONS: dict[str, str] = json.loads((WEB / "icons.json").read_text("utf-8"))

LIGHT = {
    "bg": "#eef1ef", "surface": "#ffffff", "raised": "#ffffff", "sunken": "#e6ebe8", "text": "#16211d", "muted": "#566460",
    "line": "#d5dcd8", "hover": "#f0f3f1", "rail": "#14201c", "rail_text": "#a9bab3", "danger": "#b3261e", "ok": "#17784a",
    "warn": "#8f5a06", "doc": "#2f63c9", "sheet": "#1b7d4c", "slides": "#b4600c", "pdf": "#c23434", "photo": "#8442bd",
    "video": "#b83478", "audio": "#0c7888", "code": "#5059c4", "file": "#566460", "archive": "#566460",
}  # fmt: skip
DARK = {
    "bg": "#0f1513", "surface": "#161e1b", "raised": "#1f2926", "sunken": "#232d2a", "text": "#e5ece9", "muted": "#9baaa4",
    "line": "#2c3733", "hover": "#1e2724", "rail": "#0a0f0d", "rail_text": "#93a49d", "danger": "#f2897f", "ok": "#65c896",
    "warn": "#e0b060", "doc": "#82a9f4", "sheet": "#63c491", "slides": "#e6a656", "pdf": "#f08383", "photo": "#c093ea",
    "video": "#ea87b4", "audio": "#5fc0ce", "code": "#a1a9f2", "file": "#9baaa4", "archive": "#9baaa4",
}  # fmt: skip
COLORS = {"green": "#0b7a5c", "blue": "#2563c9", "violet": "#6d4bd1", "red": "#c03050", "orange": "#b4560f", "slate": "#475a66"}


def _parts(color: str) -> list[float]:
    return [int(color[i : i + 2], 16) for i in (1, 3, 5)]


def _hex(rgb: list[float]) -> str:
    return "#" + "".join(f"{round(v):02x}" for v in rgb)


def _mix(a: list[float], b: list[float], share: float) -> list[float]:
    return [x * share + y * (1 - share) for x, y in zip(a, b, strict=True)]


def _contrast(a: list[float], b: list[float]) -> float:
    def light(rgb: list[float]) -> float:
        r, g, b = (v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def mixed(color: str, share: float, onto: str = "surface") -> str:
    """A light tint, for example behind an icon."""
    return _hex(_mix(_parts(C.get(color, color)), _parts(C.get(onto, onto)), share))


def shades(color: str, dark: bool) -> dict[str, str]:
    """Any color works: it is made darker or lighter until text in it can be read. web/theme.js does the same."""
    picked, surface = _parts(COLORS.get(color, color)), _parts((DARK if dark else LIGHT)["surface"])

    def fit(back: list[float], need: float, towards: list[float]) -> list[float]:
        for step in range(20):
            made = _mix(picked, towards, 1 - step / 20)
            if _contrast(made, back) >= need:
                return made
        return towards

    accent = fit(surface, 7 if dark else 5, [255] * 3 if dark else [0] * 3)
    return {
        "accent": _hex(accent), "accent_text": _hex(accent), "folder": _hex(accent), "on_accent": "#0a1512" if dark else "#ffffff",
        "select": _hex(_mix(accent, surface, 0.22 if dark else 0.14)), "rail_accent": _hex(fit(_parts(LIGHT["rail"]), 7, [255] * 3)),
    }  # fmt: skip


C = {**LIGHT, **shades("green", False)}  # the colors in use


def pixmap(name: str, color: str = "text", size: int = 20) -> QPixmap:
    return _pixmap(name, C.get(color, color), size, QApplication.instance().devicePixelRatio())


@lru_cache(maxsize=1000)
def _pixmap(name: str, color: str, size: int, ratio: float) -> QPixmap:
    if name == "app":
        svg = (WEB / "logo.svg").read_text("utf-8")
    else:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>'
        )
    out = QPixmap(round(size * ratio), round(size * ratio))
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(svg.replace("currentColor", color).encode())).render(painter, QRectF(out.rect()))
    painter.end()
    out.setDevicePixelRatio(ratio)
    return out


def icon(name: str, color: str = "text", size: int = 20) -> QIcon:
    made = QIcon(pixmap(name, color, size))
    made.addPixmap(pixmap(name, "muted", size), QIcon.Mode.Disabled)
    return made


def logo(name: str) -> QIcon:
    """Google's or Microsoft's own mark, in its own colors."""
    made = QPixmap(72, 72)
    made.fill(Qt.GlobalColor.transparent)
    painter = QPainter(made)
    QSvgRenderer(str(WEB / f"{name}.svg")).render(painter)
    painter.end()
    return QIcon(made)


def app_icon() -> QIcon:
    made = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        made.addPixmap(_pixmap("app", "", size, 1.0))
    return made


def is_dark(choice: str) -> bool:
    if choice in ("light", "dark"):
        return choice == "dark"
    return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def apply(app: QApplication, choice: str = "system", color: str = "green") -> None:
    dark = is_dark(choice)
    C.clear()
    C.update({**(DARK if dark else LIGHT), **shades(color, dark)})
    app.setStyle("Fusion")
    palette = QPalette()
    for role, key in (
        ("Window", "bg"), ("Base", "surface"), ("AlternateBase", "sunken"), ("Button", "surface"), ("Text", "text"),
        ("WindowText", "text"), ("ButtonText", "text"), ("Highlight", "accent"), ("HighlightedText", "on_accent"),
        ("ToolTipBase", "raised"), ("ToolTipText", "text"), ("PlaceholderText", "muted"), ("Link", "accent_text"),
    ):  # fmt: skip
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(C[key]))
    app.setPalette(palette)
    # A style sheet can only take the arrow of a drop-down list from a file.
    arrow = config_dir() / f"arrow-{C['muted'][1:]}.png"
    _pixmap("down", C["muted"], 32, 1.0).save(str(arrow))
    app.setStyleSheet(STYLE % {**C, "arrow": arrow.as_posix(), "box": f"rgba({QColor(C['accent']).red()}, {QColor(C['accent']).green()}, {QColor(C['accent']).blue()}, 40)"})


STYLE = """
* { font-size: 13px; }
QToolTip { background: %(raised)s; color: %(text)s; border: 1px solid %(line)s; padding: 5px; }
QLabel { background: transparent; }
QLabel[look="title"] { font-size: 23px; font-weight: 700; }
QLabel[look="heading"] { font-size: 16px; font-weight: 600; }
QLabel[look="strong"] { font-weight: 600; }
QLabel[look="muted"] { color: %(muted)s; }
QLabel[look="error"] { color: %(danger)s; }
QLabel[look="code"] { font-family: Consolas, "SF Mono", Menlo, monospace; font-size: 16px; font-weight: 600; }
QLabel[look="pill"], QLabel[look="pill-ok"], QLabel[look="pill-bad"], QLabel[look="pill-warn"] {
  background: %(sunken)s; color: %(muted)s; border-radius: 9px; padding: 2px 9px; font-size: 12px; font-weight: 600; }
QLabel[look="pill-ok"] { color: %(ok)s; } QLabel[look="pill-bad"] { color: %(danger)s; } QLabel[look="pill-warn"] { color: %(warn)s; }

QPushButton { background: %(surface)s; border: 1px solid %(line)s; border-radius: 8px; padding: 8px 14px; }
QPushButton:hover { background: %(hover)s; }
QPushButton:focus { border-color: %(accent)s; }
QPushButton:disabled { color: %(muted)s; }
QPushButton[look="primary"] { background: %(accent)s; color: %(on_accent)s; border-color: %(accent)s; font-weight: 600; }
QPushButton[look="primary"]:disabled { background: %(sunken)s; color: %(muted)s; border-color: %(line)s; }
QPushButton[look="danger"] { color: %(danger)s; }
QPushButton[look="link"] { border: 0; background: transparent; color: %(accent_text)s; padding: 4px 0; text-align: left; }
QPushButton[look="crumb"] { border: 0; background: transparent; color: %(muted)s; padding: 2px 7px 2px 0; }
QPushButton[look="tool"] { padding: 6px 11px; }
QPushButton[look="page"] { border: 0; background: transparent; text-align: left; padding: 9px 10px; }
QPushButton[look="page"]:hover { background: %(sunken)s; }
QPushButton[look="page"]:checked { background: %(select)s; color: %(accent)s; font-weight: 600; }
QPushButton[look="theme"] { padding: 8px; text-align: left; border: 2px solid %(line)s; border-radius: 12px; }
QPushButton[look="theme"]:checked { border-color: %(accent)s; }
QPushButton[look="crumb"]:hover { color: %(accent)s; }
QToolButton { border: 0; border-radius: 8px; padding: 7px; background: transparent; }
QToolButton:hover { background: %(hover)s; }
QToolButton:focus { background: %(hover)s; }
QToolButton:checked { background: %(select)s; }

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
  background: %(surface)s; border: 1px solid %(line)s; border-radius: 8px; padding: 8px 10px;
  selection-background-color: %(accent)s; selection-color: %(on_accent)s; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: %(accent)s; }
QLineEdit#search { background: %(sunken)s; border-color: %(sunken)s; }
QLineEdit#search:focus { background: %(surface)s; border-color: %(accent)s; }
QComboBox::drop-down { border: 0; width: 28px; }
QComboBox::down-arrow { image: url("%(arrow)s"); width: 16px; height: 16px; }
QComboBox QAbstractItemView { background: %(raised)s; border: 1px solid %(line)s; selection-background-color: %(select)s; selection-color: %(text)s; outline: 0; }

QFrame#rail { background: %(rail)s; }
QFrame#rail QToolButton { color: %(rail_text)s; font-size: 11px; font-weight: 600; border-radius: 10px; padding: 7px 2px 6px; }
QFrame#rail QToolButton:hover, QFrame#rail QToolButton:focus { background: rgba(255, 255, 255, 18); color: #ffffff; }
QFrame#rail QToolButton:checked, QFrame#rail QToolButton[drop="true"] { background: rgba(255, 255, 255, 34); color: #ffffff; }
QFrame#panel { background: %(surface)s; border: 0; border-left: 1px solid %(line)s; }
QFrame#tools { border: 0; border-bottom: 1px solid %(line)s; }
QFrame#switch { background: %(sunken)s; border-radius: 8px; }
QFrame#switch QToolButton { border-radius: 6px; padding: 5px 7px; }
QFrame#switch QToolButton:checked { background: %(surface)s; }
QFrame#dock { background: %(rail)s; border-radius: 12px; }
QFrame#dock QLabel { color: #ffffff; font-weight: 600; }
QFrame#dock QPushButton { background: transparent; border: 0; color: #ffffff; padding: 8px 10px; }
QFrame#dock QPushButton:hover, QFrame#dock QPushButton:focus { background: rgba(255, 255, 255, 34); }
QFrame#details { background: %(surface)s; border: 0; border-left: 1px solid %(line)s; }
QFrame#card { background: %(surface)s; border: 1px solid %(line)s; border-radius: 12px; }
QFrame#card[on="true"] { border-color: %(accent)s; background: %(select)s; }
QFrame#gate { background: %(surface)s; border: 1px solid %(line)s; border-radius: 16px; }
QFrame#transfers { background: %(raised)s; border: 1px solid %(line)s; border-radius: 12px; }
QFrame#transfer { background: transparent; border: 0; border-top: 1px solid %(line)s; }
QFrame#box { background: %(box)s; border: 1px solid %(accent)s; border-radius: 3px; }
QFrame#toast { background: %(rail)s; border-radius: 10px; }
QFrame#toast QLabel { color: #ffffff; }
QFrame#toast QPushButton { color: #ffffff; background: transparent; border: 0; font-weight: 700; text-decoration: underline; padding: 2px 6px; }
QFrame#editor { background: %(surface)s; border-radius: 8px; }
QFrame#editor QPlainTextEdit, QFrame#editor QTextBrowser { border: 0; border-radius: 0; padding: 14px 18px; }

QTreeView, QListView, QTreeWidget, QScrollArea { background: transparent; border: 0; outline: 0; }
QTreeView#files::item, QListView::item { background: transparent; border: 0; }
QTreeWidget#side::item { height: 34px; border: 0; }
QTreeWidget#side::item:hover { background: %(hover)s; }
QTreeWidget#side::item:selected { background: %(select)s; color: %(accent_text)s; }
QHeaderView::section { background: %(surface)s; border: 0; border-bottom: 1px solid %(line)s; padding: 9px 6px; font-weight: 600; }
QHeaderView { background: %(surface)s; }

QMenu { background: %(raised)s; border: 1px solid %(line)s; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 8px 28px 8px 12px; border-radius: 6px; }
QMenu::icon { padding-left: 10px; }
QMenu::item:selected { background: %(hover)s; }
QMenu::item:disabled { color: %(muted)s; }
QMenu::separator { height: 1px; background: %(line)s; margin: 6px 0; }
QDialog, QMessageBox { background: %(raised)s; }
QTabWidget::pane { border: 0; border-top: 1px solid %(line)s; }
QTabBar { background: transparent; }
QTabBar::tab { background: transparent; border: 0; border-bottom: 2px solid transparent; padding: 9px 12px; color: %(muted)s; font-weight: 600; }
QTabBar::tab:selected { color: %(accent_text)s; border-bottom-color: %(accent)s; }
QProgressBar { background: %(sunken)s; border: 0; border-radius: 2px; max-height: 5px; min-height: 5px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 2px; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 2px; }
QScrollBar::handle { background: %(line)s; border-radius: 3px; min-height: 36px; min-width: 36px; }
QScrollBar::handle:hover { background: %(muted)s; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { background: transparent; width: 0; height: 0; }
"""
