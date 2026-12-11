# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Tell signature decoration (logos, seals, icons) from real content.

The rule is conservative: only images that are part of the HTML body can be
removed, they have to be small, and there has to be a positive reason.
"""
import io
import re
from dataclasses import dataclass

from PIL import Image

from .quotes import header_runs

_SIGNATURE_ATTR = re.compile(
    r"(?:^|[\s_-])(?:signature|gmail_signature|ms-outlook-mobile-signature|moz-signature|"
    r"x_signature)(?:$|[\s_-])|^x?_?signature$",
    re.I,
)
_SIGNATURE_ANCHOR = "_mailautosig"
_GREETING = re.compile(
    r"^(?:mit (?:freundlichen|besten|herzlichen|lieben) grüßen|mit (?:freundlichen|besten) grüssen|"
    r"(?:freundliche|viele|beste|liebe|herzliche|schöne) (?:grüße|grüsse)|mfg|lg|vg|"
    r"(?:best|kind|warm) regards|regards|best wishes|sincerely(?: yours)?|cheers|many thanks|"
    r"cordialement|bien à vous|saludos|atentamente|cordiali saluti|met vriendelijke groeten?)"
    r"\s*[,.!]?(?:\s+[\w .-]{0,40})?$",
    re.I,
)
# what a signature block contains besides the name
_CONTACT = re.compile(
    r"(?:\btel\b|\btelefon\b|\bphone\b|\bmobil(?:e)?\b|\bfax\b|\bwww\.|https?://|@|\+\d[\d /()-]{6,}|"
    r"\bgmbh\b|\bag\b|\bkg\b|\bltd\b|\binc\b|\buid\b|\bust|\bfirmenbuch|\bamtsgericht\b|\bhrb\b|"
    r"\bgeschäftsführer\b|\bmanaging director\b)",
    re.I,
)


@dataclass
class Rules:
    max_bytes: int = 100 * 1024
    max_width: int = 600
    max_height: int = 250
    icon_px: int = 48


def natural_size(data):
    try:
        with Image.open(io.BytesIO(data)) as image:  # reads the header only
            return image.size
    except Exception:
        return None


def _css_px(value):
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(px|pt|in|cm|mm)?\s*$", value or "")
    if not match:
        return None
    factor = {None: 1, "px": 1, "pt": 4 / 3, "in": 96, "cm": 37.8, "mm": 3.78}[match.group(2)]
    return int(float(match.group(1)) * factor)


def shown_size(img):
    """Size the sender displayed the image with, if stated in the HTML."""
    style = dict(
        (k.strip().lower(), v.strip())
        for k, _, v in (item.partition(":") for item in (img.get("style") or "").split(";"))
    )
    size = []
    for key in ("width", "height"):
        size.append(_css_px(style.get(key)) or _css_px(img.get(key)))
    return size


def is_small(data, img, rules):
    if len(data) > rules.max_bytes:
        return False
    natural = natural_size(data) or (None, None)
    shown = shown_size(img) if img is not None else (None, None)
    width, height = shown[0] or natural[0], shown[1] or natural[1]
    if width is None and height is None:
        return False  # unknown dimensions: keep
    return (width or 0) <= rules.max_width and (height or 0) <= rules.max_height


def is_icon(data, img, rules):
    natural = natural_size(data) or (None, None)
    shown = shown_size(img) if img is not None else (None, None)
    width, height = shown[0] or natural[0], shown[1] or natural[1]
    return bool(width and height and max(width, height) <= rules.icon_px)


def signature_images(root, lines):
    """Set of <img> elements which sit in a signature block."""
    result = set()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        marker = " ".join(filter(None, (el.get("id"), el.get("class"))))
        if marker and _SIGNATURE_ATTR.search(marker):
            result.update(el.iter("img"))

    anchors = {
        el for el in root.iter("a")
        if (el.get("name") or "").lower() == _SIGNATURE_ANCHOR
    }
    # a quote header ends the signature of the message above it
    starts = set(header_runs(lines))
    chunks = [[]]
    for index, line in enumerate(lines):
        if index in starts:
            chunks.append([])
        chunks[-1].append(line)
    for chunk in chunks:
        texts = [line.text[:1000] for line in chunk]
        start = None
        for index, line in enumerate(chunk):
            if anchors and any(_inside(el, anchors) for el, _attr in line.slots):
                start = index
                break
            if texts[index] == "--":
                start = index
                break
            if _GREETING.match(texts[index]):
                # a greeting alone is not enough: contact data must follow
                if any(_CONTACT.search(t) for t in texts[index + 1:index + 15]):
                    start = index
                    break
        if start is not None:
            for line in chunk[start:]:
                result.update(line.images)
    return result


def _inside(el, containers):
    while el is not None:
        if el in containers:
            return True
        el = el.getparent()
    return False
