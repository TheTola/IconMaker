"""Animated startup splash for the main IconForge window."""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from AppAmbient import NightSky
from AppIdentity import apply_qt_application_identity
from AppTheme import THEMES, theme_manager
from PlanetSkies import choose_launch_sky
from SapphireFrame import SapphireFrame, sapphire_outline


ARTWORK_PATH = Path(__file__).resolve().parent / "assets" / "startup-hologram.png"
SWEEP_PATH = ARTWORK_PATH.with_name("startup-hologram-sweep.webp")
CANVAS_WIDTH = 700
CANVAS_HEIGHT = 740
FADE_IN_MS = 220
FADE_OUT_MS = 140
PULSE_PERIOD_MS = 1800


def _smoothstep(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


class StartupSplash(QtWidgets.QWidget):
    firstFrameShown = QtCore.Signal()

    def __init__(self, appearance: str) -> None:
        super().__init__(None, QtCore.Qt.SplashScreen | QtCore.Qt.FramelessWindowHint)
        artwork = QtGui.QPixmap(str(ARTWORK_PATH))
        if artwork.isNull():
            raise FileNotFoundError(f"Startup artwork is unavailable: {ARTWORK_PATH}")

        self._appearance = appearance
        self._sky = NightSky()
        self._frame = SapphireFrame()
        artwork_ratio = max(1.0, self.devicePixelRatioF())
        self._artwork = artwork.scaled(
            round(540 * artwork_ratio),
            round(540 * artwork_ratio),
            QtCore.Qt.KeepAspectRatio,
            QtCore.Qt.SmoothTransformation,
        )
        self._artwork.setDevicePixelRatio(artwork_ratio)
        self._sweep = QtGui.QMovie(str(SWEEP_PATH), parent=self)
        self._clock = QtCore.QElapsedTimer()
        self._started = False
        self._finished = False
        self._main_window: QtWidgets.QWidget | None = None
        self._ready_ms: int | None = None
        self._frame_timer = QtCore.QTimer(self)
        self._frame_timer.setTimerType(QtCore.Qt.PreciseTimer)
        self._frame_timer.setInterval(16)
        self._frame_timer.timeout.connect(self._advance)
        self._paths = self._make_text_paths()

        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        screen = QtWidgets.QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else QtCore.QRect(0, 0, 1280, 800)
        scale = min(1.0, (available.width() - 32) / CANVAS_WIDTH, (available.height() - 32) / CANVAS_HEIGHT)
        self.resize(round(CANVAS_WIDTH * scale), round(CANVAS_HEIGHT * scale))
        self.move(available.center() - self.rect().center())
        self.setWindowOpacity(0.08)
        theme_manager().changed.connect(self.set_appearance)

    @property
    def elapsed_ms(self) -> int:
        return self._clock.elapsed() if self._started else 0

    def set_appearance(self, appearance: str) -> None:
        self._appearance = appearance
        self.update()

    def set_main_window(self, window: QtWidgets.QWidget) -> None:
        self._main_window = window
        self._ready_ms = self.elapsed_ms
        self._advance()

    def abort(self) -> None:
        self._finished = True
        self._frame_timer.stop()
        self.close()

    def _start_sweep(self) -> None:
        if not self._finished and self._sweep.isValid():
            self._sweep.start()

    def _make_text_paths(self) -> tuple[QtGui.QPainterPath, ...]:
        families = set(QtGui.QFontDatabase.families())
        family = next(
            (name for name in ("Bahnschrift", "Segoe UI Variable", "Segoe UI") if name in families),
            QtWidgets.QApplication.font().family(),
        )
        lines = (
            ("POWERING ICON FORGE", 37, QtGui.QFont.DemiBold, 3.5, 570),
            ("ICON GENERATOR", 22, QtGui.QFont.Normal, 5.0, 626),
            ("PREPARING THE FORGE...", 14, QtGui.QFont.Light, 3.0, 670),
        )
        paths: list[QtGui.QPainterPath] = []
        for text, size, weight, spacing, top in lines:
            font = QtGui.QFont(family)
            font.setPixelSize(size)
            font.setWeight(weight)
            font.setLetterSpacing(QtGui.QFont.AbsoluteSpacing, spacing)
            path = QtGui.QPainterPath()
            path.addText(0, 0, font, text)
            bounds = path.boundingRect()
            path.translate(CANVAS_WIDTH / 2 - bounds.center().x(), top - bounds.top())
            paths.append(path)
        return tuple(paths)

    def _show_main(self) -> None:
        if self._main_window is None:
            return
        available = self.screen().availableGeometry()
        size = self._main_window.size().boundedTo(available.size()).expandedTo(self._main_window.minimumSize())
        self._main_window.resize(size)
        center = self.frameGeometry().center()
        x = max(available.left(), min(center.x() - size.width() // 2, available.right() - size.width() + 1))
        y = max(available.top(), min(center.y() - size.height() // 2, available.bottom() - size.height() + 1))
        self._main_window.move(x, y)
        self._main_window.show()
        self._main_window.raise_()
        self._main_window.activateWindow()

    def _advance(self) -> None:
        if not self._started or self._finished:
            return
        elapsed = self.elapsed_ms
        ready_ms = self._ready_ms
        if ready_ms is not None and elapsed - ready_ms >= FADE_OUT_MS:
            self._finished = True
            self._frame_timer.stop()
            self.close()
            QtWidgets.QApplication.instance().setQuitOnLastWindowClosed(True)
            self._show_main()
            return

        fade_in_time = elapsed if ready_ms is None else ready_ms
        opacity = max(0.08, _smoothstep(fade_in_time / FADE_IN_MS))
        if ready_ms is not None:
            opacity *= 1.0 - _smoothstep((elapsed - ready_ms) / FADE_OUT_MS)
        self.setWindowOpacity(opacity)
        self.update()

    def _paint_underglow(self, painter: QtGui.QPainter) -> None:
        phase = max(0, self.elapsed_ms - FADE_IN_MS) / PULSE_PERIOD_MS
        pulse = (1.0 - math.cos(2.0 * math.pi * phase)) / 2.0
        strength = 0.32 + 0.68 * pulse
        spread = 1.0 + 0.18 * pulse

        painter.save()
        painter.translate(CANVAS_WIDTH / 2, 658)
        painter.scale(235 * spread, 66 * spread)
        glow = QtGui.QRadialGradient(QtCore.QPointF(0, 0), 1)
        tint = QtGui.QColor(THEMES[self._appearance].accent)
        for position, alpha in ((0, 108), (0.42, 49), (1, 0)):
            tint.setAlpha(round(alpha * strength))
            glow.setColorAt(position, tint)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QtCore.QRectF(-1, -1, 2, 2))
        painter.restore()

    def _paint_text(self, painter: QtGui.QPainter) -> None:
        colors = THEMES[self._appearance]
        cores = (colors.text, colors.accent_hover, colors.muted)
        glow = QtGui.QColor(colors.accent)
        for index, (path, core) in enumerate(zip(self._paths, cores)):
            glow.setAlpha(24 if self._appearance == "Light" else 32)
            painter.strokePath(path, QtGui.QPen(glow, 8 if index == 0 else 5))
            glow.setAlpha(96 if index == 0 else 58)
            painter.strokePath(path, QtGui.QPen(glow, 2.2 if index == 0 else 1.4))
            painter.fillPath(path, QtGui.QColor(core))

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        painter.scale(self.width() / CANVAS_WIDTH, self.height() / CANVAS_HEIGHT)

        colors = THEMES[self._appearance]
        background = QtGui.QLinearGradient(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT)
        background.setColorAt(0, QtGui.QColor(colors.window))
        background.setColorAt(1, QtGui.QColor(colors.panel))
        if self._appearance == "Dark":
            canvas = QtCore.QRect(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT)
            panel = sapphire_outline(canvas)
            painter.save()
            painter.setClipPath(panel)
            painter.fillRect(canvas, background)
            self._sky.seconds = self.elapsed_ms / 1000
            self._sky.draw(painter, canvas, 0.43)
            self._frame.draw(painter, canvas)
            painter.restore()
        else:
            panel = QtGui.QPainterPath()
            panel.addRoundedRect(QtCore.QRectF(1, 1, CANVAS_WIDTH - 2, CANVAS_HEIGHT - 2), 22, 22)
            painter.fillPath(panel, background)
            painter.setPen(QtGui.QPen(QtGui.QColor(colors.border_strong), 1.4))
            painter.drawPath(panel)

        artwork_size = self._artwork.deviceIndependentSize()
        artwork_origin = QtCore.QPointF((CANVAS_WIDTH - artwork_size.width()) / 2, 23)
        sweep_frame = self._sweep.currentPixmap()
        if sweep_frame.isNull():
            painter.drawPixmap(artwork_origin, self._artwork)
        else:
            painter.drawPixmap(
                QtCore.QRectF(artwork_origin, artwork_size), sweep_frame, QtCore.QRectF(sweep_frame.rect()),
            )
        self._paint_underglow(painter)
        self._paint_text(painter)
        painter.end()

        if not self._started and self.isVisible():
            self._started = True
            self._clock.start()
            self._frame_timer.start()
            QtCore.QTimer.singleShot(0, self.firstFrameShown.emit)
            QtCore.QTimer.singleShot(0, self._start_sweep)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._finished:
            event.ignore()
            return
        self._frame_timer.stop()
        self._sweep.stop()
        try:
            theme_manager().changed.disconnect(self.set_appearance)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(event)


class _ImportWorker(QtCore.QObject):
    loaded = QtCore.Signal(object)
    failed = QtCore.Signal(object)

    @QtCore.Slot()
    def run(self) -> None:
        try:
            import Gen1

            self.loaded.emit(Gen1)
        except BaseException as exc:
            self.failed.emit(exc)


class _StartupCoordinator(QtCore.QObject):
    def __init__(
        self,
        app: QtWidgets.QApplication,
        splash: StartupSplash,
        main_module: object | None,
    ) -> None:
        super().__init__(app)
        self.app = app
        self.splash = splash
        self.main_module = main_module
        self.window: QtWidgets.QWidget | None = None
        self.failure: BaseException | None = None
        self._import_thread: QtCore.QThread | None = None
        self._import_worker: _ImportWorker | None = None
        splash.firstFrameShown.connect(self.start)

    @QtCore.Slot()
    def start(self) -> None:
        if self.main_module is not None:
            QtCore.QTimer.singleShot(0, lambda: self._build_window(self.main_module))
            return
        thread = QtCore.QThread(self)
        worker = _ImportWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.loaded.connect(self._build_window, QtCore.Qt.QueuedConnection)
        worker.failed.connect(self._fail, QtCore.Qt.QueuedConnection)
        worker.loaded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._import_thread = thread
        self._import_worker = worker
        thread.start()

    @QtCore.Slot(object)
    def _build_window(self, module: object) -> None:
        try:
            module._pre_app_setup()
            self.app.setProperty("iconforgeStartupSplashActive", True)
            try:
                self.window = module.MainWindow()
            finally:
                self.app.setProperty("iconforgeStartupSplashActive", False)
            self.app.setWindowIcon(self.window.windowIcon())
            self.splash.set_main_window(self.window)
        except BaseException as exc:
            self._fail(exc)

    @QtCore.Slot(object)
    def _fail(self, exc: BaseException) -> None:
        self.failure = exc
        self.splash.abort()
        self.app.exit(1)


def run_ui(main_module: object | None = None) -> None:
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    apply_qt_application_identity(app)
    theme = theme_manager()
    choose_launch_sky(theme.settings)
    appearance = theme.appearance
    app.setQuitOnLastWindowClosed(False)

    splash = StartupSplash(appearance)
    coordinator = _StartupCoordinator(app, splash, main_module)
    splash.show()
    exit_code = app.exec()
    if coordinator.failure is not None:
        raise coordinator.failure
    raise SystemExit(exit_code)
