// Sunucuyla JSON konuşan küçük istemci. Her yanıt `{ok, ...}` biçimine getirilir; hata fırlatmaz.

import { csrfToken } from "./dom.js";

const NETWORK_ERROR = "Sunucuya ulaşılamadı. Bağlantınızı denetleyip yeniden deneyin.";

function loginRedirect() {
  const login = document.body.dataset.loginUrl;
  if (!login) return;
  const next = window.location.pathname + window.location.search;
  window.location.assign(`${login}?next=${encodeURIComponent(next)}`);
}

async function send(url, options) {
  let response;
  try {
    response = await fetch(url, { credentials: "same-origin", ...options });
  } catch (error) {
    if (error?.name === "AbortError") return { ok: false, aborted: true };
    return { ok: false, error: NETWORK_ERROR, code: "network" };
  }
  if (response.status === 401) {
    loginRedirect();
    return { ok: false, error: "Oturumunuz sona erdi.", code: "401" };
  }
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (payload === null || typeof payload !== "object") payload = { data: payload };
  if (!response.ok) {
    payload.ok = false;
    payload.error ??= `İstek tamamlanamadı (${response.status}).`;
  } else if (payload.ok === undefined) {
    payload.ok = true;
  }
  return payload;
}

export const api = {
  /** JSON gövdeli POST; CSRF başlığını kendisi ekler. `{ok: true, ...}` ya da `{ok: false, error, code}` döner. */
  post(url, data = {}, { signal } = {}) {
    return send(url, {
      method: "POST",
      signal,
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify(data),
    });
  },

  /** JSON GET; `params` sorgu dizgisine eklenir. */
  get(url, params = {}, { signal } = {}) {
    const target = new URL(url, window.location.origin);
    for (const [key, value] of Object.entries(params)) {
      if (value !== null && value !== undefined) target.searchParams.set(key, String(value));
    }
    return send(target, { method: "GET", signal, headers: { Accept: "application/json" } });
  },
};

export { loginRedirect };
