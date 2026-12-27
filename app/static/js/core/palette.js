// Komut paleti (Ctrl/Cmd+K). `system.search` ucuyla konuşur:
//   {mode, query, commands: [{id, label, group, icon, shortcut, url, method, confirm, action}],
//    results: [{label, url, kind, icon, detail, group}], prefixes}
// Önekler: ">" komut, "@" şirket ve kişi, "#" başvuru ve ilan, "?" yardım.
// ARIA: giriş alanı combobox, liste listbox; seçili satır aria-activedescendant ile bildirilir.
// aria-expanded seçenek varken "true" olur. Küme başlıkları sunum öğesidir; listbox düz kaldığı için
// küme adı her seçeneğin erişilebilir adına görünmez bir ek olarak yazılır.

import { api } from "./api.js";
import { openDialog } from "./dialog.js";
import { closestOf, csrfToken, el, icon, isMac } from "./dom.js";
import { setPreference } from "./ui.js";

const DEBOUNCE_MS = 140;
const PREFIX_HELP = [
  { prefix: ">", label: "Komut çalıştır", detail: "> tema" },
  { prefix: "@", label: "Şirket ve kişilerde ara", detail: "@ad" },
  { prefix: "#", label: "Başvuru ve ilanlarda ara", detail: "#unvan" },
  { prefix: "?", label: "Bu yardımı göster", detail: "?" },
];

let dialog;
let input;
let list;
let status;
let options = [];
let activeIndex = -1;
let controller = null;
let timer = 0;
let pending = null; // onay bekleyen komut
let currentGroup = "";

function syncExpanded() {
  input.setAttribute("aria-expanded", options.length > 0 && dialog.open ? "true" : "false");
}

function setActive(index) {
  syncExpanded();
  if (!options.length) {
    activeIndex = -1;
    input.removeAttribute("aria-activedescendant");
    return;
  }
  activeIndex = (index + options.length) % options.length;
  options.forEach((option, position) => {
    option.node.setAttribute("aria-selected", position === activeIndex ? "true" : "false");
  });
  const current = options[activeIndex].node;
  input.setAttribute("aria-activedescendant", current.id);
  current.scrollIntoView({ block: "nearest" });
}

function addGroup(title) {
  currentGroup = title;
  list.append(el("li", { class: "palette-group", role: "presentation", text: title }));
}

function addOption({ label, iconName, detail, shortcut, danger, run }) {
  const node = el(
    "li",
    {
      class: `palette-option${danger ? " palette-option-danger" : ""}`,
      role: "option",
      id: `palette-option-${options.length}`,
      "aria-selected": "false",
    },
    icon(iconName || "chevron-right"),
    el("span", { class: "palette-option-label", text: label }),
    currentGroup ? el("span", { class: "visually-hidden", text: `, ${currentGroup}` }) : null,
    detail ? el("span", { class: "palette-option-detail", text: detail }) : null,
    shortcut ? el("kbd", { text: shortcut }) : null,
  );
  options.push({ node, run });
  list.append(node);
}

function reset() {
  list.replaceChildren();
  options = [];
  activeIndex = -1;
  currentGroup = "";
  input.removeAttribute("aria-activedescendant");
  syncExpanded();
  dialog.querySelector(".palette-note")?.remove();
}

function close() {
  if (dialog.open) dialog.close();
}

function postCommand(command) {
  // Durum değiştiren komut: CSRF'li gerçek form gönderimi (yanıt yönlendirme + bildirimdir).
  const form = el(
    "form",
    { method: "post", action: command.url, hidden: true },
    el("input", { type: "hidden", name: "csrf_token", value: csrfToken() }),
  );
  document.body.append(form);
  form.submit();
}

function runAction(action) {
  const [kind, value] = action.split(":");
  close();
  if (kind === "theme" || kind === "density") setPreference(kind, value);
  else if (kind === "dialog") openDialog(value);
  else document.dispatchEvent(new CustomEvent("palette:action", { detail: { action } }));
}

function askToRun(command) {
  // POST ve onay isteyen komutlar ikinci bir onay satırı gösterir; yanlışlıkla Enter ile çalışmaz.
  reset();
  pending = command;
  const note = el("p", {
    class: "palette-note",
    id: "palette-note",
    text: command.confirm || `"${command.label}" komutu çalıştırılsın mı?`,
  });
  list.before(note);
  addOption({
    label: "Evet, çalıştır",
    iconName: "check",
    danger: Boolean(command.confirm),
    run: () => {
      close();
      if (command.action) runAction(command.action);
      else postCommand(command);
    },
  });
  addOption({ label: "Vazgeç", iconName: "x", run: () => search(input.value) });
  setActive(1);
  status.textContent = `${note.textContent} Onaylamak için "Evet, çalıştır" satırını seçin.`;
}

function runCommand(command) {
  const isPost = (command.method || "GET").toUpperCase() !== "GET";
  if (command.confirm || isPost) {
    askToRun(command);
    return;
  }
  if (command.action) {
    runAction(command.action);
    return;
  }
  if (command.url) window.location.assign(command.url);
}

function render(payload, rawQuery) {
  reset();
  pending = null;
  const commands = payload.commands ?? [];
  const results = payload.results ?? [];

  if (payload.mode === "help") {
    addGroup("Önekler");
    for (const item of PREFIX_HELP) {
      addOption({
        label: item.label,
        iconName: "circle-help",
        detail: item.detail,
        run: () => {
          input.value = item.prefix === "?" ? "" : `${item.prefix} `;
          input.focus();
          search(input.value);
        },
      });
    }
  }

  const groups = new Map();
  for (const result of results) {
    const key = result.group || "Sonuçlar";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(result);
  }
  for (const [title, entries] of groups) {
    addGroup(title);
    for (const result of entries) {
      addOption({
        label: result.label,
        iconName: result.icon,
        detail: result.detail,
        run: () => window.location.assign(result.url),
      });
    }
  }

  const commandGroups = new Map();
  for (const command of commands) {
    const key = command.group || "Komutlar";
    if (!commandGroups.has(key)) commandGroups.set(key, []);
    commandGroups.get(key).push(command);
  }
  for (const [title, entries] of commandGroups) {
    addGroup(title);
    for (const command of entries) {
      addOption({
        label: command.label,
        iconName: command.icon,
        shortcut: command.shortcut,
        danger: Boolean(command.confirm),
        run: () => runCommand(command),
      });
    }
  }

  if (!options.length) {
    list.append(
      el("li", {
        class: "palette-empty",
        role: "presentation",
        text: rawQuery.trim() ? "Sonuç yok. Komutlar için > yazın, yardım için ? yazın." : "Yazmaya başlayın.",
      }),
    );
    status.textContent = "Sonuç yok.";
    setActive(-1);
    return;
  }
  status.textContent = `${options.length} sonuç.`;
  setActive(0);
}

async function search(rawQuery) {
  controller?.abort();
  controller = new AbortController();
  const payload = await api.get(dialog.dataset.searchUrl, { q: rawQuery }, { signal: controller.signal });
  if (payload.aborted) return;
  if (!payload.ok) {
    reset();
    list.append(el("li", { class: "palette-empty", role: "presentation", text: payload.error || "Arama yapılamadı." }));
    status.textContent = payload.error || "Arama yapılamadı.";
    return;
  }
  render(payload, rawQuery);
}

export function openPalette(prefill = "") {
  if (!dialog) return;
  if (dialog.open) {
    input.focus();
    return;
  }
  // Üstte başka bir katman varsa önce o kapanır (üst üste modal yok).
  document.querySelectorAll("dialog[open]").forEach((other) => other.close());
  input.value = prefill;
  reset();
  openDialog(dialog);
  input.focus();
  search(prefill);
}

function onKeydown(event) {
  if (event.key === "ArrowDown") {
    event.preventDefault();
    setActive(activeIndex + 1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    setActive(activeIndex - 1);
  } else if (event.key === "Home" && options.length && !input.value) {
    event.preventDefault();
    setActive(0);
  } else if (event.key === "End" && options.length && !input.value) {
    event.preventDefault();
    setActive(options.length - 1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    // Yazı dizgisi (IME) onayı satırı çalıştırmasın.
    if (event.isComposing) return;
    options[activeIndex]?.run();
  } else if (event.key === "Escape" && pending) {
    // Onay satırındayken Esc önce onayı iptal eder.
    event.preventDefault();
    search(input.value);
  }
}

export function initPalette() {
  dialog = document.getElementById("command-palette");
  if (!(dialog instanceof HTMLDialogElement)) return;
  input = dialog.querySelector("#palette-input");
  list = dialog.querySelector("#palette-list");
  status = dialog.querySelector("#palette-status");

  if (isMac()) {
    document.querySelectorAll("[data-mod-key]").forEach((node) => {
      node.textContent = "Cmd K";
    });
  }

  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (dialog.open) close();
      else openPalette();
    }
  });

  document.addEventListener("click", (event) => {
    if (closestOf(event, "[data-palette-open]")) {
      openPalette();
      return;
    }
    if (closestOf(event, "[data-palette-close]")) {
      close();
      return;
    }
    const option = closestOf(event, ".palette-option");
    if (option && list.contains(option)) {
      options.find((entry) => entry.node === option)?.run();
    }
  });

  list.addEventListener("mousemove", (event) => {
    const option = closestOf(event, ".palette-option");
    const index = options.findIndex((entry) => entry.node === option);
    if (index >= 0 && index !== activeIndex) setActive(index);
  });

  input.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => search(input.value), DEBOUNCE_MS);
  });
  input.addEventListener("keydown", onKeydown);

  // Onay satırı açıkken Esc paleti kapatmaz, yalnız onayı iptal eder.
  dialog.addEventListener("cancel", (event) => {
    if (!pending) return;
    event.preventDefault();
    search(input.value);
  });

  dialog.addEventListener("close", () => {
    controller?.abort();
    window.clearTimeout(timer);
    pending = null;
    syncExpanded();
  });
}
