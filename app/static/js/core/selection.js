// Toplu seçim. Kapsayıcı `data-select-scope`; içinde `data-select-all` (tümünü seç), `data-select-item`
// (satır kutuları), `data-bulk-bar` (toplu eylem çubuğu), `data-select-count` ve `data-select-clear` bulunur.
// Shift ile tıklama aradaki satırları da seçer.

import { announce, closestOf, onContent, qsa } from "./dom.js";

const lastClicked = new WeakMap();

function refresh(scope, { silent = false } = {}) {
  const items = qsa("[data-select-item]", scope);
  const checked = items.filter((item) => item.checked);
  for (const item of items) {
    item.closest("tr, [data-row]")?.classList.toggle("is-selected", item.checked);
  }
  for (const all of qsa("[data-select-all]", scope)) {
    all.checked = items.length > 0 && checked.length === items.length;
    all.indeterminate = checked.length > 0 && checked.length < items.length;
  }
  for (const counter of qsa("[data-select-count]", scope)) {
    counter.textContent = String(checked.length);
  }
  for (const bar of qsa("[data-bulk-bar]", scope)) {
    const wasHidden = bar.hidden;
    bar.hidden = checked.length === 0;
    // Görünür olan canlı bölge sayıyı kendisi okur; ilk belirişte ve kapanışta elle duyurulur.
    if (silent) continue;
    if (wasHidden && !bar.hidden) announce(bar.querySelector(".bulk-count")?.textContent.trim());
    else if (!wasHidden && bar.hidden) announce("Seçim temizlendi.");
  }
}

export function selectedCount(scope) {
  return qsa("[data-select-item]:checked", scope).length;
}

export function initSelection() {
  onContent((root) => {
    qsa("[data-select-scope]", root).forEach((scope) => refresh(scope, { silent: true }));
  });

  document.addEventListener("click", (event) => {
    const item = closestOf(event, "[data-select-item]");
    if (item) {
      const scope = item.closest("[data-select-scope]");
      if (!scope) return;
      const previous = lastClicked.get(scope);
      if (event.shiftKey && previous && previous !== item && previous.isConnected) {
        const items = qsa("[data-select-item]", scope);
        const [from, to] = [items.indexOf(previous), items.indexOf(item)].sort((a, b) => a - b);
        for (const between of items.slice(from, to + 1)) between.checked = item.checked;
      }
      lastClicked.set(scope, item);
      return;
    }
    const clear = closestOf(event, "[data-select-clear]");
    if (clear) {
      const scope = clear.closest("[data-select-scope]");
      if (!scope) return;
      for (const selected of qsa("[data-select-item]", scope)) selected.checked = false;
      refresh(scope);
      qsa("[data-select-all]", scope)[0]?.focus();
    }
  });

  document.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    const scope = target.closest("[data-select-scope]");
    if (!scope) return;
    if (target.matches("[data-select-all]")) {
      for (const item of qsa("[data-select-item]", scope)) item.checked = target.checked;
      refresh(scope);
    } else if (target.matches("[data-select-item]")) {
      refresh(scope);
    }
  });
}
