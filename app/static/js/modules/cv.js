// CV modülünün betiği: bölümleri sürükleyerek sıralama, otomatik kayıt durumu ve biten görevden sonra
// sayfanın yenilenmesi. Sıralamanın klavye karşılığı her bölümün menüsündeki "Yukarı / Aşağı taşı"dır;
// betik çalışmasa da düzenleyici düz form gönderimiyle tam çalışır.

import { announce, api, onContent, toast } from "../app.js";

const FINISHED = new Set(["done", "failed", "cancelled"]);

function bindSections(list) {
  if (!window.Sortable || list.dataset.bound) return;
  list.dataset.bound = "1";
  window.Sortable.create(list, {
    animation: 150,
    handle: "[data-drag-handle]",
    draggable: "li:not(.is-fixed)",
    ghostClass: "sortable-ghost",
    // Kişisel bilgiler her zaman en üstte kalır.
    onMove: (event) => !event.related.classList.contains("is-fixed"),
    onEnd: async (event) => {
      if (event.oldIndex === event.newIndex) return;
      const keys = [...list.querySelectorAll("li[data-key]:not(.is-fixed)")].map((row) => row.dataset.key);
      const result = await api.post(list.dataset.orderUrl, { keys });
      if (result.ok) {
        announce("Bölüm sırası kaydedildi.");
      } else {
        toast(result.error || "Bölüm sırası kaydedilemedi.", "danger");
        window.location.reload();
      }
    },
  });
}

function bindAutosave(form) {
  if (form.dataset.bound) return;
  form.dataset.bound = "1";
  const status = () => document.getElementById("cv-save-status");
  // Otomatik kayıt gecikmelidir: yazıp hemen Önizle'ye geçince son değişiklik önce kaydedilir.
  let edited = false;
  form.addEventListener("input", () => { edited = true; });
  form.addEventListener("change", () => { edited = true; });
  const saveAndPreview = form.querySelector("[data-cv-save-preview]");
  const previewTab = document.querySelector("[data-cv-tabs] a:not([aria-current])");
  previewTab?.addEventListener("click", (event) => {
    if (!edited || !saveAndPreview || event.button || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    form.requestSubmit(saveAndPreview);
  });
  form.addEventListener("htmx:beforeRequest", () => {
    const target = status();
    if (target) target.setAttribute("aria-busy", "true");
  });
  form.addEventListener("htmx:afterRequest", () => {
    const target = status();
    if (target) target.removeAttribute("aria-busy");
  });
}

// Görev günlüğü yoklamayla yenilenir; iş bittiğinde sayfanın geri kalanı (PDF düğmesi, ayrıştırma
// sonucu) eski kalmasın diye sayfa bir kez yeniden yüklenir.
function watchTask(container) {
  const log = container.querySelector("[data-task-log]");
  if (!log) return;
  const status = log.dataset.runStatus;
  if (!FINISHED.has(status)) {
    container.dataset.wasActive = "1";
  } else if (container.dataset.wasActive) {
    delete container.dataset.wasActive;
    window.location.replace(container.dataset.reloadOnDone);
  }
}

onContent((root) => {
  for (const list of root.querySelectorAll("[data-cv-sections]")) bindSections(list);
  for (const form of root.querySelectorAll("[data-cv-autosave]")) bindAutosave(form);
  for (const container of document.querySelectorAll("[data-reload-on-done]")) watchTask(container);
});
