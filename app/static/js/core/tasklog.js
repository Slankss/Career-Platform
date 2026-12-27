// Görev günlüğü (ui.task_log). Parça iki saniyede bir HTMX ile baştan çizilir; kullanıcının seçimleri
// (duraklat, yalnız hatalar, kaydırma konumu) burada tutulur ve her yenilemeden sonra geri uygulanır.
// Satırlar ekran okuyucuya tek tek okunmaz (aria-live="off"); durum özeti en sık 10 saniyede bir duyurulur.

import { announce, closestOf, onContent, qsa } from "./dom.js";
import { copyText } from "./ui.js";

const ANNOUNCE_EVERY_MS = 10000;
const ACTIVE = new Set(["queued", "running"]);
const states = new Map();

function stateOf(log) {
  if (!states.has(log.id)) {
    states.set(log.id, {
      paused: false,
      errorsOnly: false,
      pinned: true,
      scrollTop: 0,
      summary: null,
      status: log.dataset.runStatus,
      announcedAt: 0,
    });
  }
  return states.get(log.id);
}

function setPressed(button, pressed, label) {
  if (!button) return;
  button.setAttribute("aria-pressed", pressed ? "true" : "false");
  const text = button.querySelector(".btn-label");
  if (text && label) text.textContent = label;
}

function apply(log) {
  const state = stateOf(log);
  log.classList.toggle("is-errors-only", state.errorsOnly);
  log.classList.toggle("is-paused", state.paused);
  setPressed(log.querySelector("[data-log-errors]"), state.errorsOnly);
  setPressed(log.querySelector("[data-log-pause]"), state.paused, state.paused ? "Sürdür" : "Duraklat");

  const lines = log.querySelector(".task-log-lines");
  if (lines) {
    // En alttaysa yeni satırları izler; kullanıcı yukarı kaydırdıysa yerinde kalır.
    lines.scrollTop = state.pinned ? lines.scrollHeight : state.scrollTop;
    if (!lines.dataset.bound) {
      lines.dataset.bound = "1";
      lines.addEventListener(
        "scroll",
        () => {
          state.scrollTop = lines.scrollTop;
          state.pinned = lines.scrollTop + lines.clientHeight >= lines.scrollHeight - 8;
        },
        { passive: true },
      );
    }
  }

  const summary = log.dataset.summary;
  const status = log.dataset.runStatus;
  const finished = ACTIVE.has(state.status) && !ACTIVE.has(status);
  const now = Date.now();
  if (state.summary !== null && summary !== state.summary && (finished || now - state.announcedAt >= ANNOUNCE_EVERY_MS)) {
    announce(summary);
    state.announcedAt = now;
  }
  if (finished) {
    // Durum çubuğundaki "çalışan işler" hemen güncellensin.
    const statusBar = document.getElementById("status-live");
    if (statusBar && window.htmx) window.htmx.trigger(statusBar, "status:refresh");
  }
  state.summary = summary;
  state.status = status;
}

function logText(log) {
  return qsa(".log-line", log)
    .filter((line) => !line.classList.contains("log-empty"))
    .filter((line) => !log.classList.contains("is-errors-only") || line.classList.contains("log-error"))
    .map((line) =>
      [".log-time", ".log-level", ".log-message"].map((part) => line.querySelector(part)?.textContent.trim() ?? "").join(" "),
    )
    .join("\n");
}

export function initTaskLogs() {
  onContent((root) => qsa("[data-task-log]", root).forEach(apply));

  document.addEventListener("click", (event) => {
    const button = closestOf(event, "[data-log-pause], [data-log-errors], [data-log-copy]");
    const log = button?.closest("[data-task-log]");
    if (!log) return;
    const state = stateOf(log);
    if (button.matches("[data-log-pause]")) {
      state.paused = !state.paused;
      apply(log);
      announce(state.paused ? "Günlük akışı duraklatıldı." : "Günlük akışı sürüyor.");
    } else if (button.matches("[data-log-errors]")) {
      state.errorsOnly = !state.errorsOnly;
      apply(log);
    } else {
      copyText(logText(log), "Günlük panoya kopyalandı.");
    }
  });

  // Duraklatılmışken yoklama isteği gönderilmez (parça yerinde kalır, okunabilir).
  document.body.addEventListener("htmx:beforeRequest", (event) => {
    const source = event.detail.elt;
    if (!(source instanceof Element) || !source.matches("[data-task-log]")) return;
    if (stateOf(source).paused || document.visibilityState === "hidden") event.preventDefault();
  });
}
