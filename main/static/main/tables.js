for (const status of document.querySelectorAll(".status-filter select")) {
    status.addEventListener("change", () => status.form.requestSubmit());
}

// Keep one filter open at a time. Discard unapplied edits when it closes
// so sorting or paging won't submit a hidden draft.
const filters = document.querySelectorAll(".table-filter");
function setupProviders(filter) {
    const all = filter.querySelector("[data-all-providers]");
    const choices = Array.from(filter.querySelectorAll('input[name="provider_id"]'));
    const text = filter.querySelector('input[name="provider"]');
    const clearChoices = () => choices.forEach(choice => { choice.checked = false; });
    function updateAll() {
        all.checked = !text.value.trim() && !choices.some(choice => choice.checked);
    }
    all.parentElement.hidden = false;
    updateAll();
    filter.addEventListener("input", event => {
        if (event.target === all || event.target === text) clearChoices();
        if (event.target !== text) text.value = "";
        updateAll();
    });
}

for (const filter of filters) {
    if (filter.classList.contains("provider-filter")) setupProviders(filter);
    const controls = Array.from(filter.querySelectorAll("input, select"));
    const state = control => control.type === "checkbox" ? "checked" : "value";
    const saved = controls.map(control => control[state(control)]);
    const select = filter.querySelector("select");
    const text = filter.querySelector('input[type="text"]');
    if (select && text) {
        select.addEventListener("change", () => {
            if (select.value) text.value = "";
        });
        text.addEventListener("input", () => {
            if (text.value) select.value = "";
        });
    }
    filter.addEventListener("toggle", () => {
        if (filter.open) {
            const active = controls.find(control => control.getAttribute("aria-invalid") === "true")
                || controls.find(control => control[state(control)]) || controls[0];
            active.focus();
        } else {
            controls.forEach((control, index) => { control[state(control)] = saved[index]; });
        }
    });
    filter.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            filter.open = false;
            filter.querySelector("summary").focus();
        }
    });
}

for (const event of ["pointerdown", "focusin"]) {
    document.addEventListener(event, (event) => {
        for (const filter of filters) {
            if (filter.open && !filter.contains(event.target)) filter.open = false;
        }
    });
}
