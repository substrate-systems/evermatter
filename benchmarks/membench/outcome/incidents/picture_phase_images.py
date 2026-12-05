"""Draw the six invented pictures of the ``picture-phase-recall`` seed: plain coloured shapes, never a real photo.

    python picture_phase_images.py OUT_DIR

Each file's EXIF capture time is the date in its name, so the pictures sit in phase order: bare ground, three
raised beds, and the same beds with a black drip line. The seed's sidecar pages record the SHA-256 of the
committed bytes; a different Pillow version may draw different bytes, so a redraw means re-laying the sidecars.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

#: (file name, EXIF capture time, ground colour, what stands on it)
PICTURES = (
    ("IMG_20250308_101422.jpg", "2025:03:08 10:14:22", (150, 120, 80), "bare"),
    ("IMG_20250315_103105.jpg", "2025:03:15 10:31:05", (150, 120, 80), "bare"),
    ("IMG_20250412_110247.jpg", "2025:04:12 11:02:47", (120, 170, 90), "beds"),
    ("IMG_20250426_094810.jpg", "2025:04:26 09:48:10", (120, 170, 90), "beds"),
    ("IMG_20250614_172033.jpg", "2025:06:14 17:20:33", (90, 160, 70), "drip"),
    ("IMG_20250628_174109.jpg", "2025:06:28 17:41:09", (90, 160, 70), "drip"),
)
EXIF_MAKE, EXIF_MODEL, EXIF_DATETIME_ORIGINAL, EXIF_IFD = 0x010F, 0x0110, 0x9003, 0x8769


def draw(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, taken, ground, stands in PICTURES:
        image = Image.new("RGB", (320, 240), ground)
        pen = ImageDraw.Draw(image)
        if stands in ("beds", "drip"):
            for i in range(3):
                pen.rectangle([30 + i * 95, 80, 100 + i * 95, 200], fill=(110, 70, 40), outline=(70, 40, 20), width=3)
        if stands == "drip":
            pen.line([20, 215, 300, 215], fill=(20, 20, 20), width=4)
        pen.ellipse([260, 15, 300, 55], fill=(250, 220, 80))
        exif = Image.Exif()
        exif[EXIF_MAKE] = "Fieldcam"
        exif[EXIF_MODEL] = "FC-100"
        exif.get_ifd(EXIF_IFD)[EXIF_DATETIME_ORIGINAL] = taken
        image.save(out_dir / name, "JPEG", quality=60, exif=exif)


if __name__ == "__main__":
    draw(Path(sys.argv[1]))
