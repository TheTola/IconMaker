"""Planetary artwork and moon lighting in the original sky's pixel coordinates."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, time
from functools import lru_cache

from PySide6 import QtCore, QtGui


SKY_KEY = "appearance/nightSky"


@dataclass(frozen=True)
class SkyLight:
    """Weights in 8-bit steps, matching the precision of the painted backdrop."""

    midday: int = 0
    evening: int = 0
    horizon: int = 0

    @property
    def night(self) -> float:
        return (255 - self.midday - self.evening) / 255


def sky_light(now: time | None = None) -> SkyLight:
    """Follow local wall time even after sleep, a clock adjustment or a timezone change."""
    now = now or datetime.now().time()
    hour = now.hour + now.minute / 60 + now.second / 3600

    def fade(start: int, end: int) -> int:
        t = max(0.0, min(1.0, (hour - start) / (end - start)))
        return round(255 * t * t * (3 - 2 * t))

    # Pan only in full daylight or full sunset, so both sides of every
    # dissolve stay aligned and the moon group always clears the controls.
    if hour < 16:
        return SkyLight(midday=fade(6, 9), horizon=fade(9, 10))
    if hour < 18:
        evening = fade(16, 18)
        return SkyLight(midday=255 - evening, evening=evening, horizon=255)
    return SkyLight(evening=255 - fade(19, 21), horizon=255 - fade(18, 19))


@dataclass(frozen=True)
class Moon:
    x: int
    y: int
    radius: int
    color: str
    lit: float  # Visible fraction of the sunlit hemisphere
    angle: int  # Direction toward the sun, clockwise from screen right


@dataclass(frozen=True)
class World:
    name: str
    moons: tuple[Moon, ...]
    stars: tuple[tuple[int, int], ...]

    @property
    def filename(self) -> str:
        return "anime-night.png" if self.name == "Aetheris" else f"sky-{self.name.lower()}.png"

    @property
    def landscape(self) -> str:
        # Share the six daylight pairs by terrain, keeping each world's own night sky.
        if self.name in ("Elysia", "Caeloria", "Astralis"):
            return "aetheris"
        if self.name == "Vespera":
            return "solenne"
        return self.name.lower()


WORLDS = (
    World("Aetheris", (Moon(1255, 431, 46, "#ffe6bf", .19, 41),), (
        (160, 135), (395, 272), (917, 113), (1412, 248), (1162, 355),
        (251, 268), (1067, 660), (852, 704), (642, 316), (1363, 356),
        (874, 394), (1402, 134), (940, 411), (607, 504), (902, 242),
        (245, 50), (1332, 56), (690, 149), (552, 645),
    )),
    World("Elysia", (Moon(1152, 415, 94, "#c19cff", .69, -1),), (
        (916, 113), (161, 130), (1481, 285), (1240, 60), (640, 106),
        (398, 274), (594, 435), (1441, 71), (837, 302), (1026, 569),
        (1385, 413), (785, 659), (363, 84), (1085, 217),
    )),
    World("Nivara", (Moon(1292, 402, 107, "#94dfff", .70, -3),), (
        (509, 427), (901, 241), (995, 548), (1331, 56), (1123, 344),
        (727, 580), (361, 77), (1481, 285), (724, 370), (787, 70),
        (246, 365), (121, 55), (1017, 61), (552, 642),
    )),
    World("Solenne", (Moon(1223, 420, 75, "#ffc780", .36, 5),), (
        (591, 356), (901, 239), (1400, 133), (688, 147), (702, 564),
        (62, 403), (909, 471), (1157, 247), (263, 504), (295, 131),
        (1181, 572), (875, 651), (1018, 326), (124, 187),
    )),
    World("Viridia", (Moon(1149, 433, 70, "#65ffdb", .24, 43),), (
        (1401, 135), (689, 148), (1363, 355), (702, 666), (910, 472),
        (1156, 248), (917, 111), (275, 632), (78, 440), (693, 397),
        (394, 271), (1237, 635), (1500, 423), (1212, 59),
    )),
    World("Rosara", (Moon(1189, 368, 80, "#ff94ba", .29, 33),), (
        (1413, 248), (922, 117), (431, 87), (99, 180), (642, 316),
        (359, 474), (1182, 573), (640, 108), (395, 278), (972, 608),
        (717, 548), (1037, 358), (1231, 152), (246, 55),
    )),
    World("Caeloria", (
        Moon(1122, 455, 95, "#dde8ff", .64, 5),
        Moon(1374, 309, 46, "#698cff", .27, 19),
    ), (
        (243, 50), (606, 503), (1078, 188), (393, 272), (1385, 413),
        (787, 70), (909, 684), (431, 87), (359, 474), (99, 179),
        (1507, 164), (771, 346), (454, 678), (1263, 122),
    )),
    World("Vespera", (
        Moon(1095, 357, 105, "#ffb358", .55, 2),
        Moon(1374, 502, 50, "#c094ff", .48, 6),
    ), (
        (158, 133), (787, 70), (701, 465), (393, 270), (1389, 99),
        (925, 294), (970, 606), (524, 55), (1108, 99), (69, 345),
        (677, 244), (526, 626), (1543, 404), (764, 658),
    )),
    World("Thalassa", (
        Moon(1243, 396, 92, "#ffebd2", .72, 2),
        Moon(939, 533, 47, "#e6edff", .26, 29),
    ), (
        (760, 278), (1481, 286), (509, 427), (1066, 659), (431, 87),
        (1261, 166), (99, 179), (395, 271), (787, 70), (99, 546),
        (663, 653), (1017, 61), (963, 413), (1387, 532),
    )),
    World("Astralis", (
        Moon(1094, 373, 89, "#ecf1ff", .68, 1),
        Moon(833, 495, 38, "#91d8ff", .29, 30),
        Moon(1301, 527, 52, "#d1a3ff", .48, 3),
    ), (
        (99, 179), (361, 77), (1476, 196), (1066, 659), (788, 70),
        (1386, 412), (1008, 160), (354, 342), (1268, 105), (494, 543),
        (771, 346), (797, 666), (621, 191), (182, 469),
    )),
)


def choose_launch_sky(settings: QtCore.QSettings) -> None:
    """Only the main launcher rolls a sky. The splash and generator read the same choice."""
    last = settings.value(SKY_KEY)
    if sky_light().night == 1:
        world = random.choice([world for world in WORLDS if world.name != last])
    else:
        # Give all six landscapes equal odds, even though four planets share clouds.
        previous = next((world.landscape for world in WORLDS if world.name == last), None)
        groups = {}
        for world in WORLDS:
            if world.landscape != previous:
                groups.setdefault(world.landscape, []).append(world)
        world = random.choice(random.choice(list(groups.values())))
    settings.setValue(SKY_KEY, world.name)
    settings.sync()


def current_world(settings: QtCore.QSettings) -> World:
    name = settings.value(SKY_KEY)
    return next((world for world in WORLDS if world.name == name), WORLDS[0])


@lru_cache(maxsize=15)
def sphere_lighting(moon: Moon) -> QtGui.QImage:
    """Render a directional light pass for the painted face of a stationary sphere."""
    # The projected surface normal is (x, y, z). Recover depth and the light
    # direction from the phase so a crescent keeps its narrow band of sunlight.
    lz = 2 * moon.lit - 1
    planar = math.sqrt(1 - lz * lz)
    angle = math.radians(moon.angle)
    lx, ly = planar * math.cos(angle), planar * math.sin(angle)
    color = QtGui.QColor(moon.color)
    light = bytes((color.red(), color.green(), color.blue()))
    shadow = bytes((5, 10, 43))
    size = 128
    pixels = bytearray(size * size * 4)
    for row in range(size):
        y = (2 * row + 1) / size - 1
        for col in range(size):
            x = (2 * col + 1) / size - 1
            depth = 1 - x * x - y * y
            if depth <= 0:
                continue
            z = math.sqrt(depth)
            sunlight = max(0.0, x * lx + y * ly + z * lz)
            # Cool reflected light on the night side, with a thin luminous limb.
            rim = (1 - z) ** 3
            strength = 96 * sunlight - 52 + rim * (52 + 78 * sunlight)
            offset = (row * size + col) * 4
            pixels[offset:offset + 3] = light if strength > 0 else shadow
            pixels[offset + 3] = round(abs(strength) * min(1.0, depth * size / 4))
    return QtGui.QImage(pixels, size, size, QtGui.QImage.Format_RGBA8888).copy()
