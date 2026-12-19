"""AI image portals and unsaved image previews for IconForge."""

from __future__ import annotations

import json
import re
import sys
import time
from collections import deque
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWebEngineCore import QWebEngineContextMenuRequest, QWebEngineLoadingInfo, QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

import GenLog
from AppAmbient import NightSky, SkyAnimation
from SapphireFrame import SapphireFrame
from AppIdentity import APP_NAME, APP_ORG
from AppTheme import theme_color, theme_css, theme_manager
from AppTitleBar import CustomTitleBar, ThemedDialog, TITLE_BAR_CSS
from GeneratedImageInfo import ImageOrigin, utc_now
from IconImagePrototype import IconImagePrototype
from ImageSiteDownloads import ImageSiteDownloads
from ImageGenerationBrief import OPENING_BRIEF
from GeneratorGallery import GeneratorGallery
from GeneratorLoading import GeneratorLoading
from Gen4 import get_app_icon
from GenStartupOverlay import StartupOverlay
from GenSignInState import (
    CONTROL_SERVER_NAME, GENERATOR_OPENED_KEY, PROVIDERS, SIGN_IN_PROVIDERS, set_sign_in_status,
    should_offer_sign_in,
)


SITES = (
    ("ChatGPT", "https://chatgpt.com/"),
    ("Gemini", "https://gemini.google.com/app"),
    ("Microsoft Designer", "https://designer.microsoft.com/"),
)
CODEX_LABEL = "Codex"
LAST_SOURCE_KEY = "image_generator/last_source"
CHATGPT_RESUME_KEY = "image_generator/reopen_chatgpt"
CHATGPT_LAST_CHAT_KEY = "image_generator/last_chatgpt_conversation"
SAGE_PLUGIN_ID = "gpt-6cc59704912e3cc883948e1aafcabbd9"
CHATGPT_USER_MESSAGES = (
    '[data-user-message-bubble], [data-message-author-role="user"], '
    '[data-turnrole="user"], [data-turn="user"]'
)
SITE_ICONS = {
    "ChatGPT": "provider-chatgpt.png",
    "Gemini": "provider-gemini.png",
    "Microsoft Designer": "provider-microsoft-designer.png",
    CODEX_LABEL: "provider-codex.png",
}
SITE_TILE_LABELS = {
    "ChatGPT": "ChatGPT",
    "Gemini": "Gemini",
    "Microsoft Designer": "Designer",
    CODEX_LABEL: "Codex",
}
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def _site_surface(provider: str) -> str:
    # Designer paints its own fixed-color page all the way to the edge.
    return "#121212" if provider == "Microsoft Designer" else theme_manager().colors.window


def _site_icon(name: str) -> QtGui.QIcon:
    image = QtGui.QImage(str(ASSETS_DIR / SITE_ICONS[name]))
    if image.isNull():
        return QtGui.QIcon()
    image = image.scaled(64, 64, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
    bounds = QtCore.QRect()
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 16:
                bounds = bounds.united(QtCore.QRect(x, y, 1, 1))
    if not bounds.isNull():
        image = image.copy(bounds)
    fitted = QtGui.QPixmap.fromImage(image).scaled(
        30, 30, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation
    )
    pixmap = QtGui.QPixmap(32, 32)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.drawPixmap((32 - fitted.width()) // 2, (32 - fitted.height()) // 2, fitted)
    painter.end()
    if name in {"ChatGPT", CODEX_LABEL}:
        # Monochrome marks need contrast on both theme surfaces.
        light = QtGui.QPixmap(pixmap.size())
        light.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(light)
        painter.drawPixmap(0, 0, pixmap)
        painter.setCompositionMode(QtGui.QPainter.CompositionMode_SourceIn)
        painter.fillRect(light.rect(), QtGui.QColor(theme_manager().colors.text))
        painter.end()
        pixmap = light
    return QtGui.QIcon(pixmap)


class SitePage(QWebEnginePage):
    imageDragEnded = QtCore.Signal(str)

    def take_image_download_context(self) -> dict[str, str] | None:
        contexts = getattr(self, "_image_download_contexts", deque())
        while contexts:
            timestamp, context = contexts.popleft()
            if time.monotonic() - timestamp <= 5 and context.get("page_url") == self.url().toString():
                return context
        return None

    def javaScriptConsoleMessage(self, level: QWebEnginePage.JavaScriptConsoleMessageLevel,
                                 message: str, line_number: int, source_id: str) -> None:
        prefix = "iconforge-image-drag-end:"
        if message.startswith(prefix):
            self.imageDragEnded.emit(message[len(prefix):])
        elif message.startswith("iconforge-image-download-context:"):
            try:
                context = json.loads(message.split(":", 1)[1])
            except (TypeError, ValueError):
                return
            if isinstance(context, dict) and context.get("page_url") == self.url().toString():
                if not hasattr(self, "_image_download_contexts"):
                    self._image_download_contexts = deque(maxlen=16)
                self._image_download_contexts.append((time.monotonic(), context))
        else:
            super().javaScriptConsoleMessage(level, message, line_number, source_id)


class SiteView(QWebEngineView):
    """Keep one official site and any sign-in popups in the same browser profile."""

    addImageRequested = QtCore.Signal(str)
    popupCreated = QtCore.Signal(object)

    def __init__(
        self,
        profile: QWebEngineProfile,
        provider: str,
        popups: list[QtWidgets.QWidget],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._provider = provider
        self._popups = popups
        self._initializing = True
        page = SitePage(profile, self)
        surface = _site_surface(provider)
        page.setBackgroundColor(QtGui.QColor(surface))
        page.setProperty("imageProvider", provider)
        if provider == "ChatGPT":
            # ChatGPT reveals its skip-link wrapper on any focus. Restrict the
            # reveal to keyboard focus without removing the link from Tab order.
            skip_link = QWebEngineScript()
            skip_link.setName("icon-forge-chatgpt-skip-link")
            skip_link.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            skip_link.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            skip_link.setRunsOnSubFrames(False)
            skip_link.setSourceCode("""
                if (location.origin === 'https://chatgpt.com') {
                    const wrapper = '[data-app-shell-frame] .sr-only:has(> a.button-link[href^="#"]:only-child)';
                    const sheet = new CSSStyleSheet();
                    sheet.replaceSync(`
                        ${wrapper} {
                            clip-path: inset(50%) !important;
                            pointer-events: none !important;
                        }
                    `);
                    document.adoptedStyleSheets.push(sheet);
                    // Programmatic focus can also match :focus-visible in WebEngine.
                    // Let ChatGPT's own focus-within styling take over during Tab navigation.
                    window.__iconForgeTabEntry = () => { sheet.disabled = true; };
                    window.addEventListener('keydown', event => {
                        if (event.isTrusted && event.key === 'Tab') window.__iconForgeTabEntry();
                    }, true);
                    const reset = () => { sheet.disabled = false; };
                    window.addEventListener('focusin', event => {
                        if (sheet.disabled && !event.target.closest(wrapper)) reset();
                    }, true);
                    window.addEventListener('pointerdown', reset, true);
                    window.addEventListener('blur', reset);
                }
            """)
            page.scripts().insert(skip_link)
            self.loadFinished.connect(self._watch_tab_entry)
        if provider in {"ChatGPT", "Gemini"}:
            drag_script = QWebEngineScript()
            drag_script.setName("icon-forge-image-drag")
            drag_script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            drag_script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            drag_script.setRunsOnSubFrames(False)
            drag_script.setSourceCode("""
                let draggedImageUrl = '';
                document.addEventListener('dragstart', event => {
                    const target = event.target;
                    const image = target instanceof Element &&
                        (target.closest('img') || document.elementFromPoint(event.clientX, event.clientY)?.closest('img'));
                    if (image && image.complete && image.naturalWidth >= 256 && image.naturalHeight >= 256)
                        draggedImageUrl = image.currentSrc || image.src;
                }, true);
                document.addEventListener('dragend', () => {
                    if (draggedImageUrl)
                        console.info('iconforge-image-drag-end:' + draggedImageUrl);
                    draggedImageUrl = '';
                }, true);
            """)
            page.scripts().insert(drag_script)
        context_script = QWebEngineScript()
        context_script.setName("icon-forge-image-download-context")
        context_script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        context_script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
        context_script.setRunsOnSubFrames(False)
        context_script.setSourceCode("""(() => {
            if (!/^(chatgpt\\.com|gemini\\.google\\.com|designer\\.microsoft\\.com)$/.test(location.hostname))
                return;
            let activePrompt = '';
            let promptRoute = '';
            let baseline = new Set();
            const newImages = new Map();
            const imageUrl = image => image.currentSrc || image.src || '';
            const allImageUrls = () => new Set(Array.from(document.images, imageUrl));
            const editorText = root => {
                const selector = location.hostname === 'chatgpt.com'
                    ? '#prompt-textarea, [data-testid="prompt-textarea"], [contenteditable="true"][role="textbox"]'
                    : 'textarea, [contenteditable="true"], input[type="text"]';
                const candidates = Array.from((root || document).querySelectorAll(selector));
                const editor = candidates.reverse().find(element => element.getClientRects().length &&
                    !element.closest('[aria-hidden="true"]') &&
                    String(element.value || element.innerText || '').trim().length > 0);
                return editor ? String(editor.value || editor.innerText || '').trim() : '';
            };
            const rememberPrompt = root => {
                const prompt = (editorText(root) || editorText(document)).replace(/^@?Sage of Iconer\\s*/, '');
                if (!prompt) return;
                activePrompt = prompt;
                promptRoute = location.pathname;
                baseline = allImageUrls();
            };
            const observeImage = image => {
                if (!activePrompt || !image.complete || image.naturalWidth < 256 || image.naturalHeight < 256)
                    return;
                if (location.hostname === 'chatgpt.com' && promptRoute !== location.pathname) {
                    // The first submission changes the home URL to the new conversation.
                    if (promptRoute !== '/' || !location.pathname.includes('/c/')) {
                        activePrompt = '';
                        return;
                    }
                    promptRoute = location.pathname;
                }
                const url = imageUrl(image);
                if (url && !baseline.has(url) && !newImages.has(url))
                    newImages.set(url, {prompt: activePrompt, observed_at_utc: new Date().toISOString()});
            };
            window.__iconForgeImageOrigin = (url, image) => {
                image ??= Array.from(document.images).find(candidate => imageUrl(candidate) === url);
                const info = newImages.get(url);
                if (!image && !info) return null;
                return {
                    title: image ? (image.alt || image.title || '') : '',
                    prompt: info ? info.prompt : '',
                    observed_at_utc: info ? info.observed_at_utc : ''
                };
            };
            document.addEventListener('load', event => {
                if (event.target instanceof HTMLImageElement) observeImage(event.target);
            }, true);
            new MutationObserver(records => {
                for (const record of records)
                    for (const node of record.addedNodes)
                        if (node instanceof Element) {
                            if (node instanceof HTMLImageElement) observeImage(node);
                            node.querySelectorAll('img').forEach(observeImage);
                        }
            }).observe(document, {childList: true, subtree: true});
            document.addEventListener('submit', event => {
                if (event.isTrusted) rememberPrompt(event.target);
            }, true);
            document.addEventListener('keydown', event => {
                if (event.isTrusted && event.key === 'Enter' && !event.shiftKey &&
                    event.target instanceof Element &&
                    event.target.closest('textarea, [contenteditable="true"], input[type="text"]'))
                    rememberPrompt(event.target.closest('form'));
            }, true);
            document.addEventListener('click', event => {
                if (!event.isTrusted || !(event.target instanceof Element)) return;
                const button = event.target.closest('button, [role="button"], a[download]');
                if (!button) return;
                const label = String(button.getAttribute('aria-label') || button.getAttribute('title') ||
                    button.innerText || '').trim();
                if (button.getAttribute('data-testid') === 'send-button' ||
                    /\\b(generate|create|send|submit)\\b/i.test(label)) rememberPrompt(button.closest('form'));
                if (!/\\b(download|save)\\b/i.test(label)) return;
                let image = null;
                for (let node = button, depth = 0; node && node !== document.body && depth < 8;
                        node = node.parentElement, depth++) {
                    const images = Array.from(node.querySelectorAll('img')).filter(candidate =>
                        candidate.complete && candidate.naturalWidth >= 256 && candidate.naturalHeight >= 256);
                    if (images.length === 1) { image = images[0]; break; }
                    const matched = images.filter(candidate => newImages.has(imageUrl(candidate)));
                    if (matched.length === 1) { image = matched[0]; break; }
                }
                const info = image && newImages.get(imageUrl(image));
                console.info('iconforge-image-download-context:' + JSON.stringify({
                    page_url: location.href,
                    title: image ? (image.alt || image.title || '') : '',
                    prompt: info ? info.prompt : '',
                    observed_at_utc: info ? info.observed_at_utc : ''
                }));
            }, true);
        })();""")
        page.scripts().insert(context_script)
        self._color_script: QWebEngineScript | None = None
        if provider == "Gemini":
            script = QWebEngineScript()
            script.setName("icon-forge-gemini-colors")
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            script.setRunsOnSubFrames(False)
            script.setSourceCode(theme_css("""
                if (location.hostname === 'gemini.google.com') {
                    document.getElementById('iconforge-provider-colors')?.remove();
                    const style = document.createElement('style');
                    style.id = 'iconforge-provider-colors';
                    style.textContent = 'html, body { background-color: #080d19 !important; }';
                    document.head.appendChild(style);
                }
            """, appearance="Dark"))
            self._color_script = script
        elif provider == "ChatGPT":
            script = QWebEngineScript()
            script.setName("icon-forge-chatgpt-colors")
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            script.setRunsOnSubFrames(False)
            script.setSourceCode(theme_css("""
                if (location.hostname === 'chatgpt.com') {
                    document.getElementById('iconforge-provider-colors')?.remove();
                    const style = document.createElement('style');
                    style.id = 'iconforge-provider-colors';
                    style.textContent = `
                        html {
                            --color-token-bg-primary: #080d19 !important;
                            --color-token-main-surface-primary: #080d19 !important;
                            --color-surface-secondary: #080d19 !important;
                            --composer-background-color: #15243a !important;
                        }
                        html, body, main { background-color: #080d19 !important; }
                        aside, aside > div, aside > div > div { background-color: #0b1423 !important; }
                        [data-composer-body] {
                            --composer-layout-surface-background: #15243a !important;
                            background-color: #15243a !important;
                        }
                        div[class*="home-composer-layout:invisible"]:has([data-composer-body]) {
                            background-color: #080d19 !important;
                        }
                    `;
                    document.head.appendChild(style);
                }
            """, appearance="Dark"))
            self._color_script = script
        self.setPage(page)
        self._apply_theme()
        self._initializing = False
        theme_manager().changed.connect(self._apply_theme)
        page.windowCloseRequested.connect(self.close)

    def _watch_tab_entry(self, ok: bool) -> None:
        # The first Tab from a native toolbar control never reaches the page.
        proxy = self.focusProxy()
        if ok and proxy is not None:
            proxy.installEventFilter(self)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (event.type() == QtCore.QEvent.Type.FocusIn and watched is self.focusProxy()
                and event.reason() in (QtCore.Qt.TabFocusReason, QtCore.Qt.BacktabFocusReason)):
            self.page().runJavaScript(
                "window.__iconForgeTabEntry?.()", int(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            )
        return super().eventFilter(watched, event)

    def _apply_theme(self, *_args) -> None:
        surface = _site_surface(self._provider)
        self.page().setBackgroundColor(QtGui.QColor(surface))
        if self._color_script is None:
            return
        scripts = self.page().scripts()
        for script in scripts.toList():
            if script.name() == self._color_script.name():
                scripts.remove(script)
        if not self._initializing:
            self.page().runJavaScript("document.getElementById('iconforge-provider-colors')?.remove();")
        if theme_manager().appearance == "Dark":
            scripts.insert(self._color_script)
            if not self._initializing:
                self.page().runJavaScript(self._color_script.sourceCode())

    def createWindow(self, _window_type: QWebEnginePage.WebWindowType) -> QWebEngineView:
        popup_window = ThemedDialog(f"{self._provider} · Image Generator")
        popup_window.resize(920, 700)
        popup = SiteView(self._profile, self._provider, self._popups, popup_window)
        popup_window.content_layout.addWidget(popup)
        popup.page().windowCloseRequested.connect(popup_window.close)
        popup_window.finished.connect(popup_window.deleteLater)
        popup_window.show()
        self._popups.append(popup_window)
        popup_window.destroyed.connect(
            lambda: self._popups.remove(popup_window) if popup_window in self._popups else None
        )
        self.popupCreated.emit(popup)
        return popup

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        request = self.lastContextMenuRequest()
        menu = self.createStandardContextMenu()
        if (request is not None and menu is not None and
                request.mediaType() == QWebEngineContextMenuRequest.MediaType.MediaTypeImage and
                request.mediaUrl().isValid()):
            image_url = request.mediaUrl().toString()
            menu.addSeparator()
            menu.addAction("Add to Images", lambda: self.addImageRequested.emit(image_url))
        if menu is not None:
            menu.exec(event.globalPos())
            menu.deleteLater()
            event.accept()
        else:
            super().contextMenuEvent(event)


class PortalFade(QtWidgets.QWidget):
    """Let the page fade into the app background at its outer edges."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        fade = min(88, self.width() // 5, self.height() // 5)
        if fade <= 0:
            return
        base = theme_color("#080d19")

        def gradient(x1: int, y1: int, x2: int, y2: int, reverse: bool = False) -> QtGui.QLinearGradient:
            result = QtGui.QLinearGradient(x1, y1, x2, y2)
            stops = ((0.0, 255), (0.06, 102), (0.25, 31), (1.0, 0))
            for position, alpha in stops:
                color = QtGui.QColor(base)
                color.setAlpha(alpha)
                result.setColorAt(1.0 - position if reverse else position, color)
            return result

        width, height = self.width(), self.height()
        painter.fillRect(QtCore.QRect(0, 0, fade, height), gradient(0, 0, fade, 0))
        painter.fillRect(QtCore.QRect(width - fade, 0, fade, height), gradient(width - fade, 0, width, 0, True))
        painter.fillRect(QtCore.QRect(0, 0, width, fade), gradient(0, 0, 0, fade))
        painter.fillRect(QtCore.QRect(0, height - fade, width, fade), gradient(0, height - fade, 0, height, True))


class PortalFrame(QtWidgets.QWidget):
    """Show a site with provider-specific edge treatment."""

    def __init__(self, view: SiteView, surface: str, fade_edges: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._surface = QtGui.QColor(surface)
        self._fade_edges = fade_edges
        layout = QtWidgets.QVBoxLayout(self)
        margin = 0 if fade_edges else 7
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.addWidget(view)
        self._fade = PortalFade(self) if fade_edges else None
        if self._fade is not None:
            self._fade.raise_()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._fade is not None:
            self._fade.setGeometry(self.rect())
            self._fade.raise_()

    def set_surface(self, surface: str) -> None:
        color = QtGui.QColor(surface)
        if color.isValid() and color.alpha() == 255:
            self._surface = color
            self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        if self._fade_edges:
            painter.fillRect(self.rect(), self._surface)
            return
        outer = theme_color("#080d19")
        inner = self.rect().adjusted(7, 7, -7, -7)
        painter.fillRect(self.rect(), outer)
        painter.fillRect(inner, self._surface)
        left = QtGui.QLinearGradient(0, 0, 7, 0)
        left.setColorAt(0, outer)
        left.setColorAt(1, self._surface)
        right = QtGui.QLinearGradient(self.width() - 7, 0, self.width(), 0)
        right.setColorAt(0, self._surface)
        right.setColorAt(1, outer)
        top = QtGui.QLinearGradient(0, 0, 0, 7)
        top.setColorAt(0, outer)
        top.setColorAt(1, self._surface)
        bottom = QtGui.QLinearGradient(0, self.height() - 7, 0, self.height())
        bottom.setColorAt(0, self._surface)
        bottom.setColorAt(1, outer)
        painter.fillRect(QtCore.QRect(0, 7, 7, max(0, self.height() - 14)), left)
        painter.fillRect(QtCore.QRect(self.width() - 7, 7, 7, max(0, self.height() - 14)), right)
        painter.fillRect(QtCore.QRect(7, 0, max(0, self.width() - 14), 7), top)
        painter.fillRect(QtCore.QRect(7, self.height() - 7, max(0, self.width() - 14), 7), bottom)


class ImageSiteHub(QtWidgets.QWidget):
    providerStateChanged = QtCore.Signal(str, str)

    def __init__(self, parent: QtWidgets.QWidget | None = None, *, sign_in_only: bool = False) -> None:
        super().__init__(parent)
        window_type = QtCore.Qt.Tool if parent is not None else QtCore.Qt.Window
        self.setWindowFlags(window_type | QtCore.Qt.FramelessWindowHint)
        self._sites = dict(SITES)
        self._settings = QtCore.QSettings(APP_ORG, APP_NAME)
        self.setWindowTitle("IconForge · Image Generation")
        self.resize(1320, 860)
        self.setMinimumSize(860, 560)
        self.setObjectName("Hub")
        self._sky = NightSky()
        self._frame = SapphireFrame()
        self._animation = SkyAnimation(self, self._sky, theme_manager())
        self._theme_style = """
            QWidget#Hub { background: #080d19; color: #dbe5f2; }
            QFrame#Results { background: rgba(16,24,39,0.87); border: 1px solid #273348; border-radius: 14px; }
            QLabel { color: #dbe5f2; }
            QLabel#Heading { font-size: 18px; font-weight: 600; }
            QLabel#Muted, QLabel#Count { color: #a9b8ca; font-size: 12px; }
            QLabel#Count { color: #7bd7ea; font-weight: 600; }
            QListWidget#ImageNames { background: transparent; border: 0; outline: none; }
            QPushButton, QToolButton#SourceTile { background: #182335; color: #dbe5f2;
                border: 1px solid #2b394d; border-radius: 8px; padding: 8px 12px; font-size: 13px; }
            QPushButton:hover:enabled, QPushButton:focus { background: #1b3445; border-color: #36c9e8; }
            QPushButton:disabled { color: #738298; background: #131c2a; }
            QLineEdit { background: #0b1423; color: #dbe5f2; border: 1px solid #273348; border-radius: 8px; padding: 7px; }
            QLineEdit:focus { border-color: #36c9e8; }
            QToolButton#SourceTile { background: transparent; border-color: transparent;
                color: #a9b8ca; font-weight: 600; padding: 8px 11px; }
            QToolButton#SourceTile:hover { background: #182b3d; color: #e3ebf5; }
            QToolButton#SourceTile:checked { background: #193344; color: #e3ebf5; border-color: #4b9bb1; }
            QToolButton#SourceTile:focus { border-color: #36c9e8; }
            QPushButton#ReloadProvider { font-size: 21px; padding: 0; }
            QPushButton#DownloaderIntake { background: #0b1423; color: #a9b8ca; border: 1px dashed #4b9bb1; }
            QPushButton#DownloaderIntake:hover, QPushButton#DownloaderIntake:focus { background: #193344; border-color: #36c9e8; color: #e3ebf5; }
            QPushButton#ArchiveDropTarget:enabled { background: #23465a; color: #ecfaff; font-weight: 600; border-color: #4b9bb1; }
            QPushButton#ArchiveDropTarget:hover:enabled, QPushButton#ArchiveDropTarget:focus { background: #4856e5; border-color: #6bd7ec; }
            QMenu { background: #101827; color: #dbe5f2; border: 1px solid #273348; padding: 4px; }
            QMenu::item { padding: 7px 15px; }
            QMenu::item:selected { background: #1b3445; }
        """
        self._apply_theme()
        theme_manager().changed.connect(self._apply_theme)
        self._views: dict[str, SiteView] = {}
        self._portal_frames: dict[str, PortalFrame] = {}
        self._site_frames: dict[str, QtWidgets.QStackedWidget] = {}
        self._site_probe_timers: dict[str, QtCore.QTimer] = {}
        self._site_generations: dict[str, int] = {}
        self._site_load_ok: dict[str, bool] = {}
        self._site_errors: dict[str, str] = {}
        self._brief_phase = {"ChatGPT": "idle", "Gemini": "idle"}
        self._brief_completed_url = {"ChatGPT": "", "Gemini": ""}
        self._brief_attempts = {"ChatGPT": 0, "Gemini": 0}
        self._existing_brief_attempts = {"ChatGPT": 0, "Gemini": 0}
        self._preparation_retries = {"ChatGPT": 0, "Gemini": 0}
        self._brief_timers: dict[str, QtCore.QTimer] = {}
        self._image_scan_timers: dict[str, QtCore.QTimer] = {}
        self._seen_image_urls = {"ChatGPT": set(), "Gemini": set()}
        self._pending_image_urls = {"ChatGPT": set(), "Gemini": set()}
        self._image_first_seen: dict[str, dict[str, str]] = {"ChatGPT": {}, "Gemini": {}}
        self._image_origins_by_url: dict[str, dict[str, ImageOrigin]] = {"ChatGPT": {}, "Gemini": {}}
        self._image_scan_ready = {"ChatGPT": False, "Gemini": False}
        self._prepared_urls: dict[str, set[str]] = {}
        self._prepared_url_order: dict[str, list[str]] = {}
        for source in self._brief_phase:
            saved = self._settings.value(f"image_generator/prepared_{source.lower()}", [])
            ordered = [str(value) for value in (saved if isinstance(saved, list) else [saved]) if value]
            self._prepared_url_order[source] = ordered
            self._prepared_urls[source] = set(ordered)
        self._provider_state = {name: "idle" for name in (*self._sites, CODEX_LABEL)}
        self._provider_message: dict[str, str] = {}
        self._provider_started_at: dict[str, float] = {}
        self._popups: list[QtWidgets.QWidget] = []
        self._codex: IconImagePrototype | None = None
        self._chatgpt_site_signed_in = False
        self._restoring_chat = ""
        self._confirmed_chat = ""
        self._reopened_chat = ""
        self._sage_selection_started = False
        self._sage_selection_attempts = 0
        self._sage_selection_busy = False
        self._sage_selection_timer = QtCore.QTimer(self)
        self._sage_selection_timer.setInterval(400)
        self._sage_selection_timer.timeout.connect(self._poll_sage_selection)
        self._last_codex_prompt = ""
        self._closing_after_request = False
        self._allow_close = False
        self._shutting_down = False
        QtWidgets.QApplication.instance().aboutToQuit.connect(self._shutdown)

        profile_root = GenLog.app_data_dir() / "AI Site Browser"
        profile_root.mkdir(parents=True, exist_ok=True)
        self._profile = QWebEngineProfile("iconmaker-ai-sites", self)
        self._profile.setPersistentStoragePath(str(profile_root / "Storage"))
        self._profile.setCachePath(str(profile_root / "Cache"))
        self._profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self._profile.settings().setAttribute(
            QWebEngineSettings.WebAttribute.ForceDarkMode, theme_manager().appearance == "Dark"
        )
        self.downloads = ImageSiteDownloads(self._profile, self)
        self.downloads.statusChanged.connect(self._status)
        self.downloads.failed.connect(self._status)
        self.downloads.activeChanged.connect(self._download_active_changed)

        self._confirming_close = False
        self._build_workspace()
        self._close_timeout = QtCore.QTimer(self)
        self._close_timeout.setSingleShot(True)
        self._close_timeout.timeout.connect(self._close_after_timeout)
        last_source = str(self._settings.value(LAST_SOURCE_KEY, "ChatGPT") or "ChatGPT")
        selected = last_source if last_source in self.source_buttons else "ChatGPT"
        if sign_in_only:
            self._source_name = selected
            self.source_buttons[selected].setChecked(True)
        else:
            self._select_source(selected, remember=False)

    def _build_workspace(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(10)
        self.title_bar = CustomTitleBar(self, chooser_title="Image Generator", resizable=True)
        outer.addWidget(self.title_bar)

        navigation = QtWidgets.QHBoxLayout()
        navigation.setSpacing(6)
        self._source_name = "ChatGPT"
        self.source_buttons: dict[str, QtWidgets.QToolButton] = {}
        source_group = QtWidgets.QButtonGroup(self)
        for name in (*self._sites, CODEX_LABEL):
            button = QtWidgets.QToolButton()
            button.setObjectName("SourceTile")
            button.setText(SITE_TILE_LABELS[name])
            button.setIcon(_site_icon(name))
            button.setIconSize(QtCore.QSize(22, 22))
            button.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
            button.setCheckable(True)
            button.setMinimumHeight(40)
            button.setCursor(QtCore.Qt.PointingHandCursor)
            button.setToolTip(name)
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.clicked.connect(lambda _checked=False, source=name: self._select_source(source))
            source_group.addButton(button)
            self.source_buttons[name] = button
            navigation.addWidget(button)
        navigation.addStretch(1)
        self.toolbar = QtWidgets.QWidget()
        tools = QtWidgets.QHBoxLayout(self.toolbar)
        tools.setContentsMargins(0, 0, 0, 0)
        self.resume_chat_checkbox = QtWidgets.QCheckBox("Reopen last chat")
        self.resume_chat_checkbox.setToolTip("Continue this conversation next time you open ChatGPT in Icon Forge.")
        self.resume_chat_checkbox.setChecked(self._settings.value(CHATGPT_RESUME_KEY, True, type=bool))
        self.resume_chat_checkbox.toggled.connect(self._set_chat_resume)
        tools.addWidget(self.resume_chat_checkbox)
        self.new_chat_button = QtWidgets.QPushButton("+ New chat")
        self.new_chat_button.setAccessibleName("New chat")
        self.new_chat_button.setToolTip("Start a new ChatGPT conversation with the artwork brief. Keep the current previews.")
        self.new_chat_button.clicked.connect(self._start_new_chat)
        tools.addWidget(self.new_chat_button)
        self.reload_button = QtWidgets.QPushButton("↻")
        self.reload_button.setObjectName("ReloadProvider")
        self.reload_button.setToolTip("Reload provider page")
        self.reload_button.setAccessibleName("Reload provider page")
        self.reload_button.setFixedSize(38, 36)
        self.reload_button.clicked.connect(self._reload_selected_site)
        tools.addWidget(self.reload_button)
        self.open_site_button = QtWidgets.QPushButton("Open in browser  ↗")
        self.open_site_button.setFixedHeight(36)
        self.open_site_button.clicked.connect(self._open_in_browser)
        self.prepare_button = QtWidgets.QPushButton("Set up chat")
        self.prepare_button.setToolTip("Apply the artwork brief to an empty ChatGPT chat")
        self.prepare_button.clicked.connect(self._prepare_empty_chat)
        self.prepare_button.hide()
        tools.insertWidget(2, self.prepare_button)
        tools.addWidget(self.open_site_button)
        navigation.addWidget(self.toolbar)
        outer.addLayout(navigation)

        workspace = QtWidgets.QHBoxLayout()
        workspace.setSpacing(12)
        self.content = QtWidgets.QStackedWidget()
        workspace.addWidget(self.content, 1)
        self.gallery = GeneratorGallery(self.downloads, self)
        self.gallery.imageDropped.connect(self._on_image_dropped)
        self.gallery.statusChanged.connect(self._status)
        workspace.addWidget(self.gallery)
        outer.addLayout(workspace, 1)

        footer = QtWidgets.QHBoxLayout()
        footer.setContentsMargins(4, 0, 0, 0)
        self.source_title = QtWidgets.QLabel()
        self.source_title.setObjectName("Count")
        footer.addWidget(self.source_title)
        footer.addSpacing(8)
        self.status_label = QtWidgets.QLabel()
        self.status_label.setTextFormat(QtCore.Qt.PlainText)
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.status_label.setMaximumHeight(42)
        footer.addWidget(self.status_label, 1)
        footer.addWidget(QtWidgets.QSizeGrip(self), 0, QtCore.Qt.AlignBottom)
        outer.addLayout(footer)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        theme = theme_manager()
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(theme.colors.window))
        if theme.appearance == "Dark":
            self._sky.draw(painter, self.rect(), 0.46)
            self._frame.draw(painter, self.rect())

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.WindowStateChange and hasattr(self, "title_bar"):
            self.title_bar.sync_state()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "new_chat_button"):
            self._sync_chat_controls()

    def _sync_chat_controls(self) -> None:
        chatgpt = self._selected_source() == "ChatGPT"
        self.new_chat_button.setVisible(chatgpt)
        self.resume_chat_checkbox.setVisible(chatgpt)
        compact = chatgpt and self.width() < 1040
        for name, button in self.source_buttons.items():
            button.setToolButtonStyle(
                QtCore.Qt.ToolButtonIconOnly if compact and name != "ChatGPT"
                else QtCore.Qt.ToolButtonTextBesideIcon
            )
        self.open_site_button.setText("Browser  ↗" if compact else "Open in browser  ↗")

    def _apply_theme(self, *_args) -> None:
        self.setStyleSheet(theme_css(TITLE_BAR_CSS + self._theme_style))
        for name, button in getattr(self, "source_buttons", {}).items():
            button.setIcon(_site_icon(name))
        if hasattr(self, "_profile"):
            self._profile.settings().setAttribute(
                QWebEngineSettings.WebAttribute.ForceDarkMode, theme_manager().appearance == "Dark"
            )
        for name, frame in getattr(self, "_site_frames", {}).items():
            frame.setStyleSheet(theme_css("background: #080d19;"))
        for name, portal in getattr(self, "_portal_frames", {}).items():
            portal.set_surface(_site_surface(name))
            portal.update()
            if portal._fade is not None:
                portal._fade.update()

    def _selected_source(self) -> str:
        return self._source_name

    def _current_view(self) -> SiteView:
        return self._views[self._selected_source()]

    def provider_state(self, name: str) -> str:
        return self._provider_state[name]

    def _start_provider(self, name: str) -> None:
        if name in self._provider_started_at:
            return
        self._provider_started_at[name] = time.monotonic()
        self._provider_state[name] = "preparing"
        self.providerStateChanged.emit(name, "preparing")
        GenLog.write_line("image_site_hub", f"Preparing {name}")

    def _set_provider_state(self, name: str, state: str, message: str = "") -> None:
        previous = self._provider_state[name]
        if previous == state and self._provider_message.get(name, "") == message:
            return
        self._provider_state[name] = state
        self._provider_message[name] = message
        if name in PROVIDERS and state in {"ready", "sign_in"}:
            set_sign_in_status(self._settings, name, "signed_in" if state == "ready" else "signed_out")
        if state == "ready" and name in self._preparation_retries:
            self._preparation_retries[name] = 0
        if state in {"ready", "sign_in", "error", "unverified", "manual"} and previous != state:
            elapsed = round((time.monotonic() - self._provider_started_at[name]) * 1000)
            GenLog.write_line("image_site_hub", f"{name} preparation: {state} after {elapsed} ms")
        frame = self._site_frames.get(name)
        if frame is not None:
            loading = frame.widget(0)
            if isinstance(loading, GeneratorLoading):
                loading.set_state(state, message)
        self.providerStateChanged.emit(name, state)
        if self._selected_source() != name:
            return
        self._show_selected_content()

    def _show_selected_content(self) -> None:
        name = self._selected_source()
        state = self._provider_state[name]
        state_text = {
            "idle": "Idle", "preparing": "Preparing", "sign_in": "Sign in", "ready": "Ready",
            "unverified": "Check page", "error": "Unavailable", "manual": "Manual setup",
        }[state]
        self.prepare_button.setVisible(
            name == "ChatGPT" and state in {"manual", "unverified"}
            and name in self._views and self._views[name].url().path() == "/"
        )
        self.source_title.setText(f"{name}   ·   {state_text}")
        if name == CODEX_LABEL:
            if self._codex is None:
                return
            self.content.setCurrentWidget(self._codex)
        else:
            frame = self._site_frames.get(name)
            portal = self._portal_frames.get(name)
            if frame is None or portal is None:
                return
            self.content.setCurrentWidget(frame)
        if state == "manual":
            self._status(self._provider_message[name])
        elif state == "ready":
            self._status("")
        elif state == "sign_in":
            self._status(self._provider_message.get(name) or f"Sign in to {name} here to continue.")
        elif state == "error":
            self._status(self._provider_message.get(name) or f"{name} could not load. Retry or open it in Browser.")
        elif state == "unverified":
            self._status(self._provider_message.get(name) or f"{name} loaded, but its image prompt could not be verified. Check the page or reload it.")
        else:
            self._status(self._provider_message.get(name) or f"Still preparing {name}. You can wait, reload, or open it in Browser.")

    def _codex_connection_changed(self, message: str) -> None:
        service = self._codex.service
        if service.is_ready:
            self._set_provider_state(CODEX_LABEL, "ready")
        elif not service.is_connected and any(word in message.lower() for word in ("not found", "failed", "disconnected")):
            self._set_provider_state(CODEX_LABEL, "error", message)
        elif service.is_connected and service.account_checked and not service.is_chatgpt_signed_in:
            self._set_provider_state(CODEX_LABEL, "sign_in", "Sign in with ChatGPT in the Codex panel to continue.")
        elif service.is_chatgpt_signed_in and service.capability_checked:
            self._set_provider_state(CODEX_LABEL, "error", message)
        else:
            self._set_provider_state(CODEX_LABEL, "preparing")

    def _codex_availability_changed(self, _ready: bool) -> None:
        self._codex_connection_changed(self._codex.connection_label.text())

    def preload_generators(self) -> None:
        selected = self._selected_source()
        if selected == CODEX_LABEL:
            self._ensure_codex()
        else:
            self._ensure_site(selected)

    def _ensure_codex(self) -> None:
        if self._codex is None:
            self._start_provider(CODEX_LABEL)
            self._codex = IconImagePrototype()
            self._codex.service.imageReady.connect(self._import_codex_result)
            self._codex.service.busyChanged.connect(self._codex_busy_changed)
            self._codex.service.connectionChanged.connect(self._codex_connection_changed)
            self._codex.service.availabilityChanged.connect(self._codex_availability_changed)
            self.content.addWidget(self._codex)
            self._codex.start_service()

    def _ensure_site(self, name: str) -> None:
        if name in self._views:
            return
        self._start_provider(name)
        frame = QtWidgets.QStackedWidget(self.content)
        surface = _site_surface(name)
        frame.setStyleSheet(theme_css("background: #080d19;"))
        view = SiteView(self._profile, name, self._popups, frame)
        portal = PortalFrame(view, surface, name == "Microsoft Designer", frame)
        loading = GeneratorLoading(name, frame, ASSETS_DIR / SITE_ICONS[name])
        frame.addWidget(loading)
        frame.addWidget(portal)
        frame.setCurrentWidget(loading)
        probe_timer = QtCore.QTimer(frame)
        probe_timer.setInterval(1000)
        probe_timer.timeout.connect(lambda source=name: self._probe_site(source))
        view.loadStarted.connect(lambda source=name: self._site_loading(source))
        view.loadFinished.connect(lambda ok, source=name: self._site_loaded(source, ok))
        view.page().loadingChanged.connect(lambda info, source=name: self._site_load_changed(source, info))
        view.page().renderProcessTerminated.connect(
            lambda status, code, source=name: self._site_renderer_terminated(source, status, code)
        )
        view.urlChanged.connect(lambda url, source=name: self._site_url_changed(source, url))
        view.page().imageDragEnded.connect(
            lambda url, source=name: self._on_site_image_drag_ended(source, url)
        )
        view.addImageRequested.connect(
            lambda url, source=name: self._stage_site_image(source, url)
        )
        view.popupCreated.connect(lambda popup, source=name: self._register_popup(source, popup))
        self._views[name] = view
        self._portal_frames[name] = portal
        self._site_frames[name] = frame
        self._site_probe_timers[name] = probe_timer
        self._site_generations[name] = 0
        self._site_load_ok[name] = False
        self._site_errors[name] = ""
        if name in self._brief_phase:
            timer = QtCore.QTimer(frame)
            timer.setInterval(1000)
            timer.timeout.connect(lambda source=name: self._check_brief_submitted(source))
            self._brief_timers[name] = timer
            image_timer = QtCore.QTimer(frame)
            image_timer.setInterval(3000)
            image_timer.timeout.connect(lambda source=name: self._scan_generated_images(source))
            self._image_scan_timers[name] = image_timer
        self.content.addWidget(frame)
        initial = self._sites[name]
        if name == "ChatGPT":
            self._restoring_chat = self._chat_to_reopen()
            self._reopened_chat = self._restoring_chat
            initial = self._restoring_chat or initial
        view.load(QtCore.QUrl(initial))
        if self._site_generations[name] == 0:
            QtCore.QTimer.singleShot(
                20_000,
                lambda source=name, route=view.url().toString(): self._site_start_timeout(source, 0, route),
            )

    def _select_source(self, name: str, *, remember: bool = True) -> None:
        previous = self._selected_source()
        if previous != name and previous in self._views:
            self._pause_provider(previous)
        self._source_name = name
        self.source_buttons[name].setChecked(True)
        self._sync_chat_controls()
        if remember:
            self._settings.setValue(LAST_SOURCE_KEY, name)
            self._settings.sync()
        is_codex = name == CODEX_LABEL
        self.toolbar.setVisible(not is_codex)
        if is_codex:
            self._ensure_codex()
        else:
            self._ensure_site(name)
        self._show_selected_content()
        if not is_codex:
            self._resume_provider(name)

    def _reload_selected_site(self) -> None:
        source = self._selected_source()
        self._pause_provider(source)
        if source in self._brief_phase and self._brief_phase[source] == "failed":
            self._brief_phase[source] = "idle"
        self._current_view().reload()

    def _chat_to_reopen(self) -> str:
        if not self.resume_chat_checkbox.isChecked():
            return ""
        # Migrate once from the older setup history. An empty saved value is
        # intentional after New chat or disabling resume.
        if self._settings.contains(CHATGPT_LAST_CHAT_KEY):
            saved = self._settings.value(CHATGPT_LAST_CHAT_KEY, "")
            return self._conversation_key("ChatGPT", QtCore.QUrl(str(saved)))
        for previous in reversed(self._prepared_url_order["ChatGPT"]):
            key = self._conversation_key("ChatGPT", QtCore.QUrl(previous))
            if key:
                return key
        return ""

    def _save_chat_pointer(self, key: str) -> None:
        self._settings.setValue(CHATGPT_LAST_CHAT_KEY, key)
        self._settings.sync()

    def _set_chat_resume(self, enabled: bool) -> None:
        self._settings.setValue(CHATGPT_RESUME_KEY, enabled)
        self._save_chat_pointer(self._confirmed_chat if enabled else "")

    def _confirm_chat(self, key: str) -> None:
        if not key:
            return
        self._restoring_chat = ""
        self._confirmed_chat = key
        if self.resume_chat_checkbox.isChecked():
            self._save_chat_pointer(key)

    def _start_new_chat(self, *, fallback: bool = False) -> None:
        if self._shutting_down or "ChatGPT" not in self._views:
            return
        self._pause_provider("ChatGPT")
        self._restoring_chat = self._reopened_chat = self._confirmed_chat = ""
        # If the whole service is offline, retain the last working chat until
        # a replacement is confirmed. An explicit New chat always forgets it.
        if not fallback:
            self._save_chat_pointer("")
        # Loading the same home URL again need not emit urlChanged.
        self._reset_conversation("ChatGPT", "")
        self._site_load_ok["ChatGPT"] = False
        self._site_errors["ChatGPT"] = ""
        message = ("Could not reopen the previous chat. Starting a new one…"
                   if fallback else "Starting a new ChatGPT chat…")
        self._set_provider_state("ChatGPT", "preparing", message)
        self._views["ChatGPT"].load(QtCore.QUrl(self._sites["ChatGPT"]))

    def _fallback_from_restore(self, source: str) -> bool:
        if source != "ChatGPT" or not self._restoring_chat or self._shutting_down:
            return False
        # Consume the restore before navigating. Failures on the fresh page
        # must use normal Retry handling, not a reload loop.
        GenLog.write_line("image_site_hub", "ChatGPT conversation unavailable. Starting a fresh chat.")
        self._start_new_chat(fallback=True)
        return True

    def _preserve_chat(self, *, draft: bool) -> None:
        """Keep a usable ChatGPT conversation independent of automatic setup."""
        self._pause_provider("ChatGPT")
        self._brief_phase["ChatGPT"] = "manual"
        self._set_provider_state("ChatGPT", "manual", (
            "Your draft is intact. Send it as written, or clear it and choose Set up chat."
            if draft else "You can continue this conversation or choose New chat to apply the artwork brief."
        ))
        self._resume_provider("ChatGPT")

    def _prepare_empty_chat(self) -> None:
        if not self._provider_active("ChatGPT"):
            return
        if self._conversation_key("ChatGPT", self._current_view().url()):
            self._status("Choose New chat first. Your current conversation will stay intact.")
            return
        self._pause_provider("ChatGPT")
        self._brief_phase["ChatGPT"] = "idle"
        self._brief_attempts["ChatGPT"] = 0
        self._preparation_retries["ChatGPT"] = 0
        self._set_provider_state("ChatGPT", "preparing", "Checking the ChatGPT prompt…")
        self._resume_provider("ChatGPT")

    def _continue_preparation(self, source: str) -> None:
        if source not in self._brief_phase or not self._provider_active(source):
            return
        phase = self._brief_phase[source]
        if phase == "submitted":
            self._brief_attempts[source] = 0
            self._brief_timers[source].start()
            self._set_provider_state(source, "preparing", f"Checking {source}'s setup response...")
            self._check_brief_submitted(source)
        else:
            self._brief_phase[source] = "idle"
            self._brief_attempts[source] = 0
            if source == "ChatGPT":
                self._sage_selection_started = False
            self._site_probe_timers[source].start()
            self._set_provider_state(source, "preparing", f"Retrying {source} preparation...")
            self._probe_site(source)

    def _provider_active(self, source: str) -> bool:
        return (
            not self._shutting_down and not self._closing_after_request
            and source == self._selected_source() and self._site_load_ok.get(source, False)
            and self.isVisible() and not self.isMinimized()
        )

    def _when_current(self, source: str, callback):
        """Bind delayed work to this visit, including reloads at the same URL."""
        generation = self._site_generations[source]
        route = self._views[source].url().toString()

        def dispatch(*args):
            if (generation == self._site_generations.get(source) and self._provider_active(source)
                    and route == self._views[source].url().toString()):
                callback(*args)

        return dispatch

    def _after(self, source: str, delay: int, callback) -> None:
        QtCore.QTimer.singleShot(delay, self, self._when_current(source, callback))

    def _run_provider_script(self, source: str, script: str, callback) -> None:
        if self._provider_active(source):
            self._views[source].page().runJavaScript(script, self._when_current(source, callback))

    def _pause_provider(self, source: str) -> None:
        if source not in self._site_generations:
            return
        self._site_generations[source] += 1
        self._site_probe_timers[source].stop()
        if source in self._brief_phase:
            self._brief_timers[source].stop()
            self._image_scan_timers[source].stop()
            # An interrupted draft may have been edited outside this callback.
            # Never resume a delayed Send click, even when returning to this tab.
            if self._brief_phase[source] in {"typing", "typed"}:
                self._brief_phase[source] = "failed"
        if source == "ChatGPT":
            self._sage_selection_timer.stop()
            self._sage_selection_started = False
            self._sage_selection_busy = False
            self._sage_selection_attempts = 0

    def _resume_provider(self, source: str) -> None:
        if source not in self._views or self._shutting_down:
            return
        if not self._site_load_ok[source]:
            if self._provider_state[source] == "preparing":
                generation = self._site_generations[source]
                QtCore.QTimer.singleShot(20_000, self, lambda: self._site_start_timeout(source, generation))
            return
        if not self._provider_active(source):
            return
        if source in self._image_scan_timers:
            self._image_scan_timers[source].start()
            self._after(source, 0, lambda: self._scan_generated_images(source))
        phase = self._brief_phase.get(source)
        if phase == "manual":
            return
        if phase == "failed":
            if self._provider_state[source] != "unverified":
                self._set_provider_state(source, "unverified", "Setup paused. Check your draft before sending it.")
            return
        if phase == "submitted":
            self._brief_timers[source].start()
            self._check_brief_submitted(source)
            return
        self._site_probe_timers[source].start()
        self._after(source, 0, lambda: self._probe_site(source))
        generation = self._site_generations[source]
        self._after(source, 15_000, lambda: self._site_unverified_if_pending(source, generation))

    def _retry_preparation(self, source: str) -> None:
        if source == self._selected_source() and self._provider_state[source] == "unverified":
            self._continue_preparation(source)

    def _site_loading(self, source: str) -> None:
        if self._shutting_down:
            return
        self._pause_provider(source)
        if source in self._brief_phase:
            if self._brief_phase[source] == "manual":
                self._brief_phase[source] = "idle"
            self._brief_attempts[source] = 0
            self._existing_brief_attempts[source] = 0
            self._preparation_retries[source] = 0
        self._site_load_ok[source] = False
        self._site_errors[source] = ""
        self._set_provider_state(source, "preparing", "Reopening your last ChatGPT conversation…"
                                 if source == "ChatGPT" and self._restoring_chat else f"Loading {source}...")
        self._resume_provider(source)

    def _site_failed(self, source: str, detail: str) -> None:
        self._pause_provider(source)
        self._site_load_ok[source] = False
        frame = self._site_frames[source]
        frame.setCurrentWidget(frame.widget(0))
        self._set_provider_state(source, "error", detail)

    def _site_load_changed(self, source: str, info: QWebEngineLoadingInfo) -> None:
        if info.status() == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus:
            if source == "ChatGPT" and (self._restoring_chat or info.url() != self._views[source].url()):
                # loadFinished handles the failed restore once, before a new load starts.
                return
            self._site_errors[source] = info.errorString().strip() or "The provider page failed to load."
            GenLog.write_line("image_site_hub", f"{source} page load failed: {self._site_errors[source]}", level="warning")
            self._site_failed(
                source,
                f"{source} could not load: {self._site_errors[source]} Reload or open it in Browser.",
            )

    def _site_renderer_terminated(self, source: str, status: object, code: int) -> None:
        if self._fallback_from_restore(source):
            return
        detail = f"{source}'s browser process stopped ({status.name}, code {code}). Reload the page or open it in Browser."
        self._site_errors[source] = detail
        GenLog.write_line("image_site_hub", detail, level="error")
        self._site_failed(source, detail)

    def _site_loaded(self, source: str, ok: bool) -> None:
        if self._shutting_down or self._provider_state[source] == "error":
            return
        if ok:
            self._site_load_ok[source] = True
            self._site_errors[source] = ""
            self._reveal_site(source)
            self._match_portal_surface(source)
            self._resume_provider(source)
        elif not self._fallback_from_restore(source):
            reason = self._site_errors[source] or "The provider page failed to load."
            detail = f"{source} could not load: {reason} Reload or open it in Browser."
            GenLog.write_line("image_site_hub", detail, level="warning")
            self._site_failed(source, detail)

    def _site_unverified_if_pending(self, source: str, generation: int, route: str | None = None) -> None:
        if (generation != self._site_generations[source] or
                (route is not None and route != self._views[source].url().toString())):
            return
        if source == "ChatGPT" and self._sage_selection_timer.isActive():
            return
        if self._provider_state[source] == "preparing" and self._brief_phase.get(source, "idle") == "idle":
            if self._fallback_from_restore(source):
                return
            reason = f" Last page error: {self._site_errors[source]}" if self._site_errors[source] else ""
            self._set_provider_state(source, "unverified", f"Could not find {source}'s image prompt.{reason} Reload the page or open it in Browser.")

    def _site_start_timeout(self, source: str, generation: int, route: str | None = None) -> None:
        if (self._shutting_down or generation != self._site_generations.get(source) or
                (route is not None and route != self._views[source].url().toString())):
            return
        if self._provider_state[source] == "preparing" and not self._site_load_ok[source]:
            if self._fallback_from_restore(source):
                return
            reason = f" Last page error: {self._site_errors[source]}" if self._site_errors[source] else ""
            message = f"{source} has not finished loading.{reason} Check the page, sign in, or reload it."
            self._set_provider_state(source, "unverified", message)

    def _probe_site(self, source: str) -> None:
        if not self._provider_active(source):
            return
        if source == "ChatGPT":
            self._probe_chatgpt_sign_in()
            return
        view = self._views.get(source)
        if view is None:
            return
        generation = self._site_generations[source]
        script = f"""(() => {{
            const provider = {json.dumps(source)};
            const expected = {{
                'Gemini': 'gemini.google.com',
                'Microsoft Designer': 'designer.microsoft.com'
            }}[provider];
            if (location.hostname !== expected) return 'sign_in';
            if (document.readyState === 'loading') return 'preparing';
            const visible = element => element && element.getClientRects().length && !element.disabled &&
                element.getAttribute('aria-hidden') !== 'true' &&
                getComputedStyle(element).display !== 'none' &&
                getComputedStyle(element).visibility !== 'hidden';
            const signIn = Array.from(document.querySelectorAll('a, button')).find(element =>
                visible(element) && (/sign in|log in/i.test(
                    (element.getAttribute('aria-label') || '') + ' ' + element.textContent.trim()
                ) || /login|signin/i.test(element.getAttribute('href') || '')));
            if (signIn) return 'sign_in';
            if (provider === 'Microsoft Designer') {{
                const controls = Array.from(document.querySelectorAll('button, [role="button"]')).filter(visible);
                const account = controls.some(element => /account manager|profile|avatar/i.test(
                    (element.getAttribute('aria-label') || '') + ' ' +
                    (element.getAttribute('data-testid') || '')));
                const imageEntry = controls.some(element => /^(images|create with ai)$/i.test(
                    (element.innerText || '').trim()));
                if (account && imageEntry) return 'ready';
            }}
            const prompt = Array.from(document.querySelectorAll(
                'textarea, [contenteditable="true"][role="textbox"], input[placeholder*="prompt" i], ' +
                'input[aria-label*="prompt" i], input[placeholder*="describe" i]'
            )).find(element => visible(element) &&
                !/search/i.test((element.getAttribute('placeholder') || '') + ' ' +
                    (element.getAttribute('aria-label') || '')));
            if (prompt) return 'ready';
            return 'preparing';
        }})()"""
        view.page().runJavaScript(
            script,
            lambda result, name=source, current=generation, route=view.url().toString():
                self._on_site_probe(name, current, route, result),
        )

    def _on_site_probe(self, source: str, generation: int, route: str, result: object) -> None:
        if (not self._provider_active(source) or generation != self._site_generations[source] or
                route != self._views[source].url().toString()):
            return
        if result == "ready":
            if source == "ChatGPT" and self._brief_phase[source] != "complete":
                self._probe_chatgpt_sign_in()
                return
            if source == "Gemini" and self._brief_phase[source] != "complete":
                set_sign_in_status(self._settings, source, "signed_in")
                if self._brief_phase[source] == "idle":
                    if self._conversation_key(source, self._views[source].url()):
                        self._probe_existing_brief(source)
                    else:
                        self._set_provider_state(source, "preparing", "Preparing the Gemini conversation...")
                        self._begin_brief_submission(source)
            else:
                self._set_provider_state(source, "ready")
                self._site_probe_timers[source].stop()
        elif result == "sign_in":
            self._set_provider_state(source, "sign_in", f"Sign in to {source} in the page to continue.")
        elif result == "preparing" and self._provider_state[source] == "sign_in":
            self._set_provider_state(source, "preparing")

    def _scan_generated_images(self, source: str) -> None:
        if not self._provider_active(source):
            return
        url = self._views[source].url()
        if url.scheme() != "https" or url.port(443) != 443 or url.host() != QtCore.QUrl(self._sites[source]).host():
            return
        generation = self._site_generations[source]
        page_url = url.toString()
        reopened = bool(source == "ChatGPT" and self._reopened_chat
                        and self._conversation_key(source, url) == self._reopened_chat)
        script = f"""(() => {{
            const selector = {json.dumps(source)} === 'ChatGPT'
                ? '[data-testid="generated-image-gallery"] img, [data-message-author-role="assistant"] img, article[data-testid^="conversation-turn-"] img'
                : 'model-response img, .model-response img, [data-message-author-role="model"] img';
            const promptSelector = {json.dumps(source)} === 'ChatGPT'
                ? {json.dumps(CHATGPT_USER_MESSAGES)}
                : 'user-query, [data-user-message-bubble]';
            const setupOnly = {json.dumps(OPENING_BRIEF.rsplit("\n\n", 1)[-1])};
            const userMessages = Array.from(document.querySelectorAll(promptSelector)).reverse();
            const normalize = text => text.trim().replace(/\\s+/g, ' ');
            const promptFor = image => {{
                for (const message of userMessages) {{
                    if (!(message.compareDocumentPosition(image) & Node.DOCUMENT_POSITION_FOLLOWING))
                        continue;
                    const body = message.querySelector('[data-testid="user-message"], [data-user-message-bubble], .query-text, .whitespace-pre-wrap') || message;
                    const prompt = String(body.innerText || body.textContent || '').trim().replace(/^@?Sage of Iconer\\s*/, '');
                    return prompt.includes(setupOnly) ? '' : prompt;
                }}
                return '';
            }};
            const images = new Map();
            for (const image of document.querySelectorAll(selector)) {{
                if (!image.complete || image.naturalWidth < 256 || image.naturalHeight < 256 ||
                    image.closest(promptSelector))
                    continue;
                const url = image.currentSrc || image.src;
                if (!/^https?:|^blob:/i.test(url)) continue;
                const message = promptFor(image);
                const submitted = window.__iconForgeImageOrigin?.(url, image)?.prompt || '';
                const prompt = message || submitted;
                // Old images can load long after the first scan. On resume,
                // auto-import only results tied to a submission in this visit.
                const history = {json.dumps(reopened)} &&
                    (!submitted || (message && normalize(message) !== normalize(submitted)));
                images.set(url, {{
                    url,
                    history,
                    title: image.alt || image.title || image.closest('figure')?.querySelector('figcaption')?.innerText || '',
                    prompt: prompt.includes(setupOnly) ? '' : prompt
                }});
            }}
            return JSON.stringify(Array.from(images.values()));
        }})()"""
        self._views[source].page().runJavaScript(
            script, int(QWebEngineScript.ScriptWorldId.ApplicationWorld),
            lambda urls, name=source, current=generation, url=page_url:
                self._on_generated_images_found(name, urls, current, url),
        )

    def _on_generated_images_found(
        self, source: str, urls: object, generation: int | None = None, page_url: str | None = None
    ) -> None:
        if isinstance(urls, str):
            try:
                urls = json.loads(urls)
            except json.JSONDecodeError:
                return
        if (not self._provider_active(source) or not isinstance(urls, list) or
                (generation is not None and generation != self._site_generations[source]) or
                (page_url is not None and page_url != self._views[source].url().toString())):
            return
        current: dict[str, dict[str, str]] = {}
        for entry in urls:
            if isinstance(entry, str):
                current[entry] = {"url": entry}
            elif isinstance(entry, dict) and isinstance(entry.get("url"), str):
                current[entry["url"]] = entry
        for url in current:
            self._image_first_seen[source].setdefault(url, utc_now())
            entry = current[url]
            self._image_origins_by_url[source][url] = ImageOrigin(
                source, str(entry.get("prompt") or ""), str(entry.get("title") or ""),
                self._image_first_seen[source][url],
            )
        # Keep historical origins for explicit Add to Images and drag actions.
        current_urls = {url for url, entry in current.items() if not entry.get("history")}
        if not self._image_scan_ready[source]:
            self._pending_image_urls[source] = current_urls
            self._image_scan_ready[source] = True
            return
        new_urls = current_urls - self._seen_image_urls[source]
        for url in current:
            if url not in new_urls or url not in self._pending_image_urls[source]:
                continue
            try:
                self.downloads.stage_url(
                    self._views[source].page(), QtCore.QUrl(url),
                    origin=self._image_origins_by_url[source][url],
                )
            except (OSError, RuntimeError, ValueError) as exc:
                self._status(f"Could not import a {source} image. Try adding it manually. {exc}")
            self._seen_image_urls[source].add(url)
        self._pending_image_urls[source] = new_urls - self._seen_image_urls[source]

    def _reveal_site(self, source: str) -> None:
        self._site_frames[source].setCurrentWidget(self._portal_frames[source])

    def _reset_conversation(self, source: str, key: str) -> None:
        self._image_scan_ready[source] = False
        self._seen_image_urls[source].clear()
        self._pending_image_urls[source].clear()
        self._image_first_seen[source].clear()
        self._image_origins_by_url[source].clear()
        self._existing_brief_attempts[source] = 0
        self._brief_attempts[source] = 0
        self._preparation_retries[source] = 0
        # A cached setup is not proof that a saved conversation still exists.
        prepared = key in self._prepared_urls[source] and key != self._restoring_chat
        self._brief_phase[source] = "complete" if prepared else "idle"
        self._brief_completed_url[source] = key if prepared else ""

    def _site_url_changed(self, source: str, url: QtCore.QUrl) -> None:
        if self._shutting_down or self._provider_state[source] == "error":
            return
        self._pause_provider(source)
        if source in self._brief_phase:
            key = self._conversation_key(source, url)
            if source == "ChatGPT":
                if key != self._confirmed_chat:
                    self._confirmed_chat = ""
                if key != self._reopened_chat:
                    self._reopened_chat = ""
                if self._restoring_chat and key != self._restoring_chat:
                    # Respect sign-in redirects and user navigation. A redirect
                    # home is already the fallback, so don't load home twice.
                    self._restoring_chat = ""
                    if url == QtCore.QUrl(self._sites[source]):
                        self._save_chat_pointer("")
            self._reset_conversation(source, key)
        if source == "ChatGPT" and "/auth/" in url.path():
            self._chatgpt_site_signed_in = False
            self._set_provider_state(source, "sign_in", "Sign in to ChatGPT in the page to continue.")
        else:
            self._set_provider_state(source, "preparing", f"Checking {source}...")
        self._resume_provider(source)

    @staticmethod
    def _conversation_key(source: str, url: QtCore.QUrl) -> str:
        if url.scheme() != "https" or url.port(443) != 443:
            return ""
        path = url.path()
        if source == "ChatGPT" and url.host() == "chatgpt.com" and not url.userInfo():
            # ChatGPT first uses a transient local-* route, then a permanent ID.
            # Keep the GPT/project context, but never persist tokens or fragments.
            path = url.path(QtCore.QUrl.FullyEncoded).removesuffix("/")
            if re.fullmatch(r"/(?:g/[A-Za-z0-9_-]+/)?c/(?!local-)[A-Za-z0-9_-]+", path):
                return f"https://chatgpt.com{path}"
        if source == "Gemini" and url.host() == "gemini.google.com" and path.startswith("/app/"):
            return f"https://gemini.google.com{path}"
        return ""

    def _remember_prepared_url(self, source: str, key: str) -> None:
        if not key or key in self._prepared_urls[source]:
            return
        recent = (self._prepared_url_order[source] + [key])[-100:]
        self._prepared_url_order[source] = recent
        self._prepared_urls[source] = set(recent)
        self._settings.setValue(f"image_generator/prepared_{source.lower()}", recent)
        self._settings.sync()

    def _preparation_failed(self, source: str, message: str, *, retry: bool = False) -> None:
        if self._brief_phase[source] == "complete":
            return
        # A retry must not inherit a pending click or timeout from this attempt.
        self._site_generations[source] += 1
        self._site_probe_timers[source].stop()
        self._brief_timers[source].stop()
        if self._brief_phase[source] in {"idle", "typing", "typed"}:
            self._brief_phase[source] = "failed"
        self._set_provider_state(source, "unverified", message)
        if retry and self._preparation_retries[source] < 3:
            self._preparation_retries[source] += 1
            self._after(source, 2000, lambda: self._retry_preparation(source))

    def _probe_existing_brief(self, source: str) -> None:
        if self._brief_phase[source] != "idle":
            return
        key = self._conversation_key(source, self._views[source].url())
        if not key:
            return
        self._existing_brief_attempts[source] += 1
        script = f"""(() => {{
            const opening = 'This conversation is for creating artwork for a desktop icon-making app.';
            const messages = document.querySelectorAll(
                {json.dumps(CHATGPT_USER_MESSAGES)} + ', user-query, .user-query, [class*="user-query-content"]'
            );
            if (Array.from(document.querySelectorAll('[role="alert"], [data-testid="error-message"], main h1'))
                .some(node => /unable to load conversation|conversation (?:not found|does not exist|is unavailable)/i
                    .test(node.textContent || ''))) return 'unavailable';
            if (Array.from(messages).some(message => (message.textContent || '').includes(opening)))
                return 'prepared';
            return Array.from(messages).some(message => (message.textContent || '').trim())
                ? 'existing' : 'loading';
        }})()"""
        self._run_provider_script(source, script, lambda found: self._on_existing_brief_probe(source, key, found))

    def _on_existing_brief_probe(self, source: str, key: str, found: object) -> None:
        if (self._brief_phase[source] != "idle" or
                key != self._conversation_key(source, self._views[source].url())):
            return
        if source == "ChatGPT":
            if found in ("existing", "prepared"):
                self._confirm_chat(key)
            elif self._restoring_chat:
                if found == "unavailable":
                    self._save_chat_pointer("")
                if found == "unavailable" or self._existing_brief_attempts[source] >= 15:
                    self._fallback_from_restore(source)
                    return
        if found == "prepared" or (found == "existing" and key in self._prepared_urls[source]):
            self._brief_phase[source] = "complete"
            self._brief_completed_url[source] = self._views[source].url().toString()
            self._remember_prepared_url(source, key)
            self._site_probe_timers[source].stop()
            self._set_provider_state(source, "ready")
        elif source == "ChatGPT" and (found == "existing" or self._existing_brief_attempts[source] >= 15):
            self._preserve_chat(draft=False)
        elif self._existing_brief_attempts[source] >= 15:
            self._preparation_failed(source, f"Existing {source} conversation left unchanged. Start a new chat to apply the artwork brief.")

    @staticmethod
    def _composer_script(source: str, action: str) -> str:
        """Recheck the live, empty conversation immediately before each edit or click."""
        return f"""(() => {{
            const provider = {json.dumps(source)};
            const brief = {json.dumps(OPENING_BRIEF)};
            if (document.hidden || location.origin + location.pathname !== {json.dumps(dict(SITES)[source])})
                return 'other_page';
            const visible = el => el.getClientRects().length && !el.disabled &&
                el.getAttribute('aria-disabled') !== 'true' && getComputedStyle(el).visibility !== 'hidden';
            const selector = provider === 'ChatGPT'
                ? '#prompt-textarea, [data-testid="prompt-textarea"], [contenteditable="true"][role="textbox"]'
                : '[contenteditable="true"][aria-label*="prompt" i], textarea[aria-label*="prompt" i]';
            const editor = Array.from(document.querySelectorAll(selector)).find(visible);
            if (!editor) return 'waiting';
            if (document.querySelector({json.dumps(CHATGPT_USER_MESSAGES)} +
                    ', [data-message-author-role], user-query, model-response, .user-query, .model-response'))
                return 'existing_conversation';
            const composer = editor.closest('form, input-area-v2') ||
                editor.closest('[data-composer-body], .input-area-container, .input-area');
            const scope = composer || document;
            if (scope.querySelector('[data-testid="attachment"], [data-testid*="attachment-preview"], ' +
                    '[data-testid*="file-thumbnail"], [aria-label^="Remove attachment" i], ' +
                    '[aria-label^="Remove file" i], [aria-label^="Remove image" i], .file-preview') ||
                    Array.from(scope.querySelectorAll('input[type="file"]')).some(input => input.files.length))
                return 'occupied';
            const mentions = provider === 'ChatGPT'
                ? Array.from(scope.querySelectorAll('[plugin-mention-name], [app-mention-name]')) : [];
            const mention = mentions[0];
            if (mentions.length > 1) return 'occupied';
            if (mention && (mention.hasAttribute('plugin-mention-name')
                    ? mention.getAttribute('plugin-mention-name') !== '{SAGE_PLUGIN_ID}'
                    : mention.getAttribute('app-mention-display-name') !== 'Sage of Iconer' ||
                      mention.textContent.trim() !== 'Sage of Iconer')) return 'occupied';
            const sage = mention || (provider === 'ChatGPT' &&
                scope.querySelector('button[aria-label="Remove Sage of Iconer"]'));
            const normalized = text => text.replace(/\\s+/g, ' ').trim();
            const contents = () => {{
                const text = normalized(editor.value ?? editor.innerText ?? editor.textContent ?? '');
                return sage && editor.contains(sage) ? text.replace(/^@?Sage of Iconer\\s*/, '') : text;
            }};
            const removeSetupText = expected => {{
                if (!editor.isContentEditable || contents() !== normalized(expected) ||
                    editor.querySelector('[contenteditable="false"], img, [plugin-mention-name]')) return;
                editor.focus();
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(editor);
                selection.removeAllRanges();
                selection.addRange(range);
                document.execCommand('delete');
            }};
            {action}
        }})()"""

    def _begin_brief_submission(self, source: str) -> None:
        if not self._provider_active(source) or self._brief_phase[source] != "idle":
            return
        url = self._views[source].url()
        home = QtCore.QUrl(self._sites[source])
        if url.scheme() != "https" or url.port(443) != 443 or url.host() != home.host() or url.path() != home.path():
            self._preparation_failed(source, f"Existing {source} conversation left unchanged. Start a new chat to apply the artwork brief.")
            return
        self._brief_phase[source] = "typing"
        self._site_probe_timers[source].stop()
        if not self._brief_attempts[source]:
            self._after(source, 15_000, lambda: self._brief_input_timeout(source))
        script = self._composer_script(source, """
            if (contents()) return 'occupied';
            editor.focus();
            if (editor.isContentEditable) {
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(editor);
                range.collapse(false);
                selection.removeAllRanges();
                selection.addRange(range);
                if (!document.execCommand('insertText', false, brief)) return 'failed';
            } else {
                const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
                setter.call(editor, brief);
                editor.dispatchEvent(new Event('input', {bubbles: true}));
            }
            return contents() === normalized(brief) ? 'typed' : 'changed';
        """)
        self._run_provider_script(source, script, lambda result: self._on_brief_typed(source, result))

    def _brief_input_timeout(self, source: str) -> None:
        if self._brief_phase[source] in {"typing", "typed"}:
            self._preparation_failed(source, f"Could not confirm {source}'s artwork brief submission. Check the input or refresh the page.")

    def _on_brief_typed(self, source: str, result: object) -> None:
        if self._brief_phase[source] != "typing":
            return
        if result == "typed":
            self._brief_phase[source] = "typed"
            self._brief_attempts[source] = 0
            self._after(source, 350, lambda: self._send_brief(source))
        elif result == "waiting":
            self._brief_phase[source] = "idle"
            self._brief_attempts[source] += 1
            if self._brief_attempts[source] < 25:
                self._after(source, 500, lambda: self._begin_brief_submission(source))
            else:
                self._preparation_failed(source, f"Could not find {source}'s image prompt. Check the page or refresh it.", retry=True)
        elif source == "ChatGPT" and result in ("occupied", "existing_conversation"):
            self._preserve_chat(draft=result == "occupied")
        elif result in ("occupied", "changed"):
            self._preparation_failed(source, f"Your {source} draft was preserved. Send it or start an empty chat before applying the artwork brief.")
        elif result == "existing_conversation":
            self._preparation_failed(source, f"Existing {source} conversation left unchanged. Start a new chat to apply the artwork brief.")
        else:
            self._preparation_failed(source, f"Could not add the artwork brief to {source}. Check the input or refresh the page.")

    def _send_brief(self, source: str) -> None:
        if self._brief_phase[source] != "typed":
            return
        script = self._composer_script(source, """
            if (contents() !== normalized(brief)) return 'changed';
            if (!composer) return 'waiting';
            const buttons = Array.from(composer.querySelectorAll('button')).filter(button =>
                visible(button) && (button.getAttribute('data-testid') === 'send-button' ||
                    /^(send|submit)( (message|prompt))?$/i.test(
                        (button.getAttribute('aria-label') || button.title || '').trim())));
            if (buttons.length !== 1) return 'waiting';
            buttons[0].click();
            return 'clicked';
        """)
        self._run_provider_script(source, script, lambda result: self._on_brief_sent(source, result))

    def _on_brief_sent(self, source: str, result: object) -> None:
        if self._brief_phase[source] != "typed":
            return
        if result == "clicked":
            self._brief_phase[source] = "submitted"
            self._brief_attempts[source] = 0
            self._site_probe_timers[source].stop()
            self._brief_timers[source].start()
            self._set_provider_state(source, "preparing", f"Waiting for {source}'s setup response...")
        elif result == "waiting" and self._brief_attempts[source] < 22:
            self._brief_attempts[source] += 1
            self._after(source, 450, lambda: self._send_brief(source))
        elif result in ("changed", "occupied", "existing_conversation", "other_page"):
            self._preparation_failed(source, f"The {source} draft or page changed. Nothing was sent.")
        else:
            self._preparation_failed(source, f"Could not confirm submission to {source}. Check the conversation before sending the brief manually.")

    def _check_brief_submitted(self, source: str) -> None:
        if not self._provider_active(source) or self._brief_phase[source] != "submitted":
            self._brief_timers[source].stop()
            return
        self._brief_attempts[source] += 1
        script = f"""(() => {{
            const provider = {json.dumps(source)};
            const editorSelector = provider === 'ChatGPT'
                ? '#prompt-textarea, [data-testid="prompt-textarea"], [contenteditable="true"][role="textbox"]'
                : '[contenteditable="true"][role="textbox"][aria-label*="prompt" i], [contenteditable="true"][aria-label*="prompt" i], textarea[aria-label*="prompt" i]';
            const editor = Array.from(document.querySelectorAll(editorSelector)).find(
                element => element.getClientRects().length &&
                    getComputedStyle(element).visibility !== 'hidden'
            );
            const inputUsable = !!editor && !editor.disabled &&
                editor.getAttribute('aria-disabled') !== 'true';
            const userSelector = provider === 'ChatGPT'
                ? {json.dumps(CHATGPT_USER_MESSAGES)}
                : 'user-query, .user-query, [data-message-author-role="user"]';
            const opening = 'This conversation is for creating artwork for a desktop icon-making app.';
            const userMessages = Array.from(document.querySelectorAll(userSelector));
            const userSent = userMessages.some(
                element => (element.innerText || '').includes(opening)
            );
            const briefStillTyped = !!editor && (editor.innerText || editor.value || '').includes(opening);
            const busy = Array.from(document.querySelectorAll('button')).some(element =>
                element.getClientRects().length && /stop (generating|response)|cancel response/i.test(
                    element.getAttribute('aria-label') || ''
                )
            );
            return JSON.stringify({{userSent: userSent && !briefStillTyped, inputUsable, busy,
                laterRequest: userMessages.some(element => (element.innerText || '').trim() &&
                    !element.innerText.includes(opening))}});
        }})()"""
        self._run_provider_script(source, script, lambda result: self._on_brief_checked(source, result))

    def _on_brief_checked(self, source: str, result: object) -> None:
        if self._brief_phase[source] != "submitted":
            return
        try:
            state = json.loads(result) if isinstance(result, str) else result
        except json.JSONDecodeError:
            state = None
        if (isinstance(state, dict) and state.get("userSent") and state.get("inputUsable")
                and (not state.get("busy") or state.get("laterRequest"))):
            self._brief_phase[source] = "complete"
            self._brief_completed_url[source] = self._views[source].url().toString()
            self._brief_timers[source].stop()
            key = self._conversation_key(source, self._views[source].url())
            self._remember_prepared_url(source, key)
            if source == "ChatGPT":
                self._confirm_chat(key)
            self._set_provider_state(source, "ready")
        elif self._brief_attempts[source] >= 45:
            self._preparation_failed(source, f"The {source} brief was sent, but its usable input could not be confirmed. Check the conversation or refresh the page.", retry=True)

    def _match_portal_surface(self, source: str) -> None:
        if source == "Microsoft Designer":
            # Chromium's forced dark palette is not reflected in computed CSS colors.
            return
        script = """(() => {
            for (const element of [document.body, document.querySelector('main'), document.documentElement]) {
                if (!element) continue;
                const values = getComputedStyle(element).backgroundColor.match(/[\\d.]+/g);
                if (!values || values.length < 3 || (values.length > 3 && Number(values[3]) === 0)) continue;
                return '#' + values.slice(0, 3).map(value =>
                    Math.max(0, Math.min(255, Number(value))).toString(16).padStart(2, '0')
                ).join('');
            }
            return '';
        })()"""
        self._run_provider_script(
            source, script,
            lambda color, name=source: self._portal_frames[name].set_surface(color)
            if name in self._portal_frames and isinstance(color, str) else None,
        )

    def _probe_chatgpt_sign_in(self) -> None:
        script = """(() => {
            if (location.origin !== 'https://chatgpt.com' || document.readyState === 'loading') return 'unknown';
            const visible = element => element.getClientRects().length && getComputedStyle(element).visibility !== 'hidden';
            const login = Array.from(document.querySelectorAll('a[href*="/auth/login"], [data-testid="login-button"], button'))
                .some(el => visible(el) && (el.matches('a[href*="/auth/login"], [data-testid="login-button"]') ||
                    /^(?:log in|sign in)$/i.test(el.textContent.trim())));
            const composer = Array.from(document.querySelectorAll(
                '#prompt-textarea, [data-testid="prompt-textarea"], [contenteditable="true"][role="textbox"], ' +
                '[contenteditable="true"][data-placeholder], textarea[placeholder="Ask ChatGPT"]')).some(visible);
            if (composer && !login) return 'signed_in';
            return login ? 'sign_in' : 'unknown';
        })()"""
        self._run_provider_script("ChatGPT", script, self._on_chatgpt_sign_in_probe)

    def _on_chatgpt_sign_in_probe(self, state: object) -> None:
        if state in {"signed_in", "sign_in"}:
            self._chatgpt_site_signed_in = state == "signed_in"
            set_sign_in_status(
                self._settings, "ChatGPT", "signed_in" if state == "signed_in" else "signed_out"
            )
        if state == "sign_in":
            self._set_provider_state("ChatGPT", "sign_in", "Sign in to ChatGPT in the page to continue.")
        elif state == "signed_in":
            if self._brief_phase["ChatGPT"] == "complete":
                self._confirm_chat(self._conversation_key("ChatGPT", self._views["ChatGPT"].url()))
                self._set_provider_state("ChatGPT", "ready")
                self._site_probe_timers["ChatGPT"].stop()
            elif (self._brief_phase["ChatGPT"] == "idle" and
                  self._conversation_key("ChatGPT", self._views["ChatGPT"].url())):
                self._probe_existing_brief("ChatGPT")
            elif self._brief_phase["ChatGPT"] == "submitted" and self._provider_state["ChatGPT"] == "unverified":
                self._brief_attempts["ChatGPT"] = 0
                self._site_probe_timers["ChatGPT"].stop()
                self._brief_timers["ChatGPT"].start()
                self._set_provider_state("ChatGPT", "preparing", "Checking ChatGPT's setup response...")
                self._check_brief_submitted("ChatGPT")
            elif "/c/local-" in self._views["ChatGPT"].url().path():
                return
            elif not self._sage_selection_started and self._brief_phase["ChatGPT"] == "idle":
                self._set_provider_state("ChatGPT", "preparing", "Preparing Sage of Iconer and the artwork brief...")
                self._begin_sage_selection()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._show_selected_content()
        self._resume_provider(self._selected_source())

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._pause_provider(self._selected_source())
        super().hideEvent(event)

    def _begin_sage_selection(self) -> None:
        if not self._provider_active("ChatGPT") or self._brief_phase["ChatGPT"] != "idle":
            return
        if self._views["ChatGPT"].url().path() != "/":
            self._preparation_failed("ChatGPT", "Existing ChatGPT conversation left unchanged. Start a new chat to apply Sage and the artwork brief.")
            return
        self._sage_selection_started = True
        script = self._composer_script("ChatGPT", """
            // A restored search is not a selected mention. Reopen its choices.
            if (!sage) removeSetupText('@Sage of Iconer');
            if (contents()) return 'occupied';
            if (sage) return 'selected';
            if (!editor.isContentEditable) return 'failed';
            editor.focus();
            document.execCommand('insertText', false, '@Sage of Iconer');
            return contents() === '@Sage of Iconer' ? 'searching' : 'failed';
        """)
        self._run_provider_script("ChatGPT", script, self._on_sage_selection_started)

    def _on_sage_selection_started(self, state: object) -> None:
        if self._brief_phase["ChatGPT"] != "idle":
            return
        if state == "selected":
            self._begin_brief_submission("ChatGPT")
        elif state == "searching":
            self._sage_selection_attempts = 0
            self._sage_selection_timer.start()
            if self._selected_source() == "ChatGPT":
                self._status("Selecting Sage of Iconer in a new ChatGPT chat...")
        elif state in {"occupied", "existing_conversation"}:
            self._preserve_chat(draft=state == "occupied")
        elif state == "waiting" and self._sage_selection_attempts < 25:
            self._sage_selection_attempts += 1
            self._after("ChatGPT", 400, self._begin_sage_selection)
        elif state in {"waiting", "failed"}:
            self._send_chatgpt_brief_without_sage()
        else:
            self._preparation_failed("ChatGPT", "Could not prepare the ChatGPT page. Start an empty chat or refresh the page.", retry=True)

    def _poll_sage_selection(self) -> None:
        if not self._provider_active("ChatGPT") or self._brief_phase["ChatGPT"] != "idle":
            self._sage_selection_timer.stop()
            return
        if self._sage_selection_busy:
            return
        self._sage_selection_attempts += 1
        self._sage_selection_busy = True
        script = self._composer_script("ChatGPT", """
            if (sage) return 'selected';
            if (!contents()) return 'waiting';
            if (contents() !== '@Sage of Iconer') return 'changed';
            const choices = Array.from(document.querySelectorAll('button[data-list-navigation-item="true"]'))
                .filter(button => visible(button) &&
                    button.innerText.split('\\n')[0].trim() === 'Sage of Iconer');
            if (choices.length !== 1) return 'waiting';
            choices[0].click();
            return 'clicked';
        """)
        self._run_provider_script("ChatGPT", script, self._on_sage_selection_polled)

    def _on_sage_selection_polled(self, state: object) -> None:
        self._sage_selection_busy = False
        if self._brief_phase["ChatGPT"] != "idle":
            return
        if state == "selected":
            self._sage_selection_timer.stop()
            self._begin_brief_submission("ChatGPT")
        elif state in {"changed", "other_page", "occupied", "existing_conversation"}:
            self._preserve_chat(draft=state in {"changed", "occupied"})
        elif self._sage_selection_attempts >= 45:
            self._send_chatgpt_brief_without_sage()

    def _send_chatgpt_brief_without_sage(self) -> None:
        self._sage_selection_timer.stop()
        script = self._composer_script("ChatGPT", """
            if (!sage) removeSetupText('@Sage of Iconer');
            return contents() ? 'occupied' : 'ready';
        """)
        self._run_provider_script("ChatGPT", script, self._on_chatgpt_brief_without_sage)

    def _on_chatgpt_brief_without_sage(self, state: object) -> None:
        if self._brief_phase["ChatGPT"] != "idle":
            return
        if state in {"ready", "waiting"}:
            self._set_provider_state("ChatGPT", "preparing", "Sending the artwork brief to ChatGPT...")
            self._begin_brief_submission("ChatGPT")
        elif state in {"occupied", "existing_conversation"}:
            self._preserve_chat(draft=state == "occupied")
        else:
            self._preparation_failed("ChatGPT", "Could not prepare ChatGPT's artwork brief. Start an empty chat or refresh the page.", retry=True)

    def _open_in_browser(self) -> None:
        name = self._selected_source()
        url = self._current_view().url()
        if not url.isValid() or url.scheme() not in {"http", "https"}:
            url = QtCore.QUrl(self._sites[name])
        if QtGui.QDesktopServices.openUrl(url):
            self._status(f"Opened {name} in your browser.")
        else:
            self._status(f"Could not open {name} in your browser.")

    def _import_codex_result(self, path: str) -> None:
        try:
            self.downloads.import_file(
                "Codex", Path(path),
                origin=ImageOrigin("Codex", prompt=self._last_codex_prompt, observed_at_utc=utc_now()),
            )
        except (OSError, ValueError) as exc:
            self._status(f"Codex generated an image, but its preview could not be prepared: {exc}")

    def _register_popup(self, source: str, popup: SiteView) -> None:
        popup.addImageRequested.connect(
            lambda url, view=popup: self._stage_site_image(source, url, view)
        )
        popup.page().imageDragEnded.connect(
            lambda url, view=popup: self._on_site_image_drag_ended(source, url, view)
        )
        popup.popupCreated.connect(lambda next_popup: self._register_popup(source, next_popup))

    def _stage_site_image(self, source: str, url: str, view: SiteView | None = None) -> None:
        view = view or self._views.get(source)
        if view is None:
            self._status("Select an image provider before adding an image.")
            return
        origin = self._image_origins_by_url.get(source, {}).get(url)
        if origin is not None:
            self._stage_site_image_with_origin(source, url, view.page(), origin)
            return
        page = view.page()
        page_url = page.url().toString()
        script = ("(() => { const context = window.__iconForgeImageOrigin?.(" + json.dumps(url) +
                  "); return context ? JSON.stringify(context) : ''; })()")
        page.runJavaScript(
            script, int(QWebEngineScript.ScriptWorldId.ApplicationWorld),
            lambda result: self._on_site_image_context(source, url, view, page, page_url, result),
        )

    def _on_site_image_context(
        self, source: str, url: str, view: SiteView, page: QWebEnginePage, page_url: str, result: object
    ) -> None:
        try:
            current_page = view.page()
            current_url = page.url().toString()
        except RuntimeError:
            return
        if current_page is not page or current_url != page_url:
            return
        try:
            context = json.loads(result) if isinstance(result, str) and result else None
        except json.JSONDecodeError:
            context = None
        origin = None
        if isinstance(context, dict):
            origin = ImageOrigin(
                source, str(context.get("prompt") or ""), str(context.get("title") or ""),
                str(context.get("observed_at_utc") or ""),
            )
        self._stage_site_image_with_origin(source, url, page, origin)

    def _stage_site_image_with_origin(
        self, source: str, url: str, page: QWebEnginePage, origin: ImageOrigin | None
    ) -> None:
        try:
            started = self.downloads.stage_url(page, QtCore.QUrl(url), origin=origin)
        except (OSError, RuntimeError, ValueError) as exc:
            self._status(str(exc))
        else:
            self._status(f"Adding image from {source}…" if started else "This image was already added.")

    def _on_site_image_drag_ended(self, source: str, url: str, view: SiteView | None = None) -> None:
        if not self.gallery.download_intake.rect().contains(self.gallery.download_intake.mapFromGlobal(QtGui.QCursor.pos())):
            return
        self._stage_site_image(source, url, view)

    def _on_image_dropped(self, mime: QtCore.QMimeData) -> None:
        urls = mime.urls() if mime.hasUrls() else []
        if urls:
            for url in urls:
                if url.isLocalFile():
                    try:
                        self.downloads.import_file("Dropped", Path(url.toLocalFile()))
                    except (OSError, ValueError) as exc:
                        self._status(f"Could not add dropped image: {exc}")
                else:
                    self._stage_dropped_url(url)
            return
        if mime.hasImage():
            value = mime.imageData()
            image = value.toImage() if isinstance(value, QtGui.QPixmap) else value
            if not isinstance(image, QtGui.QImage):
                self._status("The dropped image could not be decoded.")
                return
            try:
                self.downloads.import_image("Dropped", image)
            except (OSError, ValueError) as exc:
                self._status(f"Could not add dropped image: {exc}")
            return
        if mime.hasText():
            self._stage_dropped_url(QtCore.QUrl(mime.text().strip()))

    def _stage_dropped_url(self, url: QtCore.QUrl) -> None:
        source = self._selected_source()
        view = self._views.get(source)
        if view is not None:
            self._stage_site_image(source, url.toString())
            return
        if not hasattr(self, "_drop_page"):
            self._drop_page = QWebEnginePage(self._profile, self)
            self._drop_page.setProperty("imageProvider", "Dropped")
        page = self._drop_page
        try:
            started = self.downloads.stage_url(page, url)
        except (OSError, RuntimeError, ValueError) as exc:
            self._status(str(exc))
        else:
            self._status("Adding image…" if started else "This image was already added.")

    def _status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setToolTip(message)

    def _codex_busy_changed(self, busy: bool) -> None:
        if busy and self._codex is not None:
            self._last_codex_prompt = self._codex.prompt_edit.toPlainText()
        if not busy and self._closing_after_request and self.downloads.active_count == 0:
            QtCore.QTimer.singleShot(0, self.close)

    def _download_active_changed(self, count: int) -> None:
        if count == 0 and self._closing_after_request and (self._codex is None or not self._codex.service.is_busy):
            QtCore.QTimer.singleShot(0, self.close)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._confirming_close:
            event.ignore()
            return
        self._pause_provider(self._selected_source())
        codex_busy = self._codex is not None and self._codex.service.is_busy
        if (codex_busy or self.downloads.active_count) and not self._allow_close:
            event.ignore()
            if self._closing_after_request:
                return
            self._closing_after_request = True
            self._status("Waiting for active requests to stop before closing…")
            self._close_timeout.start(20_000)
            if codex_busy:
                self._codex.service.cancel()
            self.downloads.cancel_all()
            return
        if self.parentWidget() is not None and not self._allow_close and not self._shutting_down:
            self._closing_after_request = False
            self._close_timeout.stop()
            self._show_selected_content()
            event.ignore()
            self.hide()
            return
        self._close_timeout.stop()
        if not self._shutting_down and self.gallery.unsaved_items():
            self._confirming_close = True
            self._closing_after_request = True
            try:
                confirmed = self.gallery.review_unsaved(closing=True)
            finally:
                self._confirming_close = False
            if not confirmed:
                self._allow_close = False
                self._closing_after_request = False
                self._resume_provider(self._selected_source())
                event.ignore()
                return
        if self._allow_close:
            self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self._shutdown()
        super().closeEvent(event)

    def _shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._close_timeout.stop()
        self._sage_selection_timer.stop()
        for timer in self._site_probe_timers.values():
            timer.stop()
        for timer in self._brief_timers.values():
            timer.stop()
        for timer in self._image_scan_timers.values():
            timer.stop()
        for popup in list(self._popups):
            popup.close()
        if self._codex is not None:
            self._codex.service.shutdown()
        self.downloads.cleanup()

    def _close_after_timeout(self) -> None:
        if (self._codex is not None and self._codex.service.is_busy) or self.downloads.active_count:
            self._allow_close = True
            self._status("Cancellation was not confirmed; closing the connection.")
            self.close()


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setWindowIcon(get_app_icon())
    appearance = theme_manager().appearance
    app.styleHints().setColorScheme(
        QtCore.Qt.ColorScheme.Light if appearance == "Light" else QtCore.Qt.ColorScheme.Dark
    )
    sign_in_only = "--sign-in" in sys.argv
    initial_provider = "ChatGPT"
    if "--provider" in sys.argv:
        index = sys.argv.index("--provider") + 1
        if index < len(sys.argv) and sys.argv[index] in PROVIDERS:
            initial_provider = sys.argv[index]
    window = ImageSiteHub(sign_in_only=sign_in_only)
    available = app.primaryScreen().availableGeometry()
    window.resize(min(window.width(), available.width() - 32), min(window.height(), available.height() - 32))
    window.move(available.center() - window.rect().center())
    panel = None

    def show_sign_in(provider: str = "ChatGPT") -> None:
        nonlocal panel
        from GenSignInPanel import SignInPanel

        if panel is None:
            panel = SignInPanel(
                dict(SITES),
                lambda name, parent, popups: SiteView(window._profile, name, popups, parent),
                window,
            )
            panel.authenticated.connect(
                lambda name: window._views[name].reload()
                if name in window._views and window.provider_state(name) == "sign_in" else None
            )
            panel.closed.connect(lambda: app.quit() if not window.isVisible() else None)
            panel.move(available.center() - panel.rect().center())
            window._sign_in_panel = panel
        panel.focus_provider(provider if provider in SIGN_IN_PROVIDERS else "ChatGPT")
        panel.show()
        panel.raise_()
        panel.activateWindow()

    def show_generator() -> None:
        window._sky.sync_world()
        window.update()
        offer_sign_in = should_offer_sign_in(window._settings)
        first_area_open = not window._settings.value(GENERATOR_OPENED_KEY, False, type=bool)
        if panel is not None:
            panel.hide()
        if not window._views and window._codex is None:
            window._select_source(window._source_name, remember=False)
        if not window.isVisible():
            overlay = StartupOverlay(window, appearance)
            window.startup_overlay = overlay
            if offer_sign_in:
                overlay.finished.connect(
                    lambda: show_sign_in()
                    if window.isVisible() and (first_area_open or should_offer_sign_in(window._settings)) else None
                )
            overlay.show()
            window.show()
            overlay.sync_geometry()
            overlay.start()
        elif window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()
        window._settings.setValue(GENERATOR_OPENED_KEY, True)
        window._settings.sync()

    server = QLocalServer(app)
    if not server.listen(CONTROL_SERVER_NAME):
        GenLog.write_line("image_site_hub", "Generator control channel unavailable", level="warning")

    def accept_commands() -> None:
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            socket.disconnected.connect(socket.deleteLater)

            def receive(target=socket) -> None:
                if not target.canReadLine():
                    return
                parts = bytes(target.readLine()).decode("utf-8", errors="ignore").strip().split("\t", 1)
                action = parts[0]
                provider = parts[1] if len(parts) > 1 else "ChatGPT"
                if action == "generator":
                    QtCore.QTimer.singleShot(0, show_generator)
                elif action == "sign_in" and provider in PROVIDERS:
                    QtCore.QTimer.singleShot(0, lambda source=provider: show_sign_in(source))
                else:
                    target.write(b"error\n")
                    target.flush()
                    target.disconnectFromServer()
                    return
                target.write(b"ok\n")
                target.flush()
                target.disconnectFromServer()

            socket.readyRead.connect(receive)
            if socket.bytesAvailable():
                receive()

    server.newConnection.connect(accept_commands)
    if sign_in_only:
        show_sign_in(initial_provider)
    else:
        show_generator()

    def cleanup() -> None:
        active_overlay = getattr(window, "startup_overlay", None)
        if active_overlay is not None:
            active_overlay.stop()
        if panel is not None:
            panel.close()

    app.aboutToQuit.connect(cleanup)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
