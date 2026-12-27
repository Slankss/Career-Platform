// Klavye kısayolları (docs/DESIGN.md 2.5).
//   Ctrl/Cmd+K  komut paleti (palette.js)        Ctrl/Cmd+S  kaydet
//   /           sayfadaki arama alanı            ?           kısayol yardımı
//   g + harf    bölüme git (data-shortcut="g p") n, e        data-shortcut="n" / "e" taşıyan öğe
//   j / k       listede aşağı / yukarı           Enter       satırı aç        x  satırı seç
//
// Desteklenen `data-shortcut` değerleri (başka değer hiçbir tuşa bağlanmaz, sessizce yok sayılır):
//   "n"          sayfanın "yeni kayıt" eylemi (n tuşu)
//   "e"          sayfanın "düzenle" eylemi (e tuşu; imleçli satırda önce `data-shortcut-row="e"` denenir)
//   "save"       Ctrl/Cmd+S ile tıklanacak görünür düğme; yoksa odağın içinde bulunduğu
//                `main form[method="post"]` gönderilir
//   "g <harf>"   g ardından harf: bölüme git (ör. "g p"); bağlantı gizli olsa da izlenir
// "s", "mod+s", "ctrl+s" gibi değerler DESTEKLENMEZ: kaydetme için "save" kullanın.
// Satır içi: `data-shortcut-row="e"` imleçli satırdaki düzenle öğesi (e); Enter satırdaki
// `.cell-primary a` ya da ilk bağlantıyı açar; x satırdaki `[data-select-item]` kutusunu değiştirir;
// "/" görünür ilk `[data-filter-input]` alanına odaklanır. Satırlar: `.data-table tbody tr`, `[data-row]`.
// Görünür ve etkin ilk eşleşen öğe kullanılır; aynı değeri bir sayfada birden çok görünür öğeye vermeyin.
//
// Tek tuşlu kısayollar yazı alanında ve açık bir katman varken çalışmaz; kullanıcı tercihiyle
// (`.shell[data-shortcuts="off"]`) tümü kapatılabilir (WCAG 2.1.4). Ctrl/Cmd'li olanlar her zaman çalışır.

import { openDialog } from "./dialog.js";
import { isTypingTarget, isVisible, qs, qsa } from "./dom.js";

const SEQUENCE_MS = 1200;
const ROWS = "main .data-table tbody tr, main [data-row]";

let prefix = "";
let prefixTimer = 0;

const enabled = () => qs(".shell")?.dataset.shortcuts !== "off";

function activate(key) {
  const target = qsa(`[data-shortcut="${key}"]`).find((node) => isVisible(node) && !node.disabled);
  if (!target) {
    // Etkinlik çubuğu dar ekranda gizlidir; bağlantı yine de izlenir.
    const link = qs(`a[data-shortcut="${key}"]`);
    if (!link) return false;
    window.location.assign(link.href);
    return true;
  }
  target.focus();
  target.click();
  return true;
}

function rows() {
  return qsa(ROWS).filter(isVisible);
}

function moveCursor(step) {
  const all = rows();
  if (!all.length) return false;
  const current = all.findIndex((row) => row.classList.contains("is-cursor"));
  const next = current < 0 ? (step > 0 ? 0 : all.length - 1) : Math.min(all.length - 1, Math.max(0, current + step));
  all.forEach((row, index) => row.classList.toggle("is-cursor", index === next));
  const row = all[next];
  // Odak satırın ana bağlantısına taşınır: Enter kendiliğinden açar, ekran okuyucu satırı okur.
  const link = row.querySelector(".cell-primary a, a[href]");
  if (link) link.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
  return true;
}

const cursorRow = () => qs(".is-cursor") ?? document.activeElement?.closest?.(ROWS) ?? null;

function openRow() {
  const row = cursorRow();
  const link = row?.querySelector(".cell-primary a, a[href]");
  if (!link) return false;
  link.click();
  return true;
}

function selectRow() {
  const box = cursorRow()?.querySelector("[data-select-item]");
  if (!box) return false;
  box.checked = !box.checked;
  box.dispatchEvent(new Event("change", { bubbles: true }));
  return true;
}

function editRow() {
  const inRow = cursorRow()?.querySelector('[data-shortcut-row="e"]');
  if (inRow) {
    inRow.click();
    return true;
  }
  return activate("e");
}

function save(event) {
  const button = qsa('[data-shortcut="save"]').find(isVisible);
  if (button) {
    event.preventDefault();
    button.click();
    return;
  }
  const form = document.activeElement?.closest?.("main form");
  if (form instanceof HTMLFormElement && form.method.toLowerCase() === "post") {
    event.preventDefault();
    form.requestSubmit();
  }
}

function onKeydown(event) {
  if (event.defaultPrevented || event.isComposing) return;
  const key = event.key;

  if ((event.ctrlKey || event.metaKey) && !event.altKey && key.toLowerCase() === "s") {
    if (!qs("dialog[open]")) save(event);
    return;
  }
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (!enabled() || isTypingTarget(event.target) || qs("dialog[open]")) return;

  if (prefix) {
    const sequence = `${prefix} ${key.toLowerCase()}`;
    prefix = "";
    window.clearTimeout(prefixTimer);
    if (activate(sequence)) event.preventDefault();
    return;
  }

  let handled = true;
  if (key === "g") {
    prefix = "g";
    prefixTimer = window.setTimeout(() => {
      prefix = "";
    }, SEQUENCE_MS);
  } else if (key === "?") {
    openDialog("shortcuts-dialog");
  } else if (key === "/") {
    const input = qsa("[data-filter-input]").find(isVisible);
    if (input) {
      input.focus();
      input.select();
    } else handled = false;
  } else if (key === "j") handled = moveCursor(1);
  else if (key === "k") handled = moveCursor(-1);
  else if (key === "x") handled = selectRow();
  else if (key === "e") handled = editRow();
  else if (key === "n") handled = activate("n");
  else if (key === "Enter" && !event.target.closest?.("a, button, summary, [role='button']")) handled = openRow();
  else if (key === "Escape") {
    qsa(".is-cursor").forEach((row) => row.classList.remove("is-cursor"));
    handled = false;
  } else handled = false;

  if (handled) event.preventDefault();
}

export function initShortcuts() {
  if (!qs(".shell")) return;
  document.addEventListener("keydown", onKeydown);
}
