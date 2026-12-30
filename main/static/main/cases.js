(() => {
    const same = document.getElementById("id_policyholder_is_patient");
    const policyholder = document.getElementById("policyholder-name");
    const charge = document.getElementById("id_provider_charge");
    const paid = document.getElementById("id_amount_paid");
    const balance = document.getElementById("balance");
    const cap = Math.round(Number(balance.dataset.cap) * 100);
    const dollars = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});

    function updatePolicyholder() {
        policyholder.hidden = same.checked;
        for (const field of policyholder.querySelectorAll("input")) {
            field.disabled = same.checked;
            field.required = !same.checked && !field.name.endsWith("middle_name");
        }
    }

    function updateBalance() {
        if (!charge.validity.valid || !paid.validity.valid) {
            balance.value = "—";
            return;
        }
        const billedCents = Math.round(charge.valueAsNumber * 100);
        const paidCents = Math.round(paid.valueAsNumber * 100);
        const cents = Math.max(0, Math.min(cap, billedCents) - paidCents);
        balance.value = dollars.format(cents / 100);
    }

    same.addEventListener("change", updatePolicyholder);
    charge.addEventListener("input", updateBalance);
    paid.addEventListener("input", updateBalance);
    updatePolicyholder();
    updateBalance();
})();

for (const picker of document.querySelectorAll(".document-picker")) {
    const input = picker.querySelector("input");
    const label = picker.querySelector("label");
    const selection = picker.querySelector(".selection");
    const clear = picker.querySelector(".clear-file");
    function showSelection() {
        selection.textContent = input.files[0]?.name || "";
        clear.hidden = !input.files.length;
    }
    input.classList.add("sr-only");
    label.hidden = false;
    input.addEventListener("change", showSelection);
    clear.addEventListener("click", () => {
        input.value = "";
        showSelection();
        input.focus();
    });
    showSelection();
}
