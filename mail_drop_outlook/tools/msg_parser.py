# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Outlook ``.msg`` reader (MS-OXMSG) on top of ``olefile``."""
import codecs
import email
import email.policy
import io
import mimetypes
import re
import struct
from datetime import datetime, timedelta

try:
    import olefile
except ImportError:  # pragma: no cover - declared in external_dependencies
    olefile = None

from . import rtf
from .eml_parser import apply_headers, parse_eml, to_eml
from .parsed import Mail, MailRejected, MailUnreadable, Part, clean_filename, clean_header

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# property ids (MS-OXPROPS)
P_CLASS, P_SUBJECT = 0x001A, 0x0037
P_SUBMIT_TIME, P_DELIVERY_TIME = 0x0039, 0x0E06
P_SENT_REPR_NAME, P_SENT_REPR_ADDRTYPE, P_SENT_REPR_EMAIL = 0x0042, 0x0064, 0x0065
P_TRANSPORT_HEADERS = 0x007D
P_SENDER_NAME, P_SENDER_ADDRTYPE, P_SENDER_EMAIL = 0x0C1A, 0x0C1E, 0x0C1F
P_RECIPIENT_TYPE = 0x0C15
P_BODY, P_RTF, P_HTML = 0x1000, 0x1009, 0x1013
P_MESSAGE_ID, P_REFERENCES, P_IN_REPLY_TO = 0x1035, 0x1039, 0x1042
P_DISPLAY_NAME, P_ADDRTYPE, P_EMAIL = 0x3001, 0x3002, 0x3003
P_ATTACH_DATA, P_ATTACH_SHORT_NAME, P_ATTACH_METHOD = 0x3701, 0x3704, 0x3705
P_ATTACH_LONG_NAME, P_ATTACH_MIME = 0x3707, 0x370E
P_CONTENT_ID, P_CONTENT_LOCATION = 0x3712, 0x3713
P_SMTP, P_INTERNET_CPID, P_MSG_CODEPAGE = 0x39FE, 0x3FDE, 0x3FFD
P_SENDER_SMTP, P_SENT_REPR_SMTP = 0x5D01, 0x5D02
P_HIDDEN = 0x7FFE


def _codec(codepage, default="cp1252"):
    special = {65001: "utf-8", 20127: "ascii", 28591: "latin-1", 1200: "utf-16-le",
               28605: "iso8859-15", 50220: "iso2022_jp", 54936: "gb18030"}
    name = special.get(codepage) or ("cp%d" % codepage if codepage else default)
    try:
        return codecs.lookup(name).name
    except LookupError:
        return default


class _Storage:
    """One message, recipient or attachment storage of the compound file."""

    def __init__(self, ole, entries, path, header_len, codepage=None):
        self.ole = ole
        self.entries = entries  # {lower case path tuple: real path list}
        self.path = path
        self.fixed = {}
        data = self._read("__properties_version1.0")
        if data:
            for offset in range(header_len, len(data) - 15, 16):
                tag, _flags = struct.unpack_from("<II", data, offset)
                self.fixed[tag >> 16] = (tag & 0xFFFF, data[offset + 8:offset + 16])
        self.codepage = codepage or _codec(self.integer(P_MSG_CODEPAGE) or self.integer(P_INTERNET_CPID))

    def _read(self, name):
        real = self.entries.get(tuple(p.lower() for p in self.path + [name]))
        if real is None:
            return None
        with self.ole.openstream(real) as stream:
            return stream.read()

    def children(self, prefix):
        depth = len(self.path) + 1
        base = tuple(p.lower() for p in self.path)
        found = sorted(
            key for key in self.entries
            if len(key) == depth and key[:-1] == base and key[-1].startswith(prefix)
        )
        return [self.entries[key][-1] for key in found]

    def raw(self, prop):
        for ptype in ("0102", "001f", "001e"):
            data = self._read("__substg1.0_%04X%s" % (prop, ptype))
            if data is not None:
                return ptype, data
        return None, None

    def string(self, prop, limit=20000):
        ptype, data = self.raw(prop)
        if data is None:
            return ""
        codec = "utf-16-le" if ptype == "001f" else self.codepage
        return data.decode(codec, "replace").split("\x00")[0][:limit]

    def binary(self, prop):
        return self._read("__substg1.0_%04X0102" % prop)

    def integer(self, prop):
        entry = self.fixed.get(prop)
        if not entry:
            return 0
        ptype, value = entry
        if ptype == 0x000B:
            return int(bool(value[0]))
        if ptype == 0x0002:
            return struct.unpack_from("<H", value)[0]
        return struct.unpack_from("<I", value)[0]

    def time(self, prop):
        entry = self.fixed.get(prop)
        if not entry or entry[0] != 0x0040:
            return None
        ticks = struct.unpack("<Q", entry[1])[0]
        try:
            value = datetime(1601, 1, 1) + timedelta(microseconds=ticks // 10)
        except OverflowError:
            return None
        return value.replace(microsecond=0) if 1970 <= value.year <= 2200 else None


def _smtp(storage, smtp_prop, type_prop, address_prop):
    smtp = storage.string(smtp_prop).strip()
    if "@" in smtp:
        return smtp
    address = storage.string(address_prop).strip()
    if "@" in address and storage.string(type_prop).upper() != "EX":
        return address
    return ""


def _decode_html(data, cpid):
    match = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", data[:4096], re.I)
    candidates = [_codec(cpid, "") if cpid else "",
                  match.group(1).decode("ascii", "ignore") if match else ""]
    for codec in candidates:
        if codec:
            try:
                return data.decode(codec)
            except (LookupError, UnicodeDecodeError):
                continue
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _body(root, mail, limits):
    mail.text = root.string(P_BODY, limits.max_body_chars)
    ptype, data = root.raw(P_HTML)
    if data:
        if ptype == "0102":
            mail.html = _decode_html(data, root.integer(P_INTERNET_CPID))
        else:
            mail.html = root.string(P_HTML, limits.max_body_chars)
    if not mail.html:
        compressed = root.binary(P_RTF)
        if compressed:
            try:
                kind, content = rtf.deencapsulate(rtf.decompress(compressed))
            except ValueError:
                kind, content = None, ""
                mail.warnings.append("rtf_unreadable")
            if kind == "html":
                mail.html = content
            elif kind == "text" and not mail.text:
                mail.text = content
    if len(mail.html) > limits.max_body_chars:
        mail.html = ""
        mail.warnings.append("body_truncated")


def _attachment(ole, entries, path, mail, limits, depth, codepage):
    att = _Storage(ole, entries, path, 8, codepage)
    method = att.integer(P_ATTACH_METHOD)
    name = att.string(P_ATTACH_LONG_NAME) or att.string(P_ATTACH_SHORT_NAME) or att.string(P_DISPLAY_NAME)
    mimetype = att.string(P_ATTACH_MIME).strip().lower()
    embedded = path + ["__substg1.0_3701000D"]
    has_storage = tuple(p.lower() for p in embedded) in entries
    if method == 5 and has_storage:
        if depth >= limits.max_depth:
            raise MailRejected("depth")
        inner = _read_message(ole, entries, embedded, 24, limits, depth + 1)
        data = to_eml(inner)
        title = clean_filename(inner.subject or name, "message")[:150]
        limits.add(len(data))
        mail.attachments.append(Part(title + ".eml", data, "message/rfc822"))
        return
    data = att.binary(P_ATTACH_DATA)
    if data is None:
        # OLE objects (rich text mails) or attachments "by reference"
        mail.warnings.append("ole_object" if has_storage else "attachment_without_data")
        return
    if not name:
        name = "attachment" + (mimetypes.guess_extension(mimetype) or "")
    name = clean_filename(name)
    if not mimetype:
        mimetype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    cid = clean_header(att.string(P_CONTENT_ID)).strip("<> ")
    location = clean_header(att.string(P_CONTENT_LOCATION))
    hidden = bool(att.integer(P_HIDDEN))
    limits.add(len(data))
    mail.attachments.append(Part(
        name, data, mimetype, cid=cid, location=location,
        inline=bool(cid or location or hidden), hidden=hidden,
    ))


def _read_message(ole, entries, path, header_len, limits, depth):
    root = _Storage(ole, entries, path, header_len)
    mail = Mail()
    mail.subject = clean_header(root.string(P_SUBJECT))
    mail.from_name = clean_header(root.string(P_SENDER_NAME) or root.string(P_SENT_REPR_NAME))
    mail.from_email = clean_header(
        _smtp(root, P_SENDER_SMTP, P_SENDER_ADDRTYPE, P_SENDER_EMAIL)
        or _smtp(root, P_SENT_REPR_SMTP, P_SENT_REPR_ADDRTYPE, P_SENT_REPR_EMAIL))
    mail.date = root.time(P_SUBMIT_TIME) or root.time(P_DELIVERY_TIME)
    mail.message_id = clean_header(root.string(P_MESSAGE_ID))
    mail.in_reply_to = clean_header(root.string(P_IN_REPLY_TO))
    mail.references = clean_header(root.string(P_REFERENCES), 20000)

    recipients = root.children("__recip_version1.0_#")
    if len(recipients) > 1000:
        recipients = recipients[:1000]
    for name in recipients:
        recipient = _Storage(ole, entries, path + [name], 8, root.codepage)
        pair = (clean_header(recipient.string(P_DISPLAY_NAME)),
                clean_header(_smtp(recipient, P_SMTP, P_ADDRTYPE, P_EMAIL)))
        kind = recipient.integer(P_RECIPIENT_TYPE)
        if any(pair) and kind in (1, 2):
            (mail.to if kind == 1 else mail.cc).append(pair)

    headers = root.string(P_TRANSPORT_HEADERS, 200000)
    if headers.strip():
        headers = re.sub(r"^Microsoft Mail Internet Headers.*\r?\n", "", headers.lstrip())
        apply_headers(mail, email.message_from_string(headers, policy=email.policy.default))

    _body(root, mail, limits)
    for name in root.children("__attach_version1.0_#"):
        _attachment(ole, entries, path + [name], mail, limits, depth, root.codepage)

    if "smime" in root.string(P_CLASS).lower():
        _unwrap_smime(mail, limits, depth)
    return mail


def _unwrap_smime(mail, limits, depth):
    """Clear-signed S/MIME mails carry the real content in one MIME attachment."""
    for part in list(mail.attachments):
        if part.mimetype != "multipart/signed":
            continue
        try:
            inner = parse_eml(
                b"Subject: signed\r\nMIME-Version: 1.0\r\n" + part.data
                if part.data.lstrip().lower().startswith(b"content-type:")
                else part.data, limits, depth + 1)
        except MailUnreadable:
            continue
        mail.attachments.remove(part)
        mail.attachments.extend(inner.attachments)
        mail.html = inner.html or mail.html
        mail.text = inner.text or mail.text


def parse_msg(data, limits):
    if olefile is None:
        raise MailUnreadable("python library olefile is not installed")
    if not data.startswith(OLE_MAGIC):
        raise MailUnreadable("not an OLE compound file")
    try:
        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            paths = ole.listdir(streams=True, storages=True)
            if len(paths) > 20000:
                raise MailRejected("attachments")
            entries = {tuple(p.lower() for p in path): path for path in paths}
            if ("__properties_version1.0",) not in entries:
                raise MailUnreadable("not an Outlook message")
            return _read_message(ole, entries, [], 32, limits, 0)
    except (MailUnreadable, MailRejected):
        raise
    except Exception as exc:  # defective files fail in many ways
        raise MailUnreadable("%s: %s" % (type(exc).__name__, exc)) from exc
