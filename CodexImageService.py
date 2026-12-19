"""Subscription-backed image generation through the local Codex App Server."""

from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6 import QtCore, QtGui

from ImageGenerationBrief import codex_generation_request

import GenLog


_OPERATION_METHODS = {"account/login/start", "account/login/cancel", "thread/start", "turn/start", "turn/interrupt"}
_ACCOUNT_METHODS = {"account/read", "modelProvider/capabilities/read"}
_REQUEST_TIMEOUT_MS = 30_000
_OPERATION_TIMEOUT_MS = 15 * 60_000


@dataclass
class _Request:
    method: str
    callback: Callable[[dict], None]
    timer: QtCore.QTimer


def _object(value: object) -> dict:
    """Treat malformed or missing optional protocol objects as empty."""
    return value if isinstance(value, dict) else {}


def find_codex_executable() -> str | None:
    executable = shutil.which("codex")
    if executable:
        return executable
    if os.name != "nt":
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    bin_dir = Path(local_app_data) / "OpenAI" / "Codex" / "bin"
    candidates = [path for path in bin_dir.glob("*/codex.exe") if path.is_file()]
    direct = bin_dir / "codex.exe"
    if direct.is_file():
        candidates.append(direct)
    return str(max(candidates, key=lambda path: path.stat().st_mtime)) if candidates else None


class CodexImageService(QtCore.QObject):
    connectionChanged = QtCore.Signal(str)
    availabilityChanged = QtCore.Signal(bool)
    busyChanged = QtCore.Signal(bool)
    progress = QtCore.Signal(str)
    signInUrl = QtCore.Signal(str)
    imageReady = QtCore.Signal(str)
    failed = QtCore.Signal(str)
    cancellationConfirmed = QtCore.Signal()

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._workspace = tempfile.TemporaryDirectory(prefix="iconmaker-image-", ignore_cleanup_errors=True)
        self._process = QtCore.QProcess(self)
        self._process.setProcessChannelMode(QtCore.QProcess.SeparateChannels)
        self._process.setWorkingDirectory(self._workspace.name)
        self._process.started.connect(self._on_started)
        self._process.readyReadStandardOutput.connect(self._read_stdout)
        self._process.readyReadStandardError.connect(self._drain_stderr)
        self._process.errorOccurred.connect(self._on_process_error)
        self._process.finished.connect(self._on_process_finished)
        self._buffer = bytearray()
        self._requests: dict[int, _Request] = {}
        self._operation_timer = QtCore.QTimer(self)
        self._operation_timer.setSingleShot(True)
        self._operation_timer.timeout.connect(self._on_operation_timeout)
        self._next_id = 1
        self._connected = False
        self._account_checked = False
        self._account_refresh_pending = False
        self._auth_type: str | None = None
        self._image_capability: bool | None = None
        self._capability_error = False
        self._capability_reason = ""
        self._busy: str | None = None
        self._login_id: str | None = None
        self._thread_id: str | None = None
        self._turn_id: str | None = None
        self._early_events: list[tuple[str, dict]] = []
        self._image_path: Path | None = None
        self._stored_image_ids: set[str] = set()
        self._reference_images: tuple[Path, ...] = ()
        self._image_failure: str | None = None
        self._cancel_requested = False
        self._stopping = False
        self._disconnect_reported = False

    @property
    def is_busy(self) -> bool:
        return self._busy is not None

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def account_checked(self) -> bool:
        return self._account_checked

    @property
    def capability_checked(self) -> bool:
        return self._image_capability is not None or self._capability_error

    @property
    def is_chatgpt_signed_in(self) -> bool:
        return self._connected and self._account_checked and self._auth_type == "chatgpt"

    @property
    def is_ready(self) -> bool:
        return self.is_chatgpt_signed_in and self._image_capability is True

    def start(self) -> None:
        if self._stopping or self.is_busy:
            return
        if self._connected:
            self._read_account()
            return
        if self._process.state() != QtCore.QProcess.NotRunning:
            return
        self._disconnect_reported = False
        executable = find_codex_executable()
        if not executable:
            self.connectionChanged.emit("Codex CLI was not found. Install Codex or add codex to PATH.")
            return
        self.connectionChanged.emit("Connecting to Codex...")
        self._process.start(executable, ["app-server", "--stdio"])

    def _send(self, method: str, params: dict, callback: Callable[[dict], None] | None = None) -> None:
        if self._stopping or self._disconnect_reported:
            return
        message: dict = {"method": method, "params": params}
        if callback is not None:
            request_id = self._next_id
            self._next_id += 1
            message["id"] = request_id
            timer = QtCore.QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda current=request_id: self._on_request_timeout(current))
            self._requests[request_id] = _Request(method, callback, timer)
            timer.start(_REQUEST_TIMEOUT_MS)
        payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        if self._process.write(payload) != len(payload):
            self._disconnect("Sending a request to Codex failed.")

    def _take_request(self, request_id: int) -> _Request | None:
        request = self._requests.pop(request_id, None)
        if request is not None:
            request.timer.stop()
            request.timer.deleteLater()
        return request

    def _discard_requests(self, methods: set[str] | None = None) -> None:
        for request_id, request in list(self._requests.items()):
            if methods is None or request.method in methods:
                self._take_request(request_id)

    def _on_request_timeout(self, request_id: int) -> None:
        request = self._take_request(request_id)
        if request is None:
            return
        if request.method in _OPERATION_METHODS:
            self._on_operation_timeout()
        else:
            request.callback({"error": {"message": f"Codex did not respond to {request.method} within 30 seconds."}})

    def _on_operation_timeout(self) -> None:
        if self.is_busy:
            reason = "Cancellation was not confirmed." if self._cancel_requested else "The request timed out."
            self._disconnect(f"Codex disconnected. {reason}")

    def _on_started(self) -> None:
        self._send(
            "initialize",
            {"clientInfo": {"name": "iconmaker_image_prototype", "title": "IconForge Image Generation", "version": "0.1.0"}},
            self._on_initialized,
        )

    def _on_initialized(self, message: dict) -> None:
        if "error" in message:
            self._disconnect(f"Codex App Server initialization failed: {self._error_text(message)}")
            return
        self._connected = True
        self._send("initialized", {})
        self._read_account()

    def _read_account(self) -> None:
        self._discard_requests(_ACCOUNT_METHODS)
        self._account_refresh_pending = False
        self._account_checked = False
        self._image_capability = None
        self._capability_error = False
        self._update_availability()
        self._send("account/read", {"refreshToken": False}, self._on_account)
        self._send("modelProvider/capabilities/read", {}, self._on_capabilities)

    def _on_account(self, message: dict) -> None:
        if "error" in message:
            self._disconnect(f"Codex sign-in check failed: {self._error_text(message)}")
            return
        account = _object(_object(message.get("result")).get("account"))
        self._account_checked = True
        self._auth_type = account.get("type")
        self._update_availability()

    def _on_capabilities(self, message: dict) -> None:
        self._capability_error = "error" in message
        self._capability_reason = self._error_text(message) if self._capability_error else ""
        self._image_capability = _object(message.get("result")).get("imageGeneration") is True
        self._update_availability()

    def _update_availability(self) -> None:
        if not self._connected:
            self.availabilityChanged.emit(False)
            return
        if not self._account_checked:
            self.connectionChanged.emit("Checking ChatGPT sign-in...")
        elif self._auth_type == "chatgpt" and self._image_capability:
            self.connectionChanged.emit("ChatGPT signed in; Codex image tool available.")
        elif self._auth_type == "chatgpt" and self._image_capability is None:
            self.connectionChanged.emit("ChatGPT signed in; checking image generation capability...")
        elif self._auth_type == "chatgpt" and self._capability_error:
            self.connectionChanged.emit(f"ChatGPT signed in; Codex could not report image generation capability: {self._capability_reason}")
        elif self._auth_type == "chatgpt":
            self.connectionChanged.emit("ChatGPT signed in; this Codex connection has no image generation capability.")
        elif self._auth_type == "apiKey":
            self.connectionChanged.emit("Codex is using an API key. Sign in with ChatGPT to use subscription limits.")
        else:
            self.connectionChanged.emit("Sign in with ChatGPT to generate images.")
        self.availabilityChanged.emit(self.is_ready)

    def sign_in(self) -> None:
        if not self._connected or self.is_busy:
            return
        self._discard_requests(_ACCOUNT_METHODS)
        self._cancel_requested = False
        self._login_id = None
        self._account_checked = False
        self._update_availability()
        self._set_busy("login")
        self.progress.emit("Starting official ChatGPT sign-in...")
        self._send(
            "account/login/start",
            {"type": "chatgpt", "useHostedLoginSuccessPage": True, "appBrand": "chatgpt"},
            self._on_login_started,
        )

    def _on_login_started(self, message: dict) -> None:
        if "error" in message:
            self._finish_failure(f"Could not start ChatGPT sign-in: {self._error_text(message)}")
            return
        result = _object(message.get("result"))
        self._login_id = result.get("loginId")
        url = result.get("authUrl")
        if not isinstance(self._login_id, str) or not self._login_id or not isinstance(url, str) or not url:
            self._finish_failure("Codex did not return a ChatGPT sign-in URL.")
            return
        if self._cancel_requested:
            self._send("account/login/cancel", {"loginId": self._login_id}, self._on_cancel_response)
            return
        self.progress.emit("Complete sign-in in your browser.")
        self.signInUrl.emit(url)

    def generate(self, prompt: str, reference_images: tuple[Path, ...] = ()) -> None:
        if self.is_busy:
            return
        if not self.is_ready:
            self.failed.emit("ChatGPT sign-in and built-in image generation are required.")
            return
        if not prompt.strip():
            self.failed.emit("Enter an image prompt first.")
            return
        images: list[Path] = []
        for source in reference_images:
            try:
                path = Path(source).resolve(strict=True)
            except (OSError, RuntimeError, ValueError):
                self.failed.emit("A reference image was moved or removed. Drop it again.")
                return
            if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                self.failed.emit("Reference images must be local PNG or JPEG files.")
                return
            if not QtGui.QImageReader(str(path)).canRead():
                self.failed.emit(f"Could not read reference image: {path.name}.")
                return
            images.append(path)
        self._thread_id = None
        self._turn_id = None
        self._image_path = None
        self._stored_image_ids.clear()
        self._image_failure = None
        self._cancel_requested = False
        self._prompt = prompt.strip()
        self._reference_images = tuple(images)
        self._set_busy("generation")
        self.progress.emit("Starting image generation...")
        self._send(
            "thread/start",
            {
                "cwd": self._workspace.name,
                "sandbox": "workspace-write",
                "approvalPolicy": "never",
                "ephemeral": True,
                "serviceName": "iconmaker_image_prototype",
            },
            self._on_thread_started,
        )

    def _on_thread_started(self, message: dict) -> None:
        if "error" in message:
            self._finish_failure(f"Could not start a Codex image session: {self._error_text(message)}")
            return
        self._thread_id = _object(_object(message.get("result")).get("thread")).get("id")
        if not isinstance(self._thread_id, str) or not self._thread_id:
            self._finish_failure("Codex did not return a session ID.")
            return
        if self._cancel_requested:
            self._finish_cancelled()
            return
        if any(not path.is_file() for path in self._reference_images):
            self._finish_failure("A reference image was moved or removed. Drop it again.")
            return
        inputs = [{"type": "text", "text": f"$imagegen\n{codex_generation_request(self._prompt)}"}]
        inputs.extend({"type": "localImage", "path": str(path)} for path in self._reference_images)
        self._send(
            "turn/start",
            {
                "threadId": self._thread_id,
                "input": inputs,
            },
            self._on_turn_started,
        )

    def _on_turn_started(self, message: dict) -> None:
        if "error" in message:
            self._finish_failure(f"Could not start image generation: {self._error_text(message)}")
            return
        self._turn_id = _object(_object(message.get("result")).get("turn")).get("id")
        if not isinstance(self._turn_id, str) or not self._turn_id:
            self._finish_failure("Codex did not return a turn ID.")
            return
        if self._cancel_requested:
            self._request_interrupt()
        else:
            self.progress.emit("Waiting for Codex to generate the image...")
        events, self._early_events = self._early_events, []
        for method, params in events:
            self._on_notification(method, params)

    def cancel(self) -> None:
        if not self.is_busy or self._cancel_requested:
            return
        self._cancel_requested = True
        self._operation_timer.start(_REQUEST_TIMEOUT_MS)
        self.progress.emit("Cancellation requested; waiting for Codex to confirm...")
        if self._busy == "login" and self._login_id:
            self._send("account/login/cancel", {"loginId": self._login_id}, self._on_cancel_response)
        elif self._busy == "generation" and self._turn_id:
            self._request_interrupt()

    def _request_interrupt(self) -> None:
        self._send(
            "turn/interrupt",
            {"threadId": self._thread_id, "turnId": self._turn_id},
            self._on_cancel_response,
        )

    def _on_cancel_response(self, message: dict) -> None:
        if "error" in message:
            self.progress.emit("Codex did not accept the cancellation request; waiting for the result...")
        elif self._busy == "login":
            status = _object(message.get("result")).get("status")
            if status == "canceled":
                self._login_id = None
                self._finish_cancelled()
            elif status == "notFound":
                self._set_busy(None)
                self.progress.emit("Sign-in ended before cancellation was confirmed; checking account...")
                self._read_account()

    def _read_stdout(self) -> None:
        # An inline image may span many reads. Split only the new bytes.
        lines = bytearray(self._process.readAllStandardOutput()).split(b"\n")
        self._buffer.extend(lines[0])
        if len(lines) == 1:
            return
        lines[0] = self._buffer
        self._buffer = lines.pop()
        for line in lines:
            if self._stopping or self._disconnect_reported:
                return
            try:
                message = _object(json.loads(line))
            except (ValueError, RecursionError):
                continue
            request_id = message.get("id")
            method = message.get("method")
            if isinstance(method, str) and request_id is None:
                self._on_notification(method, _object(message.get("params")))
            elif method is None and type(request_id) is int and ("result" in message or "error" in message):
                request = self._take_request(request_id)
                if request is not None:
                    request.callback(message)

    def _on_notification(self, method: str, params: dict) -> None:
        if method == "account/login/completed" and self._busy == "login":
            if not self._login_id or params.get("loginId") != self._login_id:
                return
            self._login_id = None
            if params.get("success"):
                self._set_busy(None)
                self.progress.emit("ChatGPT sign-in completed." if not self._cancel_requested else "Sign-in completed before cancellation.")
                self._read_account()
            elif self._cancel_requested:
                self._finish_failure("Sign-in ended after cancellation was requested; cancellation was not confirmed.")
            else:
                self._finish_failure(f"ChatGPT sign-in failed: {params.get('error') or 'Unknown error'}")
        elif method == "account/updated" and self._connected and self._busy != "login":
            # A background refresh must not disconnect an active generation on failure.
            if self.is_busy:
                self._account_refresh_pending = True
            else:
                self._read_account()
        elif self._busy == "generation" and method in {"item/started", "item/completed", "turn/completed"}:
            self._generation_event(method, params)

    def _generation_event(self, method: str, params: dict) -> None:
        if not self._thread_id or params.get("threadId") != self._thread_id:
            return
        turn = _object(params.get("turn"))
        item = _object(params.get("item"))
        if method != "turn/completed" and item.get("type") != "imageGeneration":
            return
        if self._turn_id is None:
            # A notification can race the response to turn/start. Validate its ID after the response.
            self._early_events.append((method, params))
            return
        turn_id = turn.get("id") if method == "turn/completed" else params.get("turnId")
        if turn_id != self._turn_id:
            return
        if method == "item/started":
            if not self._cancel_requested:
                self.progress.emit("Generating image...")
        elif method == "item/completed":
            self._capture_image_item(item)
        else:
            self._complete_turn(turn)

    def _complete_turn(self, turn: dict) -> None:
        status = turn.get("status")
        if status == "interrupted":
            self._finish_cancelled()
            return
        items = turn.get("items")
        if isinstance(items, list):
            for item in items:
                if _object(item).get("type") == "imageGeneration":
                    self._capture_image_item(item)
        if status == "completed" and self._image_path is not None:
            path = str(self._image_path)
            self._set_busy(None)
            self.progress.emit("Image ready.")
            self.imageReady.emit(path)
        else:
            detail = _object(turn.get("error")).get("message")
            self._finish_failure(str(self._image_failure or detail or "Codex finished without a retrievable generated image."))

    def _capture_image_item(self, item: dict) -> None:
        # Do not copy an image twice when turn/completed repeats item/completed.
        # A later distinct image in this turn can still supersede the first.
        image_id = item.get("id")
        image_id = image_id if isinstance(image_id, str) else ""
        if image_id in self._stored_image_ids:
            return
        failure = _object(item.get("failure"))
        if failure.get("type") == "usageLimitExceeded":
            self._image_failure = "Image generation usage limit reached for this ChatGPT account."
            return
        saved_path = item.get("savedPath")
        if isinstance(saved_path, str) and saved_path:
            path = Path(saved_path)
            try:
                if path.is_file():
                    self._store_image(path, image_id)
                    return
            except (ValueError, OSError):
                self._image_failure = "Codex returned an image that could not be kept for preview."
        result = item.get("result")
        if isinstance(result, str) and result:
            encoded = result.split(",", 1)[1] if result.startswith("data:image/") and ";base64," in result else result
            try:
                self._store_image(base64.b64decode(encoded, validate=True), image_id)
            except (ValueError, OSError):
                self._image_failure = "Codex returned an image that could not be decoded or saved."
        elif item.get("status") == "failed":
            self._image_failure = "Codex image generation failed."

    def _store_image(self, source: Path | bytes, image_id: str) -> None:
        # Preserve the original bytes and name them according to the actual file format.
        path = Path(self._workspace.name) / f"generated-original-{uuid.uuid4().hex}"
        try:
            if isinstance(source, Path):
                shutil.copyfile(source, path)
            else:
                path.write_bytes(source)
            reader = QtGui.QImageReader(str(path))
            fmt = bytes(reader.format())
            valid = fmt in {b"png", b"jpeg", b"webp", b"bmp", b"tiff"} and not reader.read().isNull()
            del reader  # Release the Windows file handle before renaming or deleting.
            if not valid:
                raise ValueError("Unsupported or corrupt image")
            self._image_path = path.rename(path.with_suffix("." + fmt.decode("ascii")))
            self._stored_image_ids.add(image_id)
        finally:
            path.unlink(missing_ok=True)

    def _set_busy(self, mode: str | None) -> None:
        if mode is None:
            self._operation_timer.stop()
            self._discard_requests(_OPERATION_METHODS)
            self._early_events.clear()
            self._thread_id = self._turn_id = self._login_id = None
            self._reference_images = ()
        else:
            self._operation_timer.start(_OPERATION_TIMEOUT_MS)
        self._busy = mode
        if mode is None and self._account_refresh_pending:
            self._read_account()
        self.busyChanged.emit(mode is not None)

    def _finish_cancelled(self) -> None:
        was_login = self._busy == "login"
        self._set_busy(None)
        self.progress.emit("Cancellation confirmed.")
        self.cancellationConfirmed.emit()
        if was_login and self._connected:
            self._read_account()

    def _finish_failure(self, message: str) -> None:
        was_login = self._busy == "login"
        self._set_busy(None)
        self._fail(message)
        if was_login and self._connected:
            self._read_account()

    def _fail(self, message: str) -> None:
        try:
            GenLog.write_line("image_prototype", message, level="error")
        except OSError:
            pass
        self.failed.emit(message)

    @staticmethod
    def _error_text(message: dict) -> str:
        return str(_object(message.get("error")).get("message") or "Unknown Codex error")

    def _drain_stderr(self) -> None:
        self._process.readAllStandardError()

    def _on_process_error(self, _error) -> None:
        self._disconnect(f"Codex connection failed: {self._process.errorString()}")

    def _on_process_finished(self, *_args) -> None:
        self._disconnect("Codex App Server disconnected.")

    def _reset_connection(self) -> None:
        self._discard_requests()
        self._operation_timer.stop()
        self._buffer.clear()
        self._connected = False
        self._account_checked = False
        self._account_refresh_pending = False
        self._auth_type = None
        self._image_capability = None
        self._capability_error = False
        self._capability_reason = ""

    def _disconnect(self, message: str) -> None:
        if self._stopping or self._disconnect_reported:
            return
        self._disconnect_reported = True
        self._reset_connection()
        if self._process.state() != QtCore.QProcess.NotRunning:
            self._process.kill()
        self.connectionChanged.emit(message)
        self.availabilityChanged.emit(False)
        if self.is_busy:
            self._finish_failure(message)
        else:
            self._fail(message)

    def shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._reset_connection()
        if self.is_busy:
            self._set_busy(None)
        if self._process.state() != QtCore.QProcess.NotRunning:
            # EOF lets the stdio server release child processes and file handles.
            self._process.closeWriteChannel()
            if not self._process.waitForFinished(2000):
                self._process.kill()
                self._process.waitForFinished(1000)
        self._workspace.cleanup()
