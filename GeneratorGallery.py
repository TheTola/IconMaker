"""Image selection, preview and Archive actions for the generator."""

from __future__ import annotations

from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from AppTheme import theme_color, theme_css, theme_manager
from AppTitleBar import ThemedDialog
from Gen2 import IMAGE_EXTS
from ImageSiteDownloads import ImageSiteDownloads


IMAGE_PATH_ROLE = QtCore.Qt.UserRole
IMAGE_SAVED_ROLE = QtCore.Qt.UserRole + 1
IMAGE_NAME_ROLE = QtCore.Qt.UserRole + 2
IMAGE_PROVIDER_ROLE = QtCore.Qt.UserRole + 3
DRAFT_NAME_ROLE = QtCore.Qt.UserRole + 4
PREVIEW_MIME = "application/x-iconforge-preview-path"


def _read_preview(path: Path, limit: int) -> tuple[QtGui.QImage, QtCore.QSize]:
    reader = QtGui.QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if max(size.width(), size.height()) > limit:
        reader.setScaledSize(size.scaled(limit, limit, QtCore.Qt.KeepAspectRatio))
    if reader.transformation() & QtGui.QImageIOHandler.Transformation.TransformationRotate90:
        size.transpose()
    image = reader.read()
    return image, size if size.isValid() else image.size()


class ImagePreview(QtWidgets.QWidget):
    activated = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = QtGui.QPixmap()
        self._drag_path = ""
        self._drag_start: QtCore.QPoint | None = None
        self.setMinimumHeight(106)

    def set_image(self, image: QtGui.QImage, path: str = "") -> None:
        self._image = QtGui.QPixmap.fromImage(image)
        self._drag_start = None
        self._drag_path = path
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton and self._drag_path:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if (self._drag_start is not None and event.buttons() & QtCore.Qt.LeftButton and
                (event.position().toPoint() - self._drag_start).manhattanLength() >=
                QtWidgets.QApplication.startDragDistance()):
            self._drag_start = None
            drag = QtGui.QDrag(self)
            mime = QtCore.QMimeData()
            mime.setData(PREVIEW_MIME, self._drag_path.encode("utf-8"))
            drag.setMimeData(mime)
            drag.setPixmap(self._image.scaled(96, 96, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))
            drag.exec(QtCore.Qt.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        clicked = self._drag_start is not None and self.rect().contains(event.position().toPoint())
        self._drag_start = None
        super().mouseReleaseEvent(event)
        if clicked and event.button() == QtCore.Qt.LeftButton:
            self.activated.emit()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        tile = QtGui.QPixmap(24, 24)
        tile.fill(theme_color("#0b1423"))
        grid = QtGui.QPainter(tile)
        for offset in (0, 12):
            grid.fillRect(offset, offset, 12, 12, theme_color("#111d31"))
        grid.end()
        painter.setBrush(QtGui.QBrush(tile))
        painter.setPen(theme_color("#273348"))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 9, 9)
        if not self._image.isNull():
            target = self.rect().adjusted(9, 9, -9, -9)
            size = self._image.size().scaled(target.size(), QtCore.Qt.KeepAspectRatio)
            target = QtWidgets.QStyle.alignedRect(self.layoutDirection(), QtCore.Qt.AlignCenter, size, target)
            painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
            painter.drawPixmap(target, self._image)


class ImageRow(QtWidgets.QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QtCore.QSize(160, 62)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 1, -1, -2)
        selected = option.state & QtWidgets.QStyle.State_Selected
        focused = option.state & QtWidgets.QStyle.State_HasFocus
        hovered = option.state & QtWidgets.QStyle.State_MouseOver
        painter.setPen(theme_color("#36c9e8") if focused else QtCore.Qt.NoPen)
        painter.setBrush(theme_color("#193344" if selected else "#182335" if hovered else "#0b1423"))
        painter.drawRoundedRect(rect, 8, 8)
        icon = index.data(QtCore.Qt.DecorationRole)
        if icon:
            icon.paint(painter, rect.left() + 7, rect.top() + 7, 44, 44)
        text = rect.adjusted(60, 6, -8, -6)
        painter.setPen(theme_color("#e3ebf5"))
        name = index.data(DRAFT_NAME_ROLE) or index.data(IMAGE_NAME_ROLE)
        painter.drawText(text, QtCore.Qt.AlignTop, painter.fontMetrics().elidedText(
            name, QtCore.Qt.ElideMiddle, text.width()
        ))
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        saved = index.data(IMAGE_SAVED_ROLE)
        painter.setPen(theme_color("#7bd7ea" if saved else "#a9b8ca"))
        detail = f"{index.data(IMAGE_PROVIDER_ROLE)}  ·  {'Saved' if saved else 'Unsaved'}"
        painter.drawText(text, QtCore.Qt.AlignBottom, detail)
        painter.restore()


class DownloaderList(QtWidgets.QListWidget):
    def startDrag(self, _supported_actions: QtCore.Qt.DropActions) -> None:
        item = self.currentItem()
        if item is None:
            return
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()
        mime.setData(PREVIEW_MIME, str(item.data(IMAGE_PATH_ROLE)).encode("utf-8"))
        drag.setMimeData(mime)
        drag.setPixmap(item.icon().pixmap(48, 48))
        drag.exec(QtCore.Qt.CopyAction)


class DownloaderIntake(QtWidgets.QPushButton):
    imageDropped = QtCore.Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("DownloaderIntake")
        self.setAccessibleName("Choose or drop images")
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setMinimumHeight(40)
        self.setAcceptDrops(True)
        self.setText("+   Add images or drop here")
        self.clicked.connect(self._choose_images)

    def _choose_images(self) -> None:
        formats = " ".join("*" + suffix for suffix in sorted(IMAGE_EXTS - {".svg"}))
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Add images", "", f"Images ({formats})",
            options=QtWidgets.QFileDialog.DontUseNativeDialog,
        )
        if files:
            mime = QtCore.QMimeData()
            mime.setUrls([QtCore.QUrl.fromLocalFile(file) for file in files])
            self.imageDropped.emit(mime)

    @staticmethod
    def _accepts(mime: QtCore.QMimeData) -> bool:
        if mime.hasImage() or mime.hasUrls():
            return True
        return mime.hasText() and QtCore.QUrl(mime.text().strip()).scheme().lower() in {"https", "http", "blob"}

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if self._accepts(event.mimeData()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if self._accepts(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        if self._accepts(event.mimeData()):
            self.imageDropped.emit(event.mimeData())
            event.acceptProposedAction()


class ArchiveDropTarget(QtWidgets.QPushButton):
    previewDropped = QtCore.Signal(str)

    def __init__(self) -> None:
        super().__init__("Save to Archive")
        self.setObjectName("ArchiveDropTarget")
        self.setToolTip("Save the selected image or drop a preview here")
        self.setMinimumHeight(38)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasFormat(PREVIEW_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if event.mimeData().hasFormat(PREVIEW_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        if event.mimeData().hasFormat(PREVIEW_MIME):
            self.previewDropped.emit(bytes(event.mimeData().data(PREVIEW_MIME)).decode("utf-8", errors="replace"))
            event.acceptProposedAction()


class GeneratorGallery(QtWidgets.QFrame):
    statusChanged = QtCore.Signal(str)
    imageDropped = QtCore.Signal(object)

    def __init__(self, downloads: ImageSiteDownloads, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.downloads = downloads
        self.downloads.imageSaved.connect(self._on_preview_ready)
        self.setObjectName("Results")
        self.setFixedWidth(304)
        downloads_layout = QtWidgets.QVBoxLayout(self)
        downloads_layout.setContentsMargins(14, 14, 14, 14)
        downloads_layout.setSpacing(10)
        title = QtWidgets.QLabel("Images")
        title.setObjectName("Heading")
        self.count_label = QtWidgets.QLabel()
        self.count_label.setObjectName("Count")
        downloads_header = QtWidgets.QHBoxLayout()
        downloads_header.addWidget(title)
        downloads_header.addStretch(1)
        downloads_header.addWidget(self.count_label)
        downloads_layout.addLayout(downloads_header)
        self.download_intake = DownloaderIntake()
        self.download_intake.imageDropped.connect(self.imageDropped)
        downloads_layout.addWidget(self.download_intake)
        self.empty = QtWidgets.QWidget()
        empty_layout = QtWidgets.QVBoxLayout(self.empty)
        empty_layout.setSpacing(10)
        empty_layout.addStretch()
        art = QtWidgets.QLabel()
        art.setAlignment(QtCore.Qt.AlignCenter)
        art.setPixmap(self._empty_art())
        empty_layout.addWidget(art)
        empty_title = QtWidgets.QLabel("No images yet")
        empty_title.setAlignment(QtCore.Qt.AlignCenter)
        empty_layout.addWidget(empty_title)
        hint = QtWidgets.QLabel("Download an image from a provider or add one from your computer.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        hint.setAlignment(QtCore.Qt.AlignCenter)
        empty_layout.addWidget(hint)
        empty_layout.addStretch()
        downloads_layout.addWidget(self.empty, 1)
        self.preview = ImagePreview()
        self.preview.setCursor(QtCore.Qt.PointingHandCursor)
        self.preview.setToolTip("Open preview")
        self.preview.activated.connect(self._preview_current)
        downloads_layout.addWidget(self.preview, 5)
        self.preview_info = QtWidgets.QLabel()
        self.preview_info.setTextFormat(QtCore.Qt.PlainText)
        self.preview_info.setAlignment(QtCore.Qt.AlignCenter)
        self.preview_info.setObjectName("Muted")
        downloads_layout.addWidget(self.preview_info)
        self.saved_list = DownloaderList()
        self.saved_list.setObjectName("ImageNames")
        self.saved_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.saved_list.setTextElideMode(QtCore.Qt.ElideMiddle)
        self.saved_list.setIconSize(QtCore.QSize(48, 48))
        self.saved_list.setDragEnabled(True)
        self.saved_list.setDragDropMode(QtWidgets.QAbstractItemView.DragOnly)
        self.saved_list.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.saved_list.hide()
        self.saved_list.currentItemChanged.connect(self._show_selected_image)
        self.saved_list.setItemDelegate(ImageRow(self.saved_list))
        self.saved_list.setMouseTracking(True)
        self.saved_list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.saved_list.setMinimumHeight(66)
        self.saved_list.itemActivated.connect(self._open_image_preview)
        self.saved_list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.saved_list.customContextMenuRequested.connect(self._show_image_menu)
        downloads_layout.addWidget(self.saved_list, 4)
        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setAccessibleName("Archive image name without extension")
        self.name_edit.setPlaceholderText("Image name")
        # Accessibility tools can replace the value without emitting textEdited.
        self.name_edit.textChanged.connect(self._edit_name)
        self.name_edit.returnPressed.connect(self._save_current)
        downloads_layout.addWidget(self.name_edit)
        buttons = QtWidgets.QHBoxLayout()
        self.archive_drop_target = ArchiveDropTarget()
        self.archive_drop_target.previewDropped.connect(self._on_archive_drop)
        self.archive_drop_target.clicked.connect(self._save_current)
        buttons.addWidget(self.archive_drop_target, 1)
        self.save_all_button = QtWidgets.QPushButton("Save all")
        self.save_all_button.setMinimumHeight(38)
        self.save_all_button.clicked.connect(self._save_all_to_archive)
        buttons.addWidget(self.save_all_button)
        downloads_layout.addLayout(buttons)
        self._update_actions()

    @staticmethod
    def _empty_art() -> QtGui.QPixmap:
        pixmap = QtGui.QPixmap(112, 90)
        pixmap.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.translate(56, 45)
        for angle, x, y, color in ((-14, -37, -27, "#273348"), (10, -24, -24, "#4b9bb1")):
            painter.save()
            painter.rotate(angle)
            painter.setBrush(theme_color("#0b1423"))
            painter.setPen(QtGui.QPen(theme_color(color), 2))
            painter.drawRoundedRect(x, y, 60, 50, 8, 8)
            painter.setPen(QtGui.QPen(theme_color("#36c9e8"), 2))
            painter.drawEllipse(x + 11, y + 10, 8, 8)
            painter.drawPolyline([QtCore.QPoint(x + dx, y + dy) for dx, dy in (
                (8, 39), (21, 26), (28, 32), (39, 19), (52, 34)
            )])
            painter.restore()
        painter.end()
        return pixmap

    def _edit_name(self, name: str) -> None:
        item = self.saved_list.currentItem()
        if item is not None and not item.data(IMAGE_SAVED_ROLE):
            item.setData(DRAFT_NAME_ROLE, name)

    def _preview_current(self) -> None:
        item = self.saved_list.currentItem()
        if item is not None:
            self._open_image_preview(item)

    def _save_current(self) -> None:
        item = self.saved_list.currentItem()
        if item is not None and not item.data(IMAGE_SAVED_ROLE):
            self._save_selected(item)

    def _status(self, message: str) -> None:
        self.statusChanged.emit(message)

    def _add_result(self, provider: str, path: Path) -> QtWidgets.QListWidgetItem:
        item = QtWidgets.QListWidgetItem()
        item.setData(IMAGE_PATH_ROLE, str(path))
        item.setData(IMAGE_SAVED_ROLE, "")
        item.setData(IMAGE_NAME_ROLE, path.stem)
        item.setData(IMAGE_PROVIDER_ROLE, provider)
        item.setData(DRAFT_NAME_ROLE, path.stem)
        thumbnail, _ = _read_preview(path, 96)
        if not thumbnail.isNull():
            pixmap = QtGui.QPixmap.fromImage(thumbnail).scaled(
                48, 48, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation
            )
            item.setIcon(QtGui.QIcon(pixmap))
        self._update_result_item(item)
        self.saved_list.insertItem(0, item)
        self.saved_list.setCurrentItem(item)
        return item

    def _update_result_item(self, item: QtWidgets.QListWidgetItem) -> None:
        name = str(item.data(IMAGE_NAME_ROLE))
        saved = bool(item.data(IMAGE_SAVED_ROLE))
        item.setText(f"✓ {name}" if saved else f"{name} · Unsaved")
        item.setToolTip("Saved to Archive" if saved else "Double-click to preview and save")

    def unsaved_items(self) -> list[QtWidgets.QListWidgetItem]:
        return [item for index in range(self.saved_list.count())
                if not (item := self.saved_list.item(index)).data(IMAGE_SAVED_ROLE)]

    def _update_actions(self) -> None:
        item = self.saved_list.currentItem()
        unsaved = len(self.unsaved_items())
        self.empty.setVisible(item is None)
        for control in (self.preview, self.preview_info, self.saved_list, self.name_edit, self.archive_drop_target):
            control.setVisible(item is not None)
        saved = item is not None and bool(item.data(IMAGE_SAVED_ROLE))
        self.name_edit.setReadOnly(saved)
        self.archive_drop_target.setText("Saved to Archive" if saved else "Save to Archive")
        self.archive_drop_target.setEnabled(item is not None and not saved)
        self.save_all_button.setVisible(unsaved > 1 or (saved and unsaved > 0))
        self.save_all_button.setText(f"Save all ({unsaved})")
        self.count_label.setText(f"{unsaved} unsaved" if unsaved else
                                 "All saved" if self.saved_list.count() else "")

    def _on_preview_ready(self, provider: str, path_text: str) -> None:
        path = Path(path_text)
        self._add_result(provider, path)
        self._status(f"Image ready from {provider}. Save it to Archive when you are ready.")

    def _on_archive_drop(self, path_text: str) -> None:
        item = next(
            (self.saved_list.item(index) for index in range(self.saved_list.count())
             if self.saved_list.item(index).data(IMAGE_PATH_ROLE) == path_text),
            None,
        )
        if item is None:
            self._status("This image is no longer available.")
            return
        if item.data(IMAGE_SAVED_ROLE):
            self._status("This image is already saved to Icon Images.")
            return
        self._save_selected(item)

    def _save_selected(self, item: QtWidgets.QListWidgetItem) -> None:
        try:
            self._save_item_to_archive(item, item.data(DRAFT_NAME_ROLE))
        except (OSError, RuntimeError, ValueError) as exc:
            self._status(f"Could not save image to Icon Images: {exc}")

    def _show_selected_image(self, current: QtWidgets.QListWidgetItem | None, _previous: QtWidgets.QListWidgetItem | None) -> None:
        self._update_actions()
        if current is None:
            return
        self.name_edit.setText(current.data(DRAFT_NAME_ROLE))
        self.name_edit.setCursorPosition(0)
        path = Path(current.data(IMAGE_PATH_ROLE))
        image, size = _read_preview(path, 640)
        self.preview.set_image(image, str(path) if not image.isNull() else "")
        if image.isNull():
            self.preview_info.setText("Preview unavailable")
            return
        self.preview_info.setText(f"{size.width()} × {size.height()}   ·   {path.suffix[1:].upper()}")

    def _save_item_to_archive(self, item: QtWidgets.QListWidgetItem, name: str) -> Path:
        saved = item.data(IMAGE_SAVED_ROLE)
        if saved:
            return Path(saved)
        destination = self.downloads.save_to_archive(
            Path(item.data(IMAGE_PATH_ROLE)), name,
            auto_name=name == str(item.data(IMAGE_NAME_ROLE)),
        )
        item.setData(IMAGE_SAVED_ROLE, str(destination))
        item.setData(IMAGE_NAME_ROLE, destination.stem)
        item.setData(DRAFT_NAME_ROLE, destination.stem)
        self._update_result_item(item)
        self._update_actions()
        if item is self.saved_list.currentItem():
            self.name_edit.setText(destination.stem)
        if self.downloads.last_metadata_error:
            self._status(f"Saved {destination.name}, but its prompt details could not be stored: "
                         f"{self.downloads.last_metadata_error}")
        else:
            self._status(f"Saved to Archive: {destination.name}")
        return destination

    def _open_image_preview(self, item: QtWidgets.QListWidgetItem) -> None:
        dialog = ThemedDialog("Image preview", self)
        dialog.resize(560, 520)
        layout = dialog.content_layout
        image = ImagePreview(dialog)
        image.setMinimumHeight(340)
        path = Path(item.data(IMAGE_PATH_ROLE))
        decoded, _ = _read_preview(path, 1300)
        image.set_image(decoded)
        layout.addWidget(image, 1)
        if decoded.isNull():
            layout.addWidget(QtWidgets.QLabel("This image could not be previewed."))
        name_label = QtWidgets.QLabel("Image name")
        layout.addWidget(name_label)
        name_edit = QtWidgets.QLineEdit(item.data(DRAFT_NAME_ROLE))
        name_edit.setAccessibleName("Image name")
        name_edit.setEnabled(not bool(item.data(IMAGE_SAVED_ROLE)))
        layout.addWidget(name_edit)
        suffix_label = QtWidgets.QLabel(f"File type: {path.suffix.lower()}")
        suffix_label.setObjectName("Muted")
        layout.addWidget(suffix_label)
        error_label = QtWidgets.QLabel()
        error_label.setStyleSheet(theme_css("color: #ffadad;"))
        error_label.setWordWrap(True)
        error_label.hide()
        layout.addWidget(error_label)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        save_button = QtWidgets.QPushButton("Save to Archive")
        save_button.setEnabled(not bool(item.data(IMAGE_SAVED_ROLE)))
        buttons.addWidget(save_button)
        close_button = QtWidgets.QPushButton("Close")
        close_button.clicked.connect(dialog.reject)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def save() -> None:
            try:
                self._save_item_to_archive(item, name_edit.text())
            except (OSError, RuntimeError, ValueError) as exc:
                error_label.setText(str(exc))
                error_label.show()
                return
            dialog.accept()

        save_button.clicked.connect(save)
        dialog.exec()
        dialog.deleteLater()

    def _show_image_menu(self, position: QtCore.QPoint) -> None:
        item = self.saved_list.itemAt(position)
        if item is None:
            return
        self.saved_list.setCurrentItem(item)
        menu = QtWidgets.QMenu(self)
        menu.addAction("Preview…" if item.data(IMAGE_SAVED_ROLE) else "Preview and rename…", lambda: self._open_image_preview(item))
        if not item.data(IMAGE_SAVED_ROLE):
            menu.addAction("Save to Archive", lambda: self._save_selected(item))
        else:
            destination = Path(item.data(IMAGE_SAVED_ROLE))
            menu.addAction(
                "Open Saved Image",
                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(destination))),
            )
        menu.addAction("Copy Image", lambda: self._copy_image(item))
        menu.exec(self.saved_list.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _copy_image(self, item: QtWidgets.QListWidgetItem) -> None:
        image = QtGui.QImageReader(str(item.data(IMAGE_PATH_ROLE))).read()
        if image.isNull():
            self._status("Could not copy this image.")
            return
        QtWidgets.QApplication.clipboard().setImage(image)
        self._status("Image copied to clipboard.")

    def _save_all_to_archive(self) -> None:
        self.review_unsaved(closing=False)

    def review_unsaved(self, *, closing: bool) -> bool:
        """Only discard items that were present when the review opened."""
        items = self.unsaved_items()
        if not items:
            return True
        title = "Unsaved images" if closing else "Save images to Archive"
        dialog = ThemedDialog(title, self)
        dialog.resize(530, min(580, 204 + len(items) * 78))
        layout = dialog.content_layout
        layout.addWidget(QtWidgets.QLabel(
            "Closing will discard unsaved previews. Save them to keep a copy." if closing
            else "Review each image name before saving."
        ))
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        rows = QtWidgets.QWidget()
        rows_layout = QtWidgets.QVBoxLayout(rows)
        editors: list[tuple[QtWidgets.QListWidgetItem, QtWidgets.QLineEdit, QtWidgets.QLabel]] = []
        for item in items:
            provider = str(item.data(IMAGE_PROVIDER_ROLE))
            suffix = Path(item.data(IMAGE_PATH_ROLE)).suffix.lower()
            row_label = QtWidgets.QLabel(f"{provider} · {suffix}")
            row = QtWidgets.QHBoxLayout()
            thumbnail = QtWidgets.QLabel()
            thumbnail.setPixmap(item.icon().pixmap(42, 42))
            row.addWidget(thumbnail)
            fields = QtWidgets.QVBoxLayout()
            fields.addWidget(row_label)
            name_edit = QtWidgets.QLineEdit(item.data(DRAFT_NAME_ROLE))
            name_edit.setAccessibleName(f"Name for {provider} image")
            fields.addWidget(name_edit)
            result = QtWidgets.QLabel()
            result.setWordWrap(True)
            result.hide()
            fields.addWidget(result)
            row.addLayout(fields, 1)
            rows_layout.addLayout(row)
            editors.append((item, name_edit, result))
        rows_layout.addStretch(1)
        scroll.setWidget(rows)
        layout.addWidget(scroll, 1)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        discard = QtWidgets.QPushButton("Discard")
        if closing:
            discard.clicked.connect(lambda: dialog.done(2))
            buttons.insertWidget(0, discard)
        save_button = QtWidgets.QPushButton("Save to Archive" if len(items) == 1 else "Save all to Archive")
        buttons.addWidget(save_button)
        close_button = QtWidgets.QPushButton("Keep working" if closing else "Close")
        close_button.clicked.connect(dialog.reject)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def save_all() -> None:
            remaining = False
            for item, name_edit, result in editors:
                if item.data(IMAGE_SAVED_ROLE):
                    continue
                try:
                    self._save_item_to_archive(item, name_edit.text())
                except (OSError, RuntimeError, ValueError) as exc:
                    result.setText(str(exc))
                    result.setStyleSheet(theme_css("color: #ffadad;"))
                    result.show()
                    remaining = True
                else:
                    name_edit.setEnabled(False)
                    result.setText("Saved to Archive")
                    result.setStyleSheet(f"color: {theme_manager().colors.success};")
                    result.show()
            if not remaining:
                dialog.accept()

        save_button.clicked.connect(save_all)
        result = dialog.exec()
        dialog.deleteLater()
        remaining = self.unsaved_items()
        if result == 2:
            return all(any(item is original for original in items) for item in remaining)
        return result == QtWidgets.QDialog.Accepted and not remaining
