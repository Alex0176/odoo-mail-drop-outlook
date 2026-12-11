# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import base64

from markupsafe import Markup

from odoo.addons.mail.tests.common import MailCommon, mail_new_test_user
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from . import common, msg_builder as mb

LOGGER = "odoo.addons.mail_drop_outlook.models.mail_thread"

OLD_TEXT = "Hello Bob, the pump of line three is leaking since Friday morning. Can you send a technician?"
OLDER_TEXT = "Dear Alice, thank you for your order of the replacement seals, we ship them next week."
NEW_TEXT = "Our technician arrives on Tuesday at nine o'clock."


def outlook_header(sender, subject, label="Von"):
    german = label == "Von"
    return (
        '<div style="border:none;border-top:solid #E1E1E1 1.0pt;padding:3.0pt 0cm 0cm 0cm">'
        '<p class="MsoNormal"><b>%s:</b> %s &lt;x@example.com&gt;<br><b>%s:</b> Montag, 2. März 2026 10:15<br>'
        '<b>%s:</b> Bob Example<br><b>%s:</b> %s</p></div>'
        % ((label, sender) + (("Gesendet", "An", "Betreff") if german else ("Sent", "To", "Subject"))
           + (subject,))
    )


@tagged("post_install", "-at_install")
class TestImport(MailCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = mail_new_test_user(
            cls.env, login="drop_user", name="Drop User", email="drop@example.com",
            groups="base.group_user,base.group_partner_manager")
        cls.reader = mail_new_test_user(
            cls.env, login="drop_reader", name="Reader", email="reader@example.com",
            groups="base.group_user")
        cls.portal = mail_new_test_user(
            cls.env, login="drop_portal", name="Portal", email="portal@example.com",
            groups="base.group_portal")
        cls.follower = mail_new_test_user(
            cls.env, login="drop_follower", name="Follower", email="follower@example.com",
            groups="base.group_user", notification_type="email")
        cls.alice = cls.env["res.partner"].create(
            {"name": "Alice Example", "email": "alice@example.com"})
        cls.record = cls.env["res.partner"].create({"name": "Example Record"})
        cls.record.message_subscribe(
            partner_ids=(cls.follower.partner_id + cls.alice).ids,
            subtype_ids=(cls.env.ref("mail.mt_note") + cls.env.ref("mail.mt_comment")).ids)

    def drop(self, data, name="mail.eml", record=None, user=None):
        record = (record or self.record).with_user(user or self.user)
        return record.mail_drop_import(name, base64.b64encode(data).decode())

    def imported(self, data, name="mail.eml", record=None):
        result = self.drop(data, name, record)
        self.assertEqual(result["status"], "imported", result)
        return self.env["mail.message"].browse(result["message_id"])

    def log(self, body, **kwargs):
        return self.record.message_post(
            body=Markup(body), message_type="comment", subtype_xmlid="mail.mt_note", **kwargs)

    # ------------------------------------------------------------
    # basics, nothing is sent
    # ------------------------------------------------------------

    def test_msg_import_sends_nothing(self):
        partners = self.env["res.partner"].search_count([])
        followers = self.record.message_follower_ids
        counts = {m: self.env[m].search_count([]) for m in ("mail.mail", "mail.notification", "mail.followers")}
        data = mb.build_msg(
            subject="Leaking pump", message_id="<msg-1@example.com>",
            to=(("Bob", "bob@example.org"), ("Follower", "follower@example.com")),
            cc=(("New Person", "unknown@example.net"),),
            html=("<p>%s</p>" % OLD_TEXT).encode(),
            attachments=[mb.attachment("report.pdf", common.PDF, "application/pdf")])
        with self.mock_mail_gateway(), self.mock_mail_app():
            message = self.imported(data, "Leaking pump.msg")
        self.assertFalse(self._mails)
        self.assertFalse(self._new_mails)
        for model, count in counts.items():
            self.assertEqual(self.env[model].search_count([]), count, model)
        self.assertEqual(self.record.message_follower_ids, followers)
        self.assertEqual(self.env["res.partner"].search_count([]), partners, "no contact created")
        self.assertEqual(message.message_type, "email")
        self.assertEqual(message.subtype_id, self.env.ref("mail.mt_note"))
        self.assertEqual(message.subject, "Leaking pump")
        self.assertEqual(message.author_id, self.alice)
        self.assertIn("alice@example.com", message.email_from)
        self.assertEqual(str(message.date), "2026-03-02 09:15:00")
        self.assertEqual(message.message_id, "<msg-1@example.com>")
        self.assertIn(OLD_TEXT, message.body)
        self.assertFalse(message.partner_ids)
        self.assertIn("unknown@example.net", message.incoming_email_cc)
        self.assertEqual(message.attachment_ids.mapped("name"), ["report.pdf"])
        self.assertEqual(message.attachment_ids.raw, common.PDF)
        self.assertEqual((message.attachment_ids.res_model, message.attachment_ids.res_id),
                         ("res.partner", self.record.id))

    def test_duplicate(self):
        data = common.eml(html="<p>%s</p>" % OLD_TEXT)
        self.imported(data)
        count = len(self.record.message_ids)
        result = self.drop(data)
        self.assertEqual(result["status"], "duplicate")
        self.assertIn("already", result["message"])
        self.assertEqual(len(self.record.message_ids), count)
        other = self.env["res.partner"].create({"name": "Other Record"})
        self.imported(data, record=other)

    def test_duplicate_without_message_id(self):
        data = mb.build_msg(subject="Draft", body="A draft without any identifier at all.")
        message = self.imported(data, "a.msg")
        self.assertTrue(message.message_id.endswith("@mail-drop.invalid>"))
        self.assertEqual(self.drop(data, "b.msg")["status"], "duplicate")

    def test_threading_and_gateway_reply(self):
        first = self.imported(common.eml(message_id="<root@example.com>", html="<p>%s</p>" % OLD_TEXT))
        second = self.imported(common.eml(
            message_id="<child@example.com>", html="<p>%s</p>" % NEW_TEXT,
            headers=[("In-Reply-To", "<root@example.com>")]))
        self.assertEqual(second.parent_id, first)
        reply = common.eml(
            message_id="<reply@example.com>", text="reply via gateway",
            headers=[("References", "<child@example.com>")], to="catchall.nothing@example.org")
        with self.mock_mail_gateway():
            self.env["mail.thread"].message_process(None, reply)
        routed = self.env["mail.message"].search([("message_id", "=", "<reply@example.com>")])
        self.assertEqual((routed.model, routed.res_id), ("res.partner", self.record.id))

    # ------------------------------------------------------------
    # access, robustness, limits
    # ------------------------------------------------------------

    def test_access(self):
        data = common.eml()
        for user in (self.reader, self.portal):
            with self.assertRaises(AccessError):
                self.drop(data, user=user)
        self.assertFalse(self.record.message_ids.filtered("mail_drop_key"))

    @mute_logger(LOGGER)
    def test_defective_files(self):
        count = len(self.record.message_ids)
        attachments = self.env["ir.attachment"].search_count([])
        for name, data in (("a.msg", b"garbage"), ("b.eml", b""), ("c.msg", mb.build_msg()[:700]),
                           ("d.eml", b"\x00\x01" * 100)):
            result = self.drop(data, name)
            self.assertEqual(result["status"], "unreadable", name)
        with self.assertRaises(UserError):
            self.record.with_user(self.user).mail_drop_import("x.eml", "not base64 !!")
        self.assertEqual(len(self.record.message_ids), count)
        self.assertEqual(self.env["ir.attachment"].search_count([]), attachments)

    def test_limits(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("mail_drop_outlook.max_attachments", 2)
        data = common.eml(files=[("%s.pdf" % i, common.PDF, "application/pdf") for i in range(3)])
        self.assertEqual(self.drop(data)["status"], "rejected")
        params.set_param("mail_drop_outlook.max_mb", 1)
        self.assertEqual(self.drop(b"x" * (1024 * 1024 + 10))["status"], "rejected")
        self.assertFalse(self.record.message_ids.filtered("mail_drop_key"))

    def test_sanitized(self):
        message = self.imported(common.eml(
            html='<p onclick="alert(1)">Hello there</p><script>alert(2)</script>'
                 '<style>p {color: red}</style><a href="javascript:alert(3)">x</a>'
                 '<iframe src="https://example.com"></iframe><form><input name="a"></form>'))
        body = str(message.body)
        for forbidden in ("onclick", "<script", "javascript:", "<iframe", "<form", "<style", "alert(2)"):
            self.assertNotIn(forbidden, body)
        self.assertIn("Hello there", body)

    def test_html_attachment_is_not_served_as_html(self):
        message = self.imported(common.eml(files=[("page.html", b"<script>x()</script>", "text/html")]))
        self.assertEqual(message.attachment_ids.mimetype, "text/plain")

    def test_nested_message(self):
        inner = mb.embedded("Inner", subject="Original complaint", body=OLD_TEXT)
        message = self.imported(mb.build_msg(body="Please see the attached mail.", attachments=[inner]), "a.msg")
        self.assertEqual(message.attachment_ids.mapped("name"), ["Original complaint.eml"])
        self.assertNotIn("pump", message.body)
        # the attached mail can itself be added
        other = self.imported(message.attachment_ids.raw, "Original complaint.eml")
        self.assertIn("pump of line three", other.body)

    def test_rtf_only_msg(self):
        message = self.imported(mb.build_msg(
            rtf=mb.mela_rtf(mb.html_rtf("<html><body><p>Straße <b>fett</b> €</p></body></html>"))), "r.msg")
        self.assertIn("Straße <b>fett</b> €", message.body)

    # ------------------------------------------------------------
    # signature images
    # ------------------------------------------------------------

    def _signed(self, message_id, extra_html="", inline=()):
        return common.eml(
            message_id=message_id,
            html="<p>See the screenshot:</p><p><img src='cid:shot@x'></p>%s%s" % (extra_html, common.SIGNATURE),
            inline=[("shot@x", common.SCREENSHOT), ("logo@x", common.LOGO), ("seal@x", common.SEAL)]
            + list(inline),
            files=[("invoice.pdf", common.PDF, "application/pdf")])

    def test_logos_removed_screenshots_kept(self):
        message = self.imported(self._signed("<s1@example.com>"))
        self.assertEqual(sorted(message.attachment_ids.mapped("name")), ["invoice.pdf", "shot.png"])
        shot = message.attachment_ids.filtered(lambda a: a.name == "shot.png")
        self.assertIn('/web/image/%s?access_token=%s' % (shot.id, shot.access_token), message.body)
        self.assertIn('data-attachment-id="%s"' % shot.id, message.body)
        self.assertEqual(message.body.count("<img"), 1)
        self.assertIn("Mit freundlichen Grüßen", message.body, "only the images go")
        self.assertEqual(self.env["ir.attachment"].search_count(
            [("res_model", "=", "res.partner"), ("res_id", "=", self.record.id)]), 2)

    def test_conservative_images(self):
        # small screenshot in the text, large photo below the signature,
        # and a greeting which is not followed by a signature
        html = (
            "<p>Error box:</p><img src='cid:small@x'><p>Thanks</p><img src='cid:small2@x'>"
            + common.SIGNATURE + "<img src='cid:shot@x'>"
        )
        message = self.imported(common.eml(html=html, inline=[
            ("small@x", common.SMALL_SHOT), ("small2@x", common.png(300, 90)),
            ("shot@x", common.SCREENSHOT), ("logo@x", common.LOGO), ("seal@x", common.SEAL)]))
        self.assertEqual(sorted(message.attachment_ids.mapped("name")),
                         ["shot.png", "small.png", "small2.png"])

    def test_signature_markers_and_icons(self):
        html = ("<p>Text</p><img src='cid:icon@x'><div id='Signature'><img src='cid:logo@x'></div>"
                "<p><a name='_MailAutoSig'>Alice</a></p><img src='cid:seal@x'>")
        message = self.imported(common.eml(html=html, inline=[
            ("icon@x", common.ICON), ("logo@x", common.LOGO), ("seal@x", common.SEAL)]))
        self.assertFalse(message.attachment_ids)
        self.assertNotIn("<img", message.body)

    def test_repeated_image_on_record(self):
        # without any signature marker the logo is kept the first time only
        def mail(mid):
            return common.eml(message_id=mid, html="<p>Hi</p><img src='cid:logo@x'>",
                              inline=[("logo@x", common.LOGO)])
        self.assertEqual(len(self.imported(mail("<a@example.com>")).attachment_ids), 1)
        self.assertFalse(self.imported(mail("<b@example.com>")).attachment_ids)

    def test_keep_logos_setting(self):
        self.env["res.config.settings"].create({"mail_drop_keep_logos": True}).execute()
        message = self.imported(self._signed("<k@example.com>"))
        self.assertEqual(len(message.attachment_ids), 4)

    def test_msg_inline_images(self):
        data = mb.build_msg(
            html=("<p>Look</p><img src='cid:shot@x'>" + common.SIGNATURE).encode(),
            attachments=[
                mb.attachment("image001.png", common.SCREENSHOT, "image/png", cid="shot@x", hidden=True),
                mb.attachment("image002.png", common.LOGO, "image/png", cid="logo@x", hidden=True),
                mb.attachment("image003.png", common.SEAL, "image/png", cid="seal@x", hidden=True),
                mb.attachment("photo.png", common.LOGO, "image/png")])
        message = self.imported(data, "a.msg")
        self.assertEqual(sorted(message.attachment_ids.mapped("name")), ["image001.png", "photo.png"],
                         "a real attachment stays even if it looks like a logo")

    def test_data_uri_image(self):
        uri = "data:image/png;base64,%s" % base64.b64encode(common.LOGO).decode()
        message = self.imported(common.eml(html="<p>x</p>%s<img src='%s' width='220'>" % (
            "<div class='gmail_signature'>", uri) + "</div>"))
        self.assertFalse(message.attachment_ids)

    # ------------------------------------------------------------
    # quoted history
    # ------------------------------------------------------------

    def assertTrimmed(self, message, kept, gone):
        body = str(message.body)
        for text in kept:
            self.assertIn(text, body)
        for text in gone:
            self.assertNotIn(text, body)

    def test_outlook_html_known_and_unknown(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        html = ("<p>%s</p>" % NEW_TEXT + outlook_header("Alice", "Pump") + "<p>%s</p>" % OLD_TEXT)
        message = self.imported(common.eml(message_id="<o1@example.com>", html=html))
        self.assertTrimmed(message, [NEW_TEXT, "left out"], ["leaking", "Gesendet", "Betreff"])
        # same mail on a record which does not know the old text: all stays
        other = self.env["res.partner"].create({"name": "Other Record"})
        message = self.imported(common.eml(message_id="<o1@example.com>", html=html), record=other)
        self.assertTrimmed(message, [NEW_TEXT, "leaking", "Gesendet"], ["left out"])

    def test_multi_level_only_known_part_removed(self):
        self.log("<p>%s</p>" % OLDER_TEXT)
        html = ("<p>%s</p>" % NEW_TEXT
                + outlook_header("Alice", "Pump", "From") + "<p>%s</p>" % OLD_TEXT
                + outlook_header("Bob", "Seals", "From") + "<p>%s</p>" % OLDER_TEXT)
        message = self.imported(common.eml(html=html))
        self.assertTrimmed(message, [NEW_TEXT, "leaking", "Alice"], ["replacement seals", "Seals"])

    def test_multi_level_middle_unknown(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        html = ("<p>%s</p>" % NEW_TEXT
                + outlook_header("Alice", "Pump") + "<p>%s</p>" % OLD_TEXT
                + outlook_header("Bob", "Seals") + "<p>%s</p>" % OLDER_TEXT)
        message = self.imported(common.eml(html=html))
        self.assertTrimmed(message, [NEW_TEXT, "replacement seals", "Seals"], ["leaking", "Pump"])

    def test_changed_quote_is_kept(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        # the sender answered inside the quoted text
        changed = OLD_TEXT.replace("morning.", "morning. [Bob: which one?]")
        html = "<p>%s</p>%s<p>%s</p>" % (NEW_TEXT, outlook_header("Alice", "Pump"), changed)
        self.assertTrimmed(self.imported(common.eml(html=html)), [NEW_TEXT, "which one"], ["left out"])

    def test_text_original_message(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        wrapped = OLD_TEXT.replace(" since ", "\nsince ")
        for number, separator in enumerate(("-----Ursprüngliche Nachricht-----", "-----Original Message-----")):
            text = "%s %s\n\n%s\nVon: Alice <alice@example.com>\nGesendet: Montag, 2. März 2026\nAn: Bob\n" \
                   "Betreff: Pump\n\n%s\n" % (NEW_TEXT, number, separator, wrapped)
            other = self.env["res.partner"].create({"name": "R%s" % number})
            other.message_post(body=Markup("<div>%s</div>") % OLD_TEXT)
            message = self.imported(common.eml(text=text), record=other)
            self.assertTrimmed(message, [NEW_TEXT[:20]], ["leaking", "Gesendet", "-----"])

    def test_text_angle_quotes(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        text = ("%s\n\nOn Mon, 2 Mar 2026 at 10:15, Alice Example\n<alice@example.com> wrote:\n"
                "> %s\n> %s\n\nPS: bring the manual along." % (NEW_TEXT, OLD_TEXT[:45], OLD_TEXT[45:]))
        message = self.imported(common.eml(text=text))
        self.assertTrimmed(message, ["Tuesday", "PS: bring the manual"], ["leaking", "wrote"])

    def test_german_wrote_and_blockquote(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        html = ("<p>%s</p><p>Am 02.03.2026 um 10:15 schrieb Alice Example:</p>"
                "<blockquote type='cite'><p>%s</p></blockquote>" % (NEW_TEXT, OLD_TEXT))
        self.assertTrimmed(self.imported(common.eml(html=html)), ["Tuesday"], ["leaking", "schrieb"])

    def test_gmail_quote_chain(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        self.log("<p>%s</p>" % OLDER_TEXT)
        html = (
            "<div dir='ltr'>%s</div><div class='gmail_quote'><div dir='ltr' class='gmail_attr'>"
            "On Mon, Mar 2, 2026 at 10:15 AM Alice &lt;alice@example.com&gt; wrote:<br></div>"
            "<blockquote class='gmail_quote'><div>%s</div><div class='gmail_quote'>"
            "<div class='gmail_attr'>On Sun, Mar 1, 2026 Bob &lt;bob@example.org&gt; wrote:<br></div>"
            "<blockquote class='gmail_quote'><div>%s</div></blockquote></div></blockquote></div>"
            % (NEW_TEXT, OLD_TEXT, OLDER_TEXT))
        message = self.imported(common.eml(html=html))
        self.assertTrimmed(message, ["Tuesday"], ["leaking", "replacement seals", "wrote"])
        self.assertNotIn("<blockquote", message.body)

    def test_chain_imported_in_order(self):
        first = common.eml(message_id="<c1@example.com>", html="<p>%s</p>%s" % (OLD_TEXT, common.SIGNATURE))
        self.imported(first)
        second = common.eml(message_id="<c2@example.com>", html="<p>%s</p>%s<p>%s</p>%s" % (
            NEW_TEXT, outlook_header("Alice", "Pump"), OLD_TEXT, common.SIGNATURE))
        self.assertTrimmed(self.imported(second), ["Tuesday"], ["leaking", "Tel."])

    def test_quote_of_mail_sent_by_odoo_with_signature(self):
        self.user.signature = Markup("<p>Drop User<br>Example Support Team</p>")
        self.record.with_user(self.user).message_post(
            body=Markup("<p>%s</p>" % OLDER_TEXT), message_type="comment", subtype_xmlid="mail.mt_note")
        html = ("<p>%s</p>%s<p>%s</p><p>Drop User<br>Example Support Team</p>"
                % (NEW_TEXT, outlook_header("Drop User", "Seals"), OLDER_TEXT))
        self.assertTrimmed(self.imported(common.eml(html=html)), ["Tuesday"], ["replacement seals"])

    def test_forward_unknown_and_short_quotes_kept(self):
        self.log("<p>ok thanks</p>")
        html = "<p>fyi</p>" + outlook_header("Alice", "Short") + "<p>ok thanks</p>"
        self.assertTrimmed(self.imported(common.eml(html=html)), ["ok thanks", "Short"], ["left out"])

    def test_text_without_quote_header_is_never_removed(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        message = self.imported(common.eml(html="<p>%s</p><p>%s</p>" % (OLD_TEXT, NEW_TEXT)))
        self.assertTrimmed(message, ["leaking", "Tuesday"], ["left out"])

    def test_image_only_in_removed_quote_is_not_lost(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        html = ("<p>%s</p>%s<p>%s</p><img src='cid:shot@x'><img src='cid:logo@x'>%s" % (
            NEW_TEXT, outlook_header("Alice", "Pump"), OLD_TEXT, ""))
        message = self.imported(common.eml(
            html=html.replace("<img src='cid:logo@x'>", "<img src='cid:icon@x'>"),
            inline=[("shot@x", common.SCREENSHOT), ("icon@x", common.ICON)]))
        self.assertTrimmed(message, ["Tuesday"], ["leaking", "<img"])
        self.assertEqual(message.attachment_ids.mapped("name"), ["shot.png"])

    def test_keep_quotes_setting(self):
        self.log("<p>%s</p>" % OLD_TEXT)
        self.env["res.config.settings"].create({"mail_drop_keep_quotes": True}).execute()
        html = "<p>%s</p>%s<p>%s</p>" % (NEW_TEXT, outlook_header("Alice", "Pump"), OLD_TEXT)
        self.assertTrimmed(self.imported(common.eml(html=html)), ["leaking"], ["left out"])

    def test_visibility_setting(self):
        self.env["res.config.settings"].create({"mail_drop_visibility": "comment"}).execute()
        with self.mock_mail_gateway():
            message = self.imported(common.eml())
        self.assertFalse(self._mails)
        self.assertFalse(message.notification_ids)
        self.assertEqual(message.subtype_id, self.env.ref("mail.mt_comment"))
