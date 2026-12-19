"""Hold embedded-site image downloads as unsaved previews."""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6 import QtCore, QtGui
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile

import Gen2
import GenLog
import GenOps
from GeneratedImageInfo import ImageOrigin, descriptive_title, image_stem, numbered_stem, save_record, utc_now
from GenName import MAX_NAME_LEN, WINDOWS_RESERVED, move_file_without_overwrite, sanitize_piece, validate_image_stem


_IMAGE_SUFFIXES = Gen2.IMAGE_EXTS - {".svg"}
_MIME_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
}
_SITE_SCHEMES = {"blob", "http", "https"}
_UrlKey = tuple[str, str]


def _decoded_suffix(path: Path) -> str:
    """Trust the file bytes, preserving valid aliases such as .jpeg and .tif."""
    reader = QtGui.QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    detected = "." + bytes(reader.format()).decode("ascii", errors="ignore").lower()
    decoded = detected in _IMAGE_SUFFIXES and not reader.read().isNull()
    # An exception traceback would otherwise keep the Windows file handle open.
    del reader
    if not decoded:
        raise ValueError(f"{path.name} is not a decodable, supported image.")
    suffix = path.suffix.lower()
    aliases = {".jpeg": ".jpg", ".tif": ".tiff"}
    canonical = aliases.get(detected, detected)
    return suffix if aliases.get(suffix, suffix) == canonical else canonical


@dataclass
class _PendingDownload:
    timer: QtCore.QTimer
    origin: ImageOrigin | None
    cancelled: bool = False


@dataclass(frozen=True)
class _PreviewIdentity:
    origin: ImageOrigin
    base_stem: str
    fallback: bool


class ImageSiteDownloads(QtCore.QObject):
    statusChanged = QtCore.Signal(str)
    imageSaved = QtCore.Signal(str, str)
    failed = QtCore.Signal(str)
    activeChanged = QtCore.Signal(int)

    def __init__(
        self,
        profile: QWebEngineProfile,
        parent: QtCore.QObject | None = None,
        *,
        root: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._temporary_workspace = tempfile.TemporaryDirectory(prefix="iconforge-previews-") if root is None else None
        self.root = Path(root) if root is not None else Path(self._temporary_workspace.name)
        self.root.mkdir(parents=True, exist_ok=True)
        self._reserved: set[Path] = set()
        self._pending: dict[_UrlKey, _PendingDownload] = {}
        self._active: dict[QWebEngineDownloadRequest, tuple[_UrlKey, Path]] = {}
        self._completed: dict[_UrlKey, Path] = {}
        self._closed = False
        self._preview_identity: dict[Path, _PreviewIdentity] = {}
        self.last_metadata_error = ""
        profile.setDownloadPath(str(self.root))
        profile.downloadRequested.connect(self._on_download_requested)

    @property
    def active_count(self) -> int:
        return len(self._active)

    def cancel_all(self) -> None:
        for pending in self._pending.values():
            pending.cancelled = True
        if self._active:
            self.statusChanged.emit("Waiting for downloads to cancel…")
        for download in list(self._active):
            download.cancel()

    def cleanup(self) -> None:
        """Remove unsaved previews after active downloads have finished."""
        if not self._closed:
            self._closed = True
            for key in list(self._pending):
                self._take_pending(key)
            self.cancel_all()
        if self._active:
            return
        self._completed.clear()
        self._preview_identity.clear()
        if self._temporary_workspace is not None:
            try:
                self._temporary_workspace.cleanup()
            except OSError as exc:
                self._log(f"Could not remove temporary image previews: {exc}")
            else:
                self._temporary_workspace = None

    def _destination(
        self, provider: str, proposed_name: str, suffix: str, origin: ImageOrigin | None = None
    ) -> Path:
        origin = origin or ImageOrigin(provider)
        title = origin.title if descriptive_title(origin.title, provider) else proposed_name
        if not descriptive_title(title, provider):
            title = ""
        origin = ImageOrigin(provider, origin.prompt, title, origin.observed_at_utc or utc_now())
        base, fallback = image_stem(provider, title, origin.prompt)
        if base.casefold() in WINDOWS_RESERVED:
            base += "_Image"
        return self._reserve(_PreviewIdentity(origin, base, fallback), suffix)

    def _reserve(self, identity: _PreviewIdentity, suffix: str) -> Path:
        if self._closed:
            raise ValueError("The image generator is closing.")
        folder = self.root / sanitize_piece(identity.origin.provider)
        folder.mkdir(parents=True, exist_ok=True)
        folder = folder.resolve()
        base, fallback = identity.base_stem, identity.fallback
        number = 1
        candidate = folder / f"{numbered_stem(base, number, suffix, fallback)}{suffix}"
        while candidate.exists() or candidate in self._reserved:
            number += 1
            candidate = folder / f"{numbered_stem(base, number, suffix, fallback)}{suffix}"
        self._reserved.add(candidate)
        self._preview_identity[candidate] = identity
        return candidate

    def _discard_preview(self, path: Path) -> None:
        self._reserved.discard(path)
        self._preview_identity.pop(path, None)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            self._log(f"Could not discard incomplete preview {path.name}: {exc}")

    def _already_downloading_or_ready(self, key: _UrlKey) -> bool:
        if not key[1]:
            return False
        if any(active_key == key for active_key, _path in self._active.values()):
            return True
        path = self._completed.get(key)
        if path is not None and path.is_file():
            return True
        self._completed.pop(key, None)
        return False

    def _take_pending(self, key: _UrlKey) -> _PendingDownload | None:
        pending = self._pending.pop(key, None)
        if pending is not None:
            pending.timer.stop()
            pending.timer.deleteLater()
        return pending

    def stage_url(self, page: QWebEnginePage, url: QtCore.QUrl, *, origin: ImageOrigin | None = None) -> bool:
        """Download one provider image into the unsaved preview area."""
        if self._closed:
            raise ValueError("The image generator is closing.")
        if (not url.isValid() or url.scheme() not in _SITE_SCHEMES or
                not (url.path() if url.scheme() == "blob" else url.host())):
            raise ValueError("This image cannot be downloaded from the page.")
        provider = str(page.property("imageProvider") or "Website")
        key = (provider, url.toString())
        prior = self._pending.get(key)
        if (prior and not prior.cancelled) or self._already_downloading_or_ready(key):
            return False
        self._take_pending(key)
        timer = QtCore.QTimer(self)
        timer.setSingleShot(True)
        pending = self._pending[key] = _PendingDownload(timer, origin)

        def expire() -> None:
            if self._pending.get(key) is pending:
                self._take_pending(key)
                if not pending.cancelled:
                    self.failed.emit(f"{provider} did not start the image download. Try adding the image again.")

        timer.timeout.connect(expire)
        timer.start(30_000)
        try:
            page.download(url)
        except (OSError, RuntimeError, ValueError) as exc:
            self._take_pending(key)
            raise ValueError(f"Could not start the {provider} image download: {exc}") from exc
        return True

    def _on_download_requested(self, download: QWebEngineDownloadRequest) -> None:
        if self._closed:
            download.cancel()
            return
        page = download.page()
        provider = str(page.property("imageProvider") or "Website") if page else "Website"
        url = download.url()
        # A data URL can contain the entire image. Never retain it in the URL index.
        image_key = (provider, url.toString() if url.scheme() in _SITE_SCHEMES else "")
        pending = self._take_pending(image_key)
        if pending and pending.cancelled:
            download.cancel()
            return
        origin = pending.origin if pending is not None else None
        if origin is None and page is not None and hasattr(page, "take_image_download_context"):
            context = page.take_image_download_context()
            if context:
                origin = ImageOrigin(
                    provider, str(context.get("prompt") or ""), str(context.get("title") or ""),
                    str(context.get("observed_at_utc") or ""),
                )
        if self._already_downloading_or_ready(image_key):
            download.cancel()
            self.statusChanged.emit(f"This {provider} image has already been added.")
            return
        raw_name = re.split(r"[\\/]", download.suggestedFileName())[-1]
        suffix = Path(raw_name).suffix.lower()
        mime = download.mimeType().lower().split(";", 1)[0].strip()
        if download.isSavePageDownload() or (suffix not in _IMAGE_SUFFIXES and mime not in _MIME_SUFFIXES):
            download.cancel()
            self.failed.emit("This was not a supported image download. Use the site's image Download action.")
            return
        if suffix not in _IMAGE_SUFFIXES:
            suffix = _MIME_SUFFIXES[mime]
        try:
            target = self._destination(provider, raw_name or "generated-image", suffix, origin)
        except OSError as exc:
            download.cancel()
            self.failed.emit(f"Could not prepare an image preview: {exc}")
            return
        self._active[download] = image_key, target
        try:
            download.setDownloadDirectory(str(target.parent))
            download.setDownloadFileName(target.name)
            download.receivedBytesChanged.connect(self._on_progress)
            download.stateChanged.connect(self._on_state)
            self.activeChanged.emit(self.active_count)
            if download in self._active:
                self.statusChanged.emit(f"Downloading {target.name} from {provider}...")
                download.accept()
        except (OSError, RuntimeError, ValueError) as exc:
            if self._active.pop(download, None) is not None:
                self._discard_preview(target)
                self.activeChanged.emit(self.active_count)
                self.failed.emit(f"Could not start the {provider} image download: {exc}")
                download.cancel()

    def _on_progress(self) -> None:
        item = self.sender()
        if item not in self._active:
            return
        name = self._active[item][1].name
        received = item.receivedBytes()
        total = item.totalBytes()
        if total > 0:
            self.statusChanged.emit(f"Downloading {name}: {received * 100 // total}%")
        else:
            self.statusChanged.emit(f"Downloading {name}: {received // 1024} KB received")

    def _on_state(self, state: QWebEngineDownloadRequest.DownloadState) -> None:
        if state not in {
            QWebEngineDownloadRequest.DownloadState.DownloadCompleted,
            QWebEngineDownloadRequest.DownloadState.DownloadCancelled,
            QWebEngineDownloadRequest.DownloadState.DownloadInterrupted,
        }:
            return
        item = self.sender()
        request = self._active.pop(item, None)
        if request is None:
            return
        image_key, path = request
        provider = image_key[0]
        self._reserved.discard(path)
        if self._closed:
            self._discard_preview(path)
            self.cleanup()
        elif state == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
            try:
                path = self._validate_download(path)
            except (OSError, ValueError) as exc:
                self._discard_preview(path)
                self.failed.emit(f"Could not preview the {provider} download: {exc}")
            else:
                if image_key[1]:
                    self._completed[image_key] = path
                self._log(f"image preview ready from {provider}: {path}")
                self.imageSaved.emit(provider, str(path))
        else:
            self._discard_preview(path)
            if state == QWebEngineDownloadRequest.DownloadState.DownloadCancelled:
                self.statusChanged.emit(f"Download canceled: {path.name}")
            else:
                self.failed.emit(f"Download interrupted: {item.interruptReasonString() or path.name}")
        item.deleteLater()
        self.activeChanged.emit(self.active_count)

    def _validate_download(self, path: Path) -> Path:
        suffix = _decoded_suffix(path)
        if suffix == path.suffix:
            return path
        # Providers sometimes return WebP or JPEG bytes under a PNG filename.
        corrected = self._reserve(self._preview_identity[path], suffix)
        try:
            move_file_without_overwrite(path, corrected)
        except OSError:
            self._preview_identity.pop(corrected, None)
            raise
        finally:
            self._reserved.discard(corrected)
        self._preview_identity.pop(path)
        return corrected

    def import_file(self, provider: str, source: Path, *, origin: ImageOrigin | None = None) -> Path:
        """Copy a Codex result or an external image into private preview storage."""
        source = Path(source)
        if not source.is_file() or source.suffix.lower() not in _IMAGE_SUFFIXES:
            raise ValueError("Choose a supported image file.")
        target = self._destination(provider, source.name, _decoded_suffix(source), origin)
        try:
            shutil.copyfile(source, target)
        except OSError:
            self._discard_preview(target)
            raise
        self._reserved.discard(target)
        self._log(f"image preview imported from {provider}: {target}")
        self.imageSaved.emit(provider, str(target))
        return target

    def import_image(self, provider: str, image: QtGui.QImage) -> Path:
        """Stage image data supplied by a native drop."""
        if image.isNull():
            raise ValueError("The dropped image could not be decoded.")
        target = self._destination(provider, "Dropped image.png", ".png")
        try:
            if not image.save(str(target), "PNG"):
                raise OSError("Could not prepare the dropped image preview.")
        except OSError:
            self._discard_preview(target)
            raise
        self._reserved.discard(target)
        self._log(f"image preview imported from {provider}: {target}")
        self.imageSaved.emit(provider, str(target))
        return target

    def save_to_archive(self, source: Path, name: str, *, auto_name: bool = False) -> Path:
        """Copy an unsaved preview to the configured Icon Images archive."""
        source = Path(source).resolve(strict=True)
        if not source.is_relative_to(self.root.resolve()) or source in self._reserved:
            raise ValueError("Choose an image from this window.")
        stem = validate_image_stem(name, suffix=source.suffix)
        archive_root = GenOps.load_archive_storage_root()
        if archive_root is None or not archive_root.is_dir():
            raise RuntimeError("Set an Archive Storage location in Icon Forge before saving.")
        if GenOps.is_archive_storage_paused():
            raise RuntimeError("Archive Storage is busy. Try again shortly.")
        paths = Gen2.EnginePaths.from_archive_storage_root(archive_root)
        suffix = source.suffix.lower()
        identity = self._preview_identity.get(source)
        if auto_name and identity is not None:
            stem = identity.base_stem
        for number in range(1, 1001):
            if auto_name and identity is not None:
                candidate = numbered_stem(stem, number, suffix, identity.fallback)
            else:
                addition = "" if number == 1 else f" ({number})"
                candidate = stem[:MAX_NAME_LEN - len(suffix) - len(addition)] + addition
            destination, collision = Gen2.mirror_copy_to_archive_sources_ex(
                source, paths=paths, target_name=f"{candidate}{suffix}",
            )
            if not collision:
                break
        else:
            raise FileExistsError("Archive has too many images with this name.")
        if destination is None or not destination.is_file():
            raise OSError("Could not copy the image into Archive Storage.")
        self.last_metadata_error = ""
        if identity is not None:
            try:
                save_record(destination, identity.origin)
            except OSError as exc:
                self.last_metadata_error = str(exc)
                self._log(f"WARN: image metadata could not be saved for {destination.name}: {exc}")
        self._log(f"image added to archive: {destination}")
        try:
            GenOps.publish_app_event("archive-storage-changed", str(destination))
        except OSError:
            pass
        return destination

    @staticmethod
    def _log(message: str) -> None:
        try:
            GenLog.write_line("image_site_downloads", message)
        except OSError:
            pass
