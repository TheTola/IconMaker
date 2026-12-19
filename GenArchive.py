#!/usr/bin/env python3
"""
GenArchive.py - Archive drawer UI for IconMaker.

Archive = the right-side browser for stored source images.
Archive Storage Root is a separate filesystem concept owned by Gen2/GenOps.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional

from PIL import Image
from PySide6 import QtCore, QtGui, QtWidgets

import Gen2 as eng
from AppTheme import theme_color, theme_css, theme_manager
from AppTitleBar import CustomTitleBar, TITLE_BAR_CSS

if TYPE_CHECKING:
    from IconPreview import IconPreview

COLLAPSED_WIDTH = 44
EXPANDED_WIDTH = 528
PREVIEW_SIZE = 184
THUMB_SIZE = 68
MAX_GRID_COLUMNS = 3
MIN_TILE_WIDTH = 112
EMPTY_ARCHIVE_MESSAGE = "Archive is empty.\nDrop files or folders here to import stored source images."


def _repolish(widget: QtWidgets.QWidget) -> None:
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
    except Exception:
        widget.update()


def _confirm_delete_image(parent: QtWidgets.QWidget, path: Path) -> bool:
    dialog = QtWidgets.QMessageBox(parent)
    dialog.setWindowTitle("Delete Image")
    dialog.setIcon(QtWidgets.QMessageBox.Warning)
    dialog.setText("Are you sure you want to delete this image?")
    dialog.setInformativeText(Path(path).name)
    cancel_button = dialog.addButton("Cancel", QtWidgets.QMessageBox.RejectRole)
    delete_button = dialog.addButton("Delete Image", QtWidgets.QMessageBox.DestructiveRole)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()
    return dialog.clickedButton() is delete_button


def _icon_sizes_text(path_text: str | None) -> str:
    if not path_text or path_text == "Unavailable":
        return "Unavailable"
    path = Path(path_text)
    if not path.is_file():
        return "Not generated"
    try:
        with Image.open(path) as icon:
            if icon.format != "ICO":
                return "Unavailable"
            dimensions = set(icon.ico.sizes())
    except Exception:
        return "Unavailable"
    if not dimensions:
        return "Unavailable"
    # Older ICOs can include extra intermediate frames; the standard range is complete.
    standard_sizes = (8, 16, 24, 32, 48, 64, 96, 128, 256)
    if {(size, size) for size in standard_sizes}.issubset(dimensions):
        return "All"
    return ", ".join(
        str(width) if width == height else f"{width}×{height}"
        for width, height in sorted(dimensions)
    )


@dataclass(slots=True)
class ArchiveEntrySnapshot:
    key: str
    path: Path
    name: str
    signature_size: int
    signature_mtime: float
    changed: bool = True
    image_size_text: str | None = None
    file_type_text: str | None = None
    file_size_text: str | None = None
    image_path_text: str | None = None
    icon_path_text: str | None = None
    icon_sizes_text: str | None = None
    created_text: str | None = None
    modified_text: str | None = None
    thumb_image: QtGui.QImage | None = None
    archive_added_ns: int = 0


class ArchiveHandleButton(QtWidgets.QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setText("Archive")
        self.setCheckable(True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Expanding)

    def sizeHint(self):
        return QtCore.QSize(COLLAPSED_WIDTH, 168)

    def minimumSizeHint(self):
        return self.sizeHint()

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.TextAntialiasing)

        painter.setBrush(QtCore.Qt.NoBrush)
        if self.hasFocus():
            rail = QtCore.QRectF(self.rect()).adjusted(3.5, 3.5, -3.5, -3.5)
            painter.setPen(QtGui.QPen(theme_color("#36c9e8"), 2))
            painter.drawRoundedRect(rail, 8, 8)

        if self.isChecked():
            divider = theme_color("#4b9bb1")
            divider.setAlphaF(0.35)
            painter.setPen(QtGui.QPen(divider, 1))
            seam = self.width() - 0.5
            painter.drawLine(QtCore.QPointF(seam, 12), QtCore.QPointF(seam, self.height() - 12))

        font = painter.font()
        font.setPointSize(9)
        font.setWeight(QtGui.QFont.DemiBold)
        font.setLetterSpacing(QtGui.QFont.AbsoluteSpacing, 1.4)
        painter.setFont(font)
        word_center = self.height() / 2
        arrow_y = word_center
        arrow_x = self.width() - 12
        direction = 1 if self.isChecked() else -1
        chevron = QtGui.QPainterPath(QtCore.QPointF(arrow_x - direction * 3, arrow_y - 5))
        chevron.lineTo(arrow_x + direction * 3, arrow_y)
        chevron.lineTo(arrow_x - direction * 3, arrow_y + 5)
        painter.setBrush(QtCore.Qt.NoBrush)
        chevron_pen = QtGui.QPen(theme_color("#8bdff0"), 1.8)
        chevron_pen.setCapStyle(QtCore.Qt.RoundCap)
        chevron_pen.setJoinStyle(QtCore.Qt.RoundJoin)
        painter.setPen(chevron_pen)
        painter.drawPath(chevron)

        painter.save()
        painter.setPen(theme_color("#d8e9f4"))
        painter.translate(16, word_center)
        painter.rotate(-90)
        painter.drawText(
            QtCore.QRect(-72, -12, 144, 24),
            QtCore.Qt.AlignCenter,
            self.text(),
        )
        painter.restore()


class ArchivePreviewLabel(QtWidgets.QLabel):
    doubleClicked = QtCore.Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ArchivePreviewFrame(QtWidgets.QFrame):
    doubleClicked = QtCore.Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ArchivePropertiesWindow(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Properties")
        self.setModal(False)
        self.setSizeGripEnabled(False)
        self.setObjectName("ArchivePropertiesWindow")
        self.setWindowFlags(QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        chrome = QtWidgets.QFrame()
        chrome.setObjectName("ArchivePropertiesChrome")
        outer.addWidget(chrome)

        chrome_layout = QtWidgets.QVBoxLayout(chrome)
        chrome_layout.setContentsMargins(1, 1, 1, 1)
        chrome_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(chrome, chooser_title="Properties")
        chrome_layout.addWidget(self.title_bar)

        card = QtWidgets.QFrame()
        card.setObjectName("ArchivePropertiesCard")
        chrome_layout.addWidget(card)

        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        heading = QtWidgets.QLabel("Selected Image")
        heading.setObjectName("ArchivePropertiesHeading")
        layout.addWidget(heading)

        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("ArchivePropertiesScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.scroll.viewport().setStyleSheet("background: transparent;")
        scroll_body = QtWidgets.QWidget()
        scroll_body.setObjectName("ArchivePropertiesBody")
        scroll_body.setLayout(grid)
        self.scroll.setWidget(scroll_body)
        layout.addWidget(self.scroll, 1)
        self._grid = grid

        self._property_labels: List[QtWidgets.QLabel] = []
        self._values: Dict[str, QtWidgets.QLabel] = {}
        property_rows = [
            ("Name:", "name"),
            ("Image Size:", "image_size"),
            ("Sizes:", "icon_sizes"),
            ("File Type:", "file_type"),
            ("File Size:", "file_size"),
            ("Image Path:", "image_path"),
            ("Icon Path:", "icon_path"),
            ("Created:", "created"),
            ("Modified:", "modified"),
        ]
        for row, (title, key) in enumerate(property_rows):
            label = QtWidgets.QLabel(title)
            label.setObjectName("ArchivePropertyLabel")
            label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
            label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
            value = QtWidgets.QLabel("")
            value.setObjectName("ArchivePropertyValue")
            value.setWordWrap(True)
            value.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
            value.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
            value.setTextInteractionFlags(
                QtCore.Qt.TextSelectableByMouse | QtCore.Qt.TextSelectableByKeyboard
            )
            grid.addWidget(label, row, 0, QtCore.Qt.AlignTop)
            grid.addWidget(value, row, 1)
            self._property_labels.append(label)
            self._values[key] = value

        self._theme_style = """
            QDialog#ArchivePropertiesWindow {
                background: transparent;
            }
            QFrame#ArchivePropertiesChrome {
                background-color: #0b1323;
                border: 1px solid rgba(75, 164, 203, 0.30);
                border-radius: 14px;
            }
            QFrame#ArchivePropertiesCard {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #132138, stop:1 #0d1729);
                border: 0;
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }
            QLabel#ArchivePropertiesHeading {
                color: #b7d9ec;
                font-size: 14px;
                font-weight: 600;
                padding-bottom: 2px;
            }
            QLabel#ArchivePropertyLabel {
                color: #8fb7cf;
                font-size: 11px;
                font-weight: 500;
                padding-top: 1px;
            }
            QLabel#ArchivePropertyValue {
                color: #e8eef8;
                font-size: 11px;
                background: transparent;
            }
            QScrollArea#ArchivePropertiesScroll {
                background: transparent;
                border: 0;
            }
            QWidget#ArchivePropertiesBody {
                background: transparent;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 7px;
            }
            QScrollBar::handle:vertical {
                background: rgba(153, 169, 191, 0.45);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0;
            }
            """
        self._apply_theme()
        theme_manager().changed.connect(self._apply_theme)
        self._refresh_layout_metrics()

    def _apply_theme(self, *_args) -> None:
        self.setStyleSheet(theme_css(TITLE_BAR_CSS + self._theme_style))

    def set_entry(self, entry: ArchiveEntrySnapshot | None) -> None:
        if entry is None:
            placeholders = {
                "name": "No archive item selected",
                "image_size": "Unavailable",
                "icon_sizes": "Unavailable",
                "file_type": "Unavailable",
                "file_size": "Unavailable",
                "image_path": "Select an archive item to inspect it.",
                "icon_path": "Unavailable",
                "created": "Unavailable",
                "modified": "Unavailable",
            }
            for key, value in placeholders.items():
                self._values[key].setText(value)
            self._refresh_layout_metrics()
            return

        values = {
            "name": entry.name or entry.path.name,
            "image_size": entry.image_size_text or "Unavailable",
            "icon_sizes": entry.icon_sizes_text or "Unavailable",
            "file_type": entry.file_type_text or "Unavailable",
            "file_size": entry.file_size_text or "Unavailable",
            "image_path": entry.image_path_text or str(entry.path),
            "icon_path": entry.icon_path_text or "Unavailable",
            "created": entry.created_text or "Unavailable",
            "modified": entry.modified_text or "Unavailable",
        }
        for key, value in values.items():
            self._values[key].setText(value)
        self._refresh_layout_metrics()

    def _refresh_layout_metrics(self) -> None:
        label_width = max((label.sizeHint().width() for label in self._property_labels), default=92)
        label_width = max(104, label_width + 6)
        value_width = 352
        self._grid.setColumnMinimumWidth(0, label_width)
        self._grid.setColumnMinimumWidth(1, value_width)
        for label in self._property_labels:
            label.setMinimumWidth(label_width)
        for value in self._values.values():
            value.setMinimumWidth(value_width)

        outer_margins = self.layout().contentsMargins()
        card = self.findChild(QtWidgets.QFrame, "ArchivePropertiesCard")
        card_layout = card.layout() if card is not None else None
        card_margins = card_layout.contentsMargins() if card_layout is not None else QtCore.QMargins(12, 12, 12, 12)
        spacing = self._grid.horizontalSpacing()
        total_width = (
            outer_margins.left()
            + outer_margins.right()
            + card_margins.left()
            + card_margins.right()
            + label_width
            + spacing
            + value_width
        )
        self.setFixedWidth(max(500, total_width))

        rows_height = 0
        for label, value in zip(self._property_labels, self._values.values()):
            text_height = value.fontMetrics().boundingRect(
                QtCore.QRect(0, 0, value_width, 10000),
                QtCore.Qt.TextWordWrap,
                value.text(),
            ).height()
            rows_height += max(label.sizeHint().height(), text_height)
        rows_height += self._grid.verticalSpacing() * (len(self._property_labels) - 1)

        heading = self.findChild(QtWidgets.QLabel, "ArchivePropertiesHeading")
        heading_height = heading.sizeHint().height() if heading is not None else 24
        desired_height = 30 + card_margins.top() + card_margins.bottom() + heading_height + 8 + rows_height + 10
        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        max_height = max(340, screen.availableGeometry().height() - 80) if screen else 640
        self.setFixedHeight(min(max(340, desired_height), max_height))


class ArchiveItem(QtWidgets.QFrame):
    clicked = QtCore.Signal(Path)
    openRequested = QtCore.Signal(Path)
    iconPreviewRequested = QtCore.Signal(Path)
    showInFolderRequested = QtCore.Signal(Path)
    duplicateRequested = QtCore.Signal(Path)
    copyImageRequested = QtCore.Signal(Path)
    copyPathRequested = QtCore.Signal(Path)
    copyIconRequested = QtCore.Signal(Path)
    renameRequested = QtCore.Signal(Path)
    deleteRequested = QtCore.Signal(Path)

    def __init__(self, path: Path, pixmap: QtGui.QPixmap, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self._selected = False
        self._keyboard_focused = False

        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        self.setContextMenuPolicy(QtCore.Qt.DefaultContextMenu)
        self.setObjectName("ArchiveItem")
        self.setAttribute(QtCore.Qt.WA_Hover, True)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(4)
        self.setFixedHeight(136)

        self.thumb = QtWidgets.QLabel()
        self.thumb.setAlignment(QtCore.Qt.AlignCenter)
        self.thumb.setFixedHeight(78)
        self.thumb.setPixmap(pixmap)
        self.thumb.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        self.name = QtWidgets.QLabel(self.path.stem)
        self.name.setAlignment(QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop)
        self.name.setWordWrap(True)
        self.name.setFixedHeight(40)
        self.name.setObjectName("ArchiveItemName")
        self.name.setToolTip(str(self.path))
        self.name.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        layout.addWidget(self.thumb)
        layout.addWidget(self.name)

        self._apply_style()
        theme_manager().changed.connect(self._apply_style)

    def update_content(self, path: Path, *, pixmap: QtGui.QPixmap | None = None) -> None:
        self.path = Path(path)
        self.name.setText(self.path.stem)
        self.name.setToolTip(str(self.path))
        if pixmap is not None:
            self.thumb.setPixmap(pixmap)

    def set_selected(self, selected: bool, *, keyboard_focused: bool = False) -> None:
        if (self._selected, self._keyboard_focused) == (selected, keyboard_focused):
            return
        self._selected = selected
        self._keyboard_focused = keyboard_focused
        self._apply_style()

    def _apply_style(self, *_args) -> None:
        if self._selected:
            self.setStyleSheet(theme_css(
                "QFrame#ArchiveItem {"
                + ("border: 2px solid #36c9e8;" if self._keyboard_focused else "border: 1px solid #4b9bb1;")
                + "border-radius: 8px;"
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
                "stop:0 #1c314b, stop:1 #14233b);"
                "}"
                "QLabel { background: transparent; color: #e8eef8; font-size: 11px; }"
            ))
        else:
            self.setStyleSheet(theme_css(
                "QFrame#ArchiveItem {"
                "border: 1px solid rgba(90, 150, 186, 0.24);"
                "border-radius: 8px;"
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
                "stop:0 #17263b, stop:1 #111d31);"
                "}"
                "QFrame#ArchiveItem:hover {"
                "border: 1px solid rgba(54, 201, 232, 0.62);"
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
                "stop:0 #203b56, stop:1 #162943);"
                "}"
                "QLabel { background: transparent; color: #c9d6e7; font-size: 11px; }"
            ))

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.clicked.emit(self.path)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.openRequested.emit(self.path)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        self.show_context_menu(event.globalPos())

    def show_context_menu(self, global_pos: QtCore.QPoint) -> None:
        path = self.path
        self.clicked.emit(path)

        menu = QtWidgets.QMenu(self)
        menu.setObjectName("ArchiveContextMenu")
        menu.setWindowFlag(QtCore.Qt.FramelessWindowHint)
        menu.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        menu.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        menu.setStyleSheet(theme_css("""
            QMenu#ArchiveContextMenu {
                background-color: rgba(9, 19, 35, 220);
                border: 1px solid rgba(112, 185, 217, 180);
                border-radius: 9px;
                padding: 6px;
                color: #eaf4fc;
            }
            QMenu#ArchiveContextMenu::item {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 5px;
                color: #eaf4fc;
                padding: 7px 20px 7px 13px;
                margin: 1px 0;
            }
            QMenu#ArchiveContextMenu::item:selected {
                background-color: rgba(42, 98, 126, 242);
                border-color: rgba(103, 212, 239, 195);
                color: #ffffff;
            }
            QMenu#ArchiveContextMenu::separator {
                height: 1px;
                background-color: rgba(131, 176, 199, 120);
                margin: 5px 10px;
            }
        """))
        open_action = menu.addAction("Open Image")
        preview_action = menu.addAction("Preview on Light and Dark…")
        show_in_folder_action = menu.addAction("Show in Folder")
        menu.addSeparator()
        copy_image_action = menu.addAction("Copy Image")
        copy_icon_action = menu.addAction("Copy Icon")
        copy_path_action = menu.addAction("Copy Path")
        menu.addSeparator()
        duplicate_action = menu.addAction("Duplicate")
        rename_action = menu.addAction("Rename")
        menu.addSeparator()
        delete_action = menu.addAction("Delete Image")
        delete_icon = QtGui.QPixmap(16, 16)
        delete_icon.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(delete_icon)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(theme_color("#ff6b76"), 1.6))
        painter.drawLine(3, 5, 13, 5)
        painter.drawLine(6, 3, 10, 3)
        painter.drawRoundedRect(QtCore.QRectF(5, 6, 6, 8), 1, 1)
        painter.end()
        delete_action.setIcon(QtGui.QIcon(delete_icon))

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen == open_action:
            self.openRequested.emit(path)
            return
        if chosen == preview_action:
            self.iconPreviewRequested.emit(path)
            return
        if chosen == show_in_folder_action:
            self.showInFolderRequested.emit(path)
            return
        if chosen == duplicate_action:
            self.duplicateRequested.emit(path)
            return
        if chosen == rename_action:
            self.renameRequested.emit(path)
            return
        if chosen == copy_image_action:
            self.copyImageRequested.emit(path)
            return
        if chosen == copy_path_action:
            self.copyPathRequested.emit(path)
            return
        if chosen == copy_icon_action:
            self.copyIconRequested.emit(path)
            return
        if chosen == delete_action:
            if _confirm_delete_image(self, path):
                self.deleteRequested.emit(path)


class ArchiveSidebar(QtWidgets.QFrame):
    """
    Right-side archive browser for managed source images.

    This widget owns archive presentation, selection state, preview updates,
    keyboard navigation, and item-level affordances. File operations are still
    delegated upward so the main window remains responsible for application
    workflow and storage policy.
    """
    filesDropped = QtCore.Signal(list)
    itemSelected = QtCore.Signal(Path)
    openImageRequested = QtCore.Signal(Path)
    iconPreviewRequested = QtCore.Signal(Path)
    showInFolderRequested = QtCore.Signal(Path)
    duplicateRequested = QtCore.Signal(Path)
    copyImageRequested = QtCore.Signal(Path)
    copyPathRequested = QtCore.Signal(Path)
    copyIconRequested = QtCore.Signal(Path)
    renameRequested = QtCore.Signal(Path)
    deleteRequested = QtCore.Signal(Path)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._open = False
        self._drop_active = False
        self._archive_sources_dir: Optional[Path] = None
        self._archive_icons_dir: Optional[Path] = None
        self._entries: Dict[str, ArchiveEntrySnapshot] = {}
        self._items: Dict[str, ArchiveItem] = {}
        self._item_order: List[str] = []
        self._visible_item_order: List[str] = []
        self._grid_columns = MAX_GRID_COLUMNS
        self._selected_key: Optional[str] = None
        self._properties_window: ArchivePropertiesWindow | None = None
        self._icon_preview: IconPreview | None = None
        self._icon_preview_path: Path | None = None

        self.setMaximumWidth(COLLAPSED_WIDTH)
        self.setMinimumWidth(COLLAPSED_WIDTH)
        self.setAcceptDrops(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)

        self._build_ui()
        self._width_anim = QtCore.QPropertyAnimation(self, b"maximumWidth", self)
        self._width_anim.setDuration(180)
        self._width_anim.finished.connect(self._sync_content_visibility)
        self._apply_surface_style()
        theme_manager().changed.connect(self._theme_changed)
        self._update_preview()

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(self.maximumWidth(), super().sizeHint().height())

    def minimumSizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(COLLAPSED_WIDTH, super().minimumSizeHint().height())

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        surface = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        gradient = QtGui.QLinearGradient(surface.topLeft(), surface.bottomRight())
        colors = theme_manager().colors
        for position, shade in ((0, colors.panel), (1, colors.field)):
            tint = QtGui.QColor(shade)
            tint.setAlphaF(0.88 if self._open else 0.70)
            gradient.setColorAt(position, tint)
        border = QtGui.QColor(colors.accent if self._drop_active else colors.border_strong)
        border.setAlphaF(0.75 if self._drop_active else 0.45)
        painter.setBrush(gradient)
        painter.setPen(QtGui.QPen(border, 1))
        painter.drawRoundedRect(surface, 10, 10)

    def _theme_changed(self, *_args) -> None:
        self._apply_surface_style()
        self.handle.update()

    def _build_ui(self) -> None:
        root = QtWidgets.QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.handle = ArchiveHandleButton()
        self.handle.setFixedWidth(COLLAPSED_WIDTH)
        self.handle.setToolTip("Open Archive")
        self.handle.clicked.connect(self.toggle)
        root.addWidget(self.handle)

        self.panel_host = QtWidgets.QWidget()
        self.panel_host.setVisible(False)
        host_layout = QtWidgets.QVBoxLayout(self.panel_host)
        host_layout.setContentsMargins(0, 0, 0, 0)

        self.panel = QtWidgets.QFrame()
        self.panel.setObjectName("ArchivePanel")
        host_layout.addWidget(self.panel)
        panel_layout = QtWidgets.QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(12, 14, 12, 12)
        panel_layout.setSpacing(12)

        self.header = QtWidgets.QWidget()
        self.header_layout = QtWidgets.QGridLayout(self.header)
        self.header_layout.setContentsMargins(0, 0, 0, 0)
        self.header_layout.setHorizontalSpacing(8)
        self.header_layout.setVerticalSpacing(6)
        self.header_layout.setColumnStretch(1, 1)
        panel_layout.addWidget(self.header)

        self.title = QtWidgets.QLabel("Archive")
        self.title.setObjectName("ArchiveTitle")
        self.header_layout.addWidget(self.title, 0, 0)
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Search filenames")
        self.search_edit.setAccessibleName("Search archive filenames")
        self.search_edit.setClearButtonEnabled(True)
        self.count_label = QtWidgets.QLabel("0 items")
        self.count_label.setObjectName("ArchiveCount")
        self._compact_header: bool | None = None
        self._fit_header()
        self.header.installEventFilter(self)

        header_rule = QtWidgets.QFrame()
        header_rule.setObjectName("ArchiveHeaderRule")
        header_rule.setFixedHeight(1)
        panel_layout.addWidget(header_rule)

        self.preview_frame = ArchivePreviewFrame()
        self.preview_frame.setObjectName("ArchivePreview")
        self.preview_frame.setFixedHeight(54)
        self.preview_frame.doubleClicked.connect(self._open_preview_image)
        self._preview_stack = QtWidgets.QStackedLayout(self.preview_frame)
        self._preview_stack.setContentsMargins(9, 9, 9, 9)
        self._image_preview = QtWidgets.QWidget()
        self._preview_stack.addWidget(self._image_preview)
        preview_layout = QtWidgets.QHBoxLayout(self._image_preview)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(12)

        self.preview_label = ArchivePreviewLabel()
        self.preview_label.setAlignment(QtCore.Qt.AlignCenter)
        self.preview_label.setFixedSize(PREVIEW_SIZE, PREVIEW_SIZE)
        self.preview_label.doubleClicked.connect(self._open_preview_image)
        preview_layout.addWidget(self.preview_label, 0, QtCore.Qt.AlignVCenter)

        self.selection_details = QtWidgets.QWidget()
        details_layout = QtWidgets.QVBoxLayout(self.selection_details)
        details_layout.setContentsMargins(0, 2, 0, 0)
        details_layout.setSpacing(6)

        self.selection_name = QtWidgets.QLabel()
        self.selection_name.setObjectName("ArchiveSelectionName")
        self.selection_name.setWordWrap(True)
        self.selection_name.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
        self.selection_name.setMaximumHeight(42)
        details_layout.addWidget(self.selection_name)

        self.selection_dimensions = QtWidgets.QLabel()
        self.selection_dimensions.setObjectName("ArchiveSelectionMeta")
        details_layout.addWidget(self.selection_dimensions)

        self.selection_sizes = QtWidgets.QLabel()
        self.selection_sizes.setObjectName("ArchiveSelectionMeta")
        self.selection_sizes.setWordWrap(True)
        details_layout.addWidget(self.selection_sizes)

        self.selection_file = QtWidgets.QLabel()
        self.selection_file.setObjectName("ArchiveSelectionMeta")
        details_layout.addWidget(self.selection_file)

        self.selection_modified = QtWidgets.QLabel()
        self.selection_modified.setObjectName("ArchiveSelectionMeta")
        self.selection_modified.setWordWrap(True)
        details_layout.addWidget(self.selection_modified)
        details_layout.addStretch(1)

        self.btn_properties = QtWidgets.QPushButton("Properties")
        self.btn_properties.setObjectName("ArchivePropertiesButton")
        self.btn_properties.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_properties.setEnabled(False)
        self.btn_properties.setFixedHeight(30)
        self.btn_properties.clicked.connect(self._open_properties_window)
        details_layout.addWidget(self.btn_properties, 0, QtCore.Qt.AlignLeft)
        preview_layout.addWidget(self.selection_details, 1)

        self.preview_hint = QtWidgets.QLabel("Select an image to preview it")
        self.preview_hint.setObjectName("ArchivePreviewHint")
        self.preview_hint.setAlignment(QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft)
        preview_layout.addWidget(self.preview_hint, 1)
        panel_layout.addWidget(self.preview_frame)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("ArchiveGridScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.scroll.setAccessibleName("Archive images")
        self.scroll.installEventFilter(self)
        self.scroll.viewport().setStyleSheet("background: transparent;")
        panel_layout.addWidget(self.scroll, 1)

        self.container = QtWidgets.QWidget()
        self.container.setObjectName("ArchiveGridContainer")
        self.grid = QtWidgets.QGridLayout(self.container)
        self.grid.setSpacing(8)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setAlignment(QtCore.Qt.AlignTop)
        self.scroll.setWidget(self.container)
        self.scroll.viewport().installEventFilter(self)

        self.empty_state = QtWidgets.QLabel(EMPTY_ARCHIVE_MESSAGE)
        self.empty_state.setObjectName("ArchiveEmptyState")
        self.empty_state.setAlignment(QtCore.Qt.AlignCenter)
        self.empty_state.setWordWrap(True)
        self.grid.addWidget(self.empty_state, 0, 0, 1, MAX_GRID_COLUMNS)

        root.addWidget(self.panel_host, 1)
        self.search_edit.textChanged.connect(self._on_search_changed)

    def _fit_header(self) -> None:
        placeholder_width = self.search_edit.fontMetrics().horizontalAdvance(self.search_edit.placeholderText())
        controls = self.title.sizeHint().width() + self.count_label.sizeHint().width()
        spacing = 2 * self.header_layout.horizontalSpacing()
        compact = self.header.width() < controls + placeholder_width + spacing + 40
        if compact == self._compact_header:
            return
        self._compact_header = compact
        alignment = QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        if compact:
            self.header_layout.addWidget(self.count_label, 0, 1, 1, 2, alignment)
            self.header_layout.addWidget(self.search_edit, 1, 0, 1, 3)
        else:
            self.header_layout.addWidget(self.search_edit, 0, 1)
            self.header_layout.addWidget(self.count_label, 0, 2, alignment)

    def _apply_surface_style(self) -> None:
        preview_border = "rgba(54,201,232,0.75)" if self._drop_active else "rgba(95,160,192,0.32)"
        self.panel.setStyleSheet(theme_css(
            f"""
            QFrame#ArchivePanel {{
                background: transparent;
                border: 0;
            }}
            QFrame#ArchivePreview {{
                border-radius: 8px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #172b44, stop:1 #101b30);
                border: 1px solid {preview_border};
            }}
            QLabel#ArchiveTitle {{
                color: #edf7ff;
                font-size: 17px;
                font-weight: 600;
            }}
            QLabel#ArchiveCount {{
                color: #a5c3d7;
                font-size: 11px;
            }}
            QFrame#ArchiveHeaderRule {{
                border: 0;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(83,171,212,0.66),
                    stop:0.34 rgba(83,171,212,0.30),
                    stop:1 rgba(83,171,212,0.04));
            }}
            QLabel#ArchiveSelectionName {{
                color: #e8eef8;
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#ArchiveSelectionMeta {{
                color: #a5c3d7;
                font-size: 11px;
            }}
            QLabel#ArchivePreviewHint {{
                padding-left: 12px;
                color: #99a9bf;
                font-size: 12px;
            }}
            QPushButton#ArchivePropertiesButton {{
                padding: 0 12px;
                border-radius: 6px;
                border: 1px solid rgba(92, 154, 190, 0.34);
                background-color: rgba(39, 72, 106, 0.38);
                color: #d4deed;
                font-size: 11px;
                font-weight: 500;
            }}
            QPushButton#ArchivePropertiesButton:hover:enabled {{
                background-color: rgba(54, 201, 232, 0.16);
                border: 1px solid rgba(54, 201, 232, 0.64);
            }}
            QPushButton#ArchivePropertiesButton:disabled {{
                color: #75849a;
            }}
            QScrollArea#ArchiveGridScroll {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 4px;
            }}
            QScrollArea#ArchiveGridScroll:focus {{
                border-color: #36c9e8;
            }}
            QWidget#ArchiveGridContainer {{
                background: transparent;
            }}
            QLabel#ArchiveEmptyState {{
                color: #99a9bf;
                font-size: 12px;
                background: transparent;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 7px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(153, 169, 191, 0.45);
                border-radius: 3px;
                min-height: 24px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0;
            }}
            """
        ))
        _repolish(self.panel)
        self.update()

    def _set_drop_active(self, active: bool) -> None:
        if self._drop_active == active:
            return
        self._drop_active = active
        self._apply_surface_style()

    def toggle(self) -> None:
        self.expand() if not self._open else self.collapse()

    def expand(self) -> None:
        self._open = True
        self.panel_host.setVisible(True)
        self._update_handle()
        self._animate_width(EXPANDED_WIDTH)

    def collapse(self) -> None:
        self._open = False
        if self._icon_preview_path is not None:
            self._restore_image_preview()
        focused = QtWidgets.QApplication.focusWidget()
        if focused is not None and self.panel_host.isAncestorOf(focused):
            self.handle.setFocus()
        self._update_handle()
        self._animate_width(COLLAPSED_WIDTH)

    def is_open(self) -> bool:
        return self._open

    def _sync_content_visibility(self) -> None:
        self.panel_host.setVisible(self._open)
        if self._open:
            self._fit_grid_to_viewport()

    def _update_handle(self) -> None:
        self.handle.setChecked(self._open)
        self.handle.setToolTip("Close Archive" if self._open else "Open Archive")

    def _animate_width(self, target: int) -> None:
        self._width_anim.stop()
        self._width_anim.setStartValue(self.width())
        self._width_anim.setEndValue(target)
        self._width_anim.start()

    def apply_snapshot(
        self,
        entries: List[ArchiveEntrySnapshot],
        *,
        archive_sources_dir: Path | None = None,
        archive_icons_dir: Path | None = None,
    ) -> None:
        if archive_sources_dir is not None:
            self._archive_sources_dir = Path(archive_sources_dir)
        if archive_icons_dir is not None:
            self._archive_icons_dir = Path(archive_icons_dir)

        previous_scroll = self.scroll.verticalScrollBar().value()
        old_selected = self._selected_key
        wanted_keys = [entry.key for entry in entries]
        wanted_key_set = set(wanted_keys)

        for dead_key in list(self._items.keys()):
            if dead_key in wanted_key_set:
                continue
            widget = self._items.pop(dead_key)
            self._entries.pop(dead_key, None)
            widget.setParent(None)
            widget.deleteLater()

        for entry in entries:
            existing = self._entries.get(entry.key)
            if existing is not None and not entry.changed:
                existing.archive_added_ns = entry.archive_added_ns
                entry = existing
            else:
                self._entries[entry.key] = entry

            widget = self._items.get(entry.key)
            if widget is None:
                widget = ArchiveItem(entry.path, self._pixmap_for_entry(entry), self.container)
                self._connect_item(widget)
                self._items[entry.key] = widget
            else:
                pixmap = self._pixmap_for_entry(entry) if entry.changed else None
                widget.update_content(entry.path, pixmap=pixmap)

        self._sort_items()
        self._reflow_items()
        self._set_selected_key(old_selected, emit_signal=False, preserve_scroll=True)
        QtCore.QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(previous_scroll))

    def _sort_items(self) -> None:
        newest_first = sorted(
            self._entries.values(), key=lambda entry: (-entry.archive_added_ns, entry.key.casefold())
        )
        self._item_order = [entry.key for entry in newest_first]

    def _on_search_changed(self) -> None:
        self._reflow_items()
        if self._selected_key is not None and self._selected_key not in self._visible_item_order:
            self._set_selected_key(None, emit_signal=False)
        self.scroll.verticalScrollBar().setValue(0)

    def _connect_item(self, item: ArchiveItem) -> None:
        item.clicked.connect(self._on_item_clicked)
        item.openRequested.connect(self.openImageRequested)
        item.iconPreviewRequested.connect(self.iconPreviewRequested)
        item.showInFolderRequested.connect(self.showInFolderRequested)
        item.duplicateRequested.connect(self.duplicateRequested)
        item.copyImageRequested.connect(self.copyImageRequested)
        item.copyPathRequested.connect(self.copyPathRequested)
        item.copyIconRequested.connect(self.copyIconRequested)
        item.renameRequested.connect(self.renameRequested)
        item.deleteRequested.connect(self.deleteRequested)

    def _on_item_clicked(self, path: Path) -> None:
        self.scroll.setFocus(QtCore.Qt.MouseFocusReason)
        self.set_current_path(path, emit_signal=True)

    def set_current_path(self, path: Path | None, *, emit_signal: bool = False) -> None:
        if path is None:
            self._set_selected_key(None, emit_signal=False)
            self._update_preview()
            return
        key = str(Path(path).resolve())
        self._set_selected_key(key, emit_signal=emit_signal)

    def _set_selected_key(
        self,
        key: Optional[str],
        *,
        emit_signal: bool = True,
        preserve_scroll: bool = False,
    ) -> None:
        if self._selected_key and self._selected_key in self._items:
            self._items[self._selected_key].set_selected(False)

        self._selected_key = key if key in self._visible_item_order else None

        if self._selected_key and self._selected_key in self._items:
            item = self._items[self._selected_key]
            item.set_selected(True, keyboard_focused=self.scroll.hasFocus())
            if not preserve_scroll:
                self.scroll.ensureWidgetVisible(item)
            if emit_signal:
                self.itemSelected.emit(item.path)

        self._update_preview()

    def current_path(self) -> Optional[Path]:
        if self._selected_key and self._selected_key in self._items:
            return self._items[self._selected_key].path
        return None

    def current_entry(self) -> ArchiveEntrySnapshot | None:
        if self._selected_key:
            return self._entries.get(self._selected_key)
        return None

    def entry_signatures(self) -> Dict[str, tuple[int, float]]:
        return {
            key: (entry.signature_size, entry.signature_mtime)
            for key, entry in self._entries.items()
        }

    def rename_item_path(self, old_path: Path, new_path: Path) -> None:
        old_key = str(Path(old_path).resolve())
        if old_key not in self._items or old_key not in self._entries:
            return

        entry = self._entries.pop(old_key)
        new_key = str(Path(new_path).resolve())
        entry.key = new_key
        entry.path = Path(new_path)
        entry.name = Path(new_path).stem
        entry.image_path_text = str(Path(new_path).resolve())
        entry.icon_path_text = self._icon_path_for_image(Path(new_path))
        entry.changed = True
        self._entries[new_key] = entry

        item = self._items.pop(old_key)
        item.update_content(Path(new_path))
        self._items[new_key] = item
        if self._selected_key == old_key:
            self._selected_key = new_key
        self._sort_items()
        self._reflow_items()
        self._set_selected_key(self._selected_key, emit_signal=False, preserve_scroll=True)

    def remove_item_path(self, path: Path) -> None:
        key = str(Path(path).resolve())
        widget = self._items.pop(key, None)
        self._entries.pop(key, None)
        self._item_order = [item_key for item_key in self._item_order if item_key != key]
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        if self._selected_key == key:
            self._selected_key = None
        self._reflow_items()
        self._update_preview()

    def _reflow_items(self) -> None:
        query = self.search_edit.text().strip().casefold()
        visible_keys: List[str] = []
        for key in self._item_order:
            item = self._items.get(key)
            if item is None:
                continue
            matches = not query or query in item.path.name.casefold()
            if matches:
                row, column = divmod(len(visible_keys), self._grid_columns)
                self.grid.addWidget(item, row, column)
                visible_keys.append(key)
            else:
                self.grid.removeWidget(item)
            item.setVisible(matches)
        self._visible_item_order = visible_keys

        count = len(self._items)
        total = f"{count} item" + ("" if count == 1 else "s")
        self.count_label.setText(f"{len(visible_keys)} of {total}" if query else total)
        self._fit_header()
        self.empty_state.setText("No matching images." if count else EMPTY_ARCHIVE_MESSAGE)
        self.empty_state.setVisible(not visible_keys)
        self._update_item_widths()

    def _fit_grid_to_viewport(self) -> None:
        spacing = max(self.grid.horizontalSpacing(), 0)
        # Allow room for the scrollbar even before it appears so column count stays stable.
        width = self.scroll.maximumViewportSize().width() - self.scroll.verticalScrollBar().sizeHint().width()
        columns = min(MAX_GRID_COLUMNS, max(1, (width + spacing) // (MIN_TILE_WIDTH + spacing)))
        if columns != self._grid_columns:
            self._grid_columns = columns
            self.grid.addWidget(self.empty_state, 0, 0, 1, columns)
            self._reflow_items()
        else:
            self._update_item_widths()

    def _update_item_widths(self) -> None:
        width = self.scroll.viewport().width()
        if width <= 0:
            return
        spacing = max(self.grid.horizontalSpacing(), 0)
        total_spacing = spacing * (self._grid_columns - 1)
        item_width = max(1, (width - total_spacing) // self._grid_columns)
        for column in range(MAX_GRID_COLUMNS):
            active = column < self._grid_columns
            self.grid.setColumnMinimumWidth(column, item_width if active else 0)
            self.grid.setColumnStretch(column, int(active))
        for key in self._visible_item_order:
            self._items[key].setFixedWidth(item_width)

    def _placeholder_thumb(self) -> QtGui.QPixmap:
        pixmap = QtGui.QPixmap(THUMB_SIZE, THUMB_SIZE)
        pixmap.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(theme_color("#8493a8")))
        painter.drawRoundedRect(4, 4, THUMB_SIZE - 8, THUMB_SIZE - 8, 6, 6)
        painter.drawText(pixmap.rect(), QtCore.Qt.AlignCenter, "?")
        painter.end()
        return pixmap

    def _pixmap_for_entry(self, entry: ArchiveEntrySnapshot) -> QtGui.QPixmap:
        if entry.thumb_image is None or entry.thumb_image.isNull():
            return self._placeholder_thumb()
        return QtGui.QPixmap.fromImage(entry.thumb_image)

    def _scaled_preview(self, path: Path) -> Optional[QtGui.QPixmap]:
        reader = QtGui.QImageReader(str(path))
        source_size = reader.size()
        if source_size.isValid():
            reader.setScaledSize(source_size.scaled(PREVIEW_SIZE, PREVIEW_SIZE, QtCore.Qt.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            return None
        return QtGui.QPixmap.fromImage(image).scaled(
            PREVIEW_SIZE,
            PREVIEW_SIZE,
            QtCore.Qt.KeepAspectRatio,
            QtCore.Qt.SmoothTransformation,
        )

    def _ensure_properties_window(self) -> ArchivePropertiesWindow:
        if self._properties_window is None:
            self._properties_window = ArchivePropertiesWindow(self)
        return self._properties_window

    def _open_properties_window(self) -> None:
        entry = self.current_entry()
        if entry is None:
            return
        self._refresh_icon_details(entry)
        window = self._ensure_properties_window()
        window.set_entry(entry)
        if not window.isVisible():
            parent_pos = self.mapToGlobal(QtCore.QPoint(24, 24))
            window.move(parent_pos)
        window.show()
        window.raise_()
        window.activateWindow()

    def _sync_properties_window(self) -> None:
        if self._properties_window is None:
            return
        self._properties_window.set_entry(self.current_entry())

    def _refresh_icon_details(self, entry: ArchiveEntrySnapshot) -> None:
        entry.icon_path_text = self._icon_path_for_image(entry.path)
        entry.icon_sizes_text = _icon_sizes_text(entry.icon_path_text)

    def show_icon_preview(self, path: Path, padding_mode: str, export_max_size: int) -> None:
        if not self._open or path != self.current_path():
            return
        if self._icon_preview is None:
            from IconPreview import IconPreview

            self._icon_preview = IconPreview(self.preview_frame)
            self._icon_preview.backRequested.connect(self._restore_image_preview)
            self._preview_stack.addWidget(self._icon_preview)

        self._icon_preview_path = path
        self._icon_preview.set_source(path, padding_mode, export_max_size)
        self._preview_stack.setCurrentWidget(self._icon_preview)
        self.preview_frame.setFixedHeight(max(PREVIEW_SIZE + 18, self.preview_frame.minimumSizeHint().height()))
        self.preview_frame.setCursor(QtCore.Qt.ArrowCursor)
        self.preview_frame.setToolTip("")

    def _restore_image_preview(self) -> None:
        self._icon_preview_path = None
        self._update_preview()

    def _update_preview(self) -> None:
        # The preview and archive cards open the full-resolution source image.
        current = self.current_path()
        entry = self.current_entry()
        self.btn_properties.setEnabled(entry is not None)
        if entry is not None:
            self._refresh_icon_details(entry)
        if self._icon_preview is not None and self._preview_stack.currentWidget() is self._icon_preview:
            if current is not None and current == self._icon_preview_path:
                self._sync_properties_window()
                return
            self._icon_preview_path = None
            self._icon_preview.set_source(None)
            self._preview_stack.setCurrentWidget(self._image_preview)
        if current is None:
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setCursor(QtCore.Qt.ArrowCursor)
            self.preview_label.setToolTip("")
            self.preview_frame.setCursor(QtCore.Qt.ArrowCursor)
            self.preview_frame.setToolTip("")
            self.preview_label.hide()
            self.selection_details.hide()
            self.preview_hint.show()
            self.preview_frame.setFixedHeight(54)
            self._sync_properties_window()
            return

        self.preview_hint.hide()
        self.preview_label.show()
        self.selection_details.show()
        self.preview_frame.setFixedHeight(PREVIEW_SIZE + 18)
        preview = self._scaled_preview(current)
        if preview is None:
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("Preview unavailable")
        else:
            self.preview_label.setText("")
            self.preview_label.setPixmap(preview)
        self.preview_label.setCursor(QtCore.Qt.PointingHandCursor)
        self.preview_label.setToolTip("Double-click to open the source image")
        self.preview_frame.setCursor(QtCore.Qt.PointingHandCursor)
        self.preview_frame.setToolTip("Double-click to open the source image")

        self.selection_name.setText(current.name)
        self.selection_name.setToolTip(str(current))
        self.selection_dimensions.setText(
            f"Dimensions  {(entry.image_size_text if entry else None) or 'Unavailable'}"
        )
        self.selection_sizes.setText(f"Sizes: {(entry.icon_sizes_text if entry else None) or 'Unavailable'}")
        self.selection_file.setText(
            f"{(entry.file_type_text if entry else None) or 'Unknown type'}  ·  "
            f"{(entry.file_size_text if entry else None) or 'Unknown size'}"
        )
        self.selection_modified.setText(
            f"Modified  {(entry.modified_text if entry else None) or 'Unavailable'}"
        )
        self._sync_properties_window()

    def _open_preview_image(self) -> None:
        current = self.current_path()
        if current is not None and self._icon_preview_path is None:
            self.openImageRequested.emit(current)

    def _icon_path_for_image(self, path: Path) -> str:
        if self._archive_sources_dir is None or self._archive_icons_dir is None:
            return "Unavailable"
        try:
            paths = eng.EnginePaths(
                self._archive_sources_dir.parent,
                self._archive_sources_dir,
                self._archive_icons_dir,
            )
            return str(eng.archive_icon_path_for_source_image(path.resolve(), paths=paths).resolve())
        except ValueError:
            return "Unavailable"

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        if self._open and event.reason() == QtGui.QContextMenuEvent.Reason.Keyboard:
            item = self._items.get(self._selected_key or "")
            if item is not None:
                item.show_context_menu(item.mapToGlobal(item.rect().center()))
                event.accept()
                return
        super().contextMenuEvent(event)

    def _handle_grid_key(self, key: int) -> bool:
        current = self.current_path()
        if key == QtCore.Qt.Key_F2 and current is not None:
            self.renameRequested.emit(current)
            return True
        if key == QtCore.Qt.Key_Delete and current is not None:
            if _confirm_delete_image(self, current):
                self.deleteRequested.emit(current)
            return True
        delta = {
            QtCore.Qt.Key_Up: -self._grid_columns,
            QtCore.Qt.Key_Down: self._grid_columns,
            QtCore.Qt.Key_Left: -1,
            QtCore.Qt.Key_Right: 1,
        }.get(key)
        if delta is None or not self._visible_item_order:
            return False
        self._move_selection(delta)
        return True

    def _move_selection(self, delta: int) -> None:
        visible_keys = self._visible_item_order
        if not visible_keys:
            return
        if self._selected_key not in visible_keys:
            self._set_selected_key(visible_keys[0])
            return
        index = visible_keys.index(self._selected_key)
        index = max(0, min(len(visible_keys) - 1, index + delta))
        self._set_selected_key(visible_keys[index])

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self._set_drop_active(True)
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self._set_drop_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drop_active(False)
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.toLocalFile()]
        if paths:
            self.filesDropped.emit(paths)
            self.expand()
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def eventFilter(self, watched, event):
        event_type = event.type()
        if watched is self.header and event_type == QtCore.QEvent.Resize:
            self._fit_header()
        if watched is self.scroll:
            if event_type == QtCore.QEvent.KeyPress and self._handle_grid_key(event.key()):
                return True
            if event_type in (QtCore.QEvent.FocusIn, QtCore.QEvent.FocusOut):
                item = self._items.get(self._selected_key or "")
                if item is not None:
                    item.set_selected(True, keyboard_focused=event_type == QtCore.QEvent.FocusIn)
        if watched is self.scroll.viewport() and event_type == QtCore.QEvent.Resize:
            self._fit_grid_to_viewport()
        return super().eventFilter(watched, event)
