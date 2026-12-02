"use strict";

{
  const dialog = $("#recipe-import");
  const fileInput = $("#recipe-import-file");
  const preview = $("#recipe-import-preview");
  const choices = $("#recipe-import-choices");
  const result = $("#recipe-import-result");
  const status = $("#recipe-import-status");
  const error = $("#recipe-import-error");
  const close = $("#close-recipe-import");
  const save = $("#save-recipe-import");
  const maxBytes = 64_000_000;
  let revision = null;
  let currentPreview = null;
  let saving = false;

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function updateSave() {
    save.disabled = saving || !revision || !choices.querySelector("input:checked");
  }

  function resetPreview() {
    currentPreview?.abort();
    currentPreview = null;
    revision = null;
    status.textContent = "";
    showError("");
    choices.replaceChildren();
    preview.hidden = true;
    result.replaceChildren();
    result.hidden = true;
    updateSave();
  }

  function renderPreview(body) {
    revision = body.revision;
    choices.replaceChildren();
    for (const recipe of body.recipes) {
      const label = element("label", "recipe-import-choice");
      const checkbox = element("input");
      checkbox.type = "checkbox";
      checkbox.value = recipe.index;
      checkbox.checked = !recipe.duplicate;
      const description = element("span", "", recipe.title);
      const details = [];
      if (recipe.duplicate === "identical") details.push("Duplikat");
      if (recipe.duplicate === "title") details.push("Ta sama nazwa");
      if (recipe.has_photo) details.push("Ze zdjęciem");
      if (details.length) description.append(element("small", "", details.join(" · ")));
      label.append(checkbox, description);
      choices.append(label);
    }
    preview.hidden = !body.recipes.length;
    status.textContent = body.recipes.length
      ? "Zaznacz przepisy do zapisania. Zaznaczony duplikat trafi do kolekcji jako osobna kopia."
      : "Plik nie zawiera przepisów.";
    updateSave();
  }

  async function upload(action, parts, signal) {
    const response = await fetch(`/api/recipe-import/${action}`, {
      method: "POST",
      body: new Blob(parts, { type: "application/octet-stream" }),
      signal,
    });
    const body = await response.json();
    if (response.status === 409 && body.revision) {
      renderPreview(body);
    }
    if (!response.ok) throw new Error(body.error || "Nie udało się zaimportować przepisów.");
    return body;
  }

  $("#open-recipe-import").addEventListener("click", () => {
    fileInput.value = "";
    resetPreview();
    dialog.showModal();
  });
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (saving) event.preventDefault();
  });
  dialog.addEventListener("close", () => currentPreview?.abort());
  choices.addEventListener("change", updateSave);

  fileInput.addEventListener("change", async () => {
    resetPreview();
    const file = fileInput.files[0];
    if (!file) return;
    if (!file.size || file.size > maxBytes) {
      showError("Wybierz plik SQLite o rozmiarze do 64 MB.");
      return;
    }
    const controller = new AbortController();
    currentPreview = controller;
    status.textContent = "Wczytywanie przepisów…";
    try {
      const body = await upload("preview", [file], controller.signal);
      if (!controller.signal.aborted) renderPreview(body);
    } catch (issue) {
      if (!controller.signal.aborted) {
        status.textContent = "";
        showError(issue.message);
      }
    }
  });

  $("#recipe-import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (save.disabled || !fileInput.files[0]) return;
    const selected = Array.from(choices.querySelectorAll("input:checked"), (input) =>
      Number(input.value),
    );
    const selection = JSON.stringify({ revision, selected }) + "\n";
    const previousStatus = status.textContent;
    saving = true;
    fileInput.disabled = close.disabled = preview.disabled = true;
    updateSave();
    showError("");
    status.textContent = "Zapisywanie przepisów…";
    try {
      const body = await upload("save", [selection, fileInput.files[0]]);
      resetPreview();
      fileInput.value = "";
      for (const recipe of body.recipes) result.append(element("li", "", recipe.title));
      result.hidden = false;
      status.textContent = `Zapisano przepisów: ${body.recipes.length}.`;
      refresh();
    } catch (issue) {
      if (status.textContent === "Zapisywanie przepisów…") status.textContent = previousStatus;
      showError(issue.message);
    } finally {
      saving = false;
      fileInput.disabled = close.disabled = preview.disabled = false;
      updateSave();
      if (!result.hidden) close.focus();
    }
  });
}
