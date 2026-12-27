// Küçük genel davranışlar: görünüm tercihleri, kenar çubuğu, göreli zaman, kopyalama, kendiliğinden
// gönderim, göster/gizle, parola göster, şablon düzenleyici, tablo kart etiketleri, durum çubuğu yoklaması.

import { api } from "./api.js";
import { announce, closestOf, el, onContent, qs, qsa, setCookie, setIcon } from "./dom.js";
import { toast } from "./toast.js";

// --- Görünüm tercihleri ---------------------------------------------------------------------------

const PREFS = {
  theme: {
    values: ["dark", "light"],
    labels: { dark: "koyu", light: "açık" },
    icons: { dark: "moon", light: "sun" },
    name: "Tema",
    apply: (value) => {
      document.documentElement.dataset.bsTheme = value;
      qs('meta[name="color-scheme"]')?.setAttribute("content", value);
    },
    current: () => document.documentElement.dataset.bsTheme || "dark",
  },
  density: {
    values: ["comfortable", "compact"],
    labels: { comfortable: "rahat", compact: "sıkı" },
    icons: { comfortable: "rows-2", compact: "rows-3" },
    name: "Yoğunluk",
    apply: (value) => {
      document.documentElement.dataset.density = value;
    },
    current: () => document.documentElement.dataset.density || "comfortable",
  },
};

const signedIn = () => Boolean(qs(".shell"));

function reflectPreference(key, value) {
  const pref = PREFS[key];
  for (const label of qsa(`[data-pref-label="${key}"]`)) {
    label.textContent = pref.labels[value];
    const button = label.closest("[data-toggle-pref]");
    if (button) {
      button.setAttribute("aria-label", `${pref.name}: ${pref.labels[value]}. Değiştir`);
      setIcon(button, pref.icons[value]);
    }
  }
}

/**
 * Görünüm tercihini hemen uygular ve kaydeder: setPreference("theme", "light"), setPreference("density", "compact").
 * Oturum açıksa `system.set_pref` ucuna, değilse yalnız çereze yazılır.
 */
export async function setPreference(key, value) {
  const pref = PREFS[key];
  if (!pref || !pref.values.includes(value)) return false;
  pref.apply(value);
  reflectPreference(key, value);
  announce(`${pref.name}: ${pref.labels[value]}`);
  // Giriş ve kayıt sayfaları son seçilen temayı çerezden okur.
  if (key === "theme") setCookie("kw_theme", value);
  if (!signedIn()) return true;
  const result = await api.post(document.body.dataset.prefsUrl, { key, value });
  if (!result.ok) toast(result.error ?? "Tercih kaydedilemedi.", "danger");
  return result.ok;
}

function initPreferences() {
  document.addEventListener("click", (event) => {
    const toggle = closestOf(event, "[data-toggle-pref]");
    if (toggle) {
      const pref = PREFS[toggle.dataset.togglePref];
      if (!pref) return;
      const next = pref.values[(pref.values.indexOf(pref.current()) + 1) % pref.values.length];
      setPreference(toggle.dataset.togglePref, next);
      return;
    }
    // data-set-pref="theme:light": belirli bir değeri seçen düğme (ayarlar sayfası).
    const setter = closestOf(event, "[data-set-pref]");
    if (setter) {
      const [key, value] = setter.dataset.setPref.split(":");
      setPreference(key, value);
    }
  });

  document.addEventListener("change", async (event) => {
    const toggle = event.target instanceof HTMLInputElement ? event.target : null;
    if (!toggle?.matches("[data-shortcuts-toggle]")) return;
    const value = toggle.checked ? "on" : "off";
    const shell = qs(".shell");
    if (shell) shell.dataset.shortcuts = value;
    announce(toggle.checked ? "Tek tuşlu kısayollar açık." : "Tek tuşlu kısayollar kapalı.");
    const result = await api.post(document.body.dataset.prefsUrl, { key: "shortcuts", value });
    if (!result.ok) toast(result.error ?? "Tercih kaydedilemedi.", "danger");
  });
}

// --- Bağlam kenar çubuğu --------------------------------------------------------------------------

const wide = window.matchMedia("(min-width: 1200px)");
const medium = window.matchMedia("(min-width: 768px) and (max-width: 1199.98px)");

function syncSidebarToggle() {
  const shell = qs(".shell");
  const root = document.documentElement;
  const expanded = medium.matches ? shell?.classList.contains("is-sidebar-peek") : root.dataset.sidebar !== "collapsed";
  for (const button of qsa("[data-sidebar-toggle]")) {
    button.setAttribute("aria-expanded", expanded ? "true" : "false");
  }
}

function closeSidebarPeek() {
  const shell = qs(".shell.is-sidebar-peek");
  if (!shell) return false;
  shell.classList.remove("is-sidebar-peek");
  syncSidebarToggle();
  return true;
}

function initSidebar() {
  if (!qs("[data-sidebar-toggle]")) return;
  syncSidebarToggle();
  wide.addEventListener("change", () => {
    closeSidebarPeek();
    syncSidebarToggle();
  });

  document.addEventListener("click", (event) => {
    const toggle = closestOf(event, "[data-sidebar-toggle]");
    const shell = qs(".shell");
    if (toggle && shell) {
      if (medium.matches) {
        // Orta genişlikte kenar çubuğu içeriğin üstüne açılır; tercih olarak saklanmaz.
        const open = shell.classList.toggle("is-sidebar-peek");
        if (open) qs("#context-sidebar a, #context-sidebar button")?.focus();
      } else {
        const collapsed = document.documentElement.dataset.sidebar !== "collapsed";
        document.documentElement.dataset.sidebar = collapsed ? "collapsed" : "open";
        setCookie("kw_sidebar", collapsed ? "collapsed" : "open");
      }
      syncSidebarToggle();
      return;
    }
    if (!closestOf(event, "#context-sidebar")) closeSidebarPeek();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !qs("dialog[open]") && closeSidebarPeek()) {
      qs("[data-sidebar-toggle]")?.focus();
    }
  });
}

// --- Göreli zaman ----------------------------------------------------------------------------------
// Sunucudaki `core.timeutil.reltime` ile aynı sözcükler.

export function relativeTime(date, now = new Date()) {
  const diff = (date.getTime() - now.getTime()) / 1000;
  const past = diff < 0;
  const seconds = Math.abs(diff);
  const tail = past ? "önce" : "sonra";
  if (seconds < 45) return past ? "az önce" : "birazdan";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} dakika ${tail}`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} saat ${tail}`;
  const days = Math.round(hours / 24);
  if (days === 1) return past ? "dün" : "yarın";
  if (days < 7) return `${days} gün ${tail}`;
  if (days < 30) return `${Math.round(days / 7)} hafta ${tail}`;
  if (days < 365) return `${Math.max(1, Math.round(days / 30))} ay ${tail}`;
  return `${Math.max(1, Math.round(days / 365))} yıl ${tail}`;
}

function refreshRelativeTimes(root = document) {
  const now = new Date();
  for (const node of qsa("time[data-reltime]", root)) {
    const date = new Date(node.getAttribute("datetime"));
    if (Number.isNaN(date.getTime())) continue;
    const text = relativeTime(date, now);
    if (node.textContent !== text) node.textContent = text;
  }
}

function initRelativeTimes() {
  onContent(refreshRelativeTimes);
  window.setInterval(() => {
    if (document.visibilityState === "visible") refreshRelativeTimes();
  }, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refreshRelativeTimes();
  });
}

// --- Kopyalama -------------------------------------------------------------------------------------

/** Metni panoya yazar ve sonucu bildirir. */
export async function copyText(text, message = "Panoya kopyalandı.") {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      // Güvenli olmayan bağlamda (http) Clipboard API yoktur.
      const helper = el("textarea", { class: "visually-hidden", "aria-hidden": "true", tabindex: "-1" });
      helper.value = text;
      document.body.append(helper);
      helper.select();
      const copied = document.execCommand("copy");
      helper.remove();
      if (!copied) throw new Error("copy");
    }
    toast(message, "success");
    return true;
  } catch {
    toast("Kopyalanamadı. Metni seçip elle kopyalayın.", "danger");
    return false;
  }
}

function initCopy() {
  document.addEventListener("click", (event) => {
    const button = closestOf(event, "[data-copy], [data-copy-target]");
    if (!button) return;
    let text = button.dataset.copy;
    if (text === undefined) {
      const target = qs(button.dataset.copyTarget);
      if (!target) return;
      text = "value" in target ? target.value : target.textContent;
    }
    copyText(text ?? "");
  });
}

// --- Küçük form davranışları -----------------------------------------------------------------------

function initForms() {
  // data-autosubmit: değer değişince form gönderilir (süzgeç seçimleri).
  document.addEventListener("change", (event) => {
    const control = event.target instanceof Element ? event.target.closest("[data-autosubmit]") : null;
    control?.closest("form")?.requestSubmit();
  });

  // data-toggle-target="#secici": düğme hedefi gösterir/gizler; onay kutusu ve radyo işaretliyken gösterir.
  const syncToggle = (control) => {
    const target = qs(control.dataset.toggleTarget);
    if (!target) return;
    if (control instanceof HTMLInputElement && ["checkbox", "radio"].includes(control.type)) {
      target.hidden = !control.checked;
    }
    control.setAttribute("aria-expanded", target.hidden ? "false" : "true");
  };
  onContent((root) => qsa("[data-toggle-target]", root).forEach(syncToggle));
  document.addEventListener("click", (event) => {
    const control = closestOf(event, "[data-toggle-target]");
    if (!control || control instanceof HTMLInputElement) return;
    const target = qs(control.dataset.toggleTarget);
    if (!target) return;
    target.hidden = !target.hidden;
    syncToggle(control);
    if (!target.hidden) target.querySelector("input, select, textarea, button, a[href]")?.focus();
  });
  document.addEventListener("change", (event) => {
    const control = event.target instanceof HTMLInputElement ? event.target : null;
    if (!control) return;
    if (control.matches("[data-toggle-target]")) syncToggle(control);
    if (control.type === "radio" && control.name) {
      // Aynı gruptaki diğer radyolar da hedeflerini günceller.
      qsa(`input[type="radio"][data-toggle-target]`, control.form ?? document)
        .filter((other) => other.name === control.name)
        .forEach(syncToggle);
    }
  });

  // Parola göster/gizle.
  document.addEventListener("click", (event) => {
    const button = closestOf(event, "[data-password-toggle]");
    if (!button) return;
    const input = document.getElementById(button.getAttribute("aria-controls"));
    if (!input) return;
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    button.setAttribute("aria-pressed", reveal ? "true" : "false");
    const label = reveal ? "Parolayı gizle" : "Parolayı göster";
    button.setAttribute("aria-label", label);
    button.title = label;
    setIcon(button, reveal ? "eye-off" : "eye");
  });

  // Gönderim sırasında düğme bekleme durumuna geçer (çift gönderimi önler). HTMX formlarını htmx-setup yönetir.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    const submitter = event.submitter;
    if (!(form instanceof HTMLFormElement) || !(submitter instanceof HTMLButtonElement)) return;
    if (event.defaultPrevented || form.matches("[hx-post], [hx-get], [hx-put], [hx-patch], [hx-delete], [data-no-loading]")) return;
    if (form.target && form.target !== "_self") return;
    // Devre dışı bırakma bir sonraki döngüye ertelenir; yoksa düğmenin adı/değeri forma girmez.
    window.setTimeout(() => {
      submitter.classList.add("is-loading");
      submitter.setAttribute("aria-busy", "true");
      submitter.dataset.submitting = "1";
      submitter.disabled = true;
    }, 0);
    // Yanıt bir dosya indirmesiyse sayfa değişmez; düğme geri açılır.
    window.setTimeout(() => clearLoading(submitter), 8000);
  });
  // Geri tuşuyla dönülen sayfada (bfcache) düğme bekler durumda kalmasın.
  window.addEventListener("pageshow", () => qsa("button[data-submitting]").forEach(clearLoading));
}

function clearLoading(button) {
  if (button.dataset.submitting === undefined) return;
  delete button.dataset.submitting;
  button.classList.remove("is-loading");
  button.removeAttribute("aria-busy");
  button.disabled = false;
}

// --- Şablon düzenleyici (ui.code_block mode="edit") --------------------------------------------------

const VARIABLE = /\{\{[^{}\n]*\}\}/g;

function paintMirror(editor) {
  const input = editor.querySelector("textarea");
  const mirror = editor.querySelector(".code-mirror");
  if (!input || !mirror) return;
  const text = input.value;
  const parts = [];
  let cursor = 0;
  for (const match of text.matchAll(VARIABLE)) {
    if (match.index > cursor) parts.push(document.createTextNode(text.slice(cursor, match.index)));
    parts.push(el("span", { class: "tpl-var", text: match[0] }));
    cursor = match.index + match[0].length;
  }
  // Sondaki satır sonu <pre> içinde yükseklik kazanmaz; bir boşluk eklenir ki kaydırma eşleşsin.
  parts.push(document.createTextNode(`${text.slice(cursor)} `));
  mirror.replaceChildren(...parts);
  mirror.scrollTop = input.scrollTop;
}

function initCodeEdit() {
  onContent((root) => {
    for (const editor of qsa("[data-code-edit]", root)) {
      paintMirror(editor);
      const input = editor.querySelector("textarea");
      if (!input || input.dataset.bound) continue;
      input.dataset.bound = "1";
      input.addEventListener("input", () => paintMirror(editor));
      input.addEventListener(
        "scroll",
        () => {
          editor.querySelector(".code-mirror").scrollTop = input.scrollTop;
        },
        { passive: true },
      );
    }
  });

  // data-insert-text + data-insert-target: metni imlecin olduğu yere ekler (değişken düğmeleri).
  document.addEventListener("click", (event) => {
    const button = closestOf(event, "[data-insert-text]");
    if (!button) return;
    const input = qs(button.dataset.insertTarget);
    if (!(input instanceof HTMLTextAreaElement || input instanceof HTMLInputElement)) return;
    input.focus();
    input.setRangeText(button.dataset.insertText, input.selectionStart, input.selectionEnd, "end");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

// --- Tablo -> kart etiketleri ------------------------------------------------------------------------

function labelTableCells(root = document) {
  for (const table of qsa("table.table-cards", root)) {
    const headers = qsa("thead th", table).map((th) => th.textContent.trim());
    for (const row of qsa("tbody tr", table)) {
      Array.from(row.cells).forEach((cell, index) => {
        if (cell.dataset.label !== undefined || cell.colSpan > 1) return;
        if (cell.matches(".col-select, .cell-primary, .cell-actions, .cell-wide")) return;
        if (headers[index]) cell.dataset.label = headers[index];
      });
    }
  }
}

// --- Durum çubuğu ------------------------------------------------------------------------------------
// HTMX'te `allowEval` kapalı olduğu için "yalnız sekme görünürken yokla" koşulu burada uygulanır.

function initStatusBar() {
  const live = document.getElementById("status-live");
  if (!live || !window.htmx) return;
  const idleEvery = Number(live.dataset.statusPoll || 30) * 1000;
  const busyEvery = 5000;
  let lastRun = Date.now();
  let lastSummary = null;
  let announcedAt = 0;

  const refresh = () => {
    lastRun = Date.now();
    window.htmx.trigger(live, "status:refresh");
  };
  const interval = () => (Number(qs("[data-running]", live)?.dataset.running || 0) > 0 ? busyEvery : idleEvery);

  window.setInterval(() => {
    if (document.visibilityState === "visible" && Date.now() - lastRun >= interval()) refresh();
  }, 1000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - lastRun >= busyEvery) refresh();
  });

  live.addEventListener("htmx:afterSwap", () => {
    const list = qs("[data-status-summary]", live);
    if (!list) return;
    const running = Number(list.dataset.running || 0);
    for (const badge of qsa("[data-status-badge]")) badge.hidden = running === 0;
    const summary = list.dataset.statusSummary;
    // İlk yüklemede okunmaz; yalnız değişince ve en sık 30 saniyede bir kibarca duyurulur.
    if (lastSummary !== null && summary !== lastSummary && Date.now() - announcedAt >= 30000) {
      announce(`Durum: ${summary}`);
      announcedAt = Date.now();
    }
    lastSummary = summary;
  });
}

export function initUi() {
  initPreferences();
  initSidebar();
  initRelativeTimes();
  initCopy();
  initForms();
  initCodeEdit();
  onContent(labelTableCells);
  initStatusBar();
}
