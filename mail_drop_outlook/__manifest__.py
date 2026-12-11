# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "Drag & Drop Outlook E-Mails to the Chatter",
    "version": "19.0.1.0.0",
    "summary": "Drop .msg / .eml files on a record: they are logged as messages, "
               "without signature logos and known quoted history",
    "category": "Productivity/Discuss",
    "author": "Biricon IT Services GmbH",
    "license": "AGPL-3",
    "depends": ["mail"],
    "external_dependencies": {"python": ["olefile"]},
    "data": ["views/res_config_settings_views.xml"],
    "assets": {
        "web.assets_backend": [
            "mail_drop_outlook/static/src/js/chatter_drop.js",
        ],
    },
    "installable": True,
}
