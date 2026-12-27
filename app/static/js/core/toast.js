// Bildirimler (toast). Sunucunun çizdiği (flash, HTMX hata parçası) ve JS'in eklediği satırlar aynı
// kurallara uyar: bilgi/başarı kendiliğinden kapanır; hata (role="alert") ve eylem taşıyan bildirim
// ("Geri al") kapatılana kadar kalır.

import { announce, closestOf, el, icon } from "./dom.js";

const ICONS = { info: "info", success: "circle-check", warning: "triangle-alert", danger: "circle-x" };
const LIFETIME = { info: 6000, success: 6000, warning: 10000 };

const region = () => document.getElementById("toast-region");

function arm(item) {
  if (item.dataset.armed) return;
  item.dataset.armed = "1";
  const tone = item.dataset.tone ?? "info";
  const lifetime = LIFETIME[tone];
  // Eylemli bildirim süreyle kapanmaz: klavye kullanıcısı sayfa sonundaki "Geri al"a zamanında ulaşamaz.
  if (!lifetime || item.querySelector(".toast-action")) return;
  let timer = window.setTimeout(() => item.remove(), lifetime);
  // Üzerindeyken ya da odaktayken kapanmaz (okumaya zaman kalsın).
  const pause = () => window.clearTimeout(timer);
  const resume = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => item.remove(), lifetime);
  };
  item.addEventListener("mouseenter", pause);
  item.addEventListener("focusin", pause);
  item.addEventListener("mouseleave", resume);
  item.addEventListener("focusout", resume);
}

/**
 * Bildirim gösterir.
 *   toast("Kaydedildi.", "success")
 *   toast("3 kayıt silindi.", "info", {actionLabel: "Geri al", actionHref: "/..."})
 * tone: info | success | warning | danger. Döndürdüğü öğe `remove()` ile kapatılabilir.
 */
export function toast(message, tone = "info", { actionLabel = null, actionHref = null } = {}) {
  const host = region();
  if (!host || !message) return null;
  const kind = ICONS[tone] ? tone : "info";
  const item = el(
    "div",
    {
      class: `toast-item toast-${kind}`,
      role: kind === "danger" ? "alert" : "status",
      dataset: { toast: "", tone: kind },
    },
    icon(ICONS[kind], { className: "toast-icon" }),
    el("p", { class: "toast-message", text: message }),
    actionLabel && actionHref ? el("a", { class: "toast-action", href: actionHref, text: actionLabel }) : null,
    el(
      "button",
      {
        type: "button",
        class: "btn btn-ghost btn-icon btn-sm",
        "aria-label": "Bildirimi kapat",
        title: "Bildirimi kapat",
        dataset: { toastClose: "" },
      },
      icon("x"),
    ),
  );
  host.append(item);
  return item;
}

export function initToasts() {
  const host = region();
  if (!host) return;

  // Sayfayla gelen (flash) bildirimler canlı bölgede "yeni" sayılmaz; bir kez elle duyurulur.
  const initial = Array.from(host.querySelectorAll("[data-toast]"));
  const polite = initial.filter((item) => item.dataset.tone !== "danger");
  const urgent = initial.filter((item) => item.dataset.tone === "danger");
  const text = (items) => items.map((item) => item.querySelector(".toast-message")?.textContent.trim()).join(" ");
  if (polite.length) announce(text(polite));
  if (urgent.length) announce(text(urgent), { assertive: true });
  initial.forEach(arm);

  new MutationObserver((records) => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node instanceof Element && node.matches("[data-toast]")) arm(node);
      }
    }
  }).observe(host, { childList: true });

  document.addEventListener("click", (event) => {
    closestOf(event, "[data-toast-close]")?.closest("[data-toast]")?.remove();
  });

  // Sunucu `HX-Trigger: {"toast": {"message": "...", "tone": "success"}}` gönderdiğinde.
  document.body.addEventListener("toast", (event) => {
    const detail = event.detail ?? {};
    toast(detail.message ?? detail.value, detail.tone ?? "info", {
      actionLabel: detail.action_label ?? null,
      actionHref: detail.action_href ?? null,
    });
  });
}
