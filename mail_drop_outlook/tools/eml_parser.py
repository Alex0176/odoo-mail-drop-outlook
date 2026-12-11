# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""RFC 5322 / MIME (``.eml``) reader and writer."""
import email
import email.policy
import mimetypes
from datetime import timezone
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, parsedate_to_datetime

from .parsed import Mail, MailUnreadable, Part, clean_filename, clean_header

_SIGNATURE_TYPES = ("application/pkcs7-signature", "application/x-pkcs7-signature",
                    "application/pgp-signature")


def _header(msg, name):
    try:
        value = msg.get(name)
        return clean_header(str(value), 20000) if value is not None else ""
    except Exception:  # defective headers raise various errors on access
        for key, value in msg.raw_items():
            if key.lower() == name.lower():
                return clean_header(str(value), 20000)
        return ""


def parse_date(value):
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo:
            date = date.astimezone(timezone.utc).replace(tzinfo=None)
        return date.replace(microsecond=0) if 1970 <= date.year <= 2200 else None
    except Exception:
        return None


def addresses(value):
    try:
        return [(clean_header(n), clean_header(a)) for n, a in getaddresses([value or ""]) if n or a]
    except Exception:
        return []


def apply_headers(mail, msg):
    """Fill the header attributes of ``mail`` that are still empty."""
    mail.subject = mail.subject or _header(msg, "Subject")
    if not mail.from_email or "@" not in mail.from_email:
        sender = addresses(_header(msg, "From"))
        if sender:
            mail.from_name = mail.from_name or sender[0][0]
            if "@" in sender[0][1]:
                mail.from_email = sender[0][1]
    mail.to = mail.to or addresses(_header(msg, "To"))
    mail.cc = mail.cc or addresses(_header(msg, "Cc"))
    mail.date = mail.date or parse_date(_header(msg, "Date"))
    mail.message_id = mail.message_id or _header(msg, "Message-ID")
    mail.in_reply_to = mail.in_reply_to or _header(msg, "In-Reply-To")
    mail.references = mail.references or _header(msg, "References")


def _decode_text(part):
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    if charset in ("us-ascii", "ascii"):
        charset = "utf-8"  # undeclared 8-bit text is common
    try:
        return payload.decode(charset, "replace")
    except (LookupError, ValueError):
        return payload.decode("cp1252", "replace")


class _Walker:
    def __init__(self, mail, limits):
        self.mail = mail
        self.limits = limits
        self.html = []
        self.text = []

    def walk(self, part, depth, in_alternative=False, in_related=False):
        if depth > 40:
            raise MailUnreadable("MIME structure nested too deeply")
        ctype = part.get_content_type()
        disposition = part.get_content_disposition()
        filename = ""
        try:
            filename = part.get_filename() or ""
        except Exception:
            filename = ""
        if ctype == "message/rfc822":
            self._nested(part, filename)
            return
        if part.is_multipart():
            children = part.get_payload()
            if ctype == "multipart/alternative":
                self._alternative(children, depth, in_related)
                return
            signed = ctype == "multipart/signed"
            for child in children:
                if signed and child.get_content_type() in _SIGNATURE_TYPES:
                    continue  # detached signature, meaningless without the original
                self.walk(child, depth + 1, in_related=ctype == "multipart/related")
            return
        is_body = ctype in ("text/plain", "text/html") and disposition != "attachment" and not filename
        if is_body:
            (self.html if ctype == "text/html" else self.text).append(_decode_text(part))
            return
        self._attachment(part, ctype, filename, disposition, in_related)

    def _alternative(self, children, depth, in_related):
        has_html = any(
            c.get_content_type() == "text/html"
            or (c.is_multipart() and any(s.get_content_type() == "text/html" for s in c.walk()))
            for c in children
        )
        for child in children:
            if has_html and child.get_content_type() == "text/plain":
                self.text.append(_decode_text(child))
                continue
            self.walk(child, depth + 1, in_alternative=True, in_related=in_related)

    def _nested(self, part, filename):
        inner = part.get_payload()
        inner = inner[0] if isinstance(inner, list) and inner else inner
        try:
            data = inner.as_bytes() if hasattr(inner, "as_bytes") else str(inner).encode()
        except Exception:
            data = str(inner).encode("utf-8", "replace")
        subject = _header(inner, "Subject") if hasattr(inner, "raw_items") else ""
        name = clean_filename(filename or (subject[:120] + ".eml"), "message.eml")
        self.limits.add(len(data))
        self.mail.attachments.append(Part(name, data, "message/rfc822"))

    def _attachment(self, part, ctype, filename, disposition, in_related):
        data = part.get_payload(decode=True)
        if data is None:
            return
        cid = clean_header(str(part.get("Content-ID") or "")).strip("<> ")
        location = clean_header(str(part.get("Content-Location") or ""))
        if not filename:
            ext = mimetypes.guess_extension(ctype) or ""
            filename = ("image" if ctype.startswith("image/") else "attachment") + ext
        self.limits.add(len(data))
        self.mail.attachments.append(Part(
            clean_filename(filename), data, ctype, cid=cid, location=location,
            inline=disposition != "attachment" and bool(cid or location or in_related),
        ))


def parse_eml(data, limits, depth=0):
    try:
        msg = email.message_from_bytes(data, policy=email.policy.default)
    except Exception as exc:
        raise MailUnreadable(str(exc)) from exc
    known = ("from", "to", "subject", "date", "message-id", "received", "mime-version")
    if sum(1 for key in msg.keys() if key.lower() in known) < 2:
        raise MailUnreadable("no mail headers found")
    mail = Mail()
    apply_headers(mail, msg)
    walker = _Walker(mail, limits)
    walker.walk(msg, depth)
    mail.html = "<br/>".join(walker.html)
    mail.text = "\n".join(walker.text)
    if len(mail.html) + len(mail.text) > limits.max_body_chars:
        mail.html, mail.text = "", (mail.text or mail.html)[: limits.max_body_chars]
        mail.warnings.append("body_truncated")
    return mail


def to_eml(mail):
    """Serialise a parsed mail, used for messages embedded in messages."""
    msg = EmailMessage(policy=email.policy.default)

    def put(name, value):
        if value:
            try:
                msg[name] = clean_header(value)
            except Exception:
                pass

    def fmt(pairs):
        return ", ".join(
            '"%s" <%s>' % (n.replace('"', "'"), a) if n and a else (a or n) for n, a in pairs
        )

    put("Subject", mail.subject)
    put("From", fmt([(mail.from_name, mail.from_email)]) if mail.from_name or mail.from_email else "")
    put("To", fmt(mail.to))
    put("Cc", fmt(mail.cc))
    put("Message-ID", mail.message_id)
    if mail.date:
        put("Date", format_datetime(mail.date.replace(tzinfo=timezone.utc)))
    if mail.html:
        msg.set_content(mail.html, subtype="html")
    else:
        msg.set_content(mail.text or "")
    for part in mail.attachments:
        maintype, _, subtype = (part.mimetype or "").partition("/")
        if maintype in ("message", "multipart") or not subtype:
            maintype, subtype = "application", "octet-stream"
        kwargs = {"filename": part.name}
        if part.cid:
            kwargs["cid"] = "<%s>" % part.cid
        msg.add_attachment(part.data, maintype=maintype, subtype=subtype, **kwargs)
    return msg.as_bytes()
