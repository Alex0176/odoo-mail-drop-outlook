# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    # Booleans are "keep ..." switches on purpose: an unchecked box removes the
    # system parameter, which must mean the default behaviour.
    mail_drop_keep_logos = fields.Boolean(
        "Keep signature images", config_parameter="mail_drop_outlook.keep_logos")
    mail_drop_keep_quotes = fields.Boolean(
        "Keep quoted history", config_parameter="mail_drop_outlook.keep_quotes")
    mail_drop_visibility = fields.Selection(
        [("note", "Internal (like a log note)"),
         ("comment", "Like a message (visible to portal users of the record)")],
        "Visibility of dropped e-mails", default="note",
        config_parameter="mail_drop_outlook.visibility")
    mail_drop_max_mb = fields.Integer(
        "Maximum e-mail file size (MB)", default=25,
        config_parameter="mail_drop_outlook.max_mb")
    mail_drop_max_attachments = fields.Integer(
        "Maximum attachments per e-mail", default=100,
        config_parameter="mail_drop_outlook.max_attachments")
    mail_drop_logo_max_kb = fields.Integer(
        "Signature image: up to KB", default=100,
        config_parameter="mail_drop_outlook.logo_max_kb")
    mail_drop_logo_max_width = fields.Integer(
        "Signature image: up to width (px)", default=600,
        config_parameter="mail_drop_outlook.logo_max_width")
    mail_drop_logo_max_height = fields.Integer(
        "Signature image: up to height (px)", default=250,
        config_parameter="mail_drop_outlook.logo_max_height")
    mail_drop_icon_max_px = fields.Integer(
        "Icons: up to (px)", default=48,
        config_parameter="mail_drop_outlook.icon_max_px")
    mail_drop_quote_min_chars = fields.Integer(
        "Quoted text: minimum characters", default=30,
        config_parameter="mail_drop_outlook.quote_min_chars")
