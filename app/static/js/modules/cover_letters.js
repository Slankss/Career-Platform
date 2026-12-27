// Ön yazı düzenleyicisi: otomatik kayıt, sözcük ve karakter sayacı.
// Kayıttan sonra `letter-saved` olayı yayınlanır; yan panel (HTMX) bu olayla kendini yeniler.
// Sunucudan gelen değerler yalnız `textContent` ile yazılır; HTML üretilmez.

import { announce, api } from "../app.js";

const SAVE_DELAY_MS = 1500;
const numberFormat = new Intl.NumberFormat("tr-TR");

function countWords(text) {
  const trimmed = text.trim();
  return trimmed ? trimmed.split(/\s+/u).length : 0;
}

function initEditor(form) {
  const url = form.dataset.letterAutosave;
  const title = form.querySelector("[data-letter-title]");
  const body = form.querySelector("[data-letter-body]");
  const status = form.querySelector("[data-letter-status]");
  const words = form.querySelector("[data-letter-words]");
  const chars = form.querySelector("[data-letter-chars]");
  if (!url || !(title instanceof HTMLInputElement) || !(body instanceof HTMLTextAreaElement)) return;

  let saved = { title: title.value, body: body.value };
  let timer = 0;
  let pending = null;
  let leaving = false;

  const isDirty = () => title.value !== saved.title || body.value !== saved.body;

  function setStatus(text, state) {
    if (!status) return;
    status.textContent = text;
    status.dataset.state = state;
  }

  function updateCounts() {
    if (words) words.textContent = numberFormat.format(countWords(body.value));
    if (chars) chars.textContent = numberFormat.format(body.value.length);
  }

  async function save() {
    window.clearTimeout(timer);
    if (pending) await pending;
    if (!isDirty() || leaving) return true;
    const snapshot = { title: title.value, body: body.value };
    setStatus("Kaydediliyor…", "saving");
    pending = api.post(url, snapshot);
    const result = await pending;
    pending = null;
    if (!result.ok) {
      const message = `Kaydedilemedi: ${result.error ?? "bilinmeyen hata"}`;
      setStatus(message, "error");
      announce(message);
      return false;
    }
    saved = snapshot;
    const note = snapshot.title.trim() ? "" : " (başlık boş: eski başlık korundu)";
    setStatus(`Kaydedildi ${result.saved_at ?? ""}`.trim() + note, "saved");
    document.body.dispatchEvent(new CustomEvent("letter-saved", { bubbles: true }));
    if (isDirty()) schedule();
    return true;
  }

  function schedule() {
    window.clearTimeout(timer);
    setStatus("Kaydedilmemiş değişiklik var", "dirty");
    timer = window.setTimeout(save, SAVE_DELAY_MS);
  }

  for (const input of [title, body]) {
    input.addEventListener("input", () => {
      updateCounts();
      if (isDirty()) schedule();
    });
    // Alan odağı bırakınca beklemeden kaydet: ardından tıklanan eylem güncel metni görsün.
    input.addEventListener("change", () => {
      if (isDirty()) save();
    });
  }

  // Form gönderilirken sayfa zaten bütün metni taşır; yarışan bir otomatik kayıt başlatılmaz.
  form.addEventListener("submit", () => {
    leaving = true;
    window.clearTimeout(timer);
  });

  // Dışa aktarma kayıtlı metni indirir: kaydedilmemiş değişiklik varsa önce kaydedilir.
  document.addEventListener("click", async (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const link = target?.closest("a[data-letter-export]");
    if (!(link instanceof HTMLAnchorElement) || !isDirty()) return;
    event.preventDefault();
    if (await save()) window.location.assign(link.href);
  });

  window.addEventListener("beforeunload", (event) => {
    if (isDirty() && !leaving) event.preventDefault();
  });

  updateCounts();
}

for (const form of document.querySelectorAll("[data-letter-form]")) {
  if (form instanceof HTMLFormElement) initEditor(form);
}
