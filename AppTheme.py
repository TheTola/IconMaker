"""Appearance preference and shared colors for IconForge-owned Qt surfaces."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from AppIdentity import APP_NAME, APP_ORG


THEME_KEY = "appearance/theme"
DEFAULT_APPEARANCE = "Dark"
APPEARANCES = ("Light", "Dark", "System")


@dataclass(frozen=True)
class ThemeColors:
    window: str
    panel: str
    raised: str
    field: str
    border: str
    border_strong: str
    text: str
    muted: str
    faint: str
    accent: str
    accent_hover: str
    accent_soft: str
    selection: str
    selection_hover: str
    selection_text: str
    disabled: str
    danger: str
    success: str
    warning: str
    on_accent: str


THEMES = {
    "Dark": ThemeColors(
        window="#06082b", panel="#101657", raised="#242e92", field="#090e3e",
        border="#4456bd", border_strong="#7c92ff",
        text="#f1f3ff", muted="#c2cbff", faint="#aab7f5",
        accent="#a2b4ff", accent_hover="#d0daff", accent_soft="#2936a4",
        selection="#343fd4", selection_hover="#4856e5", selection_text="#ffffff", disabled="#99a7e3",
        danger="#ff9db8", success="#83e6d6", warning="#ffda93", on_accent="#0a1047",
    ),
    "Light": ThemeColors(
        window="#b9dcf8", panel="#cce7fb", raised="#a8d5f4", field="#c1e2fa",
        border="#78b3da", border_strong="#398fc1",
        text="#153b59", muted="#345f7e", faint="#416a87",
        accent="#00689f", accent_hover="#005789", accent_soft="#a1d5f6",
        selection="#006ba7", selection_hover="#005789", selection_text="#e1f3ff", disabled="#5c819c",
        danger="#a52940", success="#1870b5", warning="#94600b", on_accent="#ffffff",
    ),
}

# Original QSS and painter colors are template keys. Resolve both appearances
# here so a button, a translucent overlay and a painted icon share one palette.
_COLOR_ROLES = {
    "window": "#080d19",
    "panel": "#091323 #0b1323 #0d1729 #101827 #101b30 #111d31 #14233b #162943 #162d44 #17243a #173144 #173745 #18243a",
    "raised": "#101d2d #10243e #132138 #15243a #17263b #172b44 #182335 #182b3d #192c44 #203b56 #244358 #263851 #27486a",
    "field": "#0b1423 #131c2a",
    "border": "#222d3e #263248 #273348 #2b394d #34506b #40516a",
    "border_strong": "#49bfe0 #4aa5bb #4b9bb1 #4ba4cb #4caac4 #53abd4 #5a96ba #5c9abe #5db4cb #5fa0c0 #70b9d9 #7bb3d0 #83b0c7",
    "text": "#d2e0ef #d4deed #d8e9f4 #dbe5f2 #e0ebf8 #e3ebf5 #e4edf8 #e7f6fa #e8eef8 #e9f2fb #eaf4fc #edf7ff #f1f6fd #f2f6fc",
    "muted": "#8fb7cf #99a9bf #a5c3d7 #a9b8ca #b7c5d7 #b7d9ec #b9c9da #c9d6e7",
    "faint": "#8493a8",
    "accent": "#00dcff #36c9e8 #67d4ef #7bd7ea #8bdff0",
    "accent_hover": "#53d9df #6bd7ec #70e4f3 #8be7f3",
    "accent_soft": "#193344 #1b3445 #252d55 #264359",
    "on_accent": "#000000 #071b26",
    "selection": "#164660 #1c314b #23465a #2a627e",
    "selection_hover": "#4856e5",
    "selection_text": "#ecfaff #ffffff",
    "disabled": "#738298 #75849a",
    "danger": "#e27f88 #ff6b76 #ffadad",
    "success": "#4aaee8",
    "warning": "#e4ad62",
}
_COLOR_TO_ROLE = {
    value: role
    for role, values in _COLOR_ROLES.items()
    for value in values.split()
}
_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}\b|rgba?\([^)]*\)")


def _system_appearance() -> str:
    if sys.platform.startswith("win"):
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "Light" if int(value) else "Dark"
        except (OSError, ValueError, TypeError):
            pass
    app = QtWidgets.QApplication.instance()
    if app is not None:
        return "Dark" if app.styleHints().colorScheme() == QtCore.Qt.ColorScheme.Dark else "Light"
    return "Light"


class ThemeManager(QtCore.QObject):
    changed = QtCore.Signal(str)
    preferenceChanged = QtCore.Signal(str)

    def __init__(self, app: QtWidgets.QApplication, settings: QtCore.QSettings) -> None:
        super().__init__(app)
        self.app = app
        self.settings = settings
        stored = str(settings.value(THEME_KEY, DEFAULT_APPEARANCE) or DEFAULT_APPEARANCE)
        self.preference = stored if stored in APPEARANCES else DEFAULT_APPEARANCE
        if not settings.contains(THEME_KEY) or stored != self.preference:
            settings.setValue(THEME_KEY, self.preference)
            settings.sync()
        self.appearance = ""
        self._system = _system_appearance()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._check_system)
        self._timer.start()
        app.styleHints().colorSchemeChanged.connect(self._check_system)
        self._apply()

    @property
    def colors(self) -> ThemeColors:
        return THEMES[self.appearance or self._system]

    def select(self, preference: str) -> None:
        if preference not in APPEARANCES:
            raise ValueError(f"Unsupported appearance: {preference}")
        if self.preference == preference:
            return
        self.preference = preference
        self.settings.setValue(THEME_KEY, preference)
        self.settings.sync()
        self.preferenceChanged.emit(preference)
        self._check_system()
        self._apply()

    def _check_system(self, *_args) -> None:
        self.settings.sync()
        stored = str(self.settings.value(THEME_KEY, DEFAULT_APPEARANCE) or DEFAULT_APPEARANCE)
        preference_changed = stored in APPEARANCES and stored != self.preference
        if preference_changed:
            self.preference = stored
            self.preferenceChanged.emit(stored)
        current = _system_appearance()
        if current != self._system:
            self._system = current
        if preference_changed or self.preference == "System":
            self._apply()

    def _apply(self) -> None:
        effective = self._system if self.preference == "System" else self.preference
        if effective == self.appearance:
            return
        self.appearance = effective
        c = self.colors
        palette = QtGui.QPalette()
        for role, value in (
            (QtGui.QPalette.Window, c.window),
            (QtGui.QPalette.WindowText, c.text),
            (QtGui.QPalette.Base, c.field),
            (QtGui.QPalette.AlternateBase, c.panel),
            (QtGui.QPalette.Text, c.text),
            (QtGui.QPalette.Button, c.raised),
            (QtGui.QPalette.ButtonText, c.text),
            (QtGui.QPalette.ToolTipBase, c.panel),
            (QtGui.QPalette.ToolTipText, c.text),
            (QtGui.QPalette.Highlight, c.selection),
            (QtGui.QPalette.HighlightedText, c.selection_text),
            (QtGui.QPalette.PlaceholderText, c.muted),
            (QtGui.QPalette.Link, c.accent),
            (QtGui.QPalette.LinkVisited, c.accent_hover),
            (QtGui.QPalette.Accent, c.accent),
        ):
            palette.setColor(role, QtGui.QColor(value))
        for role in (QtGui.QPalette.Text, QtGui.QPalette.WindowText, QtGui.QPalette.ButtonText):
            palette.setColor(QtGui.QPalette.Disabled, role, QtGui.QColor(c.disabled))
        self.app.setPalette(palette)
        self.app.setStyleSheet(f"""
            QToolTip {{ background: {c.panel}; color: {c.text}; border: 1px solid {c.border}; padding: 5px; }}
            QMenu {{ background: {c.panel}; color: {c.text}; border: 1px solid {c.border}; padding: 4px; }}
            QMenu::item {{ padding: 6px 16px; }}
            QMenu::item:selected {{ background: {c.selection}; color: {c.selection_text}; }}
            QMenu::item:disabled {{ color: {c.disabled}; }}
            QDialog, QMessageBox {{ background: {c.window}; color: {c.text}; }}
            QDialog QLabel, QMessageBox QLabel {{ color: {c.text}; }}
            QDialog QPushButton, QMessageBox QPushButton {{ background: {c.raised}; color: {c.text}; border: 1px solid {c.border}; border-radius: 6px; padding: 6px 12px; }}
            QDialog QPushButton:hover, QMessageBox QPushButton:hover {{ border-color: {c.accent}; }}
            QDialog QPushButton:disabled, QMessageBox QPushButton:disabled {{ color: {c.disabled}; background: {c.panel}; border-color: {c.border}; }}
            QDialog QLineEdit {{ background: {c.field}; color: {c.text}; border: 1px solid {c.border}; selection-background-color: {c.selection}; selection-color: {c.selection_text}; }}
            QDialog QAbstractItemView, QDialog QComboBox {{ background: {c.field}; color: {c.text}; border: 1px solid {c.border}; selection-background-color: {c.selection}; selection-color: {c.selection_text}; }}
        """)
        self.changed.emit(effective)


_manager: ThemeManager | None = None


def theme_manager() -> ThemeManager:
    global _manager
    app = QtWidgets.QApplication.instance()
    if app is None:
        raise RuntimeError("QApplication must exist before creating the theme manager")
    if _manager is None or _manager.app is not app:
        _manager = ThemeManager(app, QtCore.QSettings(APP_ORG, APP_NAME))
    return _manager


def theme_css(dark_css: str, *, appearance: str | None = None) -> str:
    colors = THEMES[appearance] if appearance else theme_manager().colors

    def replace(match: re.Match[str]) -> str:
        value = match.group()
        if value.startswith("#"):
            role = _COLOR_TO_ROLE.get(value.lower())
            return getattr(colors, role) if role else value
        function, args = value[:-1].split("(", 1)
        parts = [part.strip() for part in args.split(",")]
        if len(parts) not in (3, 4) or not all(part.isdigit() for part in parts[:3]):
            return value
        key = "#" + "".join(f"{int(part):02x}" for part in parts[:3])
        role = _COLOR_TO_ROLE.get(key)
        if not role:
            return value
        rgb = QtGui.QColor(getattr(colors, role)).getRgb()[:3]
        parts[:3] = map(str, rgb)
        return f"{function}({', '.join(parts)})"

    return _COLOR_PATTERN.sub(replace, dark_css)


def theme_color(dark_color: str) -> QtGui.QColor:
    role = _COLOR_TO_ROLE.get(dark_color.lower())
    return QtGui.QColor(getattr(theme_manager().colors, role) if role else dark_color)
