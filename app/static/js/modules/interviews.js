// Mülakat: çalışma ekranının klavye kısayolları, soru sırasını sürükleyerek değiştirme ve
// hikâye formunda yetkinlik önerileri. Hepsinin betiksiz karşılığı vardır (düğmeler, menü, elle yazma).

import { announce, api, onContent, toast } from "../app.js";

// --- Çalışma ekranı ---------------------------------------------------------------------------------

const shortcutsEnabled = () => document.querySelector(".shell")?.dataset.shortcuts !== "off";

function isTyping(target) {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

function reveal(card) {
  const button = card.querySelector("[data-practice-reveal]");
  const answer = card.querySelector("#practice-answer");
  if (!button || !answer) return;
  // Boşluk yanıtı yalnız açar; kapatmak için düğme kullanılır (yanlışlıkla gizlenmesin).
  if (answer.hidden) button.click();
  answer.setAttribute("tabindex", "-1");
  answer.focus({ preventScroll: false });
}

// Genel "g" + harf kısayolları (ör. "g s") bu sayfanın tek tuşlarıyla karışmasın diye "g"den hemen
// sonraki tuş burada yok sayılır. Süre, app.js'teki dizi bekleme süresinden kısa olmamalıdır.
const SEQUENCE_MS = 1500;
let prefixAt = -Infinity;
// Değerlendirme ya da atlama başladıktan sonra gelen tuşlar aynı soruyu ikinci kez göndermesin.
let leaving = false;

function leave(control, event) {
  event.preventDefault();
  leaving = true;
  control.click();
}

function onPracticeKey(event) {
  const card = document.querySelector("[data-practice]");
  if (!card || !shortcutsEnabled() || isTyping(event.target)) return;
  if (event.defaultPrevented || event.isComposing || event.repeat || leaving) return;
  if (event.ctrlKey || event.metaKey || event.altKey || document.querySelector("dialog[open]")) return;
  const afterPrefix = event.timeStamp - prefixAt < SEQUENCE_MS;
  prefixAt = event.key === "g" && !afterPrefix ? event.timeStamp : -Infinity;
  if (afterPrefix || event.key === "g") return;
  const onControl = event.target instanceof Element && event.target.closest("a, button, summary");
  if (event.key === " " && !onControl) {
    event.preventDefault();
    reveal(card);
  } else if (["1", "2", "3"].includes(event.key)) {
    const button = card.querySelector(`[data-practice-grade="${event.key}"]`);
    if (button) leave(button, event);
  } else if (event.key === "s") {
    const skip = card.querySelector("[data-practice-skip]");
    if (skip) leave(skip, event);
  }
}

// Geri tuşuyla sayfa ön bellekten dönerse tuşlar yeniden çalışsın.
window.addEventListener("pageshow", () => {
  leaving = false;
});

document.addEventListener("keydown", onPracticeKey);

// --- Soru sırası ------------------------------------------------------------------------------------

async function saveOrder(list, previous) {
  const ids = [...list.querySelectorAll(":scope > [data-id]")].map((item) => Number(item.dataset.id));
  const result = await api.post(list.dataset.reorderUrl, { ids });
  if (result.ok) {
    announce("Soru sırası kaydedildi.");
    return;
  }
  // Kaydedilemeyen sıra ekranda kalmasın: önceki sıraya dönülür.
  for (const item of previous) list.append(item);
  toast(result.error || "Sıra kaydedilemedi.", "danger");
}

function bindReorder(list) {
  if (!window.Sortable || list.dataset.reorderBound) return;
  list.dataset.reorderBound = "1";
  let previous = [];
  window.Sortable.create(list, {
    animation: 150,
    handle: "[data-drag-handle]",
    chosenClass: "is-dragging",
    onStart: () => {
      previous = [...list.children];
    },
    onEnd: (event) => {
      if (event.oldIndex !== event.newIndex) saveOrder(list, previous);
    },
  });
}

// --- Yetkinlik önerileri ----------------------------------------------------------------------------

function addTag(button) {
  const input = document.querySelector(button.dataset.tagTarget);
  if (!input) return;
  const wanted = button.dataset.tagAdd;
  const current = input.value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  const key = (value) => value.toLocaleLowerCase("tr");
  if (current.some((part) => key(part) === key(wanted))) {
    announce(`«${wanted}» zaten ekli.`);
    return;
  }
  input.value = [...current, wanted].join(", ");
  announce(`«${wanted}» eklendi.`);
}

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-tag-add]") : null;
  if (button) addTag(button);
});

onContent((root) => {
  for (const list of root.querySelectorAll("[data-reorder-url]")) bindReorder(list);
});
