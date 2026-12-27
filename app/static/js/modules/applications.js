// Başvuru panosu: kartı sürükleyerek ya da kartın "Taşı" menüsüyle aşama değiştirme.
// Menü, betik olmadan da düz form gönderimiyle çalışır; burada yalnız sayfa yenilenmeden yapılır.

import { api, onContent, toast } from "../app.js";

const WIDE = window.matchMedia("(min-width: 768px)");
const FINE_POINTER = window.matchMedia("(pointer: fine)");

const columnOf = (list) => list.closest("[data-column]");

function isAllowed(card, stage) {
  return (card.dataset.allowed || "").split(",").includes(stage);
}

function adjustCount(list, delta) {
  const counter = columnOf(list)?.querySelector("[data-count]");
  if (!counter) return;
  counter.textContent = String(Math.max(0, Number(counter.textContent) + delta));
}

function markColumns(board, card) {
  for (const list of board.querySelectorAll("[data-board-list]")) {
    const stage = list.dataset.stage;
    const open = stage === card.dataset.stage || isAllowed(card, stage);
    columnOf(list)?.classList.toggle("is-blocked", !open);
  }
}

function clearColumns(board) {
  for (const column of board.querySelectorAll("[data-column]")) {
    column.classList.remove("is-blocked", "is-target");
  }
}

// Kartın menüsü yeni aşamanın izinli geçişlerine göre sunucudan yeniden çizilir.
// Panonun (süzgeçli) adresi de gönderilir ki menüdeki eylemler aynı süzgeçli panoya dönsün.
async function refreshCard(card, { focus = false } = {}) {
  if (!window.htmx || !card.dataset.cardUrl) return;
  const id = card.id;
  const boardUrl = card.closest("[data-board]")?.dataset.boardUrl;
  const values = boardUrl ? { board: boardUrl } : {};
  await window.htmx.ajax("GET", card.dataset.cardUrl, { target: card, swap: "outerHTML", values });
  if (focus) document.getElementById(id)?.querySelector(".board-card-title")?.focus();
}

async function persist(card, from, to, restore, options = {}) {
  card.classList.add("is-saving");
  const result = await api.post(card.dataset.moveUrl, { stage: to.dataset.stage });
  card.classList.remove("is-saving");
  if (!result.ok) {
    restore();
    toast(result.error || "Aşama değiştirilemedi.", "danger");
    return;
  }
  adjustCount(from, -1);
  adjustCount(to, 1);
  card.dataset.stage = to.dataset.stage;
  toast(`«${card.dataset.title}» «${to.dataset.stageLabel}» aşamasına taşındı.`, "success");
  await refreshCard(card, options);
}

function bindDrag(board, list) {
  window.Sortable.create(list, {
    group: "basvuru-panosu",
    sort: false,
    animation: 150,
    draggable: "[data-card]",
    filter: "a, button, form, .dropdown-menu",
    preventOnFilter: false,
    ghostClass: "is-ghost",
    onStart: (event) => markColumns(board, event.item),
    onMove: (event) => {
      const open = event.to === event.from || isAllowed(event.dragged, event.to.dataset.stage);
      for (const column of board.querySelectorAll("[data-column]")) {
        column.classList.toggle("is-target", open && column === columnOf(event.to));
      }
      return open;
    },
    onEnd: (event) => {
      clearColumns(board);
      if (event.from === event.to) return;
      const before = event.from.children[event.oldIndex] ?? null;
      persist(event.item, event.from, event.to, () => event.from.insertBefore(event.item, before));
    },
  });
}

function onMenuMove(board, event) {
  const form = event.target instanceof Element ? event.target.closest("[data-move-form]") : null;
  // Dar ekranda tek sütun göründüğü için düz gönderim (sayfa yenilenir) daha anlaşılırdır.
  if (!form || !WIDE.matches) return;
  const card = form.closest("[data-card]");
  const from = card?.closest("[data-board-list]");
  // Kartta tek taşıma formu vardır; hedef aşamayı gönderen düğme (`name="stage"`) taşır.
  // Düğme bilinmiyorsa (ör. eski tarayıcı) düz gönderime bırakılır.
  const submitter = event.submitter;
  const stage = submitter instanceof HTMLButtonElement && submitter.name === "stage" ? submitter.value : "";
  if (!stage) return;
  const to = [...board.querySelectorAll("[data-board-list]")].find((list) => list.dataset.stage === stage);
  if (!card || !from || !to) return;
  event.preventDefault();
  const before = card.nextElementSibling;
  to.prepend(card);
  persist(card, from, to, () => from.insertBefore(card, before), { focus: true });
}

function bindBoard(board) {
  if (board.dataset.bound) return;
  board.dataset.bound = "1";
  board.addEventListener("submit", (event) => onMenuMove(board, event));
  if (!window.Sortable || !FINE_POINTER.matches || !WIDE.matches) return;
  for (const list of board.querySelectorAll("[data-board-list]")) bindDrag(board, list);
}

function bindAll(root) {
  for (const board of root.querySelectorAll("[data-board]")) bindBoard(board);
}

onContent(bindAll);
bindAll(document);
