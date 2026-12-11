# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import time
from datetime import datetime

from odoo.tests import BaseCase, tagged

from ..tools import content, rtf
from ..tools.eml_parser import parse_eml
from ..tools.images import Rules
from ..tools.lines import match_key
from ..tools.msg_parser import parse_msg
from ..tools.parsed import Limits, Mail, MailRejected, MailUnreadable
from . import common, msg_builder as mb


@tagged("post_install", "-at_install")
class TestParsers(BaseCase):

    def test_msg_unicode_html(self):
        data = mb.build_msg(
            subject="Grüße – Zürich €", to=(("Bob", "bob@example.org"),),
            cc=(("Carol", "carol@example.org"),), message_id="<u1@example.com>",
            html="<p>Fröhliche Grüße 😀</p>".encode(), sender_ex=True,
            attachments=[mb.attachment("Angebot.pdf", common.PDF, "application/pdf"),
                         mb.attachment("image001.png", common.LOGO, "image/png", cid="logo@x")])
        mail = parse_msg(data, Limits())
        self.assertEqual(mail.subject, "Grüße – Zürich €")
        self.assertEqual(mail.from_email, "alice@example.com")
        self.assertEqual(mail.to, [("Bob", "bob@example.org")])
        self.assertEqual(mail.cc, [("Carol", "carol@example.org")])
        self.assertEqual(mail.date, datetime(2026, 3, 2, 9, 15))
        self.assertEqual(mail.message_id, "<u1@example.com>")
        self.assertIn("Fröhliche Grüße 😀", mail.html)
        self.assertEqual([a.name for a in mail.attachments], ["Angebot.pdf", "image001.png"])
        self.assertEqual(mail.attachments[0].data, common.PDF)
        self.assertEqual(mail.attachments[1].cid, "logo@x")

    def test_msg_big_stream_and_transport_headers(self):
        data = mb.build_msg(
            sender=("Alice", ""), sender_ex=True, body="text only",
            headers="From: Alice Example <alice@example.com>\r\n"
                    "Message-ID: <hdr@example.com>\r\nReferences: <r1@example.com>\r\n",
            attachments=[mb.attachment("big.png", common.png(200, 200, noise=True), "image/png")])
        mail = parse_msg(data, Limits())
        self.assertEqual(mail.from_email, "alice@example.com")
        self.assertEqual(mail.message_id, "<hdr@example.com>")
        self.assertEqual(mail.references, "<r1@example.com>")
        self.assertEqual(mail.attachments[0].data, common.png(200, 200, noise=True))

    def test_msg_rtf_encapsulated_html(self):
        html = '<html><body><p class="a">Grüße {mit} Klammern \\ € 😀</p><img src="cid:logo@x"></body></html>'
        mail = parse_msg(mb.build_msg(body="fallback", rtf=mb.mela_rtf(mb.html_rtf(html))), Limits())
        self.assertIn('<p class="a">Grüße {mit} Klammern \\ € ', mail.html)
        self.assertIn('<img src="cid:logo@x">', mail.html)
        self.assertNotIn("Arial", mail.html)

    def test_lzfu(self):
        # compressed with dictionary back references (MS-OXRTFCP)
        data = bytes.fromhex(
            "31000000380000004c5a467522ec9a8603000a007263706731323542320af32068656c090020"
            "a27705b06c642c0eba7d0a80011070")
        self.assertEqual(rtf.decompress(data),
                         b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world, hello world}\r\n")

    def test_msg_embedded_message(self):
        inner = mb.embedded("Inner", subject="Inner mail", body="inner text",
                            message_id="<inner@example.com>",
                            attachments=[mb.attachment("a.pdf", common.PDF, "application/pdf")])
        mail = parse_msg(mb.build_msg(body="see attached", attachments=[inner]), Limits())
        self.assertEqual(len(mail.attachments), 1)
        part = mail.attachments[0]
        self.assertEqual((part.name, part.mimetype), ("Inner mail.eml", "message/rfc822"))
        nested = parse_eml(part.data, Limits())
        self.assertEqual(nested.subject, "Inner mail")
        self.assertEqual([a.name for a in nested.attachments], ["a.pdf"])

    def test_limits(self):
        data = mb.build_msg(attachments=[mb.attachment("a%d.txt" % i, b"x") for i in range(4)])
        with self.assertRaises(MailRejected):
            parse_msg(data, Limits(max_attachments=3))
        deep = mb.embedded("d", subject="d", body="x")
        for _ in range(4):
            deep = mb.embedded("d", subject="d", body="x", attachments=[deep])
        with self.assertRaises(MailRejected):
            parse_msg(mb.build_msg(attachments=[deep]), Limits(max_depth=3))

    def test_defective(self):
        good = mb.build_msg(body="x" * 5000)
        for data in (b"", b"garbage", good[:600], good[:1500], b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\xff" * 2000,
                     mb.write_cfb({"Workbook": b"not a mail"})):
            with self.assertRaises(MailUnreadable):
                parse_msg(data, Limits())
        for data in (b"", b"just some text\n", b"\x00\x01\x02" * 50):
            with self.assertRaises(MailUnreadable):
                parse_eml(data, Limits())

    def test_eml(self):
        nested = common.eml(subject="Forwarded", message_id="<in@example.com>")
        from email import message_from_bytes, policy
        from email.message import EmailMessage
        outer = message_from_bytes(common.eml(
            html="<p>Hi</p><img src='cid:logo@x'>", inline=[("logo@x", common.LOGO)],
            files=[("doc.pdf", common.PDF, "application/pdf")]), policy=policy.default)
        wrapper = EmailMessage()
        wrapper.set_content(message_from_bytes(nested, policy=policy.default))
        outer.attach(wrapper)
        mail = parse_eml(outer.as_bytes(), Limits())
        self.assertIn("<p>Hi</p>", mail.html)
        self.assertEqual([a.name for a in mail.attachments],
                         ["logo.png", "doc.pdf", "Forwarded.eml"])
        self.assertTrue(mail.attachments[0].inline)
        self.assertFalse(mail.attachments[1].inline)

    def test_hostile_text_is_processed_quickly(self):
        history = [match_key("x" * 100)]
        samples = [
            "<mailto:" * 100000,
            "From: " + "Sent: To: " * 100000,
            "On " + "wrote " * 100000,
            "a\n" * 60000,
            "From: a\nSent: b\nSubject: c\n" + "> quoted line of text\n" * 20000,
        ]
        for text in samples:
            start = time.monotonic()
            content.build(Mail(text=text), history, set(), Rules())
            self.assertLess(time.monotonic() - start, 10, text[:20])
