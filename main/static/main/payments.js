function paymentEditor(form) {
    const base = JSON.parse(document.getElementById("payment-case").textContent);
    const fields = form.querySelector("#payment-fields");
    const rows = fields.querySelector(".allocation-rows");
    const template = fields.querySelector("template");
    const distribution = fields.querySelector(".distribution");
    const total = form.elements.payment_total;
    const add = fields.querySelector("#add-case");
    const finder = fields.querySelector(".case-finder");
    const search = finder.querySelector("input");
    const results = finder.querySelector(".case-results");
    const response = form.querySelector("#response");
    const responseLabel = response.nextElementSibling;
    const responseText = responseLabel.textContent;
    const money = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
    const format = cents => money.format(cents / 100);
    let owner, timer, controller, originalRows;

    function cents(input) {
        const value = input.value.trim();
        const valid = !value || /^(?:\d{1,10}(?:\.\d{0,2})?|\.\d{1,2})$/.test(value);
        input.setCustomValidity(valid ? "" : "Enter a nonnegative amount with up to two decimal places.");
        return valid ? Math.round(Number(value) * 100) : 0;
    }

    function update() {
        const split = rows.children.length > 1;
        let allocated = 0;
        let sent = base.sent;
        for (const row of rows.children) {
            const amounts = [...row.querySelectorAll(".allocation-amounts input")];
            const sum = amounts.reduce((result, input) => result + cents(input), 0);
            allocated += sum;
            row.querySelector(".row-total").textContent = format(sum);
            const over = cents(amounts[0]) - Math.round(Number(row.dataset.balance) * 100);
            const warning = row.querySelector(".payment-warning");
            warning.hidden = over <= 0;
            if (over > 0) warning.textContent = "Benefits exceed the remaining balance by " + format(over) +
                ". You can save this as an overpayment.";
            if (row.dataset.sent === "true") sent = true;
        }
        distribution.hidden = total.disabled = !split;
        total.required = split;
        if (split) {
            const remaining = cents(total) - allocated;
            fields.querySelector("#allocated").textContent = format(allocated);
            const left = fields.querySelector("#unallocated");
            left.textContent = total.value ? format(remaining) : "—";
            left.classList.toggle("matched", remaining === 0 && allocated > 0);
            if (remaining && !total.validationMessage) total.setCustomValidity("Allocate the full payment before saving.");
        }
        const shared = !fields.disabled && split;
        const showResponse = form.elements.sender.value.startsWith("insurer:") && (shared ? sent : base.sent);
        response.parentElement.hidden = response.disabled = !showResponse;
        if (!showResponse) response.checked = false;
        response.name = showResponse ? "psd_response" : "";
        responseLabel.textContent = shared ? "PSD response for all selected cases with a sent date" : responseText;
    }

    function addRow(item) {
        const row = template.content.firstElementChild.cloneNode(true);
        row.dataset.balance = item.balance;
        row.dataset.sent = item.sent;
        row.querySelector("[name=allocation_case]").value = item.id;
        row.querySelector("[name=allocation_state]").value = item.state;
        row.querySelector("strong").textContent = item.number + " · " + item.patient;
        row.querySelector(".hint").textContent = "Balance " + format(Math.round(Number(item.balance) * 100));
        const remove = row.querySelector("button");
        remove.hidden = item.id === owner;
        remove.addEventListener("click", () => {
            row.remove();
            update();
        });
        for (const input of row.querySelectorAll(".allocation-amounts input")) {
            input.value = Number(item[input.name]) ? item[input.name] : "";
            input.addEventListener("focus", () => input.select());
        }
        rows.append(row);
        return row;
    }

    function closeSearch() {
        clearTimeout(timer);
        controller?.abort();
        add.hidden = false;
        finder.hidden = true;
        search.value = "";
        results.replaceChildren();
    }

    async function findCases() {
        controller = new AbortController();
        const body = new URLSearchParams({q: search.value, csrfmiddlewaretoken: form.elements.csrfmiddlewaretoken.value});
        try {
            const response = await fetch(finder.dataset.url, {method: "POST", body, signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            const used = new Set([...rows.querySelectorAll("[name=allocation_case]")].map(input => Number(input.value)));
            results.replaceChildren();
            for (const item of data.cases) {
                if (used.has(item.id)) continue;
                const button = document.createElement("button");
                button.type = "button";
                const name = document.createElement("strong");
                const detail = document.createElement("span");
                name.textContent = item.number + " · " + item.patient + " · " + format(Math.round(Number(item.balance) * 100));
                detail.textContent = item.provider + " · " + item.insurer + " · Claim " + item.claim;
                button.append(name, detail);
                button.addEventListener("click", () => {
                    closeSearch();
                    const original = originalRows.find(row => row.id === item.id);
                    const row = addRow(original || item);
                    update();
                    distribution.scrollIntoView({block: "nearest"});
                    row.querySelector("[name=benefits]").focus();
                });
                results.append(button);
            }
            if (!results.childElementCount) results.textContent = "No other matching active cases.";
        } catch (error) {
            if (error.name !== "AbortError") results.textContent = "Could not load cases. Try searching again.";
        }
    }

    add.addEventListener("click", () => {
        finder.hidden = false;
        add.hidden = true;
        search.focus();
        findCases();
    });
    finder.querySelector("button").addEventListener("click", closeSearch);
    search.addEventListener("input", () => {
        controller?.abort();
        clearTimeout(timer);
        results.textContent = "Searching…";
        timer = setTimeout(findCases, 160);
    });
    search.addEventListener("keydown", event => {
        if (event.key === "Enter") {
            event.preventDefault();
            results.querySelector("button")?.click();
        }
        if (event.key === "Escape") {
            event.preventDefault();
            closeSearch();
        }
    });
    fields.addEventListener("input", update);
    function show(enabled) {
        fields.disabled = fields.hidden = !enabled;
        form.closest("dialog").classList.toggle("with-payment", enabled);
        update();
    }
    for (const option of form.elements.payment_included) {
        option.addEventListener("change", () => show(option.value === "yes"));
    }

    return {
        reset(payment) {
            closeSearch();
            owner = payment?.owner || base.id;
            rows.replaceChildren();
            originalRows = payment?.rows || [base];
            for (const item of originalRows) addRow(item);
            if (payment) {
                form.elements.method.value = payment.method;
                form.elements.reference.value = payment.reference;
                total.value = payment.total;
            }
            show(Boolean(payment));
        },
        senderChanged() {
            const insurer = form.elements.sender.value.startsWith("insurer:");
            const question = form.querySelector(".payment-question");
            if (question.hidden !== !insurer) {
                question.hidden = !insurer;
                for (const input of form.elements.payment_included) {
                    input.checked = !insurer && input.value === "no";
                }
                show(false);
            }
            update();
        },
        includesCurrentCase() {
            return [...rows.querySelectorAll("[name=allocation_case]")].some(input => Number(input.value) === base.id);
        },
    };
}
