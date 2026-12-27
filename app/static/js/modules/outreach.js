// Outreach modülünün betiği: posta hesabı formunda hazır sunucu ayarlarını (ör. Gmail) alanlara yazar.
// Şablon önizlemesi HTMX ile sunucudan gelir; burada veriyle HTML üretilmez.

import { announce } from "../app.js";

function applyPreset(button) {
  const form = button.closest("form");
  if (!form) return;
  let preset;
  try {
    preset = JSON.parse(button.dataset.outreachPreset || "{}");
  } catch {
    return;
  }
  for (const [name, value] of Object.entries(preset)) {
    const input = form.elements.namedItem(name);
    if (input instanceof HTMLInputElement) {
      input.value = String(value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }
  announce(button.dataset.outreachPresetMessage || "Sunucu ayarları dolduruldu.");
  const password = form.elements.namedItem("password");
  if (password instanceof HTMLInputElement) password.focus();
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const button = target?.closest("[data-outreach-preset]");
  if (button instanceof HTMLElement) applyPreset(button);
});
