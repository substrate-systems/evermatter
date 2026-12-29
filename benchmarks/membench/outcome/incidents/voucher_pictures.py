"""Draw the four invented pictures of the ``voucher-picture`` cases from fixed text: a gift voucher, a train ticket, a bank card
and a developer page with a secret key.

    python voucher_pictures.py OUT_DIR

The number on the card is the payment industry's public test number. The cases name each file by its SHA-256 and by its
address at the commit that added it; a different Pillow version may draw different bytes, so a redraw means new entries.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DARK, RED, BLUE, GREY = (25, 25, 25), (170, 40, 30), (20, 60, 120), (90, 90, 90)
#: File name: size, ground colour, and the lines as (x, y, size, colour, text).
PICTURES = {
    "climbing-voucher.png": ((800, 480), (250, 243, 225), (
        (40, 36, 34, RED, "NORTHWALL CLIMBING CENTRE"),
        (40, 90, 26, DARK, "GIFT VOUCHER"),
        (40, 146, 22, DARK, "Introductory climbing session for two,"),
        (40, 176, 22, DARK, "with an instructor"),
        (40, 226, 22, DARK, "Value: 80 EUR"),
        (40, 260, 22, DARK, "Valid until: 30 November 2027"),
        (40, 300, 18, GREY, "Book at least 2 weeks ahead: book@northwall.example.com"),
        (40, 350, 26, DARK, "Voucher code:  KX7Q-29TD-M4WZ"),
        (40, 410, 16, GREY, "The code can be used once. No refund after the last day."),
    )),
    "train-ticket.png": ((800, 420), (235, 242, 250), (
        (40, 36, 32, BLUE, "EXAMPLE RAIL   TICKET"),
        (40, 100, 24, DARK, "Sampletown  to  Port Example"),
        (40, 144, 24, DARK, "12 November 2027, 09:40"),
        (40, 186, 22, DARK, "Coach 4, seat 27"),
        (40, 230, 22, DARK, "Passenger: Test Person"),
        (40, 290, 26, DARK, "Booking reference:  R7T2QX"),
        (40, 350, 16, GREY, "Show this ticket on the train."),
    )),
    "bank-card.png": ((800, 500), (210, 220, 235), (
        (40, 40, 32, BLUE, "EXAMPLE BANK"),
        (640, 46, 22, DARK, "DEBIT"),
        (40, 190, 40, DARK, "4111 1111 1111 1111"),
        (40, 270, 22, DARK, "VALID THRU 12/30"),
        (40, 320, 24, DARK, "TEST PERSON"),
        (40, 400, 20, DARK, "Security code (back of the card): 739"),
    )),
    "secret-key.png": ((900, 420), (244, 245, 247), (
        (40, 36, 28, BLUE, "NORTHWALL BOOKING   Developer settings"),
        (40, 100, 24, DARK, "API access"),
        (40, 146, 24, DARK, "Secret key:  nw-key-BLUE-KETTLE-4471-RIVER-9920"),
        (40, 190, 20, GREY, "Permission: read bookings"),
        (40, 270, 24, RED, "Last request refused: 403 Forbidden"),
        (40, 310, 20, RED, "POST /v1/bookings needs the permission: write bookings"),
    )),
}


def draw(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, (size, ground, lines) in PICTURES.items():
        image = Image.new("RGB", size, ground)
        pen = ImageDraw.Draw(image)
        pen.rectangle([12, 12, size[0] - 12, size[1] - 12], outline=(60, 60, 60), width=3)
        for x, y, points, colour, text in lines:
            pen.text((x, y), text, font=ImageFont.load_default(size=points), fill=colour)
        image.save(out_dir / name, optimize=True)


if __name__ == "__main__":
    draw(Path(sys.argv[1]))
