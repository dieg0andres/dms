(() => {
    "use strict";
    const get = id => document.getElementById(id);
    const config = document.querySelector("main").dataset;
    const photos = [];
    let busy = false;

    function element(tag, text, className) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text) node.textContent = text;
        return node;
    }

    function button(text, action, className = "text") {
        const node = element("button", text, className);
        node.type = "button";
        node.onclick = action;
        return node;
    }

    function show(id, message) {
        get(id).textContent = message;
        get(id).hidden = !message;
    }

    function view(photo) {
        get("viewer").querySelector("img").src = photo.preview || photo.url;
        get("viewer").showModal();
    }

    function addFiles(input) {
        show("success", "");
        show("error", "");
        const files = Array.from(input.files);
        input.value = "";
        if (files.length + photos.length > Number(config.max)) {
            return show("error", "Select up to 10 photos in total. No new photos were added.");
        }
        if (files.some(file => !file.size || file.size > Number(config.bytes))) {
            return show("error", "Select nonempty photos up to 16 MB each. No new photos were added.");
        }
        for (const file of files) photos.push({file, url: URL.createObjectURL(file)});
        render();
    }

    function remove(photo) {
        URL.revokeObjectURL(photo.url);
        photos.splice(photos.indexOf(photo), 1);
        show("error", "");
        render();
    }

    function clear() {
        for (const photo of photos) URL.revokeObjectURL(photo.url);
        photos.length = 0;
        show("error", "");
        render();
    }

    function render() {
        const n = photos.length;
        get("count").textContent = n + " of 10 photos";
        get("guide").hidden = !!n;
        get("queue").hidden = !n;
        get("clear").disabled = busy;
        get("take").disabled = get("choose").disabled = busy || n === Number(config.max);
        get("photos").replaceChildren();
        get("results").replaceChildren();
        for (const [i, photo] of photos.entries()) {
            const title = "Photo " + (i + 1);
            const li = element("li", "", "photo");
            const thumb = button("", () => view(photo), "thumb");
            thumb.setAttribute("aria-label", "View photo " + (i + 1));
            const img = element("img");
            img.alt = "";
            img.onerror = () => {
                thumb.textContent = "HEIC";
                thumb.disabled = true;
            };
            img.src = photo.preview || photo.url;
            thumb.append(img);
            const info = element("span", title);
            const state = photo.rows ? photo.rows.length + " found" : "Waiting to scan";
            info.append(element("small", photo.error || state, photo.error ? "failed" : ""));
            const discard = button("Remove", () => remove(photo));
            discard.disabled = busy;
            discard.setAttribute("aria-label", "Remove photo " + (i + 1));
            li.append(thumb, info, discard);
            get("photos").append(li);
            if (!photo.rows) continue;
            const group = element("section", "", "panel");
            const header = element("div", "", "queue-title");
            header.append(element("strong", title), button("View photo", () => view(photo)));
            group.append(header);
            photo.rows.forEach((row, index) => group.append(reviewRow(row, title, index)));
            get("results").append(group);
        }
        get("review").hidden = !photos.some(photo => photo.rows);
        document.querySelector(".action").hidden = !n || busy;
        get("read").hidden = !photos.some(photo => !photo.rows);
        get("read").textContent = photos.some(photo => photo.error) ? "Retry unscanned photos" : "Scan photos";
        get("save").hidden = !get("read").hidden;
        update();
    }

    function formatted(number) {
        return number.replace(/(.{4})(?=.)/g, "$1 ");
    }

    function reviewRow(row, title, index) {
        const div = element("div", "", "row");
        const line = element("div", "", "line");
        const input = element("input");
        input.setAttribute("aria-label", title + ", label " + (index + 1));
        input.inputMode = "numeric";
        input.autocomplete = "off";
        input.spellcheck = false;
        input.value = formatted(row.number);
        input.disabled = busy || !!row.skip;
        input.placeholder = "Enter all 22 digits";
        input.oninput = () => {
            row.number = input.value.replace(/\s/g, "");
            row.uncertain = true;
            update();
        };
        input.onblur = () => { input.value = formatted(row.number); };
        line.append(input);
        const actions = element("div", "", "row-actions");
        const status = element("small");
        const confirm = button("Confirm", () => { row.uncertain = false; update(); });
        const skip = button(row.skip ? "Undo" : "Skip", () => {
            row.skip = !row.skip;
            skip.textContent = row.skip ? "Undo" : "Skip";
            input.disabled = row.skip;
            update();
        });
        skip.disabled = confirm.disabled = busy;
        actions.append(status, confirm, skip);
        div.append(line, actions);
        row.ui = {div, status, confirm};
        return div;
    }

    function valid(number) {
        return /^[0-9]{22}$/.test(number) &&
            Array.from(number).reduce((sum, d, i) => sum + Number(d) * (i % 2 ? 1 : 3), 0) % 10 === 0;
    }

    function update() {
        const known = new Set(photos.flatMap(p => p.existing || []));
        const ready = new Set();
        let check = 0, skipped = 0;
        for (const row of photos.flatMap(p => p.rows || [])) {
            const {div, status, confirm} = row.ui;
            const n = row.number;
            let reason = "";
            if (row.skip) reason = "Skipped";
            else if (!row.uncertain && known.has(n)) reason = "Already in inventory";
            else if (!row.uncertain && ready.has(n)) reason = "Repeated in batch";
            if (reason) {
                skipped++;
                div.dataset.state = "skip";
            } else if (row.uncertain || !valid(n)) {
                check++;
                div.dataset.state = "check";
                reason = !/^[0-9]{22}$/.test(n) ? "Enter 22 digits" :
                    valid(n) ? "Check against photo" : "Check digit failed";
            } else {
                ready.add(n);
                div.dataset.state = "ready";
            }
            confirm.hidden = div.dataset.state !== "check" || !valid(n);
            status.textContent = reason || "Ready";
        }
        show("totals", get("review").hidden ? "" :
            ready.size + " ready · " + check + " to review · " + skipped + " skipped");
        get("save").disabled = busy || check > 0 || !ready.size;
        get("save").textContent = check ? "Confirm or skip flagged labels" :
            ready.size ? "Add " + ready.size + (ready.size === 1 ? " label" : " labels") : "No new labels";
        return ready;
    }

    async function post(url, data) {
        let response;
        try {
            response = await fetch(url, {
                method: "POST", body: data, mode: "same-origin", redirect: "error",
                headers: {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value},
            });
        } catch {
            throw new Error("Connection lost. Check Tailscale and try again.");
        }
        if (response.status === 403) throw new Error("Access expired. Refresh and sign in again.");
        if (!response.headers.get("content-type")?.includes("application/json")) {
            throw new Error("The server could not complete the request. Try again.");
        }
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Please try again.");
        return result;
    }

    get("read").onclick = async () => {
        if (busy) return;
        busy = true;
        show("error", "");
        render();
        for (const [i, photo] of photos.entries()) {
            if (photo.rows) continue;
            show("progress", "Scanning photo " + (i + 1) + " of " + photos.length + "…");
            const form = new FormData();
            form.append("photo", photo.file);
            try {
                const result = await post(config.read, form);
                photo.rows = result.labels;
                photo.existing = result.existing;
                photo.preview = result.preview;
                photo.error = "";
            } catch (error) {
                photo.error = error.message;
                break;
            }
        }
        busy = false;
        show("progress", "");
        render();
        if (photos.some(p => p.error)) {
            show("error", "Retry or remove the failed photo to continue. Completed photos stay in order.");
        } else {
            get("review").scrollIntoView({block: "start"});
        }
    };

    get("save").onclick = async () => {
        if (busy || !get("read").hidden) return;
        const ready = update();
        if (get("save").disabled) return;
        const data = new FormData();
        for (const number of ready) data.append("number", number);
        busy = true;
        render();
        show("error", "");
        show("progress", "Adding labels…");
        try {
            const result = await post(config.save, data);
            get("stock").querySelector("b").textContent = result.available;
            clear();
            show("success", "Added " + result.added + (result.added === 1 ? " label." : " labels.") +
                (result.skipped ? " Already in inventory: " + result.skipped + "." : ""));
            window.scrollTo(0, 0);
        } catch (error) {
            show("error", error.message);
            get("error").scrollIntoView({block: "center"});
        } finally {
            busy = false;
            show("progress", "");
            render();
        }
    };

    get("viewer").onclose = () => get("viewer").querySelector("img").removeAttribute("src");
    get("clear").onclick = () => {
        if (get("review").hidden || window.confirm("Clear these photos and all unsaved edits?")) clear();
    };
    get("take").onclick = () => get("camera").click();
    get("choose").onclick = () => get("library").click();
    for (const input of [get("camera"), get("library")]) input.onchange = () => addFiles(input);
})();
