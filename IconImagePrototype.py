"""Standalone window for subscription-backed Codex image generation."""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from AppTheme import theme_color, theme_css, theme_manager
from CodexImageService import CodexImageService


IMAGE_REFERENCE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def _dropped_files(mime: QtCore.QMimeData) -> tuple[Path, ...]:
    urls = mime.urls() if mime.hasUrls() else []
    if not urls or not all(url.isLocalFile() for url in urls):
        return ()
    return tuple(Path(url.toLocalFile()) for url in urls)


class ImagePromptEdit(QtWidgets.QPlainTextEdit):
    filesDropped = QtCore.Signal(object)
    dragActive = QtCore.Signal(bool)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if _dropped_files(event.mimeData()):
            event.acceptProposedAction()
            self.dragActive.emit(True)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if _dropped_files(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        self.dragActive.emit(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        files = _dropped_files(event.mimeData())
        if files:
            event.acceptProposedAction()
            self.dragActive.emit(False)
            self.filesDropped.emit(files)
        else:
            super().dropEvent(event)


class ImageDropOverlay(QtWidgets.QWidget):
    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        overlay = theme_color("#080d19")
        overlay.setAlpha(237)
        painter.fillRect(self.rect(), overlay)
        bounds = QtCore.QRectF(self.rect()).adjusted(18, 18, -18, -18)
        painter.setPen(QtGui.QPen(theme_color("#36c9e8"), 2, QtCore.Qt.DashLine))
        painter.setBrush(theme_color("#101d2d"))
        painter.drawRoundedRect(bounds, 18, 18)
        center = bounds.center()
        for offset in (-18, 0, 18):
            icon = QtCore.QRectF(center.x() - 24 + offset, center.y() - 78 + abs(offset) // 3, 48, 48)
            painter.setPen(QtGui.QPen(theme_color("#7bd7ea"), 2))
            painter.setBrush(theme_color("#182b3d"))
            painter.drawRoundedRect(icon, 7, 7)
        painter.setPen(theme_color("#e3ebf5"))
        title_font = painter.font()
        title_font.setPointSize(19)
        title_font.setWeight(QtGui.QFont.DemiBold)
        painter.setFont(title_font)
        painter.drawText(QtCore.QRectF(bounds.left(), center.y() - 5, bounds.width(), 36), QtCore.Qt.AlignCenter, "Add images")
        detail_font = painter.font()
        detail_font.setPointSize(10)
        detail_font.setWeight(QtGui.QFont.Normal)
        painter.setFont(detail_font)
        painter.setPen(theme_color("#a9b8ca"))
        painter.drawText(
            QtCore.QRectF(bounds.left() + 12, center.y() + 34, bounds.width() - 24, 48),
            QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap,
            "Drag PNG or JPEG files here to add them to your prompt",
        )


class ReferenceImageTile(QtWidgets.QFrame):
    removed = QtCore.Signal(object)

    def __init__(self, path: Path, image: QtGui.QImage) -> None:
        super().__init__()
        self.setObjectName("ReferenceImage")
        self.setFixedSize(204, 58)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(7, 7, 5, 7)
        row.setSpacing(6)
        thumbnail = QtWidgets.QLabel()
        thumbnail.setFixedSize(42, 42)
        thumbnail.setAlignment(QtCore.Qt.AlignCenter)
        thumbnail.setPixmap(QtGui.QPixmap.fromImage(image).scaled(
            42, 42, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation,
        ))
        row.addWidget(thumbnail)
        name = QtWidgets.QLabel()
        name.setTextFormat(QtCore.Qt.PlainText)
        name.setText(name.fontMetrics().elidedText(path.name, QtCore.Qt.ElideMiddle, 106))
        name.setToolTip(path.name)
        row.addWidget(name, 1)
        self.remove_button = QtWidgets.QToolButton()
        self.remove_button.setObjectName("RemoveReference")
        self.remove_button.setFixedSize(24, 28)
        self.remove_button.setText("×")
        self.remove_button.setToolTip(f"Remove {path.name}")
        self.remove_button.setAccessibleName(f"Remove {path.name}")
        self.remove_button.clicked.connect(lambda: self.removed.emit(path))
        row.addWidget(self.remove_button)


class PreviewCanvas(QtWidgets.QWidget):
    """Fit the last successful result to the available space without altering the layout."""

    def __init__(self) -> None:
        super().__init__()
        self.image = QtGui.QPixmap()
        self.setAccessibleName("Generated image preview")

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        bounds = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        gradient = QtGui.QRadialGradient(bounds.center(), max(1, self.width() * .56))
        gradient.setColorAt(0, theme_color("#10243e"))
        gradient.setColorAt(1, theme_color("#0b1423"))
        painter.setPen(theme_color("#273348"))
        painter.setBrush(gradient)
        painter.drawRoundedRect(bounds, 14, 14)
        if not self.image.isNull():
            frame = self.rect().adjusted(10, 10, -10, -10)
            size = self.image.size().scaled(frame.size(), QtCore.Qt.KeepAspectRatio)
            painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
            painter.drawPixmap(QtWidgets.QStyle.alignedRect(
                self.layoutDirection(), QtCore.Qt.AlignCenter, size, frame
            ), self.image)
            return

        center = bounds.center()
        grid = QtGui.QColor(theme_manager().colors.accent)
        grid.setAlpha(42)
        painter.setPen(QtGui.QPen(grid, 1.6))
        for x in range(16, self.width() - 12, 22):
            for y in range(16, self.height() - 12, 22):
                if abs(x - center.x()) > 190 or abs(y - center.y()) > 92:
                    painter.drawPoint(x, y)
        painter.translate(center)
        if self.height() >= 146:
            painter.save()
            painter.translate(0, -28)
            scale = min(1.0, (self.height() - 70) / 125)
            painter.scale(scale, scale)
            painter.setPen(QtGui.QPen(theme_color("#4b9bb1"), 1.5))
            painter.setBrush(theme_color("#101827"))
            painter.drawRoundedRect(QtCore.QRectF(-44, -44, 88, 88), 24, 24)
            painter.setPen(QtCore.Qt.NoPen)
            shine = QtGui.QLinearGradient(-30, -28, 24, 30)
            shine.setColorAt(0, theme_color("#7bd7ea"))
            shine.setColorAt(1, theme_color("#4b9bb1"))
            painter.setBrush(shine)
            for x, y, r in ((-5, 4, 26), (18, -18, 10), (23, 21, 5)):
                star = QtGui.QPainterPath(QtCore.QPointF(x, y - r))
                for dx, dy in ((r, 0), (0, r), (-r, 0), (0, -r)):
                    star.quadTo(x, y, x + dx, y + dy)
                painter.drawPath(star)
            painter.restore()
            painter.translate(0, 27)
        else:
            painter.translate(0, -25)
        font = painter.font()
        font.setPixelSize(19)
        font.setWeight(QtGui.QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(theme_color("#e3ebf5"))
        painter.drawText(QtCore.QRectF(-200, 0, 400, 28), QtCore.Qt.AlignCenter, "Create an icon")
        font.setPixelSize(13)
        font.setWeight(QtGui.QFont.Normal)
        painter.setFont(font)
        painter.setPen(theme_color("#a9b8ca"))
        painter.drawText(QtCore.QRectF(-210, 29, 420, 21), QtCore.Qt.AlignCenter,
                         "Square canvas and transparent background by default")


class GenerationActivity(QtWidgets.QWidget):
    """An indeterminate animation: time passes, but no progress is invented."""

    def __init__(self) -> None:
        super().__init__()
        self._clock = QtCore.QElapsedTimer()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)
        self._caption = "Creating your image"
        self.setMinimumHeight(84)

    def start(self) -> None:
        self._clock.start()
        self._caption = "Creating your image"
        self._timer.start()
        self.update()

    def stop(self) -> None:
        self._timer.stop()

    def set_caption(self, caption: str) -> None:
        self._caption = caption
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        bounds = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        background = QtGui.QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        background.setColorAt(0, theme_color("#101827"))
        background.setColorAt(1, theme_color("#101d2d"))
        painter.setPen(QtGui.QPen(theme_color("#273348"), 1))
        painter.setBrush(background)
        painter.drawRoundedRect(bounds, 16, 16)

        seconds = self._clock.elapsed() / 1000 if self._clock.isValid() else 0
        compact = bounds.height() < 144
        scale = 0.3 if compact else min(1.0, (bounds.height() - 82) / 210)
        radius = 91 * scale
        center_y = max(radius + 12, min(bounds.height() * 0.42, bounds.height() - radius - 75))
        center = QtCore.QPointF(52, bounds.center().y()) if compact else QtCore.QPointF(bounds.center().x(), center_y)
        painter.save()
        painter.translate(center)
        painter.rotate(seconds * 28)
        for arc_radius, span, width, color, start in (
            (76, 145, 5, "#36c9e8", 0),
            (61, 100, 4, "#7bb3d0", 165),
            (91, 55, 3, "#53d9df", 290),
        ):
            pen = QtGui.QPen(theme_color(color), max(2, width * scale))
            pen.setCapStyle(QtCore.Qt.RoundCap)
            painter.setPen(pen)
            painter.setBrush(QtCore.Qt.NoBrush)
            scaled_radius = arc_radius * scale
            painter.drawArc(
                QtCore.QRectF(-scaled_radius, -scaled_radius, scaled_radius * 2, scaled_radius * 2),
                start * 16, span * 16,
            )
        painter.restore()

        glow = QtGui.QRadialGradient(center, 48 * scale)
        glow_color = theme_color("#36c9e8")
        glow_color.setAlpha(105 + int(35 * math.sin(seconds * 2)))
        glow.setColorAt(0, glow_color)
        glow_color.setAlpha(0)
        glow.setColorAt(1, glow_color)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, 52 * scale, 52 * scale)
        painter.setPen(QtGui.QPen(theme_color("#dbe5f2"), 2))
        painter.drawLine(QtCore.QPointF(center.x() - 15 * scale, center.y()), QtCore.QPointF(center.x() + 15 * scale, center.y()))
        painter.drawLine(QtCore.QPointF(center.x(), center.y() - 15 * scale), QtCore.QPointF(center.x(), center.y() + 15 * scale))

        painter.setPen(theme_color("#e3ebf5"))
        title_font = painter.font()
        title_font.setPointSize(14)
        title_font.setWeight(QtGui.QFont.DemiBold)
        painter.setFont(title_font)
        title_y = center.y() - 26 if compact else center.y() + radius + 10
        painter.drawText(QtCore.QRectF(12, title_y, self.width() - 24, 26), QtCore.Qt.AlignCenter, self._caption)
        detail_font = painter.font()
        detail_font.setPointSize(10)
        detail_font.setWeight(QtGui.QFont.Normal)
        painter.setFont(detail_font)
        painter.setPen(theme_color("#a9b8ca"))
        painter.drawText(
            QtCore.QRectF(12, title_y + 29, self.width() - 24, 22),
            QtCore.Qt.AlignCenter,
            f"{int(seconds // 60):02}:{int(seconds % 60):02} elapsed  ·  Waiting for Codex",
        )


class IconImagePrototype(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("IconForge · Codex")
        self.resize(720, 680)
        self.setAcceptDrops(True)
        self._theme_style = """
            QWidget { background: #080d19; color: #dbe5f2; font-size: 14px; }
            QFrame#ConnectionCard { background: #101827; border: 1px solid #2b394d; border-radius: 12px; }
            QPlainTextEdit { background: #0b1423; border: 1px solid #273348; border-radius: 9px; padding: 10px; }
            QPlainTextEdit:focus { border-color: #36c9e8; }
            QPushButton { background: #182335; border: 1px solid #2b394d; border-radius: 9px; padding: 9px 14px; }
            QPushButton:hover:enabled { background: #1b3445; }
            QPushButton:disabled { color: #738298; background: #131c2a; border-color: #222d3e; }
            QPushButton#GenerateButton:enabled { background: #23465a; border-color: #4b9bb1; color: #ecfaff; font-weight: 700; }
            QPushButton#GenerateButton:hover:enabled { background: #4856e5; border-color: #6bd7ec; }
            QPushButton:focus { border-color: #36c9e8; }
            QLabel#SectionLabel { font-weight: 600; color: #dbe5f2; }
            QLabel#Progress { color: #a9b8ca; }
            QScrollArea#ReferenceStrip, QWidget#ReferenceContent { background: transparent; border: 0; }
            QFrame#ReferenceImage { background: #101827; border: 1px solid #273348; border-radius: 9px; }
            QFrame#ReferenceImage QLabel { background: transparent; border: 0; }
            QToolButton#RemoveReference { background: transparent; border: 0; color: #a9b8ca; font-size: 14pt; padding: 0; }
            QToolButton#RemoveReference:hover { color: #e3ebf5; }
        """
        self._apply_theme()
        theme_manager().changed.connect(self._apply_theme)
        self._service = CodexImageService(self)
        self._service_start_requested = False
        self._reference_images: dict[Path, ReferenceImageTile] = {}
        self._original_path: Path | None = None
        self._cancel_waiting = False
        self._generation_active = False
        self._close_when_idle = False
        self._force_close = False

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        connection_card = QtWidgets.QFrame()
        connection_card.setObjectName("ConnectionCard")
        connection_row = QtWidgets.QHBoxLayout(connection_card)
        connection_row.setContentsMargins(14, 7, 9, 7)
        self.connection_card = connection_card
        self.connection_row = connection_row
        self.connection_dot = QtWidgets.QLabel("●")
        self.connection_dot.setStyleSheet(theme_css("color: #e4ad62; background: transparent;"))
        connection_row.addWidget(self.connection_dot)
        self.connection_label = QtWidgets.QLabel("Connecting to Codex...")
        self.connection_label.setWordWrap(True)
        self.connection_label.setTextFormat(QtCore.Qt.PlainText)
        self.connection_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.connection_label.setMaximumHeight(50)
        self.connection_label.setStyleSheet("background: transparent;")
        connection_row.addWidget(self.connection_label, 1)

        self.retry_button = QtWidgets.QPushButton("Retry")
        self.retry_button.clicked.connect(self._service.start)
        self.retry_button.hide()
        connection_row.addWidget(self.retry_button)
        self.sign_in_button = QtWidgets.QPushButton("Sign in with ChatGPT")
        self.sign_in_button.setEnabled(False)
        self.sign_in_button.clicked.connect(self._service.sign_in)
        connection_row.addWidget(self.sign_in_button, alignment=QtCore.Qt.AlignRight)
        connection_card.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Maximum)
        layout.addWidget(connection_card)

        self.preview_label = PreviewCanvas()
        self.activity = GenerationActivity()
        self.preview_stack = QtWidgets.QStackedWidget()
        self.preview_stack.addWidget(self.preview_label)
        self.preview_stack.addWidget(self.activity)
        layout.addWidget(self.preview_stack, 1)

        header = QtWidgets.QHBoxLayout()
        prompt_label = QtWidgets.QLabel("Image prompt")
        prompt_label.setObjectName("SectionLabel")
        header.addWidget(prompt_label)
        header.addStretch()
        self.reference_button = QtWidgets.QPushButton("+  Add reference")
        self.reference_button.setToolTip("Choose PNG or JPEG files, or drop them onto the prompt")
        self.reference_button.clicked.connect(self._choose_references)
        header.addWidget(self.reference_button)
        layout.addLayout(header)
        self.reference_scroll = QtWidgets.QScrollArea()
        self.reference_scroll.setObjectName("ReferenceStrip")
        self.reference_scroll.setWidgetResizable(False)
        self.reference_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.reference_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.reference_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.reference_scroll.setFixedHeight(76)
        self.reference_content = QtWidgets.QWidget()
        self.reference_content.setObjectName("ReferenceContent")
        self.reference_layout = QtWidgets.QHBoxLayout(self.reference_content)
        self.reference_layout.setContentsMargins(0, 0, 0, 0)
        self.reference_layout.setSpacing(8)
        self.reference_scroll.setWidget(self.reference_content)
        self.reference_scroll.hide()
        layout.addWidget(self.reference_scroll)
        self.prompt_edit = ImagePromptEdit()
        self.prompt_edit.setAccessibleName("Image prompt")
        self.prompt_edit.setPlaceholderText("Describe the subject, colors and style. For example, a laughing skull in polished silver.")
        self.prompt_edit.setTabChangesFocus(True)
        self.prompt_edit.setMinimumHeight(68)
        self.prompt_edit.setMaximumHeight(104)
        self.prompt_edit.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(key), self.prompt_edit)
            shortcut.setContext(QtCore.Qt.WidgetShortcut)
            shortcut.activated.connect(self._generate)
        self.prompt_edit.textChanged.connect(self._refresh_buttons)
        self.prompt_edit.filesDropped.connect(self._add_reference_images)
        self.prompt_edit.dragActive.connect(self._show_drop_overlay)
        layout.addWidget(self.prompt_edit)

        actions = QtWidgets.QHBoxLayout()
        self.progress_label = QtWidgets.QLabel("Ctrl+Enter to generate")
        self.progress_label.setTextFormat(QtCore.Qt.PlainText)
        self.progress_label.setObjectName("Progress")
        self.progress_label.setWordWrap(True)
        self.progress_label.setMaximumHeight(54)
        self.progress_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        actions.addWidget(self.progress_label, 1)
        self.generate_button = QtWidgets.QPushButton("Generate")
        self.generate_button.setObjectName("GenerateButton")
        self.generate_button.setMinimumWidth(142)
        self.generate_button.setEnabled(False)
        self.generate_button.clicked.connect(self._generate_or_cancel)
        actions.addWidget(self.generate_button)
        layout.addLayout(actions)

        self._service.connectionChanged.connect(self._on_connection)
        self._service.availabilityChanged.connect(self._refresh_buttons)
        self._service.busyChanged.connect(self._on_busy)
        self._service.progress.connect(self._progress)
        self._service.failed.connect(self._on_failed)
        self._service.signInUrl.connect(self._open_sign_in)
        self._service.imageReady.connect(self._on_image_ready)
        self._service.cancellationConfirmed.connect(self._on_cancellation_confirmed)

        self._close_timeout = QtCore.QTimer(self)
        self._close_timeout.setSingleShot(True)
        self._close_timeout.timeout.connect(self._close_after_timeout)
        self.drop_overlay = ImageDropOverlay(self)
        self.drop_overlay.hide()
        QtCore.QTimer.singleShot(0, self.start_service)

    def start_service(self) -> None:
        if self._service_start_requested:
            return
        self._service_start_requested = True
        self._service.start()

    @property
    def service(self) -> CodexImageService:
        return self._service

    @property
    def original_path(self) -> Path | None:
        return self._original_path

    def _apply_theme(self, *_args) -> None:
        self.setStyleSheet(theme_css(self._theme_style))
        if hasattr(self, "connection_dot"):
            color = theme_manager().colors.success if self._service.is_ready else "#e4ad62" if self._service.is_connected else "#e27f88"
            self.connection_dot.setStyleSheet(theme_css(f"color: {color}; background: transparent;"))
        if hasattr(self, "drop_overlay"):
            self.drop_overlay.update()
        if hasattr(self, "activity"):
            self.activity.update()

    def _progress(self, message: str) -> None:
        self.progress_label.setText(message)
        self.progress_label.setToolTip(message)

    def _on_connection(self, message: str) -> None:
        ready = self._service.is_ready
        self.connection_label.setText("Connected to Codex" if ready else message)
        self.connection_label.setToolTip(message)
        color = theme_manager().colors.success if ready else "#e4ad62" if self._service.is_connected else "#e27f88"
        self.connection_dot.setStyleSheet(theme_css(f"color: {color}; background: transparent;"))
        self.sign_in_button.setText("Switch account" if self._service.is_chatgpt_signed_in else "Sign in with ChatGPT")
        self._refresh_buttons()

    def _refresh_buttons(self, *_args) -> None:
        busy = self._service.is_busy
        self.sign_in_button.setVisible(self._service.is_connected)
        self.sign_in_button.setEnabled(self._service.is_connected and not busy)
        self.retry_button.setVisible(not busy and not self._service.is_ready)
        self.reference_button.setEnabled(not busy)
        for tile in self._reference_images.values():
            tile.remove_button.setEnabled(not busy)
        if busy:
            action = "Cancel" if self._generation_active else "Cancel sign-in"
            self.generate_button.setText("Cancelling…" if self._cancel_waiting else action)
            self.generate_button.setEnabled(not self._cancel_waiting)
        else:
            self.generate_button.setText("Generate")
            self.generate_button.setEnabled(
                self._service.is_ready and not busy and bool(self.prompt_edit.toPlainText().strip())
            )

    def _on_busy(self, busy: bool) -> None:
        if busy:
            self._show_drop_overlay(False)
        if not busy:
            self._cancel_waiting = False
            self._generation_active = False
            self.activity.stop()
        self._refresh_buttons()
        if not busy and self._close_when_idle:
            QtCore.QTimer.singleShot(0, self.close)

    def _show_drop_overlay(self, active: bool) -> None:
        if active and not self._service.is_busy:
            self.drop_overlay.setGeometry(self.rect())
            self.drop_overlay.raise_()
            self.drop_overlay.show()
        else:
            self.drop_overlay.hide()

    def _choose_references(self) -> None:
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Add reference images", "", "Images (*.png *.jpg *.jpeg)",
            options=QtWidgets.QFileDialog.DontUseNativeDialog,
        )
        if paths:
            self._add_reference_images(tuple(Path(path) for path in paths))

    def _add_reference_images(self, files: tuple[Path, ...]) -> None:
        if self._service.is_busy:
            self._progress("Finish the current request before adding reference images.")
            return
        errors: list[str] = []
        added = 0
        for source in files:
            try:
                path = source.resolve(strict=True)
            except (OSError, RuntimeError):
                errors.append(f"{source.name}: file not found")
                continue
            if path in self._reference_images:
                continue
            if not path.is_file() or path.suffix.lower() not in IMAGE_REFERENCE_SUFFIXES:
                errors.append(f"{source.name}: PNG or JPEG images only")
                continue
            reader = QtGui.QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.scaled(54, 54, QtCore.Qt.KeepAspectRatio))
            thumbnail = reader.read()
            if thumbnail.isNull():
                errors.append(f"{source.name}: could not read image")
                continue
            tile = ReferenceImageTile(path, thumbnail)
            tile.removed.connect(self._remove_reference_image)
            self.reference_layout.addWidget(tile)
            self._reference_images[path] = tile
            added += 1
        self.reference_content.resize(self.reference_layout.sizeHint())
        self.reference_scroll.setVisible(bool(self._reference_images))
        if errors:
            self._progress("; ".join(errors[:3]) + ("; more files skipped" if len(errors) > 3 else ""))
        elif added:
            self._progress(f"{added} reference image{'s' if added != 1 else ''} added to the prompt.")
        self._refresh_buttons()

    def _remove_reference_image(self, path: Path) -> None:
        if self._service.is_busy:
            return
        tile = self._reference_images.pop(path, None)
        if tile is None:
            return
        tile.hide()
        self.reference_layout.removeWidget(tile)
        tile.deleteLater()
        self.reference_content.resize(self.reference_layout.sizeHint())
        self.reference_scroll.setVisible(bool(self._reference_images))

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if _dropped_files(event.mimeData()) and not self._service.is_busy:
            event.acceptProposedAction()
            self._show_drop_overlay(True)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if _dropped_files(event.mimeData()) and not self._service.is_busy:
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        self._show_drop_overlay(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        files = _dropped_files(event.mimeData())
        self._show_drop_overlay(False)
        if files:
            event.acceptProposedAction()
            self._add_reference_images(files)
        else:
            super().dropEvent(event)

    def _generate_or_cancel(self) -> None:
        if self._service.is_busy:
            self._cancel()
        else:
            self._generate()

    def _generate(self) -> None:
        if self._service.is_busy or not self._service.is_ready or not self.prompt_edit.toPlainText().strip():
            return
        self.activity.start()
        self.preview_stack.setCurrentWidget(self.activity)
        self._generation_active = True
        self._refresh_buttons()
        self._service.generate(self.prompt_edit.toPlainText(), tuple(self._reference_images))
        self._refresh_buttons()

    def _cancel(self) -> None:
        if not self._service.is_busy or self._cancel_waiting:
            return
        self._cancel_waiting = True
        if self.preview_stack.currentWidget() is self.activity:
            self.activity.set_caption("Requesting cancellation")
        self._refresh_buttons()
        self._service.cancel()

    def _open_sign_in(self, url: str) -> None:
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(url)):
            self._progress("Could not open the ChatGPT sign-in page in your browser.")
            self._cancel()

    def _on_failed(self, message: str) -> None:
        self._generation_active = False
        self._progress(message)
        if self.preview_stack.currentWidget() is self.activity:
            self.activity.stop()
            self.preview_stack.setCurrentWidget(self.preview_label)
        self._refresh_buttons()

    def _on_cancellation_confirmed(self) -> None:
        self._progress("Cancellation confirmed.")
        if self.preview_stack.currentWidget() is self.activity:
            self.activity.stop()
            self.preview_stack.setCurrentWidget(self.preview_label)

    def _on_image_ready(self, path: str) -> None:
        reader = QtGui.QImageReader(path)
        image = reader.read()
        if image.isNull():
            self._on_failed(f"Codex returned a file that could not be decoded: {reader.errorString()}")
            return
        pixmap = QtGui.QPixmap.fromImage(image)
        if pixmap.isNull():
            self._on_failed("Codex returned an image that could not be displayed.")
            return
        self._original_path = Path(path)
        self.preview_label.image = pixmap
        self.activity.stop()
        self.preview_stack.setCurrentWidget(self.preview_label)
        self.preview_label.update()
        self._progress(f"Image ready: {image.width()} × {image.height()} pixels.")
        self._refresh_buttons()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "drop_overlay"):
            self.drop_overlay.setGeometry(self.rect())

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._service.is_busy and not self._force_close:
            event.ignore()
            self._close_when_idle = True
            self._cancel()
            self._close_timeout.start(20_000)
            return
        self._close_timeout.stop()
        self._service.shutdown()
        super().closeEvent(event)

    def _close_after_timeout(self) -> None:
        if not self._service.is_busy:
            return
        self._force_close = True
        self._progress("Cancellation was not confirmed; ending the Codex connection.")
        self.close()


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    theme_manager()
    window = IconImagePrototype()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
