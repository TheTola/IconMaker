"""Exercise the real generator timers and scripts without contacting a provider."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PySide6 import QtCore, QtQml, QtTest, QtWidgets


class ChatGPTSkipLinkTests(unittest.TestCase):
    def test_only_keyboard_navigation_reveals_the_skip_link(self):
        self.enterContext(patch.dict(os.environ, {
            "QT_QPA_PLATFORM": "offscreen", "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu",
            "QT_QUICK_BACKEND": "software", "QT_OPENGL": "software",
        }))
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from ImageSiteHub import QWebEngineProfile, SiteView

        profile = QWebEngineProfile()
        window = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(window)
        toolbar = QtWidgets.QPushButton("Toolbar")
        view = SiteView(profile, "ChatGPT", [])
        layout.addWidget(toolbar)
        layout.addWidget(view)
        self.addCleanup(app.sendPostedEvents, None, QtCore.QEvent.DeferredDelete)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        loaded = QtTest.QSignalSpy(view.loadFinished)
        view.setHtml("""
            <!doctype html><style>
                .sr-only { position:absolute; clip-path:inset(50%); }
                .sr-only:focus-within { clip-path:none; }
            </style>
            <body data-app-shell-frame>
              <div class="sr-only"><a class="button-link" id="skip" href="#dynamic-id">Skip to content</a></div>
              <main id="dynamic-id" tabindex="-1"><button id="next">Next</button></main>
            </body>
        """, QtCore.QUrl("https://chatgpt.com/"))
        window.show()
        window.activateWindow()
        toolbar.setFocus()
        self.assertTrue(loaded.count() or loaded.wait(8000))
        self.assertTrue(loaded.at(0)[0])

        def check_focus(element, visible):
            # Focus changes cross the WebEngine renderer process asynchronously.
            results = []
            for _ in range(100):
                view.page().runJavaScript("""
                    JSON.stringify([document.activeElement.id,
                        getComputedStyle(document.getElementById('skip').parentElement).clipPath === 'none'])
                """, results.append)
                QtTest.QTest.qWait(20)
                if results and json.loads(results[-1]) == [element, visible]:
                    break
            self.assertTrue(results)
            self.assertEqual(json.loads(results[-1]), [element, visible])

        QtTest.QTest.keyClick(toolbar, QtCore.Qt.Key_Tab)
        check_focus("skip", True)
        target = view.focusProxy()
        QtTest.QTest.keyClick(target, QtCore.Qt.Key_Tab)
        check_focus("next", False)
        QtTest.QTest.keyClick(target, QtCore.Qt.Key_Tab, QtCore.Qt.ShiftModifier)
        check_focus("skip", True)
        QtTest.QTest.mouseClick(target, QtCore.Qt.LeftButton)
        # Wait for Chromium to process the click before simulating autofocus.
        check_focus("", False)
        view.page().runJavaScript("document.getElementById('skip').focus()")
        check_focus("skip", False)
        QtTest.QTest.keyClick(target, QtCore.Qt.Key_Tab)
        check_focus("next", False)
        QtTest.QTest.keyClick(target, QtCore.Qt.Key_Tab, QtCore.Qt.ShiftModifier)
        check_focus("skip", True)
        QtTest.QTest.keyClick(target, QtCore.Qt.Key_Return)
        check_focus("dynamic-id", False)


class OfflineView(QtWidgets.QWidget):
    loadStarted = QtCore.Signal()
    loadFinished = QtCore.Signal(bool)
    urlChanged = QtCore.Signal(QtCore.QUrl)
    addImageRequested = QtCore.Signal(str)
    popupCreated = QtCore.Signal(object)

    def __init__(self, _profile, _provider, _popups, parent):
        super().__init__(parent)
        self.page = Mock()

    def load(self, url):
        self.loadStarted.emit()
        self.url = Mock(return_value=url)
        self.urlChanged.emit(url)

    def reload(self):
        self.load(self.url())


class GeneratorWindowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.enterClassContext(patch.dict(os.environ, {
            "QT_QPA_PLATFORM": "offscreen", "USERPROFILE": str(profile),
            "LOCALAPPDATA": str(profile), "APPDATA": str(profile),
            "QT_QPA_FONTDIR": str(Path(os.environ.get("WINDIR", "")) / "Fonts"),
        }))
        cls.enterClassContext(patch.object(Path, "home", return_value=profile))
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        native_settings = QtCore.QSettings

        class Settings(native_settings):
            def __init__(self, *_args, **_kwargs):
                super().__init__(str(profile / "settings.ini"), native_settings.IniFormat)

        cls.enterClassContext(patch.object(QtCore, "QSettings", Settings))
        import ImageSiteHub

        cls.module = ImageSiteHub
        cls.enterClassContext(patch.object(ImageSiteHub, "QWebEngineProfile"))
        cls.enterClassContext(patch.object(ImageSiteHub, "SiteView", OfflineView))
        cls.enterClassContext(patch.object(ImageSiteHub.GenLog, "write_line"))

    def setUp(self):
        QtCore.QSettings().clear()
        QtCore.QSettings().setValue("appearance/theme", "Dark")
        self.hub = self.module.ImageSiteHub(sign_in_only=True)
        self.addCleanup(self.hub.deleteLater)
        self.addCleanup(self._close_window)
        self.hub.show()

    def _close_window(self):
        with patch.object(self.hub.gallery, "review_unsaved", return_value=True):
            self.hub.close()
        self.app.processEvents()

    def open_provider(self, name):
        self.hub._select_source(name, remember=False)
        view = self.hub._current_view()
        view.loadFinished.emit(True)
        self.app.processEvents()
        view.page().runJavaScript.reset_mock()
        return view


class ConversationResumeTests(GeneratorWindowCase):
    HOME = "https://chatgpt.com/"
    CHAT = HOME + "c/abc-123"
    GPT_CHAT = HOME + "g/g-foo/c/abc-123"

    def restart(self):
        """Use a new window with the same temporary profile, as on a later launch."""
        self.hub._settings.sync()
        self.assertTrue(self.hub.close())
        self.app.processEvents()
        self.hub = self.module.ImageSiteHub()
        self.addCleanup(self.hub.deleteLater)
        self.hub.show()
        return self.hub._current_view()

    def saved_chat(self):
        return self.hub._settings.value(self.module.CHATGPT_LAST_CHAT_KEY, "")

    def visit_chat(self, url, result):
        # ChatGPT can change the conversation without triggering a new page load.
        view = self.hub._current_view()
        view.url.return_value = QtCore.QUrl(url)
        view.urlChanged.emit(view.url())
        key = self.hub._conversation_key("ChatGPT", view.url())
        self.hub._on_existing_brief_probe("ChatGPT", key, result)

    def test_reopen_verified_chat_directly_without_a_second_brief(self):
        self.open_provider("ChatGPT")
        self.assertTrue(self.hub.resume_chat_checkbox.isChecked())
        self.visit_chat(self.CHAT + "?source=test#message", "prepared")
        self.assertEqual(self.saved_chat(), self.CHAT)
        view = self.restart()
        self.assertEqual(view.url().toString(), self.CHAT)
        view.loadFinished.emit(True)
        self.app.processEvents()
        self.hub._on_chatgpt_sign_in_probe("signed_in")
        script, callback = view.page().runJavaScript.call_args.args
        self.assertIn("return 'prepared'", script)
        callback("prepared")
        self.assertEqual(self.hub.provider_state("ChatGPT"), "ready")
        self.assertFalse(self.hub._sage_selection_started)
        for call in view.page().runJavaScript.call_args_list:
            self.assertNotIn("execCommand", call.args[0])

    def test_newer_existing_gpt_chat_wins_over_a_late_result_from_another_chat(self):
        view = self.open_provider("ChatGPT")
        view.url.return_value = QtCore.QUrl(self.HOME + "c/previous")
        view.urlChanged.emit(view.url())
        self.hub._probe_existing_brief("ChatGPT")
        late = view.page().runJavaScript.call_args.args[-1]
        self.visit_chat(self.GPT_CHAT + "?ref=sidebar#turn", "existing")
        late("prepared")
        self.assertEqual(self.saved_chat(), self.GPT_CHAT)
        self.assertEqual(self.restart().url().toString(), self.GPT_CHAT)

    def test_opt_out_does_not_navigate_and_enabling_remembers_the_verified_chat(self):
        view = self.open_provider("ChatGPT")
        self.visit_chat(self.CHAT, "existing")
        with patch.object(view, "load", wraps=view.load) as load:
            self.hub.resume_chat_checkbox.click()
            self.assertFalse(self.saved_chat())
            self.assertFalse(self.hub._settings.value(self.module.CHATGPT_RESUME_KEY, True, type=bool))
            self.hub.resume_chat_checkbox.click()
            self.assertEqual(self.saved_chat(), self.CHAT)
            load.assert_not_called()

    def test_disabling_blocks_legacy_restore_on_the_next_launch(self):
        self.open_provider("ChatGPT")
        self.visit_chat(self.CHAT, "prepared")
        self.hub.resume_chat_checkbox.click()
        self.assertEqual(self.restart().url().toString(), self.HOME)
        self.assertFalse(self.hub.resume_chat_checkbox.isChecked())
        self.assertFalse(self.saved_chat())

    def test_new_chat_clears_resume_without_reopening_a_legacy_chat(self):
        view = self.open_provider("ChatGPT")
        self.visit_chat(self.CHAT, "prepared")
        self.hub.new_chat_button.click()
        self.assertEqual(view.url().toString(), self.HOME)
        self.assertTrue(self.hub.resume_chat_checkbox.isChecked())
        self.assertFalse(self.saved_chat())
        self.assertEqual(self.restart().url().toString(), self.HOME)

    def test_last_legacy_prepared_chat_is_used_before_any_new_preference(self):
        self.hub._settings.setValue("image_generator/prepared_chatgpt", [self.CHAT, self.GPT_CHAT])
        self.assertEqual(self.restart().url().toString(), self.GPT_CHAT)

    def test_invalid_saved_urls_never_load(self):
        for invalid in (
            "http://chatgpt.com/c/abc-123",
            "https://user:pass@chatgpt.com/c/abc-123",
            "https://chatgpt.com.example.test/c/abc-123",
            "https://chatgpt.com:8443/c/abc-123",
            self.HOME + "other/c/abc-123",
            self.HOME + "c/abc-123/more",
            self.HOME + "c/local-unsaved",
            self.HOME + "c/abc%2Fdef",
            self.HOME + "c/",
        ):
            with self.subTest(url=invalid):
                self.hub._settings.setValue(self.module.CHATGPT_LAST_CHAT_KEY, invalid)
                self.assertEqual(self.restart().url().toString(), self.HOME)

    def test_failed_restore_falls_back_once_even_if_home_also_fails(self):
        self.hub._settings.setValue(self.module.CHATGPT_LAST_CHAT_KEY, self.CHAT)
        view = self.restart()
        self.assertEqual(view.url().toString(), self.CHAT)
        with patch.object(view, "load", wraps=view.load) as load:
            view.loadFinished.emit(False)
            self.app.processEvents()
            self.assertEqual(view.url().toString(), self.HOME)
            view.loadFinished.emit(False)
            self.app.processEvents()
            load.assert_called_once()
            self.assertEqual(self.saved_chat(), self.CHAT)

    def test_resume_timeout_opens_home_once_and_replacement_becomes_next_chat(self):
        self.hub._settings.setValue(self.module.CHATGPT_LAST_CHAT_KEY, self.CHAT)
        view = self.restart()
        generation = self.hub._site_generations["ChatGPT"]
        self.hub._site_start_timeout("ChatGPT", generation)
        self.assertEqual(view.url().toString(), self.HOME)
        view.loadFinished.emit(True)
        self.visit_chat(self.GPT_CHAT, "prepared")
        self.hub._site_start_timeout("ChatGPT", generation)
        self.assertEqual(self.saved_chat(), self.GPT_CHAT)
        self.assertEqual(self.restart().url().toString(), self.GPT_CHAT)

    def test_new_chat_does_not_drop_previews_or_reuse_previous_callbacks(self):
        view = self.open_provider("ChatGPT")
        self.visit_chat(self.CHAT, "prepared")
        self.hub.downloads.import_file("ChatGPT", Path(__file__).resolve().parents[1] / "IconForge-current-icon.png")
        delayed = self.hub._when_current("ChatGPT", lambda: self.fail("Stale callback"))
        self.hub.new_chat_button.click()
        view.loadFinished.emit(True)
        delayed()
        self.assertEqual(len(self.hub.gallery.unsaved_items()), 1)
        self.assertEqual(self.hub._brief_phase["ChatGPT"], "idle")
        self.assertTrue(self.hub._site_probe_timers["ChatGPT"].isActive())

    def test_cached_but_deleted_chat_falls_back_and_late_probe_cannot_restore_it(self):
        self.open_provider("ChatGPT")
        self.visit_chat(self.CHAT, "prepared")
        view = self.restart()
        view.loadFinished.emit(True)
        self.hub._on_chatgpt_sign_in_probe("signed_in")
        _, reply = view.page().runJavaScript.call_args.args
        reply("unavailable")
        self.assertEqual(view.url().toString(), self.HOME)
        view.loadFinished.emit(True)
        reply("prepared")
        self.assertFalse(self.saved_chat())
        self.assertEqual(self.hub._brief_phase["ChatGPT"], "idle")

    def test_chat_controls_fit_at_minimum_width_and_only_show_for_chatgpt(self):
        self.open_provider("ChatGPT")
        self.hub.resize(860, 560)
        self.hub._preserve_chat(draft=True)
        self.app.processEvents()
        self.assertEqual(self.hub.width(), 860)
        for widget in (self.hub.new_chat_button, self.hub.resume_chat_checkbox, self.hub.prepare_button):
            self.assertTrue(widget.isVisible())
            self.assertGreaterEqual(widget.width(), widget.minimumSizeHint().width())
        self.open_provider("Gemini")
        self.assertFalse(self.hub.new_chat_button.isVisible())
        self.assertFalse(self.hub.resume_chat_checkbox.isVisible())

    def test_reopen_keeps_history_available_but_only_imports_new_results(self):
        self.hub._settings.setValue(self.module.CHATGPT_LAST_CHAT_KEY, self.CHAT)
        view = self.open_provider("ChatGPT")
        self.hub._on_existing_brief_probe("ChatGPT", self.CHAT, "existing")
        self.hub._scan_generated_images("ChatGPT")
        script, _, callback = view.page().runJavaScript.call_args.args
        engine = QtQml.QJSEngine()
        engine.evaluate("""
            var images = [];
            var add = id => images.push({currentSrc: 'https://example.test/' + id, complete: true,
                naturalWidth: 1024, naturalHeight: 1024, closest: () => null});
            var window = {__iconForgeImageOrigin: url => url.endsWith('new') ? {prompt: 'Rose'} : null};
            var document = {querySelectorAll: s => s.includes('generated-image-gallery') ? images : []};
        """)
        with patch.object(self.hub.downloads, "stage_url") as stage:
            for addition in ("", "add('old')", "", "add('later')", ""):
                engine.evaluate(addition)
                callback(engine.evaluate(script).toString())
            stage.assert_not_called()
            self.assertEqual(len(self.hub._image_origins_by_url["ChatGPT"]), 2)
            engine.evaluate("add('new')")
            for _ in range(3):
                callback(engine.evaluate(script).toString())
            stage.assert_called_once()
            self.assertEqual(stage.call_args.kwargs["origin"].prompt, "Rose")
            self.hub._stage_site_image("ChatGPT", "https://example.test/old")
            self.assertEqual(stage.call_args.args[1].toString(), "https://example.test/old")


class ProviderPreparationTests(GeneratorWindowCase):
    def test_sage_picker_accepts_image_avatar_and_checks_the_selected_mention(self):
        view = self.open_provider("ChatGPT")
        self.hub._poll_sage_selection()
        script, _ = view.page().runJavaScript.call_args.args
        engine = QtQml.QJSEngine()
        engine.evaluate("""
            var location = {origin: 'https://chatgpt.com', pathname: '/'};
            var getComputedStyle = () => ({visibility: 'visible'});
            var control = {getClientRects: () => [1], getAttribute: () => null};
            var selected = [], clicks = 0;
            var option = Object.create(control);
            option.innerText = 'Sage of Iconer\\nIcon artwork';
            option.querySelector = selector => selector === 'img';
            option.click = () => clicks++;
            var choices = [option, option];
            var composer = {
                querySelector: () => null,
                querySelectorAll: s => s.includes('app-mention') ? selected : []
            };
            var editor = Object.create(control);
            editor.innerText = '@Sage of Iconer';
            editor.closest = () => composer;
            var document = {
                querySelectorAll: s => s.includes('data-list-navigation-item') ? choices : [editor],
                querySelector: () => null
            };
        """)
        self.assertEqual(engine.evaluate(script).toString(), "waiting")
        engine.evaluate("choices.pop()")
        self.assertEqual(engine.evaluate(script).toString(), "clicked")
        self.assertEqual(engine.evaluate("clicks").toInt(), 1)
        engine.evaluate("""
            var chip = {
                textContent: 'Sage of Iconer', hasAttribute: () => false,
                getAttribute: s => s === 'app-mention-display-name' ? chip.textContent : ''
            };
            selected = [chip];
        """)
        self.assertEqual(engine.evaluate(script).toString(), "selected")
        engine.evaluate("chip.textContent = 'Different assistant'")
        self.assertEqual(engine.evaluate(script).toString(), "occupied")
        engine.evaluate("chip.hasAttribute = () => true; chip.getAttribute = () => " +
                        json.dumps(self.module.SAGE_PLUGIN_ID))
        self.assertEqual(engine.evaluate(script).toString(), "selected")

    def test_chatgpt_draft_pauses_setup_but_keeps_image_import_available(self):
        view = self.open_provider("ChatGPT")
        self.hub._on_sage_selection_started("occupied")
        self.assertEqual(self.hub.provider_state("ChatGPT"), "manual")
        self.assertTrue(self.hub.prepare_button.isVisible())
        self.assertTrue(self.hub._image_scan_timers["ChatGPT"].isActive())
        self.assertFalse(self.hub._site_probe_timers["ChatGPT"].isActive())
        view.page().runJavaScript.assert_not_called()
        self.hub.prepare_button.click()
        self.assertTrue(self.hub._site_probe_timers["ChatGPT"].isActive())
        self.assertEqual(self.hub._brief_phase["ChatGPT"], "idle")

    def test_chatgpt_scan_pairs_each_result_with_its_request_or_captured_submission(self):
        view = self.open_provider("ChatGPT")
        self.hub._scan_generated_images("ChatGPT")
        script, world, callback = view.page().runJavaScript.call_args.args
        self.assertEqual(world, int(self.module.QWebEngineScript.ScriptWorldId.ApplicationWorld))
        engine = QtQml.QJSEngine()
        engine.evaluate("""
            var Node = {DOCUMENT_POSITION_FOLLOWING: 4};
            var images = [1, 3, 5].map(index => ({
                index, currentSrc: 'https://example.test/art/' + index, complete: true,
                naturalWidth: 1024, naturalHeight: 1024, alt: 'Generated image',
                closest: () => null
            }));
            var message = (index, innerText) => ({
                querySelector: () => null, innerText,
                compareDocumentPosition: image => index < image.index ? 4 : 2
            });
            var messages = [
                message(2, 'Sage of Iconer\\nCreate a photorealistic icon of a crystal skull'),
                message(4, 'Draw a red glass fox')
            ];
            var window = {__iconForgeImageOrigin: url => ({prompt: 'Draw a silver hawk'})};
            var document = {querySelectorAll: selector =>
                selector.includes('generated-image-gallery') ? images :
                selector.includes('data-user-message-bubble') ? messages : []};
        """)
        result = engine.evaluate(script)
        self.assertFalse(result.isError(), result.toString())
        with patch.object(self.hub.downloads, "stage_url") as stage:
            callback(result.toString())
            callback(result.toString())
        self.assertEqual([call.kwargs["origin"].prompt for call in stage.call_args_list], [
            "Draw a silver hawk", "Create a photorealistic icon of a crystal skull", "Draw a red glass fox"
        ])

    def test_stale_sign_in_result_cannot_prepare_another_visit_to_same_url(self):
        view = self.open_provider("ChatGPT")
        self.hub._probe_chatgpt_sign_in()
        _, callback = view.page().runJavaScript.call_args.args
        self.hub._reload_selected_site()
        view.loadFinished.emit(True)
        callback("signed_in")
        self.assertFalse(self.hub._sage_selection_started)
        self.assertFalse(self.hub._chatgpt_site_signed_in)

    def test_switch_and_return_does_not_resume_a_delayed_send(self):
        view = self.open_provider("Gemini")
        self.hub._begin_brief_submission("Gemini")
        _, callback = view.page().runJavaScript.call_args.args
        callback("typed")
        self.hub._select_source("ChatGPT", remember=False)
        self.assertFalse(self.hub._image_scan_timers["Gemini"].isActive())
        self.hub._select_source("Gemini", remember=False)
        with patch.object(self.hub, "_send_brief") as send:
            QtTest.QTest.qWait(450)
        send.assert_not_called()
        self.assertTrue(self.hub._image_scan_timers["Gemini"].isActive())
        self.assertEqual(self.hub.provider_state("Gemini"), "unverified")

    def test_renderer_failure_stops_polling_and_invalidates_late_completion(self):
        view = self.open_provider("ChatGPT")
        self.hub._brief_phase["ChatGPT"] = "submitted"
        self.hub._brief_timers["ChatGPT"].start()
        self.hub._check_brief_submitted("ChatGPT")
        _, callback = view.page().runJavaScript.call_args.args
        self.hub._site_renderer_terminated("ChatGPT", QtCore.QProcess.CrashExit, 3)
        callback({"userSent": True, "inputUsable": True})
        view.loadFinished.emit(True)
        self.assertEqual(self.hub.provider_state("ChatGPT"), "error")
        for timers in (self.hub._site_probe_timers, self.hub._brief_timers, self.hub._image_scan_timers):
            self.assertFalse(timers["ChatGPT"].isActive())
        self.hub._reload_selected_site()
        view.loadFinished.emit(True)
        self.assertTrue(self.hub._site_probe_timers["ChatGPT"].isActive())

    def test_sage_setup_waits_for_message_evidence_before_marking_ready(self):
        view = self.open_provider("ChatGPT")
        script = view.page().runJavaScript
        self.hub._probe_chatgpt_sign_in()
        script.call_args.args[1]("signed_in")
        script.call_args.args[1]("selected")
        self.assertEqual(self.hub._brief_phase["ChatGPT"], "typing")
        script.call_args.args[1]("typed")
        QtTest.QTest.qWait(450)
        self.assertIn("buttons[0].click()", script.call_args.args[0])
        script.call_args.args[1]("clicked")
        self.hub._check_brief_submitted("ChatGPT")
        script.call_args.args[1]({"userSent": False, "inputUsable": True})
        self.assertEqual(self.hub.provider_state("ChatGPT"), "preparing")
        self.hub._check_brief_submitted("ChatGPT")
        script.call_args.args[1]({"userSent": True, "inputUsable": True})
        self.assertEqual(self.hub.provider_state("ChatGPT"), "ready")
        self.assertFalse(self.hub._brief_timers["ChatGPT"].isActive())

    def test_previous_timeout_cannot_abort_retry(self):
        self.open_provider("Gemini")
        delayed = self.hub._when_current("Gemini", lambda: self.hub._brief_input_timeout("Gemini"))
        self.hub._preparation_failed("Gemini", "Prompt unavailable", retry=True)
        self.hub._retry_preparation("Gemini")
        self.hub._begin_brief_submission("Gemini")
        delayed()
        self.assertEqual(self.hub._brief_phase["Gemini"], "typing")

    def test_navigation_does_not_attribute_a_completed_brief_to_an_unrelated_chat(self):
        view = self.open_provider("Gemini")
        self.hub._brief_phase["Gemini"] = "complete"
        self.hub._brief_completed_url["Gemini"] = view.url().toString()
        view.url.return_value = QtCore.QUrl("https://gemini.google.com/app/another-chat")
        view.urlChanged.emit(view.url())
        self.assertEqual(self.hub._brief_phase["Gemini"], "idle")
        self.assertFalse(self.hub._prepared_urls["Gemini"])
        self.hub._begin_brief_submission("Gemini")
        view.page().runJavaScript.assert_not_called()

    def test_one_bad_url_does_not_block_the_remaining_images_or_loop(self):
        self.open_provider("Gemini")
        images = ["https://example.test/broken", "https://example.test/valid"]
        with patch.object(self.hub.downloads, "stage_url", side_effect=[ValueError("broken"), True]) as stage:
            for _ in range(3):
                self.hub._on_generated_images_found("Gemini", images)
        self.assertEqual([call.args[1].toString() for call in stage.call_args_list], images)

    def test_send_script_preserves_draft_attachments_and_other_conversations(self):
        view = self.open_provider("ChatGPT")
        self.hub._brief_phase["ChatGPT"] = "typed"
        self.hub._send_brief("ChatGPT")
        script, callback = view.page().runJavaScript.call_args.args
        engine = QtQml.QJSEngine()
        engine.evaluate("""
            var location = {origin: 'https://chatgpt.com', pathname: '/'};
            var clicks = 0;
            var getComputedStyle = () => ({visibility: 'visible'});
            var control = {getClientRects: () => [1], getAttribute: () => null};
            var button = Object.create(control);
            button.title = 'Send message';
            button.click = () => clicks++;
            var composer = {
                querySelector: s => s.includes('attachment') && composer.attachment,
                querySelectorAll: s => s === 'button' ? [button] : []
            };
            var editor = Object.create(control);
            editor.closest = () => composer;
            var document = {querySelectorAll: () => [editor], querySelector: () => null};
        """)
        engine.evaluate("editor.value = " + json.dumps(self.module.OPENING_BRIEF))
        for change, expected in [
            ("location.pathname = '/c/other'", "other_page"),
            ("location.pathname = '/'; document.hidden = true", "other_page"),
            ("document.hidden = false; composer.attachment = true", "occupied"),
            ("composer.attachment = false; editor.value += ' personal note'", "changed"),
            ("editor.value = " + json.dumps(self.module.OPENING_BRIEF), "clicked"),
        ]:
            engine.evaluate(change)
            self.assertEqual(engine.evaluate(script).toString(), expected)
        self.assertEqual(engine.evaluate("clicks").toInt(), 1)
        callback("changed")
        self.assertEqual(self.hub._brief_phase["ChatGPT"], "failed")
        self.assertEqual(self.hub._preparation_retries["ChatGPT"], 0)

class GeneratorWorkspaceTests(GeneratorWindowCase):
    PNG = Path(__file__).resolve().parents[1] / "IconForge-current-icon.png"

    def setUp(self):
        super().setUp()
        import GenOps
        import Gen2
        from GeneratorGallery import IMAGE_SAVED_ROLE

        self.saved_role = IMAGE_SAVED_ROLE
        self.gallery = self.hub.gallery
        self.paths = Gen2.EnginePaths.from_archive_storage_root(Path(self.enterContext(TemporaryDirectory())))
        Gen2.ensure_archive_storage_dirs(self.paths)
        GenOps.save_archive_storage_root(self.paths.storage_root)

    def codex(self):
        from CodexImageService import CodexImageService

        starts = []
        self.enterContext(patch.object(CodexImageService, "start", lambda client: starts.append(client)))
        self.hub.source_buttons["Codex"].click()
        self.app.processEvents()
        panel = self.hub._codex
        self.assertEqual(starts, [panel.service])
        panel.service.connectionChanged.emit("Codex disconnected.")
        panel.retry_button.click()
        self.assertEqual(starts, [panel.service, panel.service])
        service = panel.service
        service._connected = service._account_checked = service._image_capability = True
        service._auth_type = "chatgpt"
        service._update_availability()
        self.assertFalse(panel.retry_button.isVisible())
        return panel

    def test_replacing_the_visible_name_also_updates_the_archive_save(self):
        self.hub.downloads.import_file("ChatGPT", self.PNG)
        self.gallery.name_edit.setText("Golden Dragon")
        self.gallery.archive_drop_target.click()
        self.assertEqual((self.paths.images_dir / "Golden Dragon.png").read_bytes(), self.PNG.read_bytes())

    def test_inline_name_and_save_survive_selection_and_collisions(self):
        self.hub.downloads.import_file("Gemini", self.PNG)
        item = self.gallery.saved_list.currentItem()
        self.gallery.name_edit.selectAll()
        QtTest.QTest.keyClicks(self.gallery.name_edit, "My art")
        self.hub.downloads.import_file("ChatGPT", self.PNG)
        self.assertEqual(self.gallery.count_label.text(), "2 unsaved")
        self.gallery.saved_list.setCurrentItem(item)
        self.assertEqual(self.gallery.name_edit.text(), "My art")
        existing = self.paths.images_dir / "My art.png"
        existing.write_bytes(b"existing")
        self.gallery.archive_drop_target.click()
        new = self.paths.images_dir / "My art (2).png"
        self.assertEqual(existing.read_bytes(), b"existing")
        self.assertEqual(new.read_bytes(), self.PNG.read_bytes())
        self.assertEqual(item.data(self.saved_role), str(new))
        self.assertFalse(self.gallery.archive_drop_target.isEnabled())
        self.assertEqual(len(self.gallery.unsaved_items()), 1)

    def test_close_can_keep_working_and_discard_cannot_lose_late_images(self):
        path = self.hub.downloads.import_file("Gemini", self.PNG)

        def respond(text, late=False):
            dialog = self.app.activeModalWidget()
            if late:
                self.hub.downloads.import_file("Codex", self.PNG)
            for button in dialog.findChildren(QtWidgets.QPushButton):
                if button.text() == text:
                    button.click()
                    return
            dialog.reject()

        QtCore.QTimer.singleShot(0, lambda: respond("Keep working"))
        self.assertFalse(self.hub.close())
        self.assertTrue(self.hub.isVisible())
        self.assertTrue(path.exists())
        QtCore.QTimer.singleShot(0, lambda: respond("Discard", late=True))
        self.assertFalse(self.hub.close())
        self.assertEqual(len(self.gallery.unsaved_items()), 2)
        QtCore.QTimer.singleShot(0, lambda: respond("Discard"))
        self.assertTrue(self.hub.close())
        self.assertFalse(path.exists())

    def test_partial_batch_save_on_close_can_be_corrected_without_duplicates(self):
        for source in ("Codex", "Gemini"):
            self.hub.downloads.import_file(source, self.PNG)
        counts = []

        def review():
            dialog = self.app.activeModalWidget()
            try:
                first, second = dialog.findChildren(QtWidgets.QLineEdit)
                first.setText("Lake")
                second.setText("bad/name")
                save = next(b for b in dialog.findChildren(QtWidgets.QPushButton)
                            if b.text() == "Save all to Archive")
                save.click()
                counts.append((len(self.gallery.unsaved_items()), first.isEnabled(), second.isEnabled()))
                second.setText("Ridge")
                save.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QtCore.QTimer.singleShot(0, review)
        self.assertTrue(self.hub.close())
        self.assertEqual(counts, [(1, False, True)])
        self.assertEqual(sorted(p.name for p in self.paths.images_dir.glob("*.png")), ["Lake.png", "Ridge.png"])

    def test_small_window_and_cancel_preserve_last_preview_and_references(self):
        panel = self.codex()
        panel._on_image_ready(str(self.PNG))
        panel._add_reference_images((self.PNG, self.PNG))
        self.hub.downloads.import_file("Codex", self.PNG)
        self.hub.resize(860, 560)
        self.app.processEvents()
        self.assertGreaterEqual(self.hub.content.width(), 510)
        self.assertTrue(self.gallery.rect().contains(self.gallery.archive_drop_target.geometry()))
        self.assertTrue(panel.rect().contains(panel.generate_button.geometry()))
        self.assertFalse(panel.generate_button.isEnabled())
        panel.prompt_edit.setPlainText("A silver bird")
        panel.prompt_edit.setFocus()
        self.app.processEvents()
        with patch.object(panel.service, "_send") as send:
            QtTest.QTest.keyClick(panel.prompt_edit, QtCore.Qt.Key_Return, QtCore.Qt.ControlModifier)
            self.assertEqual(send.call_args.args[0], "thread/start")
            self.assertEqual(panel.service._reference_images, (self.PNG,))
            self.assertFalse(panel.reference_button.isEnabled())
            self.assertEqual(panel.generate_button.text(), "Cancel")
            panel.generate_button.click()
            panel.service._on_thread_started({"result": {"thread": {"id": "discard"}}})
        self.assertFalse(panel.service.is_busy)
        self.assertTrue(panel.generate_button.isEnabled())
        self.assertEqual(panel.original_path, self.PNG)
        self.assertIs(panel.preview_stack.currentWidget(), panel.preview_label)
        self.assertFalse(panel.preview_label.image.isNull())

    def test_login_can_be_cancelled_if_browser_does_not_open(self):
        from PySide6 import QtGui

        panel = self.codex()
        with patch.object(panel.service, "_send") as send, patch.object(
            QtGui.QDesktopServices, "openUrl", return_value=False
        ):
            panel.sign_in_button.click()
            self.assertEqual(panel.generate_button.text(), "Cancel sign-in")
            panel.service._on_login_started({"result": {"loginId": "login", "authUrl": "https://example.invalid/"}})
            self.assertEqual(send.call_args.args[0], "account/login/cancel")
            panel.service._on_cancel_response({"result": {"status": "canceled"}})
            self.assertFalse(panel.service.is_busy)
