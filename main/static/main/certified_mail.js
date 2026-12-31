for (const trigger of document.querySelectorAll("[data-mail-dialog]")) {
    const dialog = document.getElementById(trigger.dataset.mailDialog);
    trigger.addEventListener("click", () => {
        if (trigger.dataset.labelId) {
            dialog.querySelector("#lost-number").textContent = trigger.dataset.number;
            dialog.querySelector("[name=mark_lost]").value = trigger.dataset.labelId;
        }
        dialog.showModal();
    });
}

for (const cancel of document.querySelectorAll("[data-cancel-mail]")) {
    cancel.addEventListener("click", () => cancel.closest("dialog").close());
}

const sentDate = document.getElementById("id_psd_sent_date");
if (sentDate) {
    const shared = document.querySelector(".shared-date");
    const onClose = document.getElementById("close-mail");

    function updateMailOptions() {
        if (shared) {
            const confirm = shared.querySelector("input");
            shared.hidden = confirm.disabled = !sentDate.value || sentDate.value === shared.dataset.original;
            confirm.required = !shared.hidden;
            confirm.checked = false;
        }
        if (onClose) {
            onClose.hidden = Boolean(sentDate.value);
            const returnLabel = onClose.querySelector("input");
            if (returnLabel) returnLabel.disabled = onClose.hidden;
        }
    }

    sentDate.addEventListener("input", updateMailOptions);
    updateMailOptions();
}
