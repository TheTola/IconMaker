"""Cut sapphire perimeter for the frameless Icon Forge windows."""

from __future__ import annotations

import math

from PySide6 import QtCore, QtGui


BEVEL = 9
_CUT = 16
_CORNER = 20


def sapphire_outline(rect: QtCore.QRect) -> QtGui.QPainterPath:
    """Use the same corner cuts for painting and the native window mask."""
    w, h = rect.width(), rect.height()
    path = QtGui.QPainterPath()
    path.addPolygon(QtGui.QPolygonF([
        QtCore.QPointF(x, y) for x, y in (
            (_CUT, 0), (w - _CUT, 0), (w, _CUT), (w, h - _CUT),
            (w - _CUT, h), (_CUT, h), (0, h - _CUT), (0, _CUT),
        )
    ]))
    path.closeSubpath()
    return path


def _facet(painter: QtGui.QPainter, a, b, c, start: str, end: str) -> None:
    face = QtGui.QPainterPath()
    face.moveTo(*a)
    face.lineTo(*b)
    face.lineTo(*c)
    face.closeSubpath()
    gradient = QtGui.QLinearGradient(*a, *b)
    gradient.setColorAt(0, QtGui.QColor(start))
    gradient.setColorAt(1, QtGui.QColor(end))
    painter.fillPath(face, gradient)


def _corner(painter: QtGui.QPainter) -> None:
    # The diagonal girdle reflects a bright strip of sky between two darker cuts.
    _facet(painter, (0, 0), (8, 8), (0, _CUT), "#070d4c", "#334ad8")
    _facet(painter, (0, 0), (8, 8), (_CUT, 0), "#1821a1", "#627efa")
    center = (10, 10)
    _facet(painter, (0, _CUT), (_CUT, 0), center, "#96eaff", "#3d52d2")
    _facet(painter, (0, _CUT), (0, _CORNER), center, "#ecfcff", "#6493ff")
    _facet(painter, (_CUT, 0), (_CORNER, 0), center, "#c2cfff", "#5265fd")
    _facet(painter, (0, _CORNER), (BEVEL, _CORNER), center, "#222693", "#112482")
    _facet(painter, (_CORNER, 0), (_CORNER, BEVEL), center, "#5369dc", "#1e28a6")
    _facet(painter, (BEVEL, _CORNER), (_CORNER, BEVEL), center, "#4652ee", "#7ecaff")
    painter.setPen(QtGui.QPen(QtGui.QColor("#c4faff"), 0.9))
    painter.drawLine(QtCore.QLineF(0, _CUT + 0.6, _CUT + 0.6, 0))
    painter.setPen(QtGui.QPen(QtGui.QColor("#8196ff"), 0.8))
    painter.drawLine(QtCore.QLineF(BEVEL, _CORNER, _CORNER, BEVEL))


def _edge(length: int, side: int, ratio: float) -> QtGui.QPixmap:
    """One clockwise edge and its leading corner, in local top-edge coordinates."""
    pixmap = QtGui.QPixmap(math.ceil(length * ratio), math.ceil(_CORNER * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pixmap)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.fillRect(_CORNER, 0, length - 2 * _CORNER, BEVEL, QtGui.QColor("#111962"))
    _corner(p)

    # Stagger the ridge between the crown and the darker inward-facing facets.
    widths = (36, 74, 29, 58, 41, 106, 37, 26, 64)
    lights = ("#527aff", "#aceaff", "#7364f6", "#629cff", "#939aff", "#2939c8")
    x = _CORNER
    ridge = (x, 4)
    index = 2 * side
    stop = length - _CORNER
    while x < stop:
        end = x + widths[index % len(widths)]
        if end + 20 > stop:
            end = stop
        offset = (end - x) * (0.22, 0.50, 0.34, 0.19)[index % 4]
        tip = (end, 4) if end == stop else (end - offset, (6.5, 3, 5, 2.5, 6)[index % 5])
        light = lights[index % len(lights)]
        _facet(p, (x, 0), (end, 0), tip, "#111b91", light)
        _facet(p, ridge, tip, (x, 0), light, "#2945df")
        _facet(p, ridge, tip, (x, BEVEL), "#081050", "#4959fa")
        _facet(p, (x, BEVEL), (end, BEVEL), tip, "#151467", "#5161db" if index % 3 else "#80bfff")
        p.setPen(QtGui.QPen(QtGui.QColor(186, 218, 255, 115), 0.65))
        p.drawLine(QtCore.QLineF(*ridge, *tip))
        x, ridge = end, tip
        index += 1

    # Thin polished lips and narrow, irregular pools of reflected moonlight.
    sheen = QtGui.QLinearGradient(_CORNER, 0, stop, 0)
    for at, color in ((0, "#769bff"), (0.12, "#e0ffff"), (0.29, "#4853d4"),
                      (0.55, "#9fafff"), (0.72, "#4658d5"), (0.95, "#bcdfff"), (1, "#7785ff")):
        sheen.setColorAt(at, QtGui.QColor(color))
    p.fillRect(QtCore.QRectF(_CORNER, 0, stop - _CORNER, 1.1), sheen)
    p.fillRect(QtCore.QRectF(_CORNER, BEVEL - 1, stop - _CORNER, 0.75), sheen)
    p.setCompositionMode(QtGui.QPainter.CompositionMode_Plus)
    for fraction in ((0.08, 0.34, 0.81), (0.22, 0.87), (0.14, 0.62), (0.19, 0.72))[side]:
        p.save()
        p.translate(fraction * length, 3.4)
        p.scale(8, 1)
        shine = QtGui.QRadialGradient(0, 0, 6)
        shine.setColorAt(0, QtGui.QColor(184, 236, 255, 240))
        shine.setColorAt(0.14, QtGui.QColor(109, 204, 255, 160))
        shine.setColorAt(1, QtGui.QColor(26, 85, 255, 0))
        p.fillRect(QtCore.QRectF(-6, -3.4, 12, BEVEL), shine)
        p.restore()
    p.end()
    return pixmap


class SapphireFrame:
    """Cache only the four narrow strips, independent of the sky animation."""

    def __init__(self) -> None:
        self._edges = {}

    def draw(self, painter: QtGui.QPainter, bounds: QtCore.QRect) -> None:
        w, h = bounds.width(), bounds.height()
        if min(w, h) <= 2 * _CORNER:
            return
        ratio = painter.device().devicePixelRatioF()
        painter.save()
        for side, length in enumerate((w, h, w, h)):
            key = (length, ratio)
            if side not in self._edges or self._edges[side][0] != key:
                self._edges[side] = (key, _edge(length, side, ratio))
            painter.drawPixmap(0, 0, self._edges[side][1])
            painter.translate(length, 0)
            painter.rotate(90)
        painter.restore()
