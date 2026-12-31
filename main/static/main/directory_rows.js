function setupRows(add) {
    const {kind, prefix} = add.dataset;
    const rows = document.getElementById(`${kind}-rows`);
    const total = document.getElementById(`id_${prefix}-TOTAL_FORMS`);
    const template = document.getElementById(`empty-${kind}`);

    function updateRow(row) {
        const removed = row.querySelector('input[type="checkbox"]').checked;
        // A row marked for removal must submit its ID but skip browser validation.
        for (const input of row.querySelectorAll('input:not([type="hidden"], [type="checkbox"])')) {
            input.readOnly = removed;
            if (kind === "contact" && input.name.endsWith("-name")) input.required = !removed;
        }
    }

    for (const row of rows.children) updateRow(row);
    rows.addEventListener("change", (event) => {
        if (event.target.type === "checkbox") updateRow(event.target.closest(`.${kind}-row`));
    });

    add.hidden = false;
    add.addEventListener("click", () => {
        const index = Number(total.value);
        const number = Number(add.dataset.start || 1) + index;
        const html = template.innerHTML.replaceAll("__prefix__", index).replaceAll("__number__", number);
        rows.insertAdjacentHTML("beforeend", html);
        total.value = index + 1;
        updateRow(rows.lastElementChild);
        rows.lastElementChild.querySelector('input[type="text"]').focus();
    });
}

document.querySelectorAll(".add-row[data-kind]").forEach(setupRows);

// Status actions are separate from Save changes, including on the lawyer form.
const state = document.querySelector(".directory-state");
if (state) {
    const editor = document.querySelector("form.editor");
    const values = () => new URLSearchParams(new FormData(editor)).toString();
    const original = values();
    state.addEventListener("click", event => {
        if (event.target.closest(".button") && values() !== original &&
            !window.confirm("Changing status will discard your unsaved edits. Continue?")) {
            event.preventDefault();
        }
    });
}
