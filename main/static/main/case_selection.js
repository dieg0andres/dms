(() => {
    const all = document.querySelector("[data-select-page]");
    const rows = [...all.form.querySelectorAll('input[name="selected"]:enabled')];
    const count = all.form.querySelector("[data-selected-count]");
    const review = all.form.querySelector("[name=review_sent]");
    const print = all.form.querySelector("[data-print-psds]");
    const hint = all.form.querySelector("[data-print-hint]");
    const status = all.form.querySelector(".print-status");
    const recommendations = all.form.querySelector(".recommendations");
    const preview = all.form.querySelector(".recommendation-review");

    function update() {
        const checked = rows.filter(row => row.checked);
        const n = checked.length;
        all.checked = n > 0 && n === rows.length;
        all.indeterminate = n > 0 && n < rows.length;
        review.disabled = print.disabled = recommendations.disabled = n === 0;
        hint.hidden = n < 2 || checked.some(row => row.dataset.mailBlocker);
        count.textContent = n ? `${n} selected` : "";
        for (const row of rows) row.removeAttribute("title");
        status.classList.remove("error");
        status.textContent = "";
    }

    function mailingBlocked() {
        const blocked = rows.filter(row => row.checked && row.dataset.mailBlocker);
        if (!blocked.length) return false;
        for (const row of blocked) row.title = row.dataset.mailBlocker;
        status.classList.add("error");
        // A single response can block several rows in the same envelope.
        const reasons = [...new Set(blocked.map(row => row.dataset.mailBlocker))];
        const summary = blocked.length === 1
            ? "PSD mailing unavailable."
            : `${blocked.length} selected cases are ineligible for PSD mailing.`;
        status.textContent = [summary, ...reasons].join(" ");
        return true;
    }

    all.form.addEventListener("submit", event => {
        if (event.submitter === review && mailingBlocked()) event.preventDefault();
    });

    async function recommend(action, revision) {
        const data = new FormData(all.form);
        data.set("recommendation", action);
        if (revision) data.set("confirm", revision);
        let failure = "Could not verify the recommendations. Reload and review the selected cases.";
        status.classList.remove("error");
        status.textContent = revision ? "Saving recommendations…" : "Checking eligibility…";
        all.form.inert = preview.inert = true;
        try {
            const response = await fetch(recommendations.dataset.url, {
                method: "POST", body: data, signal: AbortSignal.timeout(30000),
            });
            if (response.redirected || !response.ok) {
                if (response.headers.get("Content-Type") === "application/json") failure = (await response.json()).error;
                throw new Error(failure);
            }
            if (response.status === 204) {
                // Refresh the same worklist and page without repeating the action.
                preview.close();
                all.form.elements.current_page.name = "page";
                all.form.submit();
                return;
            }
            preview.innerHTML = await response.text();
            preview.querySelector("[data-cancel-recommendation]").onclick = () => preview.close();
            const confirm = preview.querySelector("[data-confirm-recommendation]");
            if (confirm) confirm.onclick = () => recommend(action, confirm.value);
            preview.inert = false;
            preview.showModal();
            update();
        } catch {
            preview.close();
            status.classList.add("error");
            status.textContent = failure;
        } finally {
            all.form.inert = preview.inert = false;
        }
    }

    recommendations.hidden = false;
    recommendations.addEventListener("change", () => {
        const action = recommendations.value;
        recommendations.value = "";
        if (action) recommend(action);
    });
    preview.addEventListener("cancel", event => {
        if (preview.inert) event.preventDefault();
    });
    preview.addEventListener("close", () => {
        preview.replaceChildren();
        recommendations.focus();
    });

    print.hidden = false;
    print.addEventListener("click", async () => {
        if (mailingBlocked()) return;
        // Capture the checked rows before locking the selection. Never navigate
        // away from the list, including when Chrome's print dialog is canceled.
        const data = new FormData(all.form);
        data.set("print_psds", "yes");
        const controls = [all, ...rows, print, review, recommendations];
        for (const control of controls) control.disabled = true;
        status.classList.remove("error");
        status.textContent = "Preparing print preview…";
        try {
            status.textContent = await preparePrintPreview(all.form.action, data);
        } catch (error) {
            status.textContent = error.name === "TimeoutError"
                ? "PDFs may still be preparing. Try again or select fewer cases."
                : "Could not open print preview. Try again or print the PSDs individually.";
        } finally {
            status.classList.toggle("error", Boolean(status.textContent));
            for (const control of controls) control.disabled = false;
        }
    });

    all.parentElement.hidden = false;
    all.disabled = rows.length === 0;
    all.addEventListener("change", () => {
        for (const row of rows) row.checked = all.checked;
        update();
    });
    for (const row of rows) row.addEventListener("change", update);
    update();

    const dialog = document.querySelector(".sent-review");
    if (dialog) {
        dialog.removeAttribute("open");
        dialog.showModal();
        dialog.querySelector("[data-cancel-sent]").addEventListener("click", event => {
            event.preventDefault();
            dialog.close();
        });
        dialog.addEventListener("close", () => {
            dialog.remove();
            review.focus();
        });
    }
})();
