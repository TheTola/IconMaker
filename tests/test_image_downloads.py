"""Image staging regressions using Qt signals, local files and no browser session."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest


State = QWebEngineDownloadRequest.DownloadState
PNG = Path(__file__).resolve().parents[1] / "IconForge-current-icon.png"


class Profile(QtCore.QObject):
    downloadRequested = QtCore.Signal(object)

    def setDownloadPath(self, path: str) -> None:
        self.root = Path(path)


class Download(QtCore.QObject):
    receivedBytesChanged = QtCore.Signal()
    stateChanged = QtCore.Signal(object)

    def __init__(self, page, url, name="image.png"):
        super().__init__()
        self.page = Mock(return_value=page)
        self.url = Mock(return_value=url)
        self.suggestedFileName = Mock(return_value=name)
        self.mimeType = Mock(return_value="image/png")
        self.isSavePageDownload = Mock(return_value=False)
        self.interruptReasonString = Mock(return_value="Connection lost")
        self.accept = Mock()
        self.cancel = Mock()

    def setDownloadDirectory(self, directory):
        self.folder = Path(directory)

    def setDownloadFileName(self, name):
        self.path = self.folder / name


class ImageDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.enterClassContext(patch.dict(os.environ, {
            "QT_QPA_PLATFORM": "offscreen", "USERPROFILE": str(profile),
            "APPDATA": str(profile), "LOCALAPPDATA": str(profile),
        }))
        cls.enterClassContext(patch.object(Path, "home", return_value=profile))
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        import ImageSiteDownloads

        cls.module = ImageSiteDownloads
        cls.enterClassContext(patch.object(ImageSiteDownloads.GenLog, "write_line"))

    def setUp(self):
        self.profile = Profile()
        self.page = QtCore.QObject()
        self.page.setProperty("imageProvider", "Example")
        self.page.download = Mock()
        self.url = QtCore.QUrl("https://example.test/image")
        self.queue = self.module.ImageSiteDownloads(self.profile)
        self.addCleanup(self.queue.cleanup)
        self.ready, self.errors, self.counts = [], [], []
        self.queue.imageSaved.connect(lambda provider, path: self.ready.append(Path(path)))
        self.queue.failed.connect(self.errors.append)
        self.queue.activeChanged.connect(self.counts.append)

    def request(self, **kwargs):
        request = Download(self.page, self.url, **kwargs)
        self.profile.downloadRequested.emit(request)
        return request

    def use_temporary_archive(self):
        archive = Path(self.enterContext(TemporaryDirectory()))
        ops = self.module.GenOps
        self.enterContext(patch.object(ops, "load_archive_storage_root", return_value=archive))
        self.enterContext(patch.object(ops, "is_archive_storage_paused", return_value=False))
        self.enterContext(patch.object(ops, "publish_app_event"))

    def test_chatgpt_image_and_icon_get_subject_names_and_distinct_archive_records(self):
        from GeneratedImageInfo import load_record

        self.use_temporary_archive()
        self.page.setProperty("imageProvider", "ChatGPT")
        prompts = {
            "Crystal Skull.png": "Create a photorealistic image of a crystal skull",
            "Crystal Skull_2.png": "Create a photorealistic icon of a crystal skull",
        }
        saved = []
        for index, (expected, prompt) in enumerate(prompts.items()):
            self.url = QtCore.QUrl(f"https://example.test/output/{index}")
            origin = self.module.ImageOrigin("ChatGPT", prompt=prompt, title="Image created")
            self.assertTrue(self.queue.stage_url(self.page, self.url, origin=origin))
            request = self.request(name="ChatGPT Image Dec 18, 2026, 02_34_56 AM.png")
            request.path.write_bytes(PNG.read_bytes())
            request.stateChanged.emit(State.DownloadCompleted)
            preview = self.ready[-1]
            self.assertEqual(preview.name, expected)
            saved.append(self.queue.save_to_archive(preview, preview.stem, auto_name=True))

        self.queue.cleanup()
        self.assertEqual([path.name for path in saved], list(prompts))
        for path in saved:
            self.assertEqual(path.read_bytes(), PNG.read_bytes())
            record = load_record(path)
            self.assertEqual(record["filename"], path.name)
            self.assertEqual(record["provider"], "ChatGPT")
            self.assertEqual(record["prompt"], prompts[path.name])

    def test_chatgpt_name_keeps_the_subject_and_skips_style_and_revision_instructions(self):
        from GeneratedImageInfo import image_stem

        for prompt, expected in [
            ("crystal Dragon", "Crystal Dragon"),
            ("A golden dragon made entirely of gold", "Golden Dragon"),
            ("Draw a dragon sculpted from glass on a white background", "Glass Dragon"),
            ("Please create a 3D icon of a silver hawk, transparent background", "Silver Hawk"),
            ("Make it brighter", "Silver Hawk"),
        ]:
            with self.subTest(prompt=prompt):
                self.assertEqual(image_stem("ChatGPT", "Silver Hawk", prompt), (expected, False))

    def test_chatgpt_color_and_material_survive_suggestion_and_manual_name_wins(self):
        from GeneratedImageInfo import load_record

        self.use_temporary_archive()
        self.page.setProperty("imageProvider", "ChatGPT")
        prompt = "Create a photorealistic image of a red glass fox"
        self.page.take_image_download_context = Mock(return_value={"prompt": prompt, "title": "Generated image"})
        request = self.request(name="ChatGPT Image Dec 18, 2026, 03_21_00 AM.png")
        request.path.write_bytes(PNG.read_bytes())
        request.stateChanged.emit(State.DownloadCompleted)
        preview, = self.ready
        self.assertEqual(preview.name, "Red Glass Fox.png")
        saved = self.queue.save_to_archive(preview, "Étude in Red")
        self.assertEqual(saved.name, "Étude in Red.png")
        self.assertEqual(load_record(saved)["prompt"], prompt)

    def test_timeout_releases_url_and_stale_timer_cannot_expire_a_retry(self):
        self.assertTrue(self.queue.stage_url(self.page, self.url))
        first_timer, = self.queue.findChildren(QtCore.QTimer)
        self.assertFalse(self.queue.stage_url(self.page, self.url))
        first_timer.timeout.emit()
        self.assertIn("try", self.errors[0].lower())
        origin = self.module.ImageOrigin("Example", prompt="Draw a silver hawk")
        self.assertTrue(self.queue.stage_url(self.page, self.url, origin=origin))
        first_timer.timeout.emit()
        self.assertFalse(self.queue.stage_url(self.page, self.url))
        self.assertEqual(len(self.errors), 1)
        request = self.request()
        self.assertEqual(request.path.name, "Silver_Hawk.png")
        request.stateChanged.emit(State.DownloadCancelled)

    def test_duplicate_requests_emit_one_preview_and_missing_file_can_be_retried(self):
        self.assertTrue(self.queue.stage_url(self.page, self.url))
        first = self.request()
        self.request().cancel.assert_called_once()
        self.assertFalse(self.queue.stage_url(self.page, self.url))
        first.path.write_bytes(PNG.read_bytes())
        first.stateChanged.emit(State.DownloadCompleted)
        first.stateChanged.emit(State.DownloadCompleted)
        self.request().cancel.assert_called_once()
        self.assertEqual(self.ready, [first.path])
        self.assertEqual(self.counts, [1, 0])
        self.assertFalse(self.queue.stage_url(self.page, self.url))
        first.path.unlink()
        self.assertTrue(self.queue.stage_url(self.page, self.url))

    def test_interrupted_cancelled_and_invalid_downloads_clean_up_and_release_the_name(self):
        for state in (State.DownloadInterrupted, State.DownloadCancelled, State.DownloadCompleted):
            with self.subTest(state=state):
                self.assertTrue(self.queue.stage_url(self.page, self.url))
                item = self.request(name="Silver Hawk.png")
                self.assertEqual(item.path.name, "Silver_Hawk.png")
                item.path.write_bytes(b"invalid")
                item.stateChanged.emit(state)
                self.assertFalse(item.path.exists())
                self.assertEqual(self.queue.active_count, 0)
        self.assertFalse(self.ready)
        self.assertEqual(len(self.errors), 2)
        self.assertIn("Connection lost", self.errors[0])

    def test_start_error_does_not_leave_a_stuck_download(self):
        self.page.download.side_effect = RuntimeError("Page closed")
        with self.assertRaisesRegex(ValueError, "Page closed"):
            self.queue.stage_url(self.page, self.url)
        self.page.download.side_effect = None
        self.assertTrue(self.queue.stage_url(self.page, self.url))
        failed = Download(self.page, self.url)
        failed.accept.side_effect = RuntimeError("Request rejected")
        self.profile.downloadRequested.emit(failed)
        self.assertIn("Request rejected", self.errors[0])
        self.assertEqual(self.queue.active_count, 0)
        self.assertTrue(self.queue.stage_url(self.page, self.url))
        retry = self.request()
        self.assertEqual(retry.path, failed.path)
        retry.stateChanged.emit(State.DownloadCancelled)

    def test_real_format_corrected_without_overwrite_and_origin_saved_to_archive(self):
        origin = self.module.ImageOrigin("Example", prompt="Draw an owl", title="Night Owl")
        existing = self.queue.import_file("Example", PNG, origin=origin)
        self.queue.stage_url(self.page, self.url, origin=origin)
        request = self.request(name="image.jpg")
        request.path.write_bytes(PNG.read_bytes())
        request.stateChanged.emit(State.DownloadCompleted)
        corrected = self.ready[-1]
        self.assertEqual(corrected.name, "Night_Owl_2.png")
        self.assertFalse(request.path.exists())
        self.assertEqual(existing.read_bytes(), corrected.read_bytes())

        self.use_temporary_archive()
        with patch.object(self.module, "save_record") as metadata:
            saved = self.queue.save_to_archive(corrected, corrected.stem, auto_name=True)
            self.assertEqual(saved.name, "Night_Owl.png")
            self.assertEqual(metadata.call_args.args[1].prompt, origin.prompt)
        self.queue.cleanup()
        self.assertEqual(saved.read_bytes(), PNG.read_bytes())

    def test_failed_local_import_removes_partial_copy_and_allows_retry(self):
        def fail_copy(source, target):
            target.write_bytes(b"partial")
            raise OSError("Disk full")

        with patch.object(self.module.shutil, "copyfile", side_effect=fail_copy):
            with self.assertRaisesRegex(OSError, "Disk full"):
                self.queue.import_file("Dropped", PNG)
        self.assertFalse(any(p.is_file() for p in self.profile.root.rglob("*")))
        imported = self.queue.import_file("Dropped", PNG)
        self.assertEqual(imported.name, "Iconforge_Current_Icon.png")
        self.assertEqual(self.ready, [imported])
        with self.assertRaises(ValueError):
            self.queue.import_image("Dropped", QtGui.QImage())

    def test_cleanup_waits_for_terminal_state_and_ignores_late_requests(self):
        active = self.request()
        self.queue.stage_url(self.page, QtCore.QUrl("https://example.test/other"))
        self.queue.cleanup()
        active.cancel.assert_called_once()
        self.assertTrue(self.profile.root.exists())
        active.stateChanged.emit(State.DownloadCancelled)
        self.assertFalse(self.profile.root.exists())
        self.request().cancel.assert_called_once()
        self.assertFalse(self.profile.root.exists())
        self.assertFalse(self.ready)


if __name__ == "__main__":
    unittest.main()
