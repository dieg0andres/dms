(() => {
    const form = document.getElementById("case-form");
    const review = document.getElementById("duplicate-review");
    const error = document.getElementById("duplicate-error");
    let checked = false;
    let submitting = false;

    function showReview() {
        const warning = review.querySelector(".duplicate-warning");
        warning.removeAttribute("open");
        warning.addEventListener("close", () => review.replaceChildren());
        for (const link of warning.querySelectorAll("[aria-controls]")) {
            link.addEventListener("click", event => {
                event.preventDefault();
                document.getElementById(link.getAttribute("aria-controls")).showModal();
            });
        }
        warning.querySelector('a[href="#documents"]')?.addEventListener("click", event => {
            event.preventDefault();
            warning.close();
            document.getElementById("documents").scrollIntoView();
        });
        warning.showModal();
    }

    // A direct POST or a changed match set can also return a review with the bound form.
    if (review.querySelector(".duplicate-warning")) showReview();

    form.addEventListener("submit", async event => {
        if (submitting || form.inert) {
            event.preventDefault();
            return;
        }
        if (checked) {
            submitting = true;
            return;
        }
        event.preventDefault();
        error.hidden = true;
        // Recheck on Continue too, while the browser still has all selected files.
        const warning = review.querySelector(".duplicate-warning");
        const data = new FormData(form, event.submitter);
        for (const input of form.querySelectorAll("input[type=file]")) data.delete(input.name);
        form.inert = true;
        try {
            const response = await fetch(review.dataset.checkUrl, {
                method: "POST", body: data, redirect: "error", signal: AbortSignal.timeout(15000),
            });
            if (!response.ok) throw new Error();
            const html = await response.text();
            if (warning && !warning.open) return;  // Esc dismissed this review during the check.
            if (response.status === 204) {
                form.inert = false;
                checked = true;
                form.requestSubmit(event.submitter);
            } else {
                review.innerHTML = html;
                showReview();
            }
        } catch {
            warning?.close();
            error.textContent = "Could not check for duplicate cases. Nothing was saved. Please try again.";
            error.hidden = false;
        } finally {
            form.inert = false;
            checked = false;
        }
    });
    window.addEventListener("pageshow", () => { submitting = false; });
})();
