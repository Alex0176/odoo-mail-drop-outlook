# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Format independent representation of a dropped e-mail."""
import hashlib
import re
from dataclasses import dataclass, field


class MailUnreadable(Exception):
    """The file is not an e-mail we can read."""


class MailRejected(Exception):
    """The e-mail was read but exceeds a configured limit.

    ``code`` is one of ``attachments``, ``size``, ``depth``.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass
class Part:
    name: str
    data: bytes
    mimetype: str = "application/octet-stream"
    cid: str = ""
    location: str = ""
    inline: bool = False
    hidden: bool = False

    @property
    def checksum(self):
        # same algorithm as ir.attachment.checksum
        return hashlib.sha1(self.data).hexdigest()


@dataclass
class Mail:
    subject: str = ""
    from_name: str = ""
    from_email: str = ""
    to: list = field(default_factory=list)  # [(name, email)]
    cc: list = field(default_factory=list)
    date: object = None  # naive UTC datetime
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    html: str = ""
    text: str = ""
    attachments: list = field(default_factory=list)
    warnings: list = field(default_factory=list)  # warning codes


@dataclass
class Limits:
    max_attachments: int = 100
    max_total_bytes: int = 60 * 1024 * 1024
    max_depth: int = 5
    max_body_chars: int = 4 * 1024 * 1024
    _count: int = 0
    _total: int = 0

    def add(self, size):
        self._count += 1
        self._total += size
        if self._count > self.max_attachments:
            raise MailRejected("attachments")
        if self._total > self.max_total_bytes:
            raise MailRejected("size")


_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def clean_header(value, limit=2000):
    """Single line, no control characters."""
    return _CONTROL.sub(" ", value or "").strip()[:limit]


def clean_filename(name, default="attachment"):
    name = clean_header(name).replace("\\", "/").split("/")[-1].strip(" .")
    if len(name) > 180:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:170] + dot + ext[:9]) if dot else name[:180]
    return name or default
