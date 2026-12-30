const addName = document.getElementById("add-name");
const rows = document.getElementById("name-rows");
const total = document.getElementById("id_names-TOTAL_FORMS");
const template = document.getElementById("empty-name");

function updateRemoval(checkbox) {
    const row = checkbox.closest(".name-row");
    row.querySelector('input[type="text"]').readOnly = checkbox.checked;
    const radio = row.querySelector('input[type="radio"]');
    radio.disabled = checkbox.checked;
    if (radio.disabled) radio.checked = false;
}

function selectDefault() {
    if (rows.querySelector('input[type="radio"]:checked')) return;
    const choices = [...rows.querySelectorAll('input[type="radio"]:enabled')];
    const first = choices.find(choice => choice.closest(".name-row").querySelector('input[type="text"]').value.trim());
    if (choices.length) (first || choices[0]).checked = true;
}

rows.querySelectorAll('input[type="checkbox"]:checked').forEach(updateRemoval);
rows.addEventListener("change", (event) => {
    if (event.target.type === "checkbox") {
        updateRemoval(event.target);
        selectDefault();
    }
});

addName.hidden = false;
addName.addEventListener("click", () => {
    const index = Number(total.value);
    const html = template.innerHTML.replaceAll("__prefix__", index).replaceAll("__number__", index + 1);
    rows.insertAdjacentHTML("beforeend", html);
    total.value = index + 1;
    selectDefault();
    rows.lastElementChild.querySelector('input[type="text"]').focus();
});
