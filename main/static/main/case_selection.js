(() => {
    const all = document.querySelector("[data-select-page]");
    const rows = [...all.form.querySelectorAll('input[name="selected"]:enabled')];
    const count = all.form.querySelector("[data-selected-count]");
    const review = all.form.querySelector("[name=review_sent]");

    function update() {
        const n = rows.filter(row => row.checked).length;
        all.checked = n > 0 && n === rows.length;
        all.indeterminate = n > 0 && n < rows.length;
        review.disabled = n === 0;
        count.textContent = n ? `${n} selected` : "";
    }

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
