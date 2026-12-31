(() => {
    const buttons = document.querySelectorAll(".print-file");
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

    async function preparePreview(url) {
        if (navigator.pdfViewerEnabled === false) {
            return "Enable Chrome’s PDF viewer or download the file to print it.";
        }
        const response = await fetch(url, {
            headers: {Accept: "application/pdf, application/json"},
            signal: AbortSignal.timeout(30000),
        });
        if (response.redirected || response.status === 403) {
            return "Check your access to the case and reload the page.";
        }
        if (response.status === 404) {
            return "This file is unavailable. Reload the case to check the saved files.";
        }
        if (response.status === 409) {
            return "This document was replaced. Reload the case before printing.";
        }
        const type = response.headers.get("Content-Type");
        if (response.status === 503 && type === "application/json") {
            return (await response.json()).error;
        }
        if (!response.ok || type !== "application/pdf") {
            return "Could not prepare the preview. Try again or download the file.";
        }
        await printPDF(await response.blob());
        return "";
    }

    async function printFile(event) {
        const button = event.currentTarget;
        const status = button.closest(".demand-row, .document-row").querySelector(".print-status");
        for (const item of buttons) item.disabled = true;
        status.classList.remove("error");
        status.textContent = "Preparing print preview…";
        try {
            status.textContent = await preparePreview(button.dataset.pdfUrl);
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
