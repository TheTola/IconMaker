"""Exercise the Codex protocol and real image decoder without starting a server."""

from __future__ import annotations

import base64
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6 import QtWidgets

import CodexImageService as service


PNG = Path(__file__).resolve().parents[1] / "IconForge-current-icon.png"


class ImageServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}))
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        cls.enterClassContext(patch.object(service.GenLog, "write_line"))
        cls.enterClassContext(patch.object(service, "find_codex_executable", return_value="fake-codex"))

    def setUp(self):
        self.client = service.CodexImageService()
        self.addCleanup(self.client.shutdown)
        process = self.client._process
        self.enterContext(patch.object(process, "start", side_effect=lambda *_: process.started.emit()))
        self.write = self.enterContext(patch.object(process, "write", side_effect=len))
        self.read = self.enterContext(patch.object(process, "readAllStandardOutput"))
        self.images, self.errors, self.cancelled = [], [], []
        self.client.imageReady.connect(self.images.append)
        self.client.failed.connect(self.errors.append)
        self.client.cancellationConfirmed.connect(lambda: self.cancelled.append(True))
        self.connect_service()

    def receive(self, data):
        self.read.return_value = data
        self.client._process.readyReadStandardOutput.emit()

    def send(self, message):
        self.receive(json.dumps(message).encode() + b"\n")

    def latest(self, method):
        for call in reversed(self.write.call_args_list):
            request = json.loads(call.args[0])
            if request["method"] == method:
                return request
        self.fail(f"No request for {method}")

    def reply(self, method, **result):
        self.send({"id": self.latest(method)["id"], "result": result})

    def connect_service(self):
        self.client.start()
        self.reply("initialize")
        self.reply("account/read", account={"type": "chatgpt"})
        self.reply("modelProvider/capabilities/read", imageGeneration=True)
        self.assertTrue(self.client.is_ready)

    def begin(self):
        self.client.generate("A glass prism", (PNG,))
        self.reply("thread/start", thread={"id": "thread"})
        self.reply("turn/start", turn={"id": "turn"})
        self.assertTrue(self.client.is_busy)

    def complete(self, *items, status="completed"):
        self.send({"method": "turn/completed", "params": {
            "threadId": "thread", "turn": {"id": "turn", "status": status, "items": items},
        }})

    def test_cancel_completion_retires_pending_interrupt_before_retry(self):
        self.begin()
        self.client.cancel()
        request = self.latest("turn/interrupt")
        timer = self.client._requests[request["id"]].timer
        self.complete(status="interrupted")
        self.assertEqual(self.cancelled, [True])
        self.assertFalse(timer.isActive())
        self.assertFalse(self.client.is_busy)

        self.begin()
        timer.timeout.emit()
        self.send({"id": request["id"], "error": {"message": "late response"}})
        self.complete({"type": "imageGeneration", "savedPath": str(PNG)})
        self.assertEqual(len(self.images), 1)
        self.assertFalse(self.errors)

    def test_cancel_during_thread_start_never_submits_the_prompt(self):
        self.client.generate("A glass prism")
        self.client.cancel()
        self.reply("thread/start", thread={"id": "thread"})
        self.assertEqual(self.cancelled, [True])
        self.assertFalse(self.client.is_busy)
        self.assertEqual(json.loads(self.write.call_args.args[0])["method"], "thread/start")

    def test_interrupt_ack_without_completion_times_out_then_reconnects(self):
        self.begin()
        self.client.cancel()
        self.reply("turn/interrupt")
        self.assertTrue(self.client._operation_timer.isActive())
        self.client._operation_timer.timeout.emit()
        self.assertFalse(self.client.is_busy)
        self.assertFalse(self.client.account_checked)
        self.assertFalse(self.client.capability_checked)
        self.assertFalse(self.cancelled)
        self.assertIn("not confirmed", self.errors[0])
        self.connect_service()
        self.client._process.finished.emit(1)
        self.assertFalse(self.client.is_ready)
        self.assertEqual(len(self.errors), 2)

    def test_stale_items_and_wrong_turn_cannot_supply_an_image(self):
        self.begin()
        for thread, turn in (("other", "turn"), ("thread", "other"), (None, None)):
            self.send({"method": "item/completed", "params": {
                "threadId": thread, "turnId": turn, "item": {"type": "imageGeneration", "savedPath": str(PNG)},
            }})
        self.complete()
        self.assertFalse(self.images)
        self.assertEqual(len(self.errors), 1)

    def test_early_fragmented_result_and_duplicate_completion_keep_one_image(self):
        self.client.generate("A star")
        self.reply("thread/start", thread={"id": "thread"})
        item = {"type": "imageGeneration", "id": "img", "savedPath": str(PNG)}
        event = json.dumps({"method": "item/completed", "params": {
            "threadId": "thread", "turnId": "turn", "item": item,
        }}).encode()
        self.receive(b'[]\ninvalid\n{"id":[]}\n' + event[:20])
        self.receive(event[20:] + b"\n")
        self.complete(item)
        self.assertFalse(self.images)
        self.reply("turn/start", turn={"id": "turn"})
        self.assertEqual(len(self.images), 1)
        image = Path(self.images[0])
        self.assertEqual(list(image.parent.glob("generated-original-*")), [image])
        self.assertEqual(image.read_bytes(), PNG.read_bytes())
        self.assertFalse(self.client._operation_timer.isActive())

    def test_corrupt_saved_file_falls_back_to_verified_inline_bytes(self):
        bad = Path(self.client._workspace.name) / "broken.png"
        bad.write_bytes(b"not an image")
        encoded = base64.b64encode(PNG.read_bytes()).decode("ascii")
        for prefix in ("", "data:image/jpeg;base64,"):
            self.begin()
            self.complete({"type": "imageGeneration", "savedPath": str(bad), "result": prefix + encoded})
            image = Path(self.images[-1])
            self.assertEqual(image.suffix, ".png")
            self.assertEqual(image.read_bytes(), PNG.read_bytes())
        self.assertEqual(len(self.images), 2)
        self.assertEqual(len(list(bad.parent.glob("generated-original-*"))), 2)
        self.assertFalse(self.errors)

    def test_account_refresh_waits_until_the_final_image_is_selected(self):
        self.begin()
        initial_read = self.latest("account/read")
        self.send({"method": "account/updated", "params": {}})
        self.assertEqual(self.latest("account/read"), initial_read)
        revision = PNG.parent / "assets" / "provider-codex.png"
        self.complete(
            {"type": "imageGeneration", "id": "first", "savedPath": str(PNG)},
            {"type": "imageGeneration", "id": "revision", "savedPath": str(revision)},
        )
        self.assertEqual(len(self.images), 1)
        self.assertEqual(Path(self.images[0]).read_bytes(), revision.read_bytes())
        self.assertFalse(self.client.is_ready)
        self.reply("account/read", account={"type": "chatgpt"})
        self.reply("modelProvider/capabilities/read", imageGeneration=True)
        self.assertTrue(self.client.is_ready)

    def test_no_completion_after_turn_started_times_out_and_resets_the_service(self):
        self.begin()
        self.assertTrue(self.client._operation_timer.isActive())
        self.client._operation_timer.timeout.emit()
        self.assertFalse(self.client.is_busy)
        self.assertIn("timed out", self.errors[0])
        self.connect_service()
        self.assertFalse(self.client._operation_timer.isActive())

    def test_login_cancel_ignores_late_updates_and_refreshes_capabilities(self):
        self.client.sign_in()
        self.client.cancel()
        self.reply("account/login/start", loginId="login", authUrl="https://example.invalid")
        self.reply("account/login/cancel", status="canceled")
        self.assertEqual(self.cancelled, [True])
        self.reply("account/read", account={"type": "chatgpt"})
        self.assertFalse(self.client.is_ready)
        self.reply("modelProvider/capabilities/read", imageGeneration=True)
        self.assertTrue(self.client.is_ready)
        self.send({"method": "account/login/completed", "params": {"loginId": "login", "success": False}})
        self.assertFalse(self.errors)

    def test_missing_reference_and_transport_error_do_not_leave_busy_state(self):
        self.client.generate("A star", (Path(self.client._workspace.name) / "missing.png",))
        self.assertFalse(self.client.is_busy)
        self.assertEqual(len(self.errors), 1)
        self.write.side_effect = lambda _: -1
        self.client.generate("A star")
        self.assertFalse(self.client.is_connected)
        self.assertFalse(self.client.is_busy)
        self.assertFalse(self.client._requests)
        self.assertEqual(len(self.errors), 2)
