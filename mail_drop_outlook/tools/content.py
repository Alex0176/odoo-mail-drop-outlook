# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Turn a parsed mail into the body and attachments of a log message."""
import base64
import binascii
import re
from dataclasses import dataclass, field
from html import escape
from urllib.parse import unquote

import lxml.html

from odoo.tools.mail import html_sanitize

from . import images, quotes
from .lines import drop_element, linearize, match_key, prepare, remove_lines
from .parsed import MailRejected, Part

_DATA_URI = re.compile(r"data:image/([a-z0-9.+-]+);base64,([a-z0-9+/=\s]+)", re.I)


@dataclass
class Content:
    root: object  # lxml element wrapping the body
    attachments: list = field(default_factory=list)  # Part
    inline: list = field(default_factory=list)  # (img element, Part)
    removed_images: int = 0
    removed_quotes: int = 0

    def html(self):
        inner = escape(self.root.text or "", quote=False)
        inner += "".join(lxml.html.tostring(child, encoding="unicode") for child in self.root)
        return inner

    @property
    def is_empty(self):
        return not self.inline and not (self.root.text_content() or "").strip() \
            and not self.root.findall(".//img")


def text_to_html(text):
    """Plain text to HTML, ``>`` quoting becomes nested blockquotes."""
    out = ['<div style="white-space: pre-wrap">']
    depth = 0
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = re.match(r"^((?:>[ \t]?)*)(.*)$", line)
        level = min(match.group(1).count(">"), 20)
        while depth < level:
            out.append('<blockquote type="cite">')
            depth += 1
        while depth > level:
            out.append("</blockquote>")
            depth -= 1
        out.append(escape(match.group(2), quote=False) + "<br/>")
    out.append("</blockquote>" * depth + "</div>")
    return "".join(out)


def _extract_data_uris(html, parts):
    """Embedded base64 images follow the same rules as attached ones."""
    def repl(match):
        try:
            data = base64.b64decode(match.group(2))
        except (binascii.Error, ValueError):
            return ""
        cid = "data-uri-%d" % len(parts)
        subtype = match.group(1).lower().split("+")[0]
        parts.append(Part("image%d.%s" % (len(parts), subtype), data,
                          "image/%s" % match.group(1).lower(), cid=cid, inline=True))
        return "cid:" + cid

    return _DATA_URI.sub(repl, html)


def _to_tree(html):
    clean = html_sanitize(html, silent=False)
    root = lxml.html.fragment_fromstring(str(clean or ""), create_parent="div")
    for el in list(root.iter("style", "script", "head", "title", "meta", "link", "base")):
        el.drop_tree()
    prepare(root)
    return root


def history_key(html):
    """Comparison key of an already logged message body."""
    if not html or not str(html).strip():
        return ""
    try:
        root = lxml.html.fragment_fromstring(str(html), create_parent="div")
    except (ValueError, lxml.etree.ParserError):
        return ""
    for el in list(root.iter("style", "script")):
        el.drop_tree()
    prepare(root)
    return match_key("\n".join(line.text for line in linearize(root)))


def _find_part(src, by_cid, by_location):
    if src.lower().startswith("cid:"):
        cid = src[4:].strip().strip("<>")
        return by_cid.get(cid) or by_cid.get(unquote(cid))
    return by_location.get(src)


def build(mail, history, known_checksums, rules, trim_quotes=True, strip_logos=True,
          min_quote_chars=30, max_body_chars=4 * 1024 * 1024):
    """
    :param history: comparison keys of the messages already on the record
    :param known_checksums: checksums of the attachments already on the record
    """
    parts = list(mail.attachments)
    html = _extract_data_uris(mail.html, parts) if mail.html.strip() else text_to_html(mail.text)
    if len(html) > max_body_chars * 2:
        raise MailRejected("size")
    root = _to_tree(html)
    content = Content(root)

    by_cid = {p.cid: p for p in parts if p.cid}
    by_location = {p.location: p for p in parts if p.location}
    references = []  # (img, part)
    for img in list(root.iter("img")):
        src = img.get("src") or ""
        part = _find_part(src, by_cid, by_location)
        if part is not None:
            references.append((img, part))
        elif src.lower().startswith("cid:"):
            img.drop_tree()  # broken reference

    lines = linearize(root)
    in_signature = images.signature_images(root, lines)

    removed_imgs = set()
    if trim_quotes and history:
        known = quotes.known_segments(lines, history, min_quote_chars)
        if known:
            doomed = []
            for segment in known:
                doomed.extend(lines[i] for i in segment.header + segment.body)
            for line in doomed:
                removed_imgs.update(line.images)
            remove_lines(root, doomed)
            content.removed_quotes = len(known)

    def decoration(part, img, signature):
        if not strip_logos or not part.mimetype.startswith("image/"):
            return False
        if not images.is_small(part.data, img, rules):
            return False
        return (signature or part.checksum in known_checksums
                or images.is_icon(part.data, img, rules))

    attached = {}  # checksum -> Part, identical files are stored once

    def attach(part):
        key = (part.checksum, part.name if not part.inline else "")
        if key not in attached:
            attached[key] = part
            content.attachments.append(part)
        return attached[key]

    referenced = {id(part) for _img, part in references}
    dropped = set()
    shown = set()
    for img, part in references:
        if img in removed_imgs:
            continue
        if decoration(part, img, img in in_signature):
            dropped.add(part.checksum)
            drop_element(root, img)
        else:
            content.inline.append((img, attach(part)))
            shown.add(part.checksum)

    # images only seen in removed quotes: gone only if known or decoration
    for img, part in references:
        if img not in removed_imgs or part.checksum in shown:
            continue
        if part.checksum in known_checksums:
            continue
        if decoration(part, img, img in in_signature):
            dropped.add(part.checksum)
        else:
            attach(part)

    for part in parts:
        if id(part) in referenced:
            continue
        if part.inline and part.mimetype.startswith("image/") and decoration(part, None, False):
            dropped.add(part.checksum)
            continue
        attach(part)

    content.removed_images = len(dropped - shown)
    return content
