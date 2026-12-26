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
    "bg": "#f6f8fc", "surface": "#ffffff", "raised": "#ffffff", "sunken": "#eef2f9", "text": "#1b2230", "muted": "#5b6577",
    "line": "#dde3ed", "accent": "#2563eb", "accent_text": "#1d4fc4", "on_accent": "#ffffff", "select": "#dbe7fe",
    "hover": "#edf1f8", "danger": "#c22f2f", "ok": "#177a4b", "warn": "#96610a", "doc": "#2563eb", "sheet": "#17834f",
    "slides": "#c2710c", "pdf": "#cf3737", "photo": "#8a46c9", "video": "#c2387d", "audio": "#0d8192", "code": "#5563d6",
    "folder": "#64748b", "file": "#5b6577", "archive": "#5b6577",
}  # fmt: skip
DARK = {
    "bg": "#12151b", "surface": "#1a1e26", "raised": "#222732", "sunken": "#232936", "text": "#e6eaf2", "muted": "#9ca7ba",
    "line": "#2e3542", "accent": "#5b8df6", "accent_text": "#9dbcfb", "on_accent": "#0c1526", "select": "#243a66",
    "hover": "#252b37", "danger": "#f08080", "ok": "#62c795", "warn": "#e2b25c", "doc": "#7aa5f8", "sheet": "#5cc08d",
    "slides": "#e8a550", "pdf": "#f07f7f", "photo": "#bd8cec", "video": "#ee84b4", "audio": "#58c0cf", "code": "#9aa4f4",
    "folder": "#94a3b8", "file": "#9ca7ba", "archive": "#9ca7ba",
}  # fmt: skip
C = dict(LIGHT)  # the colors in use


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


def app_icon() -> QIcon:
    made = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        made.addPixmap(_pixmap("app", "", size, 1.0))
    return made


def is_dark(choice: str) -> bool:
    if choice in ("light", "dark"):
        return choice == "dark"
    return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def apply(app: QApplication, choice: str = "system") -> None:
    C.clear()
    C.update(DARK if is_dark(choice) else LIGHT)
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
    app.setStyleSheet(STYLE % {**C, "arrow": arrow.as_posix()})


STYLE = """
* { font-size: 13px; }
QToolTip { background: %(raised)s; color: %(text)s; border: 1px solid %(line)s; padding: 5px; }
QLabel { background: transparent; }
QLabel[look="title"] { font-size: 21px; font-weight: 500; }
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
QPushButton[look="new"] { background: %(raised)s; border-radius: 15px; padding: 13px 22px 13px 14px; font-weight: 600; font-size: 14px; }
QPushButton[look="new"]:hover { background: %(hover)s; }
QPushButton[look="crumb"] { border: 0; background: transparent; font-size: 18px; padding: 4px 8px; }
QPushButton[look="crumb"]:hover, QPushButton[look="crumb"][drop="true"] { background: %(select)s; }
QToolButton { border: 0; border-radius: 17px; padding: 7px; background: transparent; }
QToolButton:hover { background: %(hover)s; }
QToolButton:focus { background: %(hover)s; }
QToolButton:checked { background: %(select)s; }

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
  background: %(surface)s; border: 1px solid %(line)s; border-radius: 8px; padding: 8px 10px;
  selection-background-color: %(accent)s; selection-color: %(on_accent)s; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: %(accent)s; }
QLineEdit#search { border-radius: 21px; background: %(sunken)s; padding: 11px 14px; border-color: %(sunken)s; font-size: 14px; }
QLineEdit#search:focus { background: %(surface)s; border-color: %(line)s; }
QComboBox::drop-down { border: 0; width: 28px; }
QComboBox::down-arrow { image: url("%(arrow)s"); width: 16px; height: 16px; }
QComboBox QAbstractItemView { background: %(raised)s; border: 1px solid %(line)s; selection-background-color: %(select)s; selection-color: %(text)s; outline: 0; }

QFrame#panel { background: %(surface)s; border: 1px solid %(line)s; border-right: 0; border-bottom: 0; border-top-left-radius: 16px; }
QFrame#details { background: %(surface)s; border: 0; border-left: 1px solid %(line)s; }
QFrame#card { background: %(surface)s; border: 1px solid %(line)s; border-radius: 12px; }
QFrame#card[on="true"] { border-color: %(accent)s; background: %(select)s; }
QFrame#gate { background: %(surface)s; border: 1px solid %(line)s; border-radius: 16px; }
QFrame#picked { background: %(sunken)s; border-radius: 18px; }
QFrame#transfers { background: %(raised)s; border: 1px solid %(line)s; border-radius: 12px; }
QFrame#toast { background: %(text)s; border-radius: 10px; }
QFrame#toast QLabel { color: %(bg)s; }
QFrame#toast QPushButton { color: %(bg)s; background: transparent; border: 0; font-weight: 700; text-decoration: underline; padding: 2px 6px; }
QFrame#editor { background: %(surface)s; border-radius: 8px; }
QFrame#editor QPlainTextEdit, QFrame#editor QTextBrowser { border: 0; border-radius: 0; padding: 14px 18px; }

QTreeView, QListView, QTreeWidget, QScrollArea { background: transparent; border: 0; outline: 0; }
QTreeView#files { background: %(surface)s; }
QTreeView#files::item { height: 45px; border-bottom: 1px solid %(line)s; padding-left: 4px; }
QTreeView#files::item:hover { background: %(hover)s; }
QTreeView#files::item:selected { background: %(select)s; color: %(text)s; }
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
