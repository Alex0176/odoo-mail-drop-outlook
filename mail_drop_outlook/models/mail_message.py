# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class MailMessage(models.Model):
    _inherit = "mail.message"

    mail_drop_key = fields.Char(
        "Dropped E-Mail", readonly=True, copy=False,
        help="Message-ID of an e-mail file added by drag and drop.",
    )

    # one transaction per mail: the index also closes the race of two users
    _mail_drop_unique = models.UniqueIndex(
        "(model, res_id, mail_drop_key) WHERE mail_drop_key IS NOT NULL",
        "This e-mail is already in the log of this record.",
    )
