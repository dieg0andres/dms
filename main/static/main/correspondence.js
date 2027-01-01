(() => {
    function showEntry() {
        const entry = document.getElementById(location.hash.slice(1));
        if (entry?.classList.contains("correspondence-entry")) {
            entry.open = true;
            entry.scrollIntoView();
        }
    }

    function reloadEntry(id) {
        history.replaceState(null, "", "#" + id);
        location.reload();
    }

    window.addEventListener("hashchange", showEntry);
    window.addEventListener("pageshow", () => requestAnimationFrame(showEntry));
    // Clicking the same document link twice doesn't trigger another hashchange.
    for (const link of document.querySelectorAll('#documents a[href*="#correspondence-"]')) {
        link.addEventListener("click", () => {
            if (link.hash === location.hash) showEntry();
        });
    }

    const dialog = document.getElementById("log-correspondence");
    if (!dialog) return;
    const form = dialog.querySelector("form");
    const fields = form.querySelector("#entry-fields");
    const sender = form.elements.sender;
    const other = form.querySelector("#other-sender");
    const notes = form.querySelector("#entry-notes");
    const payments = paymentEditor(form);
    const error = form.querySelector("[role=alert]");
    const submit = form.querySelector('[type="submit"]');
    const picker = form.elements.attachments;
    const selection = form.querySelector(".file-selection");
    const files = [];
    let destination, correction;

    function showSender() {
        if (!fields.disabled) payments.senderChanged();
        const required = sender.value === "other";
        other.hidden = form.elements.other_sender.disabled = !required;
        form.elements.other_sender.required = required;
        if (required) form.elements.other_sender.focus();
    }

    function showFiles() {
        selection.replaceChildren();
        error.hidden = true;
        files.forEach((file, index) => {
            const row = document.createElement("li");
            const name = document.createElement("span");
            name.textContent = file.name;
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "remove-row";
            remove.textContent = "Remove";
            remove.setAttribute("aria-label", "Remove " + file.name);
            remove.addEventListener("click", () => {
                files.splice(index, 1);
                showFiles();
                picker.focus();
            });
            row.append(name, remove);
            selection.append(row);
        });
        submit.disabled = fields.disabled && !correction && !files.length;
    }

    for (const button of document.querySelectorAll("[data-log]")) {
        button.addEventListener("click", () => {
            form.reset();
            const attach = button.dataset.attach;
            correction = button.dataset.payment && JSON.parse(document.getElementById(button.dataset.payment).textContent);
            destination = attach || button.dataset.url || form.action;
            fields.disabled = fields.hidden = notes.disabled = notes.hidden = Boolean(attach || correction);
            picker.disabled = picker.closest(".attach-box").hidden = Boolean(correction);
            dialog.querySelector("h2").textContent = correction ? button.textContent.trim()
                : attach ? "Add attachments" : "Log correspondence";
            const context = dialog.querySelector("[data-entry-context]");
            context.hidden = !attach && !correction;
            if (!context.hidden) context.textContent = button.closest("details").querySelector(".entry-source").innerText;
            submit.textContent = correction ? "Save payment" : attach ? "Save attachments" : "Save correspondence";
            dialog.querySelector(".received-date").hidden = Boolean(attach || correction);
            const now = new Date();
            dialog.querySelector(".received-date strong").textContent = now.toLocaleDateString("en-US", {
                timeZone: "America/New_York", month: "short", day: "numeric", year: "numeric",
            });
            form.elements.correspondence_date.value = now.toLocaleDateString("sv-SE", {timeZone: "America/New_York"});
            form.querySelector(".payment-question").hidden = false;
            payments.reset(correction);
            showSender();
            files.length = 0;
            showFiles();
            dialog.showModal();
            dialog.scrollTop = 0;
        });
    }
    sender.addEventListener("change", showSender);
    picker.addEventListener("change", () => {
        // Append repeated selections and allow removing any one file before saving.
        files.push(...picker.files);
        picker.value = "";
        showFiles();
        dialog.scrollTop = dialog.scrollHeight;
    });
    form.querySelector("[data-cancel]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => {
        if (form.inert) event.preventDefault();
    });

    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (form.inert) return;
        const body = new FormData(form);
        if (correction) {
            body.set("action", "correct");
            body.set("revision", correction.revision);
        }
        body.delete("attachments");
        for (const file of files) body.append("attachments", file);
        error.hidden = true;
        form.inert = true;
        try {
            const response = await fetch(destination, {method: "POST", body});
            if (response.redirected || response.status === 403) {
                throw new Error("Check your case access and reload the page.");
            }
            if (response.status === 413) throw new Error("Choose fewer or smaller files and try again.");
            const result = await response.json();
            if (!response.ok) throw new Error(result.error);
            if (correction && !payments.includesCurrentCase()) {
                location.assign(result.owner + "#correspondence-" + result.entry);
                return;
            }
            reloadEntry("correspondence-" + result.entry);
        } catch (failure) {
            form.inert = false;
            error.textContent = failure.name === "Error" && failure.message
                ? failure.message : "Could not confirm the save. Check the case before trying again.";
            error.hidden = false;
            dialog.scrollTop = dialog.scrollHeight;
        }
    });

    const voidDialog = document.getElementById("void-payment");
    const voidForm = voidDialog.querySelector("form");
    const voidError = voidForm.querySelector("[role=alert]");
    for (const button of document.querySelectorAll("[data-void]")) {
        button.addEventListener("click", () => {
            const payment = JSON.parse(document.getElementById(button.dataset.void).textContent);
            voidForm.reset();
            voidError.hidden = true;
            voidForm.dataset.url = button.dataset.url;
            voidForm.elements.revision.value = payment.revision;
            const cases = payment.rows.map(row => row.number).join(", ");
            voidForm.querySelector("p").textContent =
                "Reverse $" + payment.total + " across " + cases + "? Correspondence and files will be kept.";
            voidDialog.showModal();
        });
    }
    voidForm.querySelector(".secondary").addEventListener("click", () => voidDialog.close());
    voidForm.addEventListener("submit", async event => {
        event.preventDefault();
        if (voidForm.inert) return;
        voidForm.inert = true;
        try {
            const response = await fetch(voidForm.dataset.url, {method: "POST", body: new FormData(voidForm)});
            const data = await response.json();
            if (!response.ok) throw new Error(data.error);
            reloadEntry("correspondence-" + data.entry);
        } catch (failure) {
            voidForm.inert = false;
            voidError.textContent = failure.name === "Error" ? failure.message : "Reload to verify the payment status.";
            voidError.hidden = false;
        }
    });

    for (const button of document.querySelectorAll(".correspondence-entry .delete-document")) {
        button.addEventListener("click", async () => {
            const entry = button.closest("details");
            const status = entry.querySelector("[role=alert]");
            const name = button.closest(".document-row").querySelector(".document-file a").textContent;
            const scope = entry.querySelector("[data-shared]") ? " on all linked cases" : "";
            if (!confirm("Delete “" + name + "” from Correspondence and Documents" + scope + "? The entry will be kept.")) return;
            status.hidden = true;
            button.disabled = true;
            try {
                const response = await fetch(button.dataset.url, {
                    method: "POST",
                    headers: {"X-CSRFToken": form.elements.csrfmiddlewaretoken.value},
                    body: new URLSearchParams({revision: button.dataset.revision}),
                });
                if (response.status !== 204) throw new Error();
                reloadEntry(entry.id);
            } catch {
                button.disabled = false;
                status.textContent = "Could not confirm deletion. Reload the case to check the saved attachments.";
                status.hidden = false;
            }
        });
    }
})();
