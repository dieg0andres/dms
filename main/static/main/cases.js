(() => {
    const same = document.getElementById("id_policyholder_is_patient");
    const policyholder = document.getElementById("policyholder-name");
    const charge = document.getElementById("id_provider_charge");
    const paid = document.getElementById("id_amount_paid");
    const balance = document.getElementById("balance");
    const cap = Math.round(Number(balance.dataset.cap) * 100);
    const dollars = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
    const loss = document.getElementById("id_date_of_loss");
    const start = document.getElementById("id_service_start");
    const end = document.getElementById("id_service_end");

    // Reassigning a date's own min while typing can reset the year in Chrome.
    function linkMinimumDate(source, target) {
        function update() {
            target.min = source.value;
        }
        source.addEventListener("input", update);
        update();
    }

    function updatePolicyholder() {
        policyholder.hidden = same.checked;
        for (const field of policyholder.querySelectorAll("input")) {
            field.disabled = same.checked;
            field.required = !same.checked && !field.name.endsWith("middle_name");
        }
    }

    function updateBalance() {
        if (!charge.validity.valid || !paid.validity.valid) {
            balance.value = "—";
            return;
        }
        const billedCents = Math.round(charge.valueAsNumber * 100);
        const paidCents = Math.round(paid.valueAsNumber * 100);
        const benefits = Math.round(Number(balance.dataset.benefits) * 100);
        const cents = Math.max(0, Math.min(cap, billedCents) - paidCents - benefits);
        balance.value = dollars.format(cents / 100);
    }

    same.addEventListener("change", updatePolicyholder);
    charge.addEventListener("input", updateBalance);
    paid.addEventListener("input", updateBalance);
    if (start.hasAttribute("data-new-case")) linkMinimumDate(loss, start);
    linkMinimumDate(start, end);
    updatePolicyholder();
    updateBalance();
})();

for (const picker of document.querySelectorAll(".document-picker")) {
    const input = picker.querySelector("input");
    const label = picker.querySelector("label");
    const selection = picker.querySelector(".selection");
    const clear = picker.querySelector(".clear-file");
    const remove = picker.querySelector(".delete-document");
    function showSelection() {
        selection.textContent = input.files[0]?.name || "";
        clear.hidden = !input.files.length;
        if (remove) remove.hidden = Boolean(input.files.length);
    }
    input.classList.add("sr-only");
    label.hidden = false;
    input.addEventListener("change", showSelection);
    clear.addEventListener("click", () => {
        input.value = "";
        showSelection();
        input.focus();
    });
    showSelection();
}

const deleteDialog = document.getElementById("delete-document-dialog");
if (deleteDialog) {
    const cancel = deleteDialog.querySelector(".secondary");
    const confirm = deleteDialog.querySelector(".destructive");
    const error = deleteDialog.querySelector("[role=alert]");
    let selected;

    for (const button of document.querySelectorAll(".delete-document")) {
        button.addEventListener("click", () => {
            selected = button;
            const row = button.closest(".document-row");
            deleteDialog.querySelector(".delete-details strong").textContent = button.dataset.kind;
            deleteDialog.querySelector(".delete-details span").textContent = row.querySelector(".document-file a").textContent;
            error.hidden = true;
            confirm.disabled = false;
            deleteDialog.showModal();
        });
    }
    cancel.addEventListener("click", () => deleteDialog.close());
    deleteDialog.addEventListener("cancel", event => {
        if (cancel.disabled) event.preventDefault();
    });

    confirm.addEventListener("click", async () => {
        cancel.disabled = confirm.disabled = true;
        error.hidden = true;
        let stale = false;
        try {
            // Submit only the saved attachment. Keep all unsaved case edits in place.
            const response = await fetch(selected.dataset.url, {
                method: "POST",
                headers: {"X-CSRFToken": selected.form.elements.csrfmiddlewaretoken.value},
                body: new URLSearchParams({revision: selected.dataset.revision}),
            });
            if (response.status === 204 && !response.redirected) {
                const row = selected.closest(".document-row");
                row.querySelector(".document-file").remove();
                row.querySelector(".document-picker label span").textContent = "Choose file";
                row.querySelector(".document-status").textContent = "Document deleted.";
                deleteDialog.close();
                selected.remove();
                row.querySelector("input[type=file]").focus({preventScroll: true});
                return;
            }
            stale = response.status === 404 || response.status === 409;
            if (stale) {
                error.textContent = "The case or document changed. Reload the case to see its status and current files.";
            } else if (response.redirected || response.status === 403) {
                error.textContent = "Check your case editing access and reload the page.";
            } else {
                error.textContent = "Could not delete this document. Please try again.";
            }
        } catch {
            error.textContent = "Could not confirm deletion. Check your connection and reload the case.";
        } finally {
            cancel.disabled = false;
            confirm.disabled = stale;
        }
        error.hidden = false;
    });
}
