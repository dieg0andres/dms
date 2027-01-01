const preparePrintPreview = (() => {
    let releasePreview;

    async function printPDF(pdf) {
        releasePreview?.();
        // Give Chrome's PDF viewer a private copy without navigating or downloading.
        const url = URL.createObjectURL(pdf);
        const frame = document.createElement("iframe");
        frame.className = "print-frame";
        frame.tabIndex = -1;
        frame.setAttribute("aria-hidden", "true");
        let timer;
        function release() {
            clearTimeout(timer);
            window.removeEventListener("pagehide", release);
            frame.remove();
            URL.revokeObjectURL(url);
            releasePreview = null;
        }
        try {
            await new Promise((resolve, reject) => {
                timer = setTimeout(reject, 15000);
                frame.onload = resolve;
                frame.onerror = reject;
                frame.src = url;
                document.body.append(frame);
            });
            clearTimeout(timer);
            // Chrome can return from print() while still reading the PDF, and
            // its built-in viewer doesn't always send afterprint to the frame.
            releasePreview = release;
            window.addEventListener("pagehide", release);
            frame.contentWindow.addEventListener("afterprint", release, {once: true});
            timer = setTimeout(release, 60000);
            frame.contentWindow.print();
        } catch (error) {
            release();
            throw error;
        }
    }

    return async function (url, body) {
        if (navigator.pdfViewerEnabled === false) {
            return "Enable Chrome’s PDF viewer to print, or download individual files.";
        }
        // A 202 means one more saved Word letter was converted. Each retry
        // rechecks the selection and only the complete PDF reaches Chrome.
        let attempts = body?.getAll("selected").length || 1;
        let response;
        do {
            response = await fetch(url, {
                method: body ? "POST" : "GET", body,
                headers: {Accept: "application/pdf, application/json"},
                signal: AbortSignal.timeout(30000),
            });
        } while (response.status === 202 && --attempts > 0);
        if (response.redirected || response.status === 403) {
            return "Check your access to the case and reload the page.";
        }
        if (response.status === 404) {
            return "This file is unavailable. Reload the case to check the saved files.";
        }
        const type = response.headers.get("Content-Type");
        if (!response.ok && type === "application/json") {
            return (await response.json()).error;
        }
        if (response.status === 409) {
            return "This document was replaced. Reload the case before printing.";
        }
        if (!response.ok || type !== "application/pdf") {
            return "Could not prepare the preview. Try again or print the files individually.";
        }
        const pdf = await response.blob();
        const missing = Number(response.headers.get("X-Unselected-Envelope-Cases"));
        if (missing && !window.confirm(
            `${missing} unselected case${missing === 1 ? " shares" : "s share"} an envelope with your selection. ` +
            "Mark PSD as sent will include everyone in each envelope for review.\n\nPrint only the selected PSDs?"
        )) {
            return "";
        }
        await printPDF(pdf);
        return "";
    };
})();

(() => {
    const buttons = document.querySelectorAll(".print-file");

    async function printFile(event) {
        const button = event.currentTarget;
        const status = button.closest(".demand-row, .document-row").querySelector(".print-status");
        for (const item of buttons) item.disabled = true;
        status.classList.remove("error");
        status.textContent = "Preparing print preview…";
        try {
            status.textContent = await preparePrintPreview(button.dataset.pdfUrl);
        } catch {
            status.textContent = "Could not open print preview. Try again or download the file.";
        } finally {
            status.classList.toggle("error", Boolean(status.textContent));
            for (const item of buttons) item.disabled = false;
        }
    }

    for (const button of buttons) {
        button.addEventListener("click", printFile);
        button.hidden = false;
    }
})();
