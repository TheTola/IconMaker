"""Actual-size previews for the selected image on light and dark backgrounds."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets
from PIL.ImageQt import ImageQt

from AppTheme import THEMES
from Gen2 import ICO_MAX_SIZE, render_ico_frames


_PREVIEW_SIZES = (16, 32, 48)
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"


@dataclass(frozen=True)
class _PreviewRequest:
    source: Path
    padding_mode: str
    export_max_size: int
    file_stamp: tuple[int, int]


class _PreviewLoader(QtCore.QObject):
    finished = QtCore.Signal(int, object)

    def render(self, revision: int, request: _PreviewRequest) -> None:
        try:
            frames = render_ico_frames(
                request.source, _PREVIEW_SIZES, padding_mode=request.padding_mode,
                export_max_size=request.export_max_size,
            )
        except Exception:
            frames = None
        self.finished.emit(revision, frames)


class IconPreview(QtWidgets.QWidget):
    backRequested = QtCore.Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._request: _PreviewRequest | None = None
        self._revision = 0
        self._loading = False
        self._loader = _PreviewLoader()
        self._loader.finished.connect(self._show_frames, QtCore.Qt.ConnectionType.QueuedConnection)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._start_render)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        title = QtWidgets.QLabel("Icon preview")
        title.setObjectName("CardTitle")
        scale = QtWidgets.QLabel("Actual size")
        scale.setObjectName("SettingHint")
        heading = QtWidgets.QHBoxLayout()
        heading.addWidget(title, 1)
        heading.addWidget(scale)
        back = QtWidgets.QPushButton("Back to Image")
        back.setCursor(QtCore.Qt.PointingHandCursor)
        back.clicked.connect(self.backRequested)
        heading.addWidget(back)
        layout.addLayout(heading)

        self._content = QtWidgets.QStackedLayout()
        layout.addLayout(self._content, 1)
        self._message = QtWidgets.QLabel("Select an image to preview.")
        self._message.setObjectName("SettingHint")
        self._message.setWordWrap(True)
        self._message.setAlignment(QtCore.Qt.AlignCenter)
        self._content.addWidget(self._message)

        self._comparison = QtWidgets.QWidget()
        self._content.addWidget(self._comparison)
        comparison_layout = QtWidgets.QVBoxLayout(self._comparison)
        comparison_layout.setContentsMargins(0, 0, 0, 0)
        comparison_layout.setSpacing(8)

        sizes = QtWidgets.QHBoxLayout()
        sizes.setContentsMargins(11, 0, 11, 0)
        sizes.setSpacing(0)
        sizes.addSpacing(68)
        for size in _PREVIEW_SIZES:
            caption = self._sample_label()
            caption.setText(f"{size} px")
            caption.setObjectName("SettingHint")
            sizes.addWidget(caption, 1)
        comparison_layout.addLayout(sizes)

        dark = THEMES["Dark"]
        self._samples = [[] for _ in _PREVIEW_SIZES]
        for tone, background, border, ink in (
            ("Light", "#eef3f8", "#cdd9e6", "#294357"),
            ("Dark", dark.window, dark.border, dark.muted),
        ):
            swatch = QtWidgets.QFrame()
            swatch.setObjectName("IconPreviewSwatch")
            swatch.setMinimumHeight(62)
            swatch.setStyleSheet(f"""
                QFrame#IconPreviewSwatch {{
                    background: {background};
                    border: 1px solid {border};
                    border-radius: 10px;
                }}
                QFrame#IconPreviewSwatch QLabel {{
                    background: transparent;
                    color: {ink};
                }}
            """)
            row = QtWidgets.QHBoxLayout(swatch)
            row.setContentsMargins(10, 6, 10, 6)
            row.setSpacing(0)
            tone_label = QtWidgets.QHBoxLayout()
            tone_label.setSpacing(6)
            glyph = QtWidgets.QLabel()
            glyph.setFixedSize(16, 16)
            glyph.setPixmap(QtGui.QPixmap(str(_ASSETS_DIR / f"icon-preview-{tone.lower()}.svg")))
            tone_label.addWidget(glyph)
            tone_label.addWidget(QtWidgets.QLabel(tone), 1)
            label_cell = QtWidgets.QWidget()
            label_cell.setFixedWidth(68)
            label_cell.setLayout(tone_label)
            row.addWidget(label_cell)
            for size, column in zip(_PREVIEW_SIZES, self._samples):
                sample = self._sample_label()
                sample.setAccessibleName(f"{size} px on {tone.lower()} background")
                row.addWidget(sample, 1)
                column.append(sample)
            comparison_layout.addWidget(swatch, 1)

    @staticmethod
    def _sample_label() -> QtWidgets.QLabel:
        label = QtWidgets.QLabel()
        label.setMinimumWidth(_PREVIEW_SIZES[-1])
        label.setAlignment(QtCore.Qt.AlignCenter)
        return label

    def set_source(
        self, source: Path | None, padding_mode: str = "None", export_max_size: int = ICO_MAX_SIZE,
    ) -> None:
        request = None
        if source is not None:
            try:
                stat = source.stat()
            except OSError:
                pass
            else:
                request = _PreviewRequest(
                    source, padding_mode, export_max_size, (stat.st_mtime_ns, stat.st_size),
                )
        if request == self._request:
            return

        self._request = request
        self._revision += 1
        self._timer.stop()
        self._message.setText("Loading preview…" if request else "Select an image to preview.")
        self._content.setCurrentWidget(self._message)
        if request:
            self._timer.start()

    def _start_render(self) -> None:
        if self._loading or self._request is None:
            return
        self._loading = True
        QtCore.QThreadPool.globalInstance().start(
            partial(self._loader.render, self._revision, self._request)
        )

    @QtCore.Slot(int, object)
    def _show_frames(self, revision: int, frames) -> None:
        self._loading = False
        if revision != self._revision:
            if not self._timer.isActive():
                self._start_render()
            return
        if frames is None:
            self._message.setText("Preview unavailable for this image.")
            return
        for frame, column in zip(frames, self._samples):
            pixmap = QtGui.QPixmap.fromImage(ImageQt(frame))
            for sample in column:
                sample.setPixmap(pixmap)
        self._content.setCurrentWidget(self._comparison)
