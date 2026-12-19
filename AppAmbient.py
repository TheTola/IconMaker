"""Layered planetary skies shared by Icon Forge's Qt windows."""

from __future__ import annotations

import math
import random
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from AppTheme import ThemeManager, theme_manager
from PlanetSkies import WORLDS, World, current_world, sky_light, sphere_lighting
from SapphireFrame import BEVEL, SapphireFrame, sapphire_outline


_ASSETS = Path(__file__).resolve().parent / "assets"
_HALO_RADIUS = 2.35


def _glint() -> QtGui.QPixmap:
    """Soft blue bloom with a sharp four-point highlight."""
    sprite = QtGui.QPixmap(48, 48)
    sprite.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(sprite)
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    painter.translate(24, 24)
    glow = QtGui.QRadialGradient(0, 0, 24)
    for radius, alpha in ((0, 230), (0.14, 130), (0.42, 45), (1, 0)):
        glow.setColorAt(radius, QtGui.QColor(103, 158, 255, alpha))
    painter.fillRect(-24, -24, 48, 48, glow)
    path = QtGui.QPainterPath()
    path.moveTo(0, -19)
    for x, y in ((13, 0), (0, 19), (-13, 0), (0, -19)):
        path.quadTo(0, 0, x, y)
    painter.fillPath(path, QtGui.QColor(226, 244, 255))
    painter.end()
    return sprite


class NightSky:
    """Paint a single world with independent moonlight, stars and drifting clouds."""

    def __init__(self, *, workspace: bool = False) -> None:
        self._workspace = workspace
        self.workspace_top = 222
        self.sage_radius = 90
        self._set_world(current_world(theme_manager().settings))
        moonlit = QtGui.QPixmap(str(_ASSETS / "moonlit-clouds.png"))
        silver = QtGui.QPixmap(str(_ASSETS / "silver-clouds.png"))
        # Each sheet has two isolated clouds. The more distant layers drift slowly.
        # Sprite, relative width, height in sky, starting x, widths per second, opacity.
        self._clouds = (
            (silver.copy(0, 0, silver.width(), 270), 0.42, 0.192, 0.455, 0.0035, 0.67),
            (moonlit.copy(0, 0, moonlit.width(), 260), 0.49, 0.535, 0.66, 0.0045, 0.64),
            (silver.copy(0, 320, silver.width(), 404), 0.34, 0.442, 0.308, 0.0068, 0.79),
            (moonlit.copy(0, 302, moonlit.width(), 422), 0.66, 0.805, -0.16, 0.009, 0.86),
        )
        self._spark = _glint()
        self.seconds = 0.0

    def _set_world(self, world: World) -> None:
        self.image = QtGui.QPixmap(str(_ASSETS / world.filename))
        if self.image.isNull() and world != WORLDS[0]:
            world = WORLDS[0]
            self.image = QtGui.QPixmap(str(_ASSETS / world.filename))
        self.world = world
        self._moon_bounds = QtCore.QRectF()
        for moon in world.moons:
            r = moon.radius
            self._moon_bounds |= QtCore.QRectF(moon.x - r, moon.y - r, 2 * r, 2 * r)
        self._backdrop = QtGui.QPixmap()
        self._cache_key = None
        self._light = None
        self._day_images = {}
        self.sync_light()

    def sync_light(self) -> bool:
        light = sky_light()
        if light == self._light:
            return False
        self._light = light
        # Keep only the source images needed for this fade. A missing layer
        # leaves its share of the original night artwork visible.
        layers = {}
        self._night = light.night
        for period, weight in (("midday", light.midday), ("evening", light.evening)):
            if not weight:
                continue
            if period in self._day_images:
                image, _ = self._day_images[period]
            else:
                image = QtGui.QPixmap(str(_ASSETS / f"sky-{self.world.landscape}-{period}.png"))
            if image.isNull():
                self._night += weight / 255
            else:
                layers[period] = image, weight / 255
        self._day_images = layers
        self._cache_key = None
        return True

    def sync_world(self) -> None:
        # A generator left open across main-window launches can be reused via IPC.
        settings = theme_manager().settings
        settings.sync()
        world = current_world(settings)
        if world != self.world:
            self._set_world(world)

    def frame(self, bounds: QtCore.QRect) -> QtCore.QRectF:
        if self.image.isNull() or bounds.isEmpty():
            return QtCore.QRectF(bounds)
        width, height = bounds.width(), bounds.height()
        scale = max(width / self.image.width(), height / self.image.height())
        moons = self._moon_bounds
        top = left = 10
        right = width - 10
        if self._workspace:
            # Leave room below the source input and between Sage and the Archive tab.
            top, right = self.workspace_top, width - 68
            left = width / 2 + self.sage_radius - 10
            fit_right = min(left / moons.left(), right / moons.right())
            desired = max(top / moons.top(), fit_right)
            scale = max(scale, min(desired, (height - 10) / moons.bottom()))

        # Pan only as far as necessary to fit the lunar group in the visible crop.
        size = QtCore.QSizeF(self.image.size()) * scale

        def pan(excess: float, preferred: float, start: float, end: float) -> float:
            # If the available area is too small, keep the outer edge in view.
            return max(0, min(excess, max(end, min(start, preferred * excess))))

        dx = pan(size.width() - width, 0.75, moons.left() * scale - left, moons.right() * scale - right)
        dy = pan(size.height() - height, 0.5, moons.top() * scale - top, moons.bottom() * scale - height + 10)
        if not self._night:
            dy += (size.height() - height - dy) * self._light.horizon / 255
        return QtCore.QRectF(bounds.x() - dx, bounds.y() - dy, size.width(), size.height())

    def _stars(self, frame: QtCore.QRectF):
        scale = frame.width() / max(1, self.image.width())
        for index, (x, y) in enumerate(self.world.stars):
            yield index, frame.topLeft() + QtCore.QPointF(x + 0.5, y + 0.5) * scale

    def _moons(self, frame: QtCore.QRectF):
        scale = frame.width() / max(1, self.image.width())
        for moon in self.world.moons:
            center = frame.topLeft() + QtCore.QPointF(moon.x, moon.y) * scale
            yield moon, center, moon.radius * scale

    def _draw_moonlight(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        painter.save()
        painter.setCompositionMode(QtGui.QPainter.CompositionMode_Screen)
        base = painter.opacity()
        for index, (moon, center, radius) in enumerate(self._moons(frame)):
            # The glow is strongest over the sunlit limb, even on thin crescents.
            angle = math.radians(moon.angle)
            shift = QtCore.QPointF(math.cos(angle), math.sin(angle)) * radius * (1 - moon.lit * 0.56)
            reach = radius * _HALO_RADIUS
            halo = QtGui.QRadialGradient(center, reach, center + shift)
            tint = QtGui.QColor(moon.color)
            for distance, alpha in ((0, 86), (0.18, 58), (0.4, 26), (0.68, 7), (1, 0)):
                tint.setAlpha(alpha)
                halo.setColorAt(distance, tint)
            pulse = math.sin(self.seconds * (0.57 + 0.06 * index) + index * 2.4)
            painter.setOpacity(base * (0.78 + 0.2 * pulse))
            painter.fillRect(QtCore.QRectF(center.x() - reach, center.y() - reach, 2 * reach, 2 * reach), halo)
        painter.restore()

    def _banks(self, bounds: QtCore.QRect):
        # Each strip wraps only once it has fully cleared the opposite edge.
        width, height = bounds.width(), bounds.height()
        for sprite, span, level, phase, speed, opacity in self._clouds:
            if sprite.isNull():
                continue
            w = min(span * width, span * height * 2.1)
            h = w * sprite.height() / sprite.width()
            x = (phase + self.seconds * speed) % 1.0 * width
            for left in (x - width, x):
                if left + w > 0:
                    yield QtCore.QRectF(left, height * level - h / 2, w, h), sprite, opacity

    def meteor(self, bounds: QtCore.QRect) -> QtCore.QLineF | None:
        if not self._night:
            return None
        # Vary both the track and the quiet interval between passes.
        moment = self.seconds % 45
        for start, x, y, distance in ((1.4, 0.97, 0.08, 0.56), (14.9, 0.69, 0.26, 0.46), (32.2, 0.93, 0.34, 0.42)):
            t = (moment - start) / 1.65
            if 0 < t < 1:
                origin = QtCore.QPointF(x * bounds.width(), y * bounds.height())
                travel = QtCore.QPointF(-distance * bounds.width(), 0.43 * bounds.height())
                # Grow a tail as the meteor brightens, then let it dissipate in flight.
                head = origin + travel * t
                tail = travel * (0.32 * math.sin(math.pi * t) ** 1.4)
                return QtCore.QLineF(head - tail, head)
        return None

    def motion_region(self, bounds: QtCore.QRect) -> QtGui.QRegion:
        region = QtGui.QRegion()
        if self._night:
            frame = self.frame(bounds)
            for _, point in self._stars(frame):
                region |= QtCore.QRectF(point.x() - 25, point.y() - 25, 50, 50).toAlignedRect()
            for _, center, radius in self._moons(frame):
                reach = radius * _HALO_RADIUS
                region |= QtCore.QRectF(center.x() - reach, center.y() - reach, 2 * reach, 2 * reach).toAlignedRect()
        for target, _, _ in self._banks(bounds):
            region |= target.toAlignedRect().adjusted(-2, -2, 2, 2)
        line = self.meteor(bounds)
        if line:
            trail = QtCore.QRectF(line.p1(), line.p2()).normalized()
            region |= trail.toAlignedRect().adjusted(-25, -25, 25, 25)
        return region.intersected(bounds)

    def _draw_meteor(self, painter: QtGui.QPainter, line: QtCore.QLineF) -> None:
        tail, head = line.p1(), line.p2()
        fade = min(1.0, line.length() / 95)
        painter.save()
        painter.setOpacity(painter.opacity() * fade)
        trail = QtGui.QLinearGradient(tail, head)
        trail.setColorAt(0, QtGui.QColor(123, 94, 255, 0))
        trail.setColorAt(0.55, QtGui.QColor(103, 171, 255, 155))
        trail.setColorAt(1, QtGui.QColor(225, 248, 255))
        base = painter.opacity()
        for width, alpha in ((10, 0.10), (5, 0.26), (1.6, 1)):
            painter.setOpacity(base * alpha)
            painter.setPen(QtGui.QPen(QtGui.QBrush(trail), width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            painter.drawLine(line)
        painter.drawPixmap(head - QtCore.QPointF(24, 24), self._spark)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor(255, 250, 225))
        painter.drawEllipse(head, 2.6, 2.6)
        painter.restore()

    def draw(self, painter: QtGui.QPainter, bounds: QtCore.QRect, opacity: float) -> None:
        if self.image.isNull() or bounds.isEmpty():
            return
        frame = self.frame(bounds)
        ratio = painter.device().devicePixelRatioF()
        key = (bounds.size(), ratio, frame)
        if key != self._cache_key:
            # Only cache the visible crop. Resampling it every tick is expensive at high DPI.
            self._backdrop = QtGui.QPixmap(bounds.size() * ratio)
            self._backdrop.setDevicePixelRatio(ratio)
            background = QtGui.QPainter(self._backdrop)
            background.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
            if self._night:
                background.drawPixmap(frame, self.image, QtCore.QRectF(self.image.rect()))
                # The painted crater detail stays registered with the shaded sphere.
                for moon, center, radius in self._moons(frame):
                    disk = QtCore.QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)
                    background.drawImage(disk, sphere_lighting(moon))
            # All three paintings share the same crop. Composite at full strength
            # before applying the host's opacity, including on the startup splash.
            coverage = self._night
            for image, weight in self._day_images.values():
                coverage += weight
                background.setOpacity(weight / coverage)
                background.drawPixmap(frame, image, QtCore.QRectF(image.rect()))
            if self._day_images:
                background.setOpacity(1 - self._night)
                shade = QtGui.QLinearGradient(0, 0, 0, bounds.height())
                shade.setColorAt(0, QtGui.QColor(3, 8, 44, 58))
                shade.setColorAt(0.55, QtGui.QColor(4, 9, 46, 45))
                shade.setColorAt(0.9, QtGui.QColor(4, 8, 39, 12))
                shade.setColorAt(1, QtGui.QColor(4, 8, 39, 44))
                background.fillRect(bounds, shade)
            background.end()
            self._cache_key = key

        painter.save()
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        base = painter.opacity() * opacity
        painter.setOpacity(base)
        painter.drawPixmap(bounds.topLeft(), self._backdrop)
        if self._night:
            painter.setOpacity(base * self._night)
            self._draw_night_effects(painter, bounds, frame)
        for target, sprite, alpha in self._banks(bounds):
            painter.setOpacity(base * alpha * (0.55 + 0.45 * self._night))
            painter.drawPixmap(target, sprite, QtCore.QRectF(sprite.rect()))
        painter.restore()

    def _draw_night_effects(self, painter: QtGui.QPainter, bounds: QtCore.QRect, frame: QtCore.QRectF) -> None:
        base = painter.opacity()
        self._draw_moonlight(painter, frame)
        for index, point in self._stars(frame):
            wave = 0.5 + 0.5 * math.sin(self.seconds * (1.1 + 0.22 * (index % 6)) + index * 2.4)
            painter.setOpacity(base * 0.88 * wave ** 2)
            radius = 5 + (8 + index % 5) * wave
            rect = QtCore.QRectF(point.x() - radius, point.y() - radius, radius * 2, radius * 2)
            painter.drawPixmap(rect, self._spark, QtCore.QRectF(self._spark.rect()))
        painter.setOpacity(base)
        line = self.meteor(bounds)
        if line:
            self._draw_meteor(painter, line)


class SkyAnimation(QtCore.QObject):
    """Follow local time while visible and animate only while active."""

    def __init__(self, host: QtWidgets.QWidget, sky: NightSky, theme: ThemeManager) -> None:
        super().__init__(host)
        self._host = host
        self._sky = sky
        self._theme = theme
        self._clock = QtCore.QElapsedTimer()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._advance)
        # Visible windows follow the clock even while their motion is paused.
        self._light_timer = QtCore.QTimer(self)
        self._light_timer.setInterval(10_000)
        self._light_timer.timeout.connect(self._sync_light)
        self._previous = QtGui.QRegion()
        host.installEventFilter(self)
        theme.changed.connect(self._sync)

    def eventFilter(self, watched, event) -> bool:
        # A central widget is parented after construction. Its top-level
        # window receives the activation and minimize notifications.
        if event.type() == QtCore.QEvent.Show and watched is self._host:
            window = self._host.window()
            if window is not self._host:
                window.installEventFilter(self)
            QtCore.QTimer.singleShot(0, self, self._sync)
        elif event.type() == QtCore.QEvent.Hide:
            self._light_timer.stop()
            self._timer.stop()
        elif event.type() == QtCore.QEvent.WindowDeactivate:
            self._timer.stop()
        elif event.type() in (QtCore.QEvent.WindowActivate, QtCore.QEvent.ActivationChange,
                              QtCore.QEvent.WindowStateChange):
            self._sync()
        return False

    def _sync_light(self) -> None:
        if self._sky.sync_light():
            # The clock changes the whole background, beyond the animated regions.
            self._host.update()

    def _sync(self) -> None:
        visible = self._host.isVisible() and not self._host.window().isMinimized()
        if visible and self._theme.appearance == "Dark":
            self._sync_light()
            if not self._light_timer.isActive():
                self._light_timer.start()
        else:
            self._light_timer.stop()
        active = visible and self._host.isActiveWindow()
        if active and not self._timer.isActive():
            self._clock.start()
            self._previous = self._sky.motion_region(self._host.rect())
            self._timer.start(66)
        elif not active:
            self._timer.stop()

    def _advance(self) -> None:
        if not self._host.isActiveWindow() or self._host.window().isMinimized():
            self._timer.stop()
            return
        self._sky.seconds += min(0.12, self._clock.restart() / 1000)
        if self._theme.appearance == "Light":
            self._host.update()
            return
        bounds = self._host.rect()
        region = self._sky.motion_region(bounds)
        self._host.update(self._previous | region)
        self._previous = region
        interval = 33 if self._sky.meteor(bounds) else 66
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)


class AppAmbientRoot(QtWidgets.QWidget):
    _resize_cursors = {
        QtCore.Qt.LeftEdge: QtCore.Qt.SizeHorCursor,
        QtCore.Qt.RightEdge: QtCore.Qt.SizeHorCursor,
        QtCore.Qt.TopEdge: QtCore.Qt.SizeVerCursor,
        QtCore.Qt.BottomEdge: QtCore.Qt.SizeVerCursor,
        QtCore.Qt.TopEdge | QtCore.Qt.LeftEdge: QtCore.Qt.SizeFDiagCursor,
        QtCore.Qt.BottomEdge | QtCore.Qt.RightEdge: QtCore.Qt.SizeFDiagCursor,
        QtCore.Qt.TopEdge | QtCore.Qt.RightEdge: QtCore.Qt.SizeBDiagCursor,
        QtCore.Qt.BottomEdge | QtCore.Qt.LeftEdge: QtCore.Qt.SizeBDiagCursor,
    }

    def __init__(self, theme: ThemeManager, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AppRoot")
        self.setAttribute(QtCore.Qt.WA_Hover)
        self._theme = theme
        self._sky = NightSky(workspace=True)
        self._frame = SapphireFrame()
        self._animation = SkyAnimation(self, self._sky, theme)
        theme.changed.connect(self._appearance_changed)
        rng = random.Random(1701)
        self._motes = tuple(
            (rng.random(), rng.uniform(0.6, 1.05), rng.uniform(0.7, 1.7), rng.uniform(0, math.tau))
            for _ in range(24)
        )

    def _appearance_changed(self, _appearance: str) -> None:
        self.update()

    def set_sky_clearance(self, top: int, radius: int) -> None:
        self._sky.workspace_top = top
        self._sky.sage_radius = radius
        self.update()

    def _resize_edges(self, point: QtCore.QPoint) -> QtCore.Qt.Edge:
        window = self.window()
        edges = QtCore.Qt.Edge(0)
        if not window.windowFlags() & QtCore.Qt.FramelessWindowHint or window.isMaximized() or window.isFullScreen():
            return edges
        x, y = point.x(), point.y()
        dx, dy = min(x, self.width() - 1 - x), min(y, self.height() - 1 - y)
        # The cut corners need a longer grip along each edge, never into the controls.
        if 0 <= min(dx, dy) < BEVEL:
            if dx < 3 * BEVEL:
                edges |= QtCore.Qt.LeftEdge if x < self.width() / 2 else QtCore.Qt.RightEdge
            if dy < 3 * BEVEL:
                edges |= QtCore.Qt.TopEdge if y < self.height() / 2 else QtCore.Qt.BottomEdge
        return edges

    def event(self, event: QtCore.QEvent) -> bool:
        if event.type() in (QtCore.QEvent.HoverMove, QtCore.QEvent.HoverLeave):
            cursor = None
            if event.type() == QtCore.QEvent.HoverMove:
                cursor = self._resize_cursors.get(self._resize_edges(event.position().toPoint()))
            if cursor is not None:
                self.setCursor(cursor)
            elif self.testAttribute(QtCore.Qt.WA_SetCursor):
                self.unsetCursor()
        return super().event(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            edges = self._resize_edges(event.position().toPoint())
            handle = self.window().windowHandle()
            if edges and handle is not None and handle.startSystemResize(edges):
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        width, height = float(self.width()), float(self.height())
        if width < 2 or height < 2:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        if self._theme.appearance == "Light":
            outline = QtGui.QPainterPath()
            outline.addRoundedRect(QtCore.QRectF(0.5, 0.5, width - 1, height - 1), 18, 18)
            painter.setClipPath(outline)
            self._paint_radiance(painter, width, height, self._sky.seconds)
            painter.setClipping(False)
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor(self._theme.colors.border), 1))
            painter.drawPath(outline)
        else:
            if not self.window().isMaximized():
                painter.setClipPath(sapphire_outline(self.rect()))
            painter.fillRect(self.rect(), QtGui.QColor(self._theme.colors.window))
            self._sky.draw(painter, self.rect(), 0.96)
            self._frame.draw(painter, self.rect())

    @staticmethod
    def _paint_glow(
        painter: QtGui.QPainter,
        center: QtCore.QPointF,
        x_radius: float,
        y_radius: float,
        color: QtGui.QColor,
        opacity: int,
    ) -> None:
        painter.save()
        painter.translate(center)
        painter.scale(x_radius, y_radius)
        glow = QtGui.QRadialGradient(QtCore.QPointF(0, 0), 1)
        core = QtGui.QColor(color)
        core.setAlpha(opacity)
        glow.setColorAt(0, core)
        core.setAlpha(opacity // 3)
        glow.setColorAt(0.5, core)
        core.setAlpha(0)
        glow.setColorAt(1, core)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QtCore.QRectF(-1, -1, 2, 2))
        painter.restore()

    def _paint_radiance(self, painter: QtGui.QPainter, width: float, height: float, seconds: float) -> None:
        colors = self._theme.colors
        background = QtGui.QLinearGradient(0, 0, width, height)
        background.setColorAt(0, QtGui.QColor(colors.panel))
        background.setColorAt(0.56, QtGui.QColor(colors.window))
        background.setColorAt(1, QtGui.QColor(colors.raised))
        painter.fillRect(QtCore.QRectF(0, 0, width, height), background)

        center = QtCore.QPointF(
            width * (0.52 + 0.03 * math.sin(seconds * 0.18)),
            height * (0.89 + 0.015 * math.cos(seconds * 0.22)),
        )
        self._paint_glow(
            painter, center, width * 0.68, height * 0.67,
            QtGui.QColor(colors.selection_text), 180,
        )
        self._paint_glow(
            painter,
            QtCore.QPointF(width * (0.18 + 0.025 * math.sin(seconds * 0.14)), height * 0.77),
            width * 0.44, height * 0.45, QtGui.QColor(colors.accent_soft), 105,
        )
        self._paint_glow(
            painter,
            QtCore.QPointF(width * 0.9, height * 0.41),
            width * 0.32, height * 0.49, QtGui.QColor(colors.selection_text), 95,
        )

        reach = 1.4 * max(width, height)
        painter.setPen(QtCore.Qt.NoPen)
        for index in range(13):
            angle = -math.pi + index * math.pi / 12 + seconds * 0.012
            spread = 0.045 + 0.02 * math.sin(index * 2.7)
            far = QtCore.QPointF(center.x() + math.cos(angle) * reach, center.y() + math.sin(angle) * reach)
            ray = QtGui.QPainterPath(center)
            ray.lineTo(center.x() + math.cos(angle - spread) * reach, center.y() + math.sin(angle - spread) * reach)
            ray.lineTo(center.x() + math.cos(angle + spread) * reach, center.y() + math.sin(angle + spread) * reach)
            ray.closeSubpath()
            fade = QtGui.QLinearGradient(center, far)
            tint = QtGui.QColor(colors.selection_text)
            tint.setAlpha(48 if index % 3 else 68)
            fade.setColorAt(0, tint)
            tint.setAlpha(0)
            fade.setColorAt(0.75, tint)
            painter.fillPath(ray, fade)

        for index in range(2):
            radius = width * (0.37 + index * 0.18) + 8 * math.sin(seconds * 0.4 + index)
            ring = QtCore.QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
            arc = QtGui.QPainterPath()
            arc.arcMoveTo(ring, 12)
            arc.arcTo(ring, 12, 156)
            tint = QtGui.QColor(colors.selection_text)
            tint.setAlpha(45 - index * 15)
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setPen(QtGui.QPen(tint, 1.3))
            painter.drawPath(arc)

        for nx, ny, size, phase in self._motes:
            y = ((ny - seconds * 0.009) % 1.12) * height
            x = nx * width + 7 * math.sin(seconds * 0.25 + phase)
            alpha = round(45 + 45 * (0.5 + 0.5 * math.sin(seconds * 0.8 + phase)))
            color = QtGui.QColor(colors.selection_text)
            color.setAlpha(alpha)
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QtCore.QPointF(x, y), size, size)
