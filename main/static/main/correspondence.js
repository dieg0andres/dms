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
    const paymentHint = form.querySelector(".payment-question .hint");
    const error = form.querySelector("[role=alert]");
    const submit = form.querySelector('[type="submit"]');
    const picker = form.elements.attachments;
    const selection = form.querySelector(".file-selection");
    const files = [];
    let destination;

    function showSender() {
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
        submit.disabled = fields.disabled && !files.length;
    }

    for (const button of document.querySelectorAll("[data-log]")) {
        button.addEventListener("click", () => {
            form.reset();
            const attach = button.dataset.attach;
            destination = attach || form.action;
            fields.disabled = fields.hidden = Boolean(attach);
            dialog.querySelector("h2").textContent = attach ? "Add attachments" : "Log correspondence";
            const context = dialog.querySelector("[data-entry-context]");
            context.hidden = !attach;
            if (attach) context.textContent = button.closest("details").querySelector(".entry-source").innerText;
            submit.textContent = attach ? "Save attachments" : "Save correspondence";
            dialog.querySelector(".received-date").hidden = Boolean(attach);
            dialog.querySelector(".received-date strong").textContent = new Date().toLocaleDateString("en-US", {
                timeZone: "America/New_York", month: "short", day: "numeric", year: "numeric",
            });
            paymentHint.hidden = true;
            showSender();
            files.length = 0;
            showFiles();
            dialog.showModal();
            dialog.scrollTop = 0;
        });
    }
    sender.addEventListener("change", showSender);
    fields.addEventListener("change", () => {
        paymentHint.hidden = form.elements.payment_included.value !== "yes";
    });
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
            reloadEntry("correspondence-" + result.entry);
        } catch (failure) {
            form.inert = false;
            error.textContent = failure.name === "Error" && failure.message
                ? failure.message : "Could not confirm the save. Check the case before trying again.";
            error.hidden = false;
            dialog.scrollTop = dialog.scrollHeight;
        }
    });

    for (const button of document.querySelectorAll(".correspondence-entry .delete-document")) {
        button.addEventListener("click", async () => {
            const entry = button.closest("details");
            const status = entry.querySelector("[role=alert]");
            const name = button.closest(".document-row").querySelector(".document-file a").textContent;
            if (!confirm("Delete “" + name + "” from both Correspondence and Documents? The entry will be kept.")) return;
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
