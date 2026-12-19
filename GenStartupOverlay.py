"""Theme-aware startup sequence for the image-generator window."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from AppAmbient import NightSky
from AppTheme import THEMES, theme_manager
from SapphireFrame import BEVEL


ARTWORK_PATH = Path(__file__).resolve().parent / "assets" / "startup-loading.png"


def choose_startup_duration_ms() -> int:
    return 1400


def _smoothstep(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


class StartupOverlay(QtWidgets.QWidget):
    """Covers the live generator window until the awakening sequence ends."""

    finished = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget, appearance: str) -> None:
        super().__init__(parent)
        self._artwork = QtGui.QPixmap(str(ARTWORK_PATH))
        self._sky = NightSky()
        self.duration_ms = choose_startup_duration_ms()
        self._appearance = appearance
        self._clock = QtCore.QElapsedTimer()
        self._running = False
        self._fade_opacity = 1.0
        self._frame_timer = QtCore.QTimer(self)
        self._frame_timer.setInterval(33)
        self._frame_timer.timeout.connect(self.update)
        self._end_timer = QtCore.QTimer(self)
        self._end_timer.setSingleShot(True)
        self._end_timer.timeout.connect(self._begin_fade)
        self._fade = QtCore.QPropertyAnimation(self, b"fadeOpacity", self)
        self._fade.setDuration(270)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QtCore.QEasingCurve.InOutCubic)
        self._fade.finished.connect(self._finish)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.sync_geometry()
        parent.installEventFilter(self)
        QtWidgets.QApplication.instance().installEventFilter(self)
        theme_manager().changed.connect(self.set_appearance)

    def get_fade_opacity(self) -> float:
        return self._fade_opacity

    def set_fade_opacity(self, value: float) -> None:
        self._fade_opacity = value
        self.update()

    fadeOpacity = QtCore.Property(float, get_fade_opacity, set_fade_opacity)

    def set_appearance(self, appearance: str) -> None:
        self._appearance = appearance
        self.sync_geometry()
        self.update()

    def sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        title_bar = getattr(parent, "title_bar", None)
        top = 0
        if title_bar is not None:
            layout = parent.layout()
            margin = layout.contentsMargins().top() if layout is not None else 0
            top = max(margin + title_bar.height(), title_bar.y() + title_bar.height())
        top = min(top, parent.height())
        inset = BEVEL if self._appearance == "Dark" else 0
        self.setGeometry(inset, top, parent.width() - 2 * inset, max(0, parent.height() - top - inset))

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        if self._artwork.isNull():
            self._finish()
            return
        self.raise_()
        self.setFocus(QtCore.Qt.OtherFocusReason)
        self._clock.start()
        self._frame_timer.start()
        self._end_timer.start(self.duration_ms - self._fade.duration())

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._frame_timer.stop()
        self._end_timer.stop()
        self._fade.stop()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        parent = self.parentWidget()
        if parent is not None:
            parent.removeEventFilter(self)
        try:
            theme_manager().changed.disconnect(self.set_appearance)
        except (RuntimeError, TypeError):
            pass

    def _begin_fade(self) -> None:
        self._frame_timer.stop()
        self._fade.start()

    def _finish(self) -> None:
        self.stop()
        self.hide()
        parent = self.parentWidget()
        if parent is not None:
            parent.startup_overlay = None
        self.finished.emit()
        self.deleteLater()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        parent = self.parentWidget()
        if watched is parent:
            if event.type() in (QtCore.QEvent.Resize, QtCore.QEvent.Show, QtCore.QEvent.LayoutRequest):
                self.sync_geometry()
                self.raise_()
            return False
        if self._running and isinstance(watched, QtWidgets.QWidget) and watched.window() is parent:
            if event.type() in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease, QtCore.QEvent.ShortcutOverride):
                if (event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_F4
                        and event.modifiers() & QtCore.Qt.AltModifier):
                    parent.close()
                elif event.type() == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Escape, QtCore.Qt.Key_Space):
                    self._finish()
                return True
        return False

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        event.accept()
        if self._running:
            self._finish()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        if self._artwork.isNull():
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        painter.setOpacity(self._fade_opacity)
        width, height = self.width(), self.height()
        light = self._appearance == "Light"
        colors = THEMES[self._appearance]
        accent = QtGui.QColor(colors.accent)
        progress = min(1.0, self._clock.elapsed() / self.duration_ms) if self._running else 0.0
        power = _smoothstep((progress - 0.08) / 0.50)
        awakening = _smoothstep((progress - 0.24) / 0.22) * (1.0 - _smoothstep((progress - 0.70) / 0.22))
        pulse = (math.sin(self._clock.elapsed() * 0.009) + 1.0) / 2.0 if self._running else 0.0

        background = QtGui.QLinearGradient(0, 0, width, height)
        background.setColorAt(0, QtGui.QColor(colors.window))
        background.setColorAt(1, QtGui.QColor(colors.panel))
        painter.fillRect(self.rect(), background)
        if not light:
            self._sky.seconds = self._clock.elapsed() / 1000 if self._running else 0.0
            self._sky.draw(painter, self.rect(), 0.43)

        center = QtCore.QPointF(width / 2, height / 2)
        radius = max(width * 0.48, height * 0.58)
        glow = QtGui.QRadialGradient(center, radius)
        tint = QtGui.QColor(accent)
        for position, alpha in ((0, 34 if light else 49), (0.55, 12 if light else 21), (1, 0)):
            tint.setAlpha(round(alpha * power))
            glow.setColorAt(position, tint)
        painter.fillRect(self.rect(), glow)

        artwork_width = min(width * 0.84, 1550.0)
        artwork_height = artwork_width * self._artwork.height() / self._artwork.width()
        scale = 1.0 + 0.012 * awakening * pulse
        art_rect = QtCore.QRectF(
            center.x() - artwork_width * scale / 2,
            center.y() - artwork_height * scale / 2,
            artwork_width * scale,
            artwork_height * scale,
        )

        if light:
            painter.setPen(QtGui.QPen(QtGui.QColor(colors.border_strong), 1.5))
            backing = QtGui.QColor(THEMES["Dark"].panel)
            backing.setAlpha(238)
            painter.setBrush(backing)
            painter.drawRoundedRect(art_rect.adjusted(-22, -18, 22, 18), 24, 24)

        ring_center = QtCore.QPointF(art_rect.left() + art_rect.width() * 0.17, art_rect.center().y())
        ring_size = min(art_rect.height() * 0.79, height * 0.27)
        painter.save()
        painter.translate(ring_center)
        for index, direction in enumerate((1, -1, 1)):
            painter.save()
            painter.rotate(direction * (progress * (65 + index * 24)))
            pen_color = QtGui.QColor(accent)
            pen_color.setAlpha(round((26 + 64 * power + 35 * awakening * pulse) * (1.0 - index * 0.20)))
            painter.setPen(QtGui.QPen(pen_color, 1.4 if index == 0 else 1.0))
            ring = ring_size * (1.0 + index * 0.22)
            painter.drawArc(QtCore.QRectF(-ring, -ring, 2 * ring, 2 * ring), 24 * 16, (66 + index * 18) * 16)
            painter.drawArc(QtCore.QRectF(-ring, -ring, 2 * ring, 2 * ring), 202 * 16, (45 + index * 18) * 16)
            painter.restore()
        painter.restore()

        painter.save()
        painter.setOpacity(self._fade_opacity * (0.32 + 0.68 * power))
        painter.drawPixmap(art_rect, self._artwork, QtCore.QRectF(self._artwork.rect()))
        painter.restore()

        transparent = QtGui.QColor(accent)
        transparent.setAlpha(0)
        if 0.16 < progress < 0.88:
            scan_fraction = (progress - 0.16) / 0.72
            scan_x = art_rect.left() + art_rect.width() * scan_fraction
            scan = QtGui.QLinearGradient(scan_x - 20, 0, scan_x + 20, 0)
            scan_color = QtGui.QColor(colors.accent_hover)
            scan_color.setAlpha(round(25 + 40 * awakening))
            scan.setColorAt(0, transparent)
            scan.setColorAt(0.5, scan_color)
            scan.setColorAt(1, transparent)
            painter.fillRect(QtCore.QRectF(scan_x - 20, art_rect.top(), 40, art_rect.height()), scan)

        line_y = art_rect.bottom() + min(54.0, height * 0.065)
        line_width = min(width * 0.55, 900.0)
        line = QtGui.QLinearGradient(center.x() - line_width / 2, 0, center.x() + line_width / 2, 0)
        tint.setAlpha(round(35 + 95 * power))
        line.setColorAt(0, transparent)
        line.setColorAt(0.5, tint)
        line.setColorAt(1, transparent)
        painter.fillRect(QtCore.QRectF(center.x() - line_width / 2, line_y, line_width, 2), line)

        for index in range(16):
            angle = index * math.tau / 16 + progress * (0.35 if index % 2 else -0.25)
            orbit_x = ring_center.x() + math.cos(angle) * ring_size * 1.57
            orbit_y = ring_center.y() + math.sin(angle) * ring_size * 1.12
            particle = QtGui.QColor(accent)
            particle.setAlpha(round((13 + 72 * power) * (0.5 + 0.5 * math.sin(index + progress * 16) ** 2)))
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(particle)
            painter.drawEllipse(QtCore.QPointF(orbit_x, orbit_y), 1.5, 1.5)

        painter.end()
