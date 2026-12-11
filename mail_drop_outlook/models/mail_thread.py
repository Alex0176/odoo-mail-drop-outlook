# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import base64
import binascii
import hashlib
import logging
import re

import psycopg2
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import str2bool
from odoo.tools.mail import formataddr

from ..tools import content as mail_content
from ..tools.eml_parser import parse_eml
from ..tools.images import Rules
from ..tools.msg_parser import OLE_MAGIC, parse_msg
from ..tools.parsed import Limits, MailRejected, MailUnreadable

_logger = logging.getLogger(__name__)

_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
_HISTORY_LIMIT = 2000


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    def _get_message_create_valid_field_names(self):
        return super()._get_message_create_valid_field_names() | {"mail_drop_key"}

    # ------------------------------------------------------------
    # CONFIGURATION
    # ------------------------------------------------------------

    @api.model
    def _mail_drop_config(self):
        get = self.env["ir.config_parameter"].sudo().get_param

        def number(key, default):
            try:
                value = int(get("mail_drop_outlook.%s" % key, default))
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        return {
            "max_bytes": number("max_mb", 25) * 1024 * 1024,
            "max_attachments": number("max_attachments", 100),
            "quote_min_chars": number("quote_min_chars", 30),
            "rules": Rules(
                max_bytes=number("logo_max_kb", 100) * 1024,
                max_width=number("logo_max_width", 600),
                max_height=number("logo_max_height", 250),
                icon_px=number("icon_max_px", 48),
            ),
            "keep_logos": str2bool(get("mail_drop_outlook.keep_logos", "False"), False),
            "keep_quotes": str2bool(get("mail_drop_outlook.keep_quotes", "False"), False),
            "visibility": get("mail_drop_outlook.visibility", "note"),
        }

    # ------------------------------------------------------------
    # IMPORT
    # ------------------------------------------------------------

    def mail_drop_import(self, filename, data_base64):
        """Log the e-mail file ``filename`` as a message of this record.

        Nothing is sent: the message is created directly, without followers,
        notifications or e-mails.

        :return: ``{"status": status, "message": text}`` with status
            ``imported``, ``duplicate``, ``rejected`` or ``unreadable``
            (the web client then attaches the file as an ordinary file).
        """
        self.ensure_one()
        if not self.env.user._is_internal():
            raise AccessError(self.env._("Only internal users can add e-mails."))
        if self._name in ("mail.thread", "discuss.channel") or not self.exists():
            raise UserError(self.env._("E-mails cannot be added here."))
        self.check_access("write")

        config = self._mail_drop_config()
        filename = str(filename or "")[:200]
        too_big = {
            "status": "rejected",
            "message": self.env._(
                "%(file)s is larger than %(size)s MB and was not added.",
                file=filename, size=config["max_bytes"] // (1024 * 1024)),
        }
        if not isinstance(data_base64, str):
            raise UserError(self.env._("Invalid file content."))
        if len(data_base64) > config["max_bytes"] * 4 // 3 + 8:
            return too_big
        try:
            data = base64.b64decode(data_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise UserError(self.env._("Invalid file content.")) from exc
        if len(data) > config["max_bytes"]:
            return too_big

        try:
            # savepoint: a failure leaves neither message nor attachments
            with self.env.cr.savepoint():
                return self._mail_drop_process(filename, data, config)
        except MailRejected as exc:
            reasons = {
                "attachments": self.env._("it has too many attachments"),
                "size": self.env._("its content is too large"),
                "depth": self.env._("it contains too many nested messages"),
            }
            return {"status": "rejected", "message": self.env._(
                "%(file)s was not added: %(reason)s.",
                file=filename, reason=reasons.get(exc.code, exc.code))}
        except psycopg2.errors.UniqueViolation:
            return self._mail_drop_duplicate(filename)
        except (AccessError, psycopg2.OperationalError):
            raise  # serialization conflicts must reach Odoo's retry
        except MailUnreadable as exc:
            _logger.info("Unreadable e-mail file %r: %s", filename, exc)
        except Exception:
            _logger.warning("Could not import e-mail file %r", filename, exc_info=True)
        return {"status": "unreadable", "message": self.env._(
            "%(file)s could not be read as an e-mail. It was attached as an ordinary file.",
            file=filename)}

    def _mail_drop_duplicate(self, filename, existing=None):
        if existing:
            message = self.env._(
                "%(file)s is already in the log of this record (message of %(date)s).",
                file=filename,
                date=fields.Datetime.context_timestamp(self, existing.date).strftime("%Y-%m-%d %H:%M"))
        else:
            message = self.env._("%(file)s is already in the log of this record.", file=filename)
        return {"status": "duplicate", "message": message}

    def _mail_drop_parse(self, filename, data, config):
        limits = Limits(max_attachments=config["max_attachments"],
                        max_total_bytes=config["max_bytes"] * 2)
        if data.startswith(OLE_MAGIC) or filename.lower().endswith(".msg"):
            return parse_msg(data, limits)
        return parse_eml(data, limits)

    def _mail_drop_message_id(self, mail):
        """Message-ID in the form used by the mail gateway, so that later
        replies are routed to this record."""
        found = _MESSAGE_ID.search(mail.message_id or "")
        if found:
            return found.group(0)
        if mail.message_id.strip():
            return "<%s>" % mail.message_id.strip().strip("<>")[:900]
        # drafts and some sent items have none: derive a stable one
        seed = "\x00".join([
            mail.from_email, str(mail.date), mail.subject, mail.text or mail.html,
            ",".join(sorted(a.checksum for a in mail.attachments)),
        ])
        return "<%s@mail-drop.invalid>" % hashlib.sha256(
            seed.encode("utf-8", "replace")).hexdigest()

    def _mail_drop_history(self):
        """Comparison keys of the messages already logged on this record."""
        messages = self.env["mail.message"].sudo().search(
            [("model", "=", self._name), ("res_id", "=", self.id), ("body", "!=", False)],
            order="id desc", limit=_HISTORY_LIMIT)
        history = []
        for message in messages:
            key = mail_content.history_key(message.body)
            if not key:
                continue
            history.append(key)
            # Odoo adds the signature when sending, it is not in the body
            if message.email_add_signature and message.message_type in ("comment", "email_outgoing"):
                user = message.author_id.user_ids[:1]
                if user.signature:
                    history.append(key + mail_content.history_key(user.signature))
        return history

    def _mail_drop_process(self, filename, data, config):
        mail = self._mail_drop_parse(filename, data, config)
        message_id = self._mail_drop_message_id(mail)

        Message = self.env["mail.message"].sudo()
        document = [("model", "=", self._name), ("res_id", "=", self.id)]
        existing = Message.search(
            document + ["|", ("message_id", "=", message_id), ("mail_drop_key", "=", message_id)],
            limit=1)
        if existing:
            return self._mail_drop_duplicate(filename, existing)

        known_checksums = set(self.env["ir.attachment"].sudo().search(
            [("res_model", "=", self._name), ("res_id", "=", self.id),
             ("res_field", "=", False)]).mapped("checksum"))
        content = mail_content.build(
            mail, [] if config["keep_quotes"] else self._mail_drop_history(),
            known_checksums, config["rules"],
            trim_quotes=not config["keep_quotes"],
            strip_logos=not config["keep_logos"],
            min_quote_chars=config["quote_min_chars"])

        attachments = self._mail_drop_attachments(content)
        message = self._message_create([self._mail_drop_message_values(
            mail, content, attachments, message_id, config)])
        message.flush_recordset()  # raise a unique violation inside the savepoint
        return {
            "status": "imported",
            "message_id": message.id,
            "message": self._mail_drop_summary(filename, mail, content),
        }

    def _mail_drop_attachments(self, content):
        Attachment = self.env["ir.attachment"]
        values = []
        inline = {id(part) for _img, part in content.inline}
        for part in content.attachments:
            vals = {
                "name": part.name,
                "raw": part.data,
                "res_model": self._name,
                "res_id": self.id,
            }
            company = self._mail_get_companies()[self.id]
            if company:
                vals["company_id"] = company.id
            if id(part) in inline:
                vals["access_token"] = Attachment._generate_access_token()
            values.append(vals)
        attachments = Attachment.create(values)
        by_part = {id(part): att for part, att in zip(content.attachments, attachments)}
        for img, part in content.inline:
            attachment = by_part[id(part)]
            img.set("src", "/web/image/%s?access_token=%s" % (attachment.id, attachment.access_token))
            img.set("data-attachment-id", str(attachment.id))
        return attachments

    def _mail_drop_message_values(self, mail, content, attachments, message_id, config):
        body = content.html()
        notes = Markup()
        if content.removed_quotes:
            notes += Markup('<p class="text-muted"><em>%s</em></p>') % self.env._(
                "Earlier correspondence, already in this log, was left out.")
        if content.is_empty:
            body = Markup('<p class="text-muted"><em>%s</em></p>') % self.env._("(no new text)")

        email_from = formataddr((mail.from_name, mail.from_email)) if mail.from_email else mail.from_name
        author = self.env["res.partner"]
        if mail.from_email:
            author = self.env["mail.thread"]._partner_find_from_emails_single(
                [mail.from_email], no_create=True)

        parent = self.env["mail.message"]
        references = _MESSAGE_ID.findall("%s %s" % (mail.references, mail.in_reply_to))
        if references:
            parent = parent.sudo().search(
                [("model", "=", self._name), ("res_id", "=", self.id),
                 ("message_id", "in", references[-50:])], order="id desc", limit=1)

        def pairs(values):
            return ", ".join(
                formataddr((name, address)) if address else name for name, address in values)

        subtype = "mail.mt_comment" if config["visibility"] == "comment" else "mail.mt_note"
        return {
            "model": self._name,
            "res_id": self.id,
            "message_type": "email",
            "subtype_id": self.env["ir.model.data"]._xmlid_to_res_id(subtype),
            "subject": mail.subject or False,
            "body": Markup(body) + notes,
            "date": mail.date or fields.Datetime.now(),
            "author_id": author.id,
            "email_from": email_from or False,
            "incoming_email_to": pairs(mail.to) or False,
            "incoming_email_cc": pairs(mail.cc) or False,
            "message_id": message_id,
            "mail_drop_key": message_id,
            "parent_id": parent.id,
            "record_company_id": self._mail_get_companies(default=self.env.company)[self.id].id,
            "attachment_ids": [(4, attachment.id) for attachment in attachments],
        }

    def _mail_drop_summary(self, filename, mail, content):
        lines = [self.env._("%(file)s was added to the log.", file=filename)]
        if content.removed_images:
            lines.append(self.env._("Signature images left out: %s", content.removed_images))
        if content.removed_quotes:
            lines.append(self.env._("Quoted passages already in the log left out: %s",
                                    content.removed_quotes))
        if "ole_object" in mail.warnings or "attachment_without_data" in mail.warnings:
            lines.append(self.env._(
                "Attention: embedded Outlook objects could not be extracted. Please check the original."))
        if "body_truncated" in mail.warnings or "rtf_unreadable" in mail.warnings:
            lines.append(self.env._(
                "Attention: the formatted text could not be read completely. Please check the original."))
        return "\n".join(lines)
