// DOM yardımcıları. Kural: veri HTML olarak yazılmaz; öğeler createElement + textContent ile kurulur
// (CSP `script-src 'self'` ve XSS güvenliği).

const SVG_NS = "http://www.w3.org/2000/svg";

export const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.content ?? "";

export const qs = (selector, root = document) => root.querySelector(selector);
export const qsa = (selector, root = document) => Array.from(root.querySelectorAll(selector));

/** Olay hedefinden yukarı doğru `selector` ile eşleşen ilk öğe (metin düğümlerine karşı güvenli). */
export function closestOf(event, selector) {
  const target = event.target instanceof Element ? event.target : event.target?.parentElement;
  return target ? target.closest(selector) : null;
}

/**
 * Öğe kurar: el("button", {class: "btn", type: "button", dataset: {copy: "x"}, text: "Kopyala"}, child, ...)
 * `text` textContent'e, `dataset` data-* özniteliklerine, diğer anahtarlar özniteliklere yazılır
 * (false/null/undefined atlanır, true boş öznitelik olur).
 */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === false || value === null || value === undefined) continue;
    if (key === "text") node.textContent = String(value);
    else if (key === "class") node.className = String(value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}

const spriteUrl = () => document.body.dataset.spriteUrl ?? "/static/icons/sprite.svg";

/** Sprite ikonu (ui.icon makrosunun JS karşılığı). `label` verilmezse süs sayılır. */
export function icon(name, { size = null, className = "", label = null } = {}) {
  const svg = document.createElementNS(SVG_NS, "svg");
  const classes = ["icon", size ? `icon-${size}` : "", className].filter(Boolean).join(" ");
  svg.setAttribute("class", classes);
  for (const [key, value] of Object.entries({
    width: "16",
    height: "16",
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    focusable: "false",
  })) {
    svg.setAttribute(key, value);
  }
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  const use = document.createElementNS(SVG_NS, "use");
  use.setAttribute("href", `${spriteUrl()}#${name}`);
  svg.append(use);
  return svg;
}

/** Var olan bir ikonun simgesini değiştirir (ör. göz -> üstü çizili göz). */
export function setIcon(root, name) {
  const use = root?.querySelector("use");
  if (use) use.setAttribute("href", `${spriteUrl()}#${name}`);
}

/**
 * Ekran okuyucuya duyuru. Görsel karşılığı olmayan durum değişiklikleri içindir
 * (seçim sayısı, iş özeti, tema). `assertive: true` yalnız hata için.
 */
export function announce(message, { assertive = false } = {}) {
  const region = document.getElementById(assertive ? "live-alert" : "live-status");
  if (!region || !message) return;
  // Aynı metin art arda gelirse de okunsun diye önce boşaltılır.
  region.textContent = "";
  window.setTimeout(() => {
    region.textContent = message;
  }, 50);
}

/** Odak bir yazı alanında mı? Tek tuşlu kısayollar bu durumda çalışmaz. */
export function isTypingTarget(target) {
  if (!(target instanceof Element)) return false;
  if (target.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])")) {
    const input = target.closest("input");
    // Onay kutusu ve radyo yazı alanı değildir.
    return !(input && ["checkbox", "radio", "button", "submit"].includes(input.type));
  }
  return Boolean(target.closest("[role='combobox'], [role='textbox']"));
}

export function setCookie(name, value, days = 365) {
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${name}=${encodeURIComponent(value)}; Max-Age=${days * 86400}; Path=/; SameSite=Lax${secure}`;
}

export const isVisible = (node) => Boolean(node && (node.offsetParent !== null || node.getClientRects().length));

export const isMac = () => /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");

// --- İçerik başlatıcıları -----------------------------------------------------------------------
// Sayfa yüklenince ve her HTMX yerleşiminden sonra çalışır; işlevler yinelenen çağrıya dayanıklı olmalıdır.

const contentHooks = [];

export function onContent(hook) {
  contentHooks.push(hook);
}

export function initContent(root = document) {
  for (const hook of contentHooks) {
    try {
      hook(root);
    } catch (error) {
      console.error(error);
    }
  }
}
