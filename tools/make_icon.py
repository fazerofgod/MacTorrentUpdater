#!/usr/bin/env python3
"""Génère un dossier AppIcon.iconset (prêt pour `iconutil -c icns`).

Usage (avec le venv du projet) :
    QT_QPA_PLATFORM=offscreen .venv/bin/python tools/make_icon.py build/icon

Si `assets/AppIcon.png` (idéalement 1024x1024) existe, il est utilisé à la place
du dessin généré : il suffit de le déposer pour personnaliser l'icône.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QBrush,
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CUSTOM_ICON = PROJECT_ROOT / "assets" / "AppIcon.png"
MASTER_SIZE = 1024

# (nom de fichier, taille en pixels) : jeu standard attendu par iconutil.
ICONSET_FILES = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def draw_master(size: int = MASTER_SIZE) -> QImage:
    """Dessine l'icône : carré arrondi dégradé bleu + flèche de mise à jour."""
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHints(
        QPainter.Antialiasing | QPainter.SmoothPixmapTransform
    )
    s = float(size)

    # Fond : carré arrondi (marge ~10 % comme les icônes macOS).
    margin = s * 0.098
    body = QRectF(margin, margin, s - 2 * margin, s - 2 * margin)
    radius = body.width() * 0.225
    grad = QLinearGradient(body.topLeft(), body.bottomRight())
    grad.setColorAt(0.0, QColor("#4FA8FF"))
    grad.setColorAt(1.0, QColor("#1750D8"))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(body, radius, radius)

    # Reflet léger en haut.
    gloss = QLinearGradient(body.topLeft(), QPointF(body.left(), body.center().y()))
    gloss.setColorAt(0.0, QColor(255, 255, 255, 70))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(QBrush(gloss))
    p.drawRoundedRect(body, radius, radius)

    # Symbole : arc de rafraîchissement + flèche vers le haut (mise à jour).
    cx, cy = body.center().x(), body.center().y()
    r = body.width() * 0.27
    pen = QPen(QColor("white"), s * 0.062, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    arc_rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
    # Arc de 300 degrés (unités de 1/16 de degré), ouverture en haut à droite.
    p.drawArc(arc_rect, 40 * 16, 290 * 16)

    # Pointe de flèche à l'extrémité de l'arc (angle 40 deg, côté haut-droit).
    import math

    ang = math.radians(40)
    tip = QPointF(cx + r * math.cos(ang), cy - r * math.sin(ang))
    head = s * 0.11
    path = QPainterPath()
    path.moveTo(tip.x() + head * 0.15, tip.y() - head * 1.05)
    path.lineTo(tip.x() + head * 1.05, tip.y() + head * 0.55)
    path.lineTo(tip.x() - head * 0.85, tip.y() + head * 0.45)
    path.closeSubpath()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("white"))
    p.drawPath(path)

    # Petit disque central (point d'ancrage visuel).
    p.drawEllipse(QPointF(cx, cy), s * 0.05, s * 0.05)
    p.end()
    return img


def load_master() -> QImage:
    if CUSTOM_ICON.is_file():
        img = QImage(str(CUSTOM_ICON))
        if img.isNull():
            raise SystemExit(f"Image illisible : {CUSTOM_ICON}")
        img = img.convertToFormat(QImage.Format_ARGB32)
        if img.width() != MASTER_SIZE or img.height() != MASTER_SIZE:
            img = img.scaled(
                MASTER_SIZE,
                MASTER_SIZE,
                Qt.IgnoreAspectRatio,
                Qt.SmoothTransformation,
            )
        print(f"Icône source : {CUSTOM_ICON}")
        return img
    print("Icône source : dessin généré (QPainter)")
    return draw_master()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage : make_icon.py <dossier_sortie>", file=sys.stderr)
        return 2
    out_root = Path(argv[1]).resolve()
    iconset = out_root / "AppIcon.iconset"
    iconset.mkdir(parents=True, exist_ok=True)

    _app = QGuiApplication.instance() or QGuiApplication(["make_icon"])
    master = load_master()

    for name, px in ICONSET_FILES:
        img = master if px == MASTER_SIZE else master.scaled(
            px, px, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        )
        if not img.save(str(iconset / name), "PNG"):
            print(f"Échec d'écriture : {iconset / name}", file=sys.stderr)
            return 1
    print(f"Iconset généré : {iconset}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
