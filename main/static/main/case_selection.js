(() => {
    const all = document.querySelector("[data-select-page]");
    const rows = [...all.form.querySelectorAll('input[name="selected"]:enabled')];
    const count = all.form.querySelector("[data-selected-count]");
    const review = all.form.querySelector("[name=review_sent]");
    const print = all.form.querySelector("[data-print-psds]");
    const hint = all.form.querySelector("[data-print-hint]");
    const status = all.form.querySelector(".print-status");

    function update() {
        const n = rows.filter(row => row.checked).length;
        all.checked = n > 0 && n === rows.length;
        all.indeterminate = n > 0 && n < rows.length;
        review.disabled = n === 0;
        print.disabled = n === 0;
        hint.hidden = n < 2;
        count.textContent = n ? `${n} selected` : "";
        status.textContent = "";
    }

    print.hidden = false;
    print.addEventListener("click", async () => {
        // Capture the checked rows before locking the selection. Never navigate
        // away from the list, including when Chrome's print dialog is canceled.
        const data = new FormData(all.form);
        data.set("print_psds", "yes");
        const controls = [all, ...rows, print, review];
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
