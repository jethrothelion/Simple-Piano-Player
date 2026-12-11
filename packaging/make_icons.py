"""Make the app's icons from the logo. Run after changing the logo.

    python packaging/make_icons.py

Reads `Assets/Images/logo.png` and writes:

    Assets/Images/icon.png     1024 px square; what the running app shows
    packaging/icon.ico         for the Windows executable
    packaging/icon.icns        for the macOS app bundle

An icon has to be square, and has to read on any background. The logo is
neither: it is wider than it is tall, and its white keys are see-through,
which on a dark taskbar leaves black keys on black. So the drawing is
trimmed to its edges, everything enclosed by its outline is filled white,
and the result is centred on a transparent square.

Uses only Qt and numpy, which the app needs anyway.
"""

import sys
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "Assets" / "Images" / "logo.png"
ICON_PNG = ROOT / "Assets" / "Images" / "icon.png"
ICON_ICO = ROOT / "packaging" / "icon.ico"
ICON_ICNS = ROOT / "packaging" / "icon.icns"

MASTER_SIZE = 1024
#: The largest size the ICO format holds, and the one Windows scales from.
ICO_SIZE = 256
#: How much of the square the drawing may fill; the rest is breathing room.
FILL = 0.88
#: Alpha at or above this is part of the drawing's outline.
SOLID = 128

BYTES_PER_PIXEL = 4
# Qt's ARGB32 is stored B, G, R, A on every machine this runs on.
ALPHA = 3


def pixels(image: QImage) -> np.ndarray:
    """Return an image's pixels as a (height, width, 4) array sharing its memory."""
    shape = (image.height(), image.bytesPerLine() // BYTES_PER_PIXEL, BYTES_PER_PIXEL)
    return np.frombuffer(image.bits(), dtype=np.uint8).reshape(shape)[
        :, : image.width()
    ]


def outside_of(solid: np.ndarray) -> np.ndarray:
    """Return which pixels can be reached from the edge without crossing ink.

    A flood from the border, grown a step at a time until it stops growing.
    Whatever is neither ink nor reached is enclosed by the drawing.
    """
    open_ = ~solid
    reached = np.zeros_like(solid)
    reached[0, :], reached[-1, :] = open_[0, :], open_[-1, :]
    reached[:, 0], reached[:, -1] = open_[:, 0], open_[:, -1]
    while True:
        grown = reached.copy()
        grown[1:, :] |= reached[:-1, :]
        grown[:-1, :] |= reached[1:, :]
        grown[:, 1:] |= reached[:, :-1]
        grown[:, :-1] |= reached[:, 1:]
        grown &= open_
        if np.array_equal(grown, reached):
            return reached
        reached = grown


def fill_enclosed_white(image: QImage) -> QImage:
    """Return the drawing with everything its outline encloses made white."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    data = pixels(image)
    alpha = data[:, :, ALPHA].astype(np.float32) / 255.0
    inside = ~outside_of(data[:, :, ALPHA] >= SOLID)
    # Inside, the ink is laid over white and made opaque; the soft edge of
    # each line then fades to white rather than to nothing.
    for channel in range(ALPHA):
        over_white = data[:, :, channel] * alpha + 255.0 * (1.0 - alpha)
        data[:, :, channel] = np.where(inside, over_white, data[:, :, channel])
    data[:, :, ALPHA] = np.where(inside, 255, data[:, :, ALPHA])
    return image


def trimmed(image: QImage) -> QImage:
    """Return the image cropped to the part that is not fully transparent."""
    rows, columns = np.nonzero(pixels(image)[:, :, ALPHA])
    return image.copy(
        QRect(
            int(columns.min()),
            int(rows.min()),
            int(columns.max() - columns.min() + 1),
            int(rows.max() - rows.min() + 1),
        )
    )


def squared(image: QImage, size: int) -> QImage:
    """Return the image centred on a transparent square, scaled to fit."""
    room = round(size * FILL)
    scaled = image.scaled(
        room,
        room,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    canvas = QImage(size, size, QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.drawImage(
        (size - scaled.width()) // 2, (size - scaled.height()) // 2, scaled
    )
    painter.end()
    return canvas


def main() -> int:
    """Write every icon, and say what was written."""
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    logo = QImage(str(LOGO))
    if logo.isNull():
        print(f"cannot read {LOGO}", file=sys.stderr)
        return 1

    master = squared(trimmed(fill_enclosed_white(logo)), MASTER_SIZE)
    small = master.scaled(
        ICO_SIZE,
        ICO_SIZE,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    failed = False
    for path, image in ((ICON_PNG, master), (ICON_ICO, small), (ICON_ICNS, master)):
        if image.save(str(path)):
            print(f"wrote {path.relative_to(ROOT)}")
        else:
            print(f"could not write {path.relative_to(ROOT)}", file=sys.stderr)
            failed = True
    del app
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
