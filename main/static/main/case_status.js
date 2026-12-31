(() => {
    const dialog = document.querySelector(".status-dialog");
    const trigger = document.querySelector("[data-open-status]");
    const fields = dialog.querySelector("fieldset");

    function showReasonFields() {
        const choice = fields.querySelector("input[name=reason]:checked")?.value;
        for (const row of fields.querySelectorAll("[data-choice]")) {
            const input = row.querySelector("input, textarea");
            row.hidden = input.disabled = row.dataset.choice !== choice;
            input.required = !row.hidden;
        }
    }

    function openDialog() {
        if (fields) {
            // The closure fields share the edit form so pending edits and files
            // are submitted together. Cancel leaves a normal Save unchanged.
            if (!trigger.form.reportValidity()) return;
            const form = trigger.form.elements;
            document.getElementById("close-patient").textContent = [
                form.patient_first_name, form.patient_middle_name, form.patient_last_name,
            ].map(field => field.value.trim()).filter(Boolean).join(" ");
            document.getElementById("close-balance").textContent = form.balance.value;
            fields.disabled = false;
            showReasonFields();
        }
        dialog.showModal();
        dialog.querySelector('[aria-invalid="true"]:not(:disabled)')?.focus();
    }

    trigger.addEventListener("click", openDialog);
    dialog.querySelector("[data-cancel-status]").addEventListener("click", () => {
        if (fields) fields.disabled = true;
        dialog.close();
    });
    if (fields) {
        fields.addEventListener("change", showReasonFields);
        dialog.addEventListener("cancel", () => { fields.disabled = true; });
        if (dialog.hasAttribute("data-show-errors")) openDialog();
    }
})();
