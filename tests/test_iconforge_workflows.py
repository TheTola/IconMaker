"""Windows workflow regressions using the real widgets and a temporary Archive."""

from __future__ import annotations

import logging
import os
import unittest
from contextlib import chdir
from datetime import time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from PySide6 import QtCore, QtTest, QtWidgets


ROOT = Path(__file__).resolve().parents[1]
PNG = ROOT / "IconForge-current-icon.png"
SVG = ROOT / "assets" / "icon-preview-dark.svg"


class IconForgeWorkflows(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        profile = Path(cls.enterClassContext(TemporaryDirectory(prefix="iconforge-tests-"))).resolve()
        cls.profile = profile
        env = {
            "USERPROFILE": str(profile),
            "LOCALAPPDATA": str(profile),
            "APPDATA": str(profile),
            "QT_QPA_PLATFORM": "offscreen",
        }
        fonts = Path(os.environ.get("WINDIR", "")) / "Fonts"
        if fonts.is_dir():
            env["QT_QPA_FONTDIR"] = str(fonts)
        cls.enterClassContext(patch.dict(os.environ, env))
        cls.enterClassContext(patch.object(Path, "home", return_value=profile))

        native_settings = QtCore.QSettings

        class TestSettings(native_settings):
            def __init__(self, *_args, **_kwargs):
                super().__init__(str(profile / "settings.ini"), native_settings.IniFormat)

        cls.enterClassContext(patch.object(QtCore, "QSettings", TestSettings))
        cls.addClassCleanup(logging.shutdown)
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        import Gen1
        import Gen2
        import GenArchive
        import GenOps
        import IconPreview
        from StartupSplash import StartupSplash

        cls.ui = Gen1
        cls.engine = Gen2
        cls.archive_module = GenArchive
        cls.ops = GenOps
        cls.preview_module = IconPreview
        cls.splash = StartupSplash

        cls.enterClassContext(patch.object(GenOps, "apply_launch_tray_at_startup", return_value=True))
        cls.enterClassContext(patch.object(Gen1, "ensure_iconmaker_folder_icons"))
        for name in ("_startup_scan", "_offer_sign_in_if_needed", "_refresh_archive_view"):
            cls.enterClassContext(patch.object(Gen1.MainWindow, name, lambda _window, **_kwargs: None))

    def setUp(self) -> None:
        self.workspace = Path(self.enterContext(TemporaryDirectory(dir=self.profile))).resolve()
        self.paths = self.engine.EnginePaths.from_archive_storage_root(self.workspace / "archive")
        self.engine.ensure_archive_storage_dirs(self.paths)

    def _wait_for(self, condition, message: str, timeout: float = 6) -> None:
        deadline = monotonic() + timeout
        while not condition() and monotonic() < deadline:
            QtTest.QTest.qWait(20)
        self.assertTrue(condition(), message)

    def _open_window(self):
        self.ops.save_archive_storage_root(self.paths.storage_root)
        window = self.ui.MainWindow()

        def close_window():
            window.close()
            self._wait_for(lambda: not window._run_in_progress, "Conversion did not stop on close")
            QtCore.QThreadPool.globalInstance().waitForDone(6000)
            self.app.processEvents()

        self.addCleanup(close_window)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        return window

    def _add_archive_images(self, archive, *sources: Path) -> None:
        worker = self.ui.ArchiveRefreshWorker(0, self.paths, archive.entry_signatures())
        entries = [worker._build_snapshot(path) for path in sources]
        archive.apply_snapshot(entries, archive_sources_dir=self.paths.images_dir, archive_icons_dir=self.paths.icons_dir)

    def test_relative_png_and_svg_keep_distinct_icon_targets(self) -> None:
        source = self.paths.images_dir / "Set"
        source.mkdir()
        inputs = [source / "Forge.png", source / "Forge.svg"]
        for fixture, target in zip((PNG, SVG), inputs):
            copyfile(fixture, target)

        with chdir(self.workspace):
            result = self.ops.run_conversion(self.ops.ConversionRequest(
                source.relative_to(self.workspace), self.paths, (16, 32), "None",
            ))
            icons = [
                self.engine.archive_icon_path_for_source_image(path.relative_to(self.workspace), paths=self.paths)
                for path in inputs
            ]

        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.converted, 2)
        for path, icon in zip(inputs, icons):
            self.assertEqual(icon, self.engine.archive_icon_path_for_source_image(path, paths=self.paths))
            self.assertEqual(icon.parent, self.paths.icons_dir / "Set")
            with Image.open(icon) as generated:
                self.assertEqual(generated.info["sizes"], {(16, 16), (32, 32)})
        self.assertNotEqual(*icons)

    def test_cancel_then_retry_keeps_the_completed_icon(self) -> None:
        source = self.workspace / "sources"
        source.mkdir()
        copyfile(PNG, source / "First.png")
        copyfile(SVG, source / "Second.svg")
        window = self._open_window()
        window.set_quality_preset("16-32")
        window._set_input(str(source))

        first_committed = Event()
        resume = Event()
        make_ico = self.engine.make_ico

        def wait_after_first_write(*args, **kwargs):
            result = make_ico(*args, **kwargs)
            if not first_committed.is_set():
                first_committed.set()
                resume.wait(10)
            return result

        with patch.object(self.engine, "make_ico", side_effect=wait_after_first_write):
            window.btn_run.click()
            try:
                self._wait_for(first_committed.is_set, "First icon was never written", timeout=15)
                window.btn_run.click()
                self.assertFalse(window.btn_run.isEnabled())
            finally:
                resume.set()
                self._wait_for(lambda: not window._run_in_progress, "Cancellation did not complete")

        cancelled = window._operation_result
        self.assertTrue(cancelled.cancelled)
        self.assertEqual((cancelled.converted, cancelled.skipped, cancelled.failed), (1, 0, 0))
        completed_icon, = self.paths.icons_dir.rglob("*.ico")
        original = completed_icon.read_bytes()
        stamp = completed_icon.stat().st_mtime_ns

        window.btn_run.click()
        self._wait_for(lambda: not window._run_in_progress, "Retry did not complete")
        retried = window._operation_result
        self.assertTrue(retried.ok)
        self.assertEqual((retried.converted, retried.skipped, retried.failed), (1, 1, 0))
        self.assertEqual(completed_icon.read_bytes(), original)
        self.assertEqual(completed_icon.stat().st_mtime_ns, stamp)
        self.assertEqual(len(list(self.paths.icons_dir.rglob("*.ico"))), 2)
        self.assertEqual(len(self.engine.list_archive_source_images(paths=self.paths)), 2)

    def test_switching_archive_images_discards_the_previous_comparison_render(self) -> None:
        window = self._open_window()
        archive = window.archive_sidebar
        first = self.paths.images_dir / "First.png"
        second = self.paths.images_dir / "Second.svg"
        copyfile(PNG, first)
        copyfile(SVG, second)
        self._add_archive_images(archive, first, second)
        archive.expand()
        archive.set_current_path(first)
        self.assertIsNone(archive._icon_preview)

        first_started = Event()
        resume = Event()

        def controlled_render(path, sizes, **_settings):
            if path == first:
                first_started.set()
                resume.wait(10)
            color = "#f12d34" if path == first else "#2265cf"
            return [Image.new("RGBA", (size, size), color) for size in sizes]

        with patch.object(self.preview_module, "render_ico_frames", side_effect=controlled_render):
            archive.iconPreviewRequested.emit(first)
            preview = archive._icon_preview
            try:
                self._wait_for(first_started.is_set, "First comparison never started")
                archive.set_current_path(second)
                self.assertIs(archive._preview_stack.currentWidget(), archive._image_preview)
                archive.iconPreviewRequested.emit(second)
                self.assertIs(archive._preview_stack.currentWidget(), preview)
                self.assertIs(preview.parentWidget(), archive.preview_frame)
                self.assertFalse(preview.isWindow())

                displayed = []

                def record_current_frame(_index):
                    if preview._content.currentWidget() is preview._comparison:
                        sample = preview._samples[0][0].pixmap().toImage()
                        displayed.append(sample.pixelColor(0, 0).name())

                preview._content.currentChanged.connect(record_current_frame)
                resume.set()
                self._wait_for(lambda: bool(displayed), "Second comparison never displayed")
                self.assertEqual(displayed, ["#2265cf"])
            finally:
                resume.set()
            back, = [button for button in preview.findChildren(QtWidgets.QPushButton) if button.text() == "Back to Image"]
            back.click()
            self.assertIs(archive._preview_stack.currentWidget(), archive._image_preview)

    def test_conversion_status_fades_over_five_minutes_and_restarts_on_every_update(self) -> None:
        window = self._open_window()
        fade = window._status_fade
        self.assertEqual(fade.duration(), 300_000)
        self.assertEqual(fade.state(), QtCore.QTimeLine.Running)
        self.assertEqual(window.status_line.text(), "Ready.")
        self.assertTrue(window.status_line.sizePolicy().retainSizeWhenHidden())
        window._on_operation_progress(1, 3, "Creating icons…")
        fade.setCurrentTime(150_000)
        self.assertTrue(0 < window._status_opacity.opacity() < 1)
        window._on_operation_progress(2, 3, "Creating icons…")
        self.assertEqual(fade.currentTime(), 0)
        self.assertEqual(window._status_opacity.opacity(), 1.0)
        fade.setCurrentTime(fade.duration())
        self.assertTrue(window.status_line.isHidden())
        window._on_operation_progress(3, 3, "Finishing…")
        self.assertTrue(window.status_line.isVisible())
        self.assertEqual(window._status_opacity.opacity(), 1.0)

    def test_last_result_can_be_reopened_with_counts_and_failed_filename(self) -> None:
        source = self.workspace / "sources"
        source.mkdir()
        copyfile(PNG, source / "Existing.png")
        self.assertTrue(self.ops.run_conversion(self.ops.ConversionRequest(
            source, self.paths, (16, 32), "None",
        )).ok)
        copyfile(SVG, source / "New.svg")
        damaged = source / "cancel-broken.png"
        damaged.write_bytes(b"not a PNG")

        window = self._open_window()
        window.set_quality_preset("16-32")
        window._set_input(str(source))
        window._completion_idle_timer.setInterval(30)
        self.assertTrue(window.btn_last_result.isHidden())
        window.btn_run.click()
        self._wait_for(lambda: not window._run_in_progress, "Conversion did not finish")
        self._wait_for(window.bar.isHidden, "Progress did not fade")

        self.assertEqual(window.status_line.text(), "Finished with errors.")
        self.assertTrue(window.result_detail.isVisible())
        window._status_fade.setCurrentTime(150_000)
        self.assertTrue(0 < window._detail_opacity.opacity() < 1)
        self.assertEqual(window._detail_opacity.opacity(), window._status_opacity.opacity())
        window._status_fade.setCurrentTime(window._status_fade.duration())
        self.assertTrue(window.status_line.isHidden())
        self.assertTrue(window.result_detail.isHidden())
        self.assertTrue(window.btn_last_result.isVisible())
        self.assertTrue(window.conversion_summary.isHidden())
        window.btn_last_result.click()
        self.assertTrue(window.conversion_summary.isVisible())
        summary = window.conversion_summary.toPlainText()
        self.assertIn("Created 1    Skipped 1    Failed 1", summary)
        self.assertIn(str(damaged), summary)
        window.btn_last_result.click()
        self.assertTrue(window.conversion_summary.isHidden())
        window.btn_last_result.click()
        self.assertEqual(window.conversion_summary.toPlainText(), summary)

    def test_archive_fits_a_small_window_and_keeps_last_import_first(self) -> None:
        window = self._open_window()
        archive = window.archive_sidebar
        work_area = QtCore.QRect(0, 0, 1280, 680)
        splash = SimpleNamespace(
            _main_window=window,
            screen=lambda: SimpleNamespace(availableGeometry=lambda: work_area),
            frameGeometry=lambda: work_area,
        )
        self.splash._show_main(splash)
        self.assertTrue(work_area.contains(window.frameGeometry()))
        self.assertEqual(archive.handle.height(), archive.height())

        window.resize(860, 480)
        incoming = self.workspace / "incoming"
        incoming.mkdir()
        imported = []
        for index, name in enumerate(("Forge Alpha.png", "Orbit.png", "Forge Beta.png")):
            path = incoming / name
            copyfile(PNG, path)
            modified = 1700000000 - index
            os.utime(path, (modified, modified))
            destination = self.engine.mirror_copy_to_archive_sources(path, paths=self.paths)
            self.assertIsNotNone(destination)
            imported.append(destination)
        alpha, _, beta = imported
        self._add_archive_images(archive, *self.engine.list_archive_source_images(paths=self.paths))
        self.app.processEvents()
        closed_edge = archive.handle.mapToGlobal(QtCore.QPoint()).x()

        for _ in range(35):
            if archive.handle.hasFocus():
                break
            QtTest.QTest.keyClick(self.app.focusWidget() or window, QtCore.Qt.Key_Tab)
        self.assertTrue(archive.handle.hasFocus())
        QtTest.QTest.keyClick(archive.handle, QtCore.Qt.Key_Space)
        self._wait_for(lambda: archive._width_anim.state() == QtCore.QAbstractAnimation.Stopped, "Drawer did not open")
        self.assertTrue(archive.is_open())
        self.assertLess(archive.width(), self.archive_module.EXPANDED_WIDTH)
        self.assertEqual(archive.handle.height(), archive.height())
        self.assertLess(archive.handle.mapToGlobal(QtCore.QPoint()).x(), closed_edge)
        self.assertEqual(archive.panel_host.x(), archive.handle.geometry().right() + 1)
        self.assertEqual(window.main_scroll.verticalScrollBar().maximum(), 0)
        self.assertTrue(window.main_scroll.viewport().rect().contains(window.sage_card.geometry()))
        self.assertFalse(archive.header.findChildren(QtWidgets.QComboBox))

        archive.search_edit.setText("fOrGe")
        self.assertEqual(archive.count_label.text(), "2 of 3 items")
        archive.scroll.setFocus()
        QtTest.QTest.keyClick(archive.scroll, QtCore.Qt.Key_Right)
        self.assertEqual(archive.current_path(), beta)

        os.utime(alpha, (1700000010, 1700000010))
        self._add_archive_images(archive, *self.engine.list_archive_source_images(paths=self.paths))
        self.assertEqual(archive.current_path(), beta)
        self.assertEqual(archive.search_edit.text(), "fOrGe")
        archive.scroll.setFocus()
        QtTest.QTest.keyClick(archive.scroll, QtCore.Qt.Key_Left)
        self.assertEqual(archive.current_path(), beta)

        latest_input = incoming / "Forge Latest.png"
        copyfile(PNG, latest_input)
        os.utime(latest_input, (1600000000, 1600000000))
        latest = self.engine.mirror_copy_to_archive_sources(latest_input, paths=self.paths)
        self.assertIsNotNone(latest)
        self._add_archive_images(archive, *self.engine.list_archive_source_images(paths=self.paths))
        self.assertEqual(archive.current_path(), beta)
        self.assertEqual(archive.count_label.text(), "3 of 4 items")
        QtTest.QTest.keyClick(archive.scroll, QtCore.Qt.Key_Left)
        self.assertEqual(archive.current_path(), latest)
        self.assertTrue(archive._items[str(latest.resolve())]._keyboard_focused)

        bottom_of_rail = QtCore.QPoint(archive.handle.width() // 2, archive.handle.height() - 8)
        QtTest.QTest.mouseClick(archive.handle, QtCore.Qt.LeftButton, pos=bottom_of_rail)
        self._wait_for(lambda: not archive.panel_host.isVisible(), "Drawer did not close")
        self.assertFalse(archive.is_open())
        self.assertEqual(archive.width(), self.archive_module.COLLAPSED_WIDTH)
        self.assertEqual(archive.handle.height(), archive.height())

    def test_archive_import_times_survive_retry_rename_and_storage_relocation(self) -> None:
        from GeneratedImageInfo import ImageOrigin, archive_added_ns, load_record, move_record, save_record

        incoming = self.workspace / "original.png"
        copyfile(PNG, incoming)
        original = self.engine.mirror_copy_to_archive_sources(incoming, paths=self.paths)
        self.assertIsNotNone(original)
        added = archive_added_ns(original)
        self.assertEqual(self.engine.mirror_copy_to_archive_sources(incoming, paths=self.paths), original)
        self.assertEqual(archive_added_ns(original), added)

        saved, collision = self.engine.mirror_copy_to_archive_sources_ex(
            incoming, paths=self.paths, target_name="Generator save.png",
        )
        self.assertIsNone(collision)
        self.assertIsNotNone(saved)
        saved_at = archive_added_ns(saved)
        self.assertGreater(saved_at, added)
        save_record(saved, ImageOrigin("Test generator", prompt="An icon"))
        self.assertEqual(archive_added_ns(saved), saved_at)

        renamed = original.with_name("Renamed image.png")
        original.rename(renamed)
        move_record(original, renamed)
        self.assertEqual(archive_added_ns(renamed), added)

        legacy = self.paths.images_dir / "Legacy image.png"
        copyfile(PNG, legacy)
        os.utime(legacy, (1500000000, 1500000000))
        legacy_added = archive_added_ns(legacy)
        self.assertNotEqual(legacy_added, legacy.stat().st_mtime_ns)

        target_root = self.workspace / "relocated"
        with patch.object(self.ops, "ensure_iconmaker_folder_icons"):
            result = self.ops.relocate_archive_storage(self.paths.storage_root, target_root)
        self.assertTrue(result.ok, result.message)
        target = self.engine.EnginePaths.from_archive_storage_root(target_root)
        for image, expected in ((renamed, added), (saved, saved_at), (legacy, legacy_added)):
            with self.subTest(image=image.name):
                self.assertEqual(archive_added_ns(target.images_dir / image.name), expected)
        self.assertEqual(load_record(target.images_dir / saved.name)["prompt"], "An icon")

    def _sky_settings(self):
        from AppTheme import theme_manager
        from PlanetSkies import SKY_KEY

        theme = theme_manager()
        theme.select("Dark")
        settings = theme.settings
        if settings.contains(SKY_KEY):
            self.addCleanup(settings.setValue, SKY_KEY, settings.value(SKY_KEY))
        else:
            self.addCleanup(settings.remove, SKY_KEY)
        return settings

    def test_launch_sky_excludes_the_previous_world_and_matches_the_splash(self) -> None:
        from PlanetSkies import SKY_KEY, WORLDS, SkyLight, choose_launch_sky, current_world

        self.enterContext(patch("PlanetSkies.sky_light", return_value=SkyLight()))
        settings = self._sky_settings()
        with patch("PlanetSkies.random.choice", side_effect=lambda choices: choices[-1]) as pick:
            for previous in WORLDS:
                with self.subTest(previous=previous.name):
                    settings.setValue(SKY_KEY, previous.name)
                    choose_launch_sky(settings)
                    self.assertCountEqual(pick.call_args.args[0], [w for w in WORLDS if w != previous])
                    self.assertNotEqual(current_world(settings), previous)

        chosen = current_world(settings)
        splash = self.splash("Dark")
        self.addCleanup(splash.abort)
        window = self._open_window()
        self.assertEqual(splash._sky.world, chosen)
        self.assertEqual(window.centralWidget()._sky.world, chosen)

    def test_daytime_launch_excludes_other_planets_sharing_the_previous_landscape(self) -> None:
        from PlanetSkies import SKY_KEY, WORLDS, choose_launch_sky, current_world, sky_light

        settings = self._sky_settings()
        with patch("PlanetSkies.sky_light", return_value=sky_light(time(17))):
            for previous in WORLDS:
                settings.setValue(SKY_KEY, previous.name)
                with patch("PlanetSkies.random.choice", side_effect=lambda choices: choices[0]) as pick:
                    choose_launch_sky(settings)
                    groups = pick.call_args_list[0].args[0]
                    self.assertEqual(len(groups), 5)
                    self.assertCountEqual([w for group in groups for w in group],
                                          [w for w in WORLDS if w.landscape != previous.landscape])
                    self.assertNotEqual(current_world(settings).landscape, previous.landscape)

    def test_workspace_keeps_moons_clear_of_the_source_field_on_resize(self) -> None:
        from PlanetSkies import SKY_KEY, WORLDS, SkyLight

        self.enterContext(patch("AppAmbient.sky_light", return_value=SkyLight()))
        settings = self._sky_settings()
        window = self._open_window()
        root = window.centralWidget()
        field = window.edit_input
        for width, height in ((860, 480), (1180, 760), (1920, 1040)):
            window.resize(width, height)
            self.app.processEvents()
            below_field = field.mapTo(root, field.rect().bottomLeft()).y() + 1
            for world in WORLDS:
                with self.subTest(world=world.name, width=width):
                    settings.setValue(SKY_KEY, world.name)
                    sky = root._sky
                    sky.sync_world()
                    self.assertEqual(sky.world, world)
                    for _, center, radius in sky._moons(sky.frame(root.rect())):
                        self.assertGreaterEqual(center.y() - radius, below_field)
                        self.assertLess(center.y() + radius, root.height())
                        self.assertLess(center.x() + radius, root.width())

    def test_all_skies_have_moving_clouds_and_glowing_moons(self) -> None:
        from PySide6 import QtGui
        from AppAmbient import NightSky
        from PlanetSkies import SKY_KEY, WORLDS, SkyLight

        self.enterContext(patch("AppAmbient.sky_light", return_value=SkyLight()))
        settings = self._sky_settings()
        self.assertCountEqual([len(w.moons) for w in WORLDS], [1] * 6 + [2] * 3 + [3])
        for world in WORLDS:
            with self.subTest(world=world.name):
                settings.setValue(SKY_KEY, world.name)
                sky = NightSky()
                self.assertEqual(sky.world, world)
                self.assertFalse(sky.image.isNull())
                bounds = sky.image.rect()
                positions = []
                frames = []
                for seconds in (0, 3.5):
                    sky.seconds = seconds
                    positions.append([rect.x() for rect, _, _ in sky._banks(bounds) if rect.x() >= 0])
                    image = QtGui.QImage(bounds.size(), QtGui.QImage.Format_RGB32)
                    image.fill(QtCore.Qt.black)
                    # A passing cloud would otherwise pass the changing moonlight check.
                    with patch.object(sky, "_banks", return_value=()), QtGui.QPainter(image) as painter:
                        sky.draw(painter, bounds, 1.0)
                        damage = sky.motion_region(bounds)
                    frames.append(image)
                self.assertEqual(len(positions[0]), 4)
                self.assertTrue(all(x != y for x, y in zip(*positions, strict=True)))
                for moon in world.moons:
                    x, y, r = moon.x, moon.y, moon.radius
                    self.assertTrue(all((sx - x)**2 + (sy - y)**2 > r**2 for sx, sy in world.stars))
                    # Native-size coordinates let us sample the halo beyond the painted disk.
                    halo = QtCore.QRect(x + r, y - r // 2, r // 2, r)
                    self.assertTrue(QtGui.QRegion(halo).subtracted(damage).isEmpty())
                    self.assertNotEqual(frames[0].copy(halo), frames[1].copy(halo))

    def test_night_sky_stays_visible_through_the_workspace(self) -> None:
        from PlanetSkies import SKY_KEY, SkyLight

        self.enterContext(patch("AppAmbient.sky_light", return_value=SkyLight()))
        self._sky_settings().setValue(SKY_KEY, "Aetheris")
        window = self._open_window()
        card = window.btn_sage.parentWidget()
        for width in (1180, 1920):
            with self.subTest(width=width):
                window.resize(width, 850)
                self.app.processEvents()
                # Sample an unoccupied part of the Sage card, away from the
                # title and artwork. An opaque panel hides the stellar highlights.
                origin = card.mapTo(window, QtCore.QPoint(30, 60))
                sample = window.grab(QtCore.QRect(origin, QtCore.QSize(300, 140))).toImage()
                levels = [sample.pixelColor(x, y).lightness()
                          for y in range(0, sample.height(), 3)
                          for x in range(0, sample.width(), 3)]
                self.assertLess(sum(levels) / len(levels), 80)
                self.assertGreater(max(levels) - min(levels), 80)

    def test_local_sky_fades_and_wraps_at_midnight(self) -> None:
        from PlanetSkies import SkyLight, sky_light

        for hour in (0, 6, 21, 23):
            self.assertEqual(sky_light(time(hour)), SkyLight())
        self.assertEqual(sky_light(time(7, 30)), SkyLight(midday=128))
        self.assertEqual(sky_light(time(9)), SkyLight(midday=255))
        for hour in (10, 12, 16):
            self.assertEqual(sky_light(time(hour)), SkyLight(midday=255, horizon=255))
        self.assertEqual(sky_light(time(17)), SkyLight(midday=127, evening=128, horizon=255))
        self.assertEqual(sky_light(time(18)), SkyLight(evening=255, horizon=255))
        self.assertEqual(sky_light(time(19)), SkyLight(evening=255))
        self.assertEqual(sky_light(time(20)), SkyLight(evening=127))

    def test_planet_sky_pairs_render_and_blend_in_the_same_crop(self) -> None:
        from PySide6 import QtGui
        from AppAmbient import NightSky
        from PlanetSkies import SKY_KEY, WORLDS, sky_light

        settings = self._sky_settings()
        clock = self.enterContext(patch("AppAmbient.sky_light"))
        bounds = QtCore.QRect(0, 0, 480, 230)
        landscapes = {world.landscape: world for world in WORLDS}
        self.assertEqual(len(landscapes), 6)
        for world in landscapes.values():
            with self.subTest(world=world.name):
                settings.setValue(SKY_KEY, world.name)
                clock.return_value = sky_light(time(12))
                sky = NightSky()
                sky.seconds = 2
                crop = sky.frame(bounds)
                self.assertAlmostEqual(crop.bottom(), bounds.height())
                frames = []
                for hour in (12, 17, 18):
                    clock.return_value = sky_light(time(hour))
                    sky.sync_light()
                    self.assertEqual(sky.frame(bounds), crop)
                    self.assertEqual(sky._night, 0)
                    self.assertIsNone(sky.meteor(bounds))
                    image = QtGui.QImage(bounds.size(), QtGui.QImage.Format_RGB32)
                    with QtGui.QPainter(image) as painter:
                        sky.draw(painter, bounds, 1)
                    frames.append(image)
                midday, blend, evening = frames
                self.assertNotEqual(midday, evening)
                for point in (QtCore.QPoint(75, 80), QtCore.QPoint(350, 210)):
                    a, b, c = [frame.pixelColor(point).getRgb() for frame in frames]
                    for channel in range(3):
                        self.assertAlmostEqual(b[channel], (a[channel] + c[channel]) / 2, delta=3)

    def test_sky_catches_up_on_restore_without_changing_planet(self) -> None:
        from PlanetSkies import sky_light

        self._sky_settings()
        clock = self.enterContext(patch("AppAmbient.sky_light", return_value=sky_light(time(12))))
        window = self._open_window()
        root = window.centralWidget()
        sky = root._sky
        world = sky.world
        self.assertEqual(sky._night, 0)
        window.showMinimized()
        self.app.processEvents()
        self.assertFalse(root._animation._light_timer.isActive())
        clock.return_value = sky_light(time(22))
        window.showNormal()
        window.activateWindow()
        self._wait_for(lambda: sky._night == 1, "Sky did not follow the new local time")
        self.assertEqual(sky.world, world)
        self.assertFalse(sky._day_images)
        self.assertTrue(root._animation._light_timer.isActive())

    def test_sky_starts_on_first_show_and_pauses_when_minimized(self) -> None:
        window = self._open_window()
        window._theme.select("Dark")
        sky = window.centralWidget()._sky
        self._wait_for(lambda: sky.seconds > 0, "Sky did not start on first activation")
        bounds = window.centralWidget().rect()

        def positions():
            # A cloud crossing the frame edge is drawn twice but moves as one layer.
            return {sprite.cacheKey(): target.x() for target, sprite, _ in sky._banks(bounds)
                    if target.x() >= 0}

        before = positions()
        self.assertEqual(len(before), 4)
        window.showMinimized()
        self.app.processEvents()
        paused = sky.seconds
        QtTest.QTest.qWait(200)
        self.assertEqual(sky.seconds, paused)
        window.showNormal()
        window.activateWindow()
        self._wait_for(lambda: sky.seconds > paused, "Sky did not resume")
        after = positions()
        distances = {(after[key] - x) % bounds.width() for key, x in before.items()}
        self.assertNotIn(0, distances)
        self.assertEqual(len(distances), 4)

    def test_sapphire_frame_tracks_all_four_edges_after_resize(self) -> None:
        from PySide6 import QtGui
        from SapphireFrame import BEVEL, SapphireFrame

        frame = SapphireFrame()
        for w, h, scale in ((860, 480, 1), (1180, 760, 1.25), (1180, 760, 1.5), (1180, 760, 2)):
            with self.subTest(size=(w, h), scale=scale):
                surface = QtGui.QPixmap(round(w * scale), round(h * scale))
                surface.setDevicePixelRatio(scale)
                surface.fill(QtCore.Qt.transparent)
                with QtGui.QPainter(surface) as painter:
                    frame.draw(painter, QtCore.QRect(0, 0, w, h))
                image = surface.toImage()
                for distance, opaque in ((BEVEL // 2, True), (BEVEL + 2, False)):
                    for x, y in ((distance, h / 2), (w - distance, h / 2),
                                 (w / 2, distance), (w / 2, h - distance)):
                        alpha = image.pixelColor(round(x * scale), round(y * scale)).alpha()
                        self.assertEqual(alpha, 255 if opaque else 0)

    def test_sapphire_outline_keeps_straight_sides_and_16px_chamfers_after_resize(self) -> None:
        from PySide6 import QtGui
        from SapphireFrame import sapphire_outline

        window = self._open_window()
        window._theme.select("Dark")
        for w, h in ((1180, 760), (860, 480), (1180, 760)):
            with self.subTest(size=(w, h)):
                window.resize(w, h)
                self.app.processEvents()
                corners = ((16, 0), (w - 16, 0), (w, 16), (w, h - 16),
                           (w - 16, h), (16, h), (0, h - 16), (0, 16))
                expected = QtGui.QRegion(QtGui.QPolygon([QtCore.QPoint(x, y) for x, y in corners]))
                outline = sapphire_outline(window.rect()).toFillPolygon().toPolygon()
                self.assertEqual(QtGui.QRegion(outline), expected)
                if not window._use_native_window_controls:
                    self.assertEqual(window.mask(), expected)

    def test_dark_controls_and_painted_accents_share_the_palette(self) -> None:
        from AppTheme import theme_color, theme_css, theme_manager

        theme = theme_manager()
        theme.select("Dark")
        accent = theme_color("#36c9e8")
        self.assertEqual(accent.name(), theme.colors.accent)
        self.assertEqual(theme_css("#36c9e8"), accent.name())
        self.assertEqual(theme_css("rgba(54,201,232,0.62)"),
                         f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 0.62)")
        self.assertNotEqual(theme_color("#0b1423"), theme_color("#111d31"))

    def test_workspace_scales_with_window_and_fits_beside_archive(self) -> None:
        window = self._open_window()
        window.btn_last_result.show()
        viewport = window.main_scroll.viewport()
        workspace = window.main_area
        cards = window.source_card, window.conversion_card, window.sage_card
        previous = None
        for width, height in ((860, 480), (1180, 760), (1920, 1040), (2560, 1440)):
            with self.subTest(size=(width, height)):
                window.resize(width, height)
                self.app.processEvents()
                self.assertEqual(workspace.size(), viewport.size())
                for card, fraction in zip(cards, (0.30, 0.21, 0.46)):
                    self.assertEqual(card.width(), viewport.width())
                    self.assertAlmostEqual(card.height() / viewport.height(), fraction, delta=0.02)
                dimensions = (window.btn_run.width(), window.edit_input.height(),
                              window.btn_sage.iconSize().height(), window.title_bar.height())
                if previous is not None:
                    self.assertTrue(all(a > b for a, b in zip(dimensions, previous)))
                previous = dimensions
                self.assertFalse(window.btn_sage.mask().contains(QtCore.QPoint(0, 0)))
                self.assertTrue(window.btn_sage.mask().contains(window.btn_sage.rect().center()))

        archive = window.archive_sidebar
        archive.expand()
        self._wait_for(lambda: archive._width_anim.state() == QtCore.QAbstractAnimation.Stopped, "Drawer did not open")
        window.mode_seg.set_mode("folder")
        window.resize(860, 480)
        self._wait_for(lambda: workspace.size() == viewport.size(), "Compact layout did not settle")
        self.assertEqual(window.main_scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(window.main_scroll.verticalScrollBar().maximum(), 0)
        self.assertGreater(window.chk_recursive.x(), window.mode_seg.geometry().right())

        actions = (window.btn_run, window.btn_last_result, window.btn_open_icons_folder)
        centers = [button.geometry().center() for button in actions]
        self.assertLess(centers[0].x(), centers[1].x())
        self.assertLess(centers[1].x(), centers[2].x())
        self.assertAlmostEqual(centers[0].y(), centers[2].y(), delta=1)
        self.assertGreater(window.status_line.y(), max(button.geometry().bottom() for button in actions))

        caption = window.findChild(QtWidgets.QLabel, "SageHint")
        self.assertGreaterEqual(caption.width(), caption.fontMetrics().horizontalAdvance(caption.text()))

    def test_resize_grips_stay_in_the_sapphire_rim(self) -> None:
        window = self._open_window()
        root = window.centralWidget()
        self.assertFalse(root._resize_edges(root.rect().center()))
        self.assertFalse(root._resize_edges(QtCore.QPoint(12, 12)))
        left = QtCore.QPoint(3, root.height() // 2)
        if not window._use_native_window_controls:
            self.assertEqual(root._resize_edges(left), QtCore.Qt.LeftEdge)
            self.assertEqual(root._resize_edges(QtCore.QPoint(18, 3)), QtCore.Qt.LeftEdge | QtCore.Qt.TopEdge)
        window.showMaximized()
        self.app.processEvents()
        self.assertFalse(root._resize_edges(left))


if __name__ == "__main__":
    unittest.main()
