// Keep one filter open at a time. Discard unapplied edits when it closes
// so sorting or paging won't submit a hidden draft.
const filters = document.querySelectorAll(".table-filter");
for (const filter of filters) {
    const controls = Array.from(filter.querySelectorAll("input, select"));
    const saved = controls.map(control => control.value);
    const select = filter.querySelector("select");
    if (select) {
        const text = filter.querySelector("input");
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
                || controls.find(control => control.value) || controls[0];
            active.focus();
        } else {
            controls.forEach((control, index) => { control.value = saved[index]; });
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
