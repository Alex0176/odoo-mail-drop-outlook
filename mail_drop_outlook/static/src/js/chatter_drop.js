// License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import { AttachmentUploader } from "@mail/core/common/attachment_uploader_hook";

import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";

const MAIL_FILE = /\.(msg|eml)$/i;
const MAX_PENDING = 20;

// e-mails are imported one after the other, in the order they were dropped
let queue = Promise.resolve();
let pending = 0;

function readBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(",") + 1));
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(file);
    });
}

patch(AttachmentUploader.prototype, {
    uploadFile(file, options) {
        const thread = options?.thread || this.thread;
        // composer (outgoing message) and activity uploads stay plain files
        if (
            !MAIL_FILE.test(file.name) ||
            this.composer ||
            options?.activity ||
            !thread?.id ||
            thread.model === "discuss.channel"
        ) {
            return super.uploadFile(file, options);
        }
        const { orm, notification } = this.attachmentUploadService.env.services;
        if (pending >= MAX_PENDING) {
            notification.add(
                _t("Please add at most %s e-mails at once. %s was skipped.", MAX_PENDING, file.name),
                { type: "warning" }
            );
            return Promise.resolve();
        }
        const uploadAsFile = () => super.uploadFile(file, options);
        const importMail = async () => {
            const data = await readBase64(file);
            const result = await orm.call(thread.model, "mail_drop_import", [
                [thread.id],
                file.name,
                data,
            ]);
            const types = { imported: "success", duplicate: "warning", unreadable: "warning" };
            notification.add(result.message, { type: types[result.status] || "danger" });
            if (result.status === "unreadable") {
                await uploadAsFile();
            } else if (result.status === "imported") {
                await thread.fetchThreadData(["attachments", "messages"]);
            }
        };
        pending++;
        const done = queue.then(importMail).finally(() => pending--);
        queue = done.catch(() => {});
        return done;
    },
});
