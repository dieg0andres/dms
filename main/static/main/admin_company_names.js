// Keep Django's per-row checkbox fields, including newly added inline rows.
document.addEventListener("change", (event) => {
    const primary = '#names-group input[name$="-is_primary"]';
    if (!event.target.matches(primary) || !event.target.checked) return;
    for (const field of document.querySelectorAll(primary)) {
        if (field !== event.target) field.checked = false;
    }
});
