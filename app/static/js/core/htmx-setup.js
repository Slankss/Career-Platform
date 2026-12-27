// HTMX ayarı. Yapılandırma base.html'deki <meta name="htmx-config"> ile verilir (allowEval kapalı,
// gösterge stilleri eklenmez); burada CSRF başlığı, oturum sonu ve hata bildirimleri vardır.

import { loginRedirect } from "./api.js";
import { csrfToken, initContent } from "./dom.js";
import { toast } from "./toast.js";

const NETWORK_ERROR = "Sunucuya ulaşılamadı. Bağlantınızı denetleyip yeniden deneyin.";

function setBusy(event, busy) {
  const submitter = event.detail.requestConfig?.triggeringEvent?.submitter;
  if (!(submitter instanceof HTMLButtonElement)) return;
  submitter.classList.toggle("is-loading", busy);
  if (busy) submitter.setAttribute("aria-busy", "true");
  else submitter.removeAttribute("aria-busy");
  submitter.disabled = busy;
}

export function initHtmx() {
  const body = document.body;

  body.addEventListener("htmx:configRequest", (event) => {
    event.detail.headers["X-CSRFToken"] = csrfToken();
  });

  body.addEventListener("htmx:beforeSwap", (event) => {
    const xhr = event.detail.xhr;
    if (!xhr) return;
    if (xhr.status === 401) {
      // Sunucu HX-Redirect de gönderir; başlık yoksa da giriş sayfasına gidilir.
      event.detail.shouldSwap = false;
      event.detail.isError = false;
      if (!xhr.getResponseHeader("HX-Redirect")) loginRedirect();
      return;
    }
    if (xhr.status >= 400 && xhr.getResponseHeader("HX-Retarget")) {
      // Sunucunun hata parçası (errors/_fragment.html) bildirim alanına yerleşir.
      event.detail.shouldSwap = true;
      event.detail.isError = false;
    }
  });

  body.addEventListener("htmx:responseError", (event) => {
    const status = event.detail.xhr?.status ?? 0;
    toast(`İstek tamamlanamadı (${status}). Yeniden deneyin.`, "danger");
  });
  body.addEventListener("htmx:sendError", () => toast(NETWORK_ERROR, "danger"));
  body.addEventListener("htmx:timeout", () => toast("Sunucu zamanında yanıt vermedi. Yeniden deneyin.", "danger"));

  body.addEventListener("htmx:beforeRequest", (event) => setBusy(event, true));
  body.addEventListener("htmx:afterRequest", (event) => setBusy(event, false));

  body.addEventListener("htmx:afterSettle", () => initContent(document));
}
