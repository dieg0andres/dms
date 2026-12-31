document.addEventListener("DOMContentLoaded", () => {
    const official = document.getElementById("id_name");
    const short = document.getElementById("id_short_name");
    if (!official || !short) return;

    // The directory supplies its own layout. Add the same action to Django admin.
    let copy = document.getElementById("copy-provider-name");
    if (!copy) {
        copy = document.createElement("button");
        copy.type = "button";
        copy.className = "button";
        copy.textContent = "Copy official name";
        short.after(copy);
    }
    copy.hidden = false;
    copy.addEventListener("click", () => {
        if (!official.value.trim()) {
            official.focus();
            return;
        }
        short.value = official.value.trim();
        short.focus();
    });
});
