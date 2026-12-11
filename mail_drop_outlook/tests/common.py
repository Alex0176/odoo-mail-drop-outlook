# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Invented sample data."""
import io
import zlib
from email.message import EmailMessage

from PIL import Image


def png(width, height, color=(200, 30, 30), noise=False):
    image = Image.new("RGB", (width, height), color)
    if noise:  # incompressible content, to get a big file
        seed, pixels = 7, []
        for _ in range(width * height):
            seed = zlib.crc32(seed.to_bytes(4, "little"))
            pixels.append((seed & 255, seed >> 8 & 255, seed >> 16 & 255))
        image.putdata(pixels)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


LOGO = png(220, 60)
SEAL = png(120, 120, (20, 90, 160))
ICON = png(24, 24, (0, 0, 0))
SCREENSHOT = png(900, 500, (240, 240, 240))
SMALL_SHOT = png(380, 120, (250, 250, 210))
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"

SIGNATURE = (
    '<p>Mit freundlichen Grüßen<br>Alice Example</p>'
    '<p>Example Works Ltd<br>Tel. +43 1 000 00 00<br>www.example.com</p>'
    '<p><img src="cid:logo@x" width="220" height="60">'
    '<img src="cid:seal@x" width="120" height="120"></p>'
)


def eml(subject="Test", html=None, text=None, sender="Alice Example <alice@example.com>",
        to="Bob Example <bob@example.org>", message_id="<m1@example.com>",
        date="Mon, 02 Mar 2026 10:15:00 +0100", inline=(), files=(), headers=()):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"], msg["Date"] = subject, sender, to, date
    if message_id:
        msg["Message-ID"] = message_id
    for key, value in headers:
        msg[key] = value
    msg.set_content(text if text is not None else "plain version")
    if html is not None:
        msg.add_alternative(html, subtype="html")
        target = msg.get_payload()[1]
        for cid, data in inline:
            target.add_related(data, "image", "png", cid="<%s>" % cid,
                               disposition="inline", filename="%s.png" % cid.split("@")[0])
    for name, data, mimetype in files:
        maintype, subtype = mimetype.split("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg.as_bytes()
