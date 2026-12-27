// Modal, çekmece, alt sayfa (<dialog>) ve onay penceresi.
// Odak tuzağı ve Esc tarayıcının kendi <dialog> davranışıdır; burada açma/kapama, arka plana tıklama,
// odağın tetikleyiciye dönmesi ve `data-confirm` akışı vardır.

import { closestOf, isVisible, qsa } from "./dom.js";

const HTMX_VERBS = "[hx-get], [hx-post], [hx-put], [hx-patch], [hx-delete]";
const openers = new WeakMap();

// Modal açıkken dışındaki her şey etkisizdir (inert): bildirimler tıklanamaz, canlı bölgeler okunmaz.
// Bu yüzden bildirim alanı ve duyuru bölgeleri en üstteki açık katmanın içine taşınır, kapanınca geri döner.
const FLOATING_IDS = ["toast-region", "live-status", "live-alert"];
const stack = [];

function moveFloatingLayers() {
  const host = stack.findLast((dialog) => dialog.open) ?? document.body;
  for (const id of FLOATING_IDS) {
    const node = document.getElementById(id);
    if (node && node.parentElement !== host) host.append(node);
  }
}

/** Bir <dialog> öğesini (ya da kimliğini) modal olarak açar; kapanınca odak `opener`a döner. */
export function openDialog(target, opener = document.activeElement) {
  const dialog = typeof target === "string" ? document.getElementById(target) : target;
  if (!(dialog instanceof HTMLDialogElement) || dialog.open) return dialog ?? null;
  // Açılır menü öğesi menü kapanınca gizlenir; odak menü düğmesine dönmelidir.
  const menuToggle = opener instanceof Element ? opener.closest(".dropdown")?.querySelector("[data-bs-toggle]") : null;
  openers.set(dialog, { opener, fallback: menuToggle });
  dialog.showModal();
  stack.push(dialog);
  moveFloatingLayers();
  return dialog;
}

export function closeDialog(target, returnValue = "") {
  const dialog = typeof target === "string" ? document.getElementById(target) : target;
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close(returnValue);
}

function restoreFocus(dialog) {
  const record = openers.get(dialog);
  openers.delete(dialog);
  if (!record) return;
  const candidate = [record.opener, record.fallback].find(
    (node) => node instanceof HTMLElement && node.isConnected && isVisible(node),
  );
  candidate?.focus();
}

/**
 * Onay penceresi; `Promise<boolean>` döner.
 *   if (await confirmDialog("3 kişi kalıcı olarak silinecek.", {title: "Kişileri sil", label: "Sil", danger: true})) ...
 * Tehlikeli eylemde odak "Vazgeç"te başlar ve onay düğmesi dolu kırmızıdır.
 */
export function confirmDialog(message, { title = null, label = null, danger = false } = {}) {
  const dialog = document.getElementById("confirm-dialog");
  if (!(dialog instanceof HTMLDialogElement)) return Promise.resolve(window.confirm(message));
  if (dialog.open) dialog.close("cancel");

  const accept = dialog.querySelector("[data-confirm-accept]");
  const cancel = dialog.querySelector("[data-confirm-cancel]");
  dialog.querySelector("#confirm-title").textContent = title || (danger ? "Emin misiniz?" : "Onay gerekiyor");
  dialog.querySelector("#confirm-message").textContent = message;
  accept.textContent = label || (danger ? "Sil" : "Onayla");
  accept.className = danger ? "btn btn-danger btn-solid" : "btn btn-primary";

  return new Promise((resolve) => {
    const onAccept = () => dialog.close("accept");
    const onCancel = () => dialog.close("cancel");
    const onClose = () => {
      accept.removeEventListener("click", onAccept);
      cancel.removeEventListener("click", onCancel);
      resolve(dialog.returnValue === "accept");
    };
    accept.addEventListener("click", onAccept);
    cancel.addEventListener("click", onCancel);
    dialog.addEventListener("close", onClose, { once: true });
    dialog.returnValue = "cancel";
    openDialog(dialog);
    (danger ? cancel : accept).focus();
  });
}

/** `data-confirm` taşıyan öğeden onay seçeneklerini okur; `{count}` seçili kayıt sayısıyla değişir. */
function confirmOptions(source) {
  const scope = source.closest("[data-select-scope]");
  const count = scope ? qsa("[data-select-item]:checked", scope).length : 0;
  const fill = (text) => (text ?? "").replaceAll("{count}", String(count));
  return {
    message: fill(source.dataset.confirm),
    title: source.dataset.confirmTitle ? fill(source.dataset.confirmTitle) : null,
    label: source.dataset.confirmLabel ?? null,
    danger: source.dataset.confirmDanger !== undefined,
  };
}

export function askConfirm(source) {
  const { message, ...options } = confirmOptions(source);
  return confirmDialog(message, options);
}

export function initDialogs() {
  let pressedOnBackdrop = false;

  document.addEventListener("mousedown", (event) => {
    pressedOnBackdrop = event.target instanceof HTMLDialogElement;
  });

  document.addEventListener("click", (event) => {
    // Arka plana tıklama kapatır (basış da bırakış da arka plandaysa; metin seçerken kapanmasın).
    if (event.target instanceof HTMLDialogElement && pressedOnBackdrop && event.target.open) {
      const box = event.target.getBoundingClientRect();
      const inside =
        event.clientX >= box.left && event.clientX <= box.right && event.clientY >= box.top && event.clientY <= box.bottom;
      if (!inside) event.target.close("cancel");
      return;
    }
    const opener = closestOf(event, "[data-dialog-open]");
    if (opener) {
      const parent = opener.closest("dialog[open]");
      // Bir katmanın içinden başka katman açılıyorsa önce o kapanır (üst üste modal yok).
      if (parent && parent.id !== opener.dataset.dialogOpen) parent.close();
      openDialog(opener.dataset.dialogOpen, parent ? document.activeElement : opener);
      return;
    }
    const closer = closestOf(event, "[data-dialog-close]");
    if (closer) closer.closest("dialog")?.close("cancel");
  });

  // `close` olayı kabarcıklanmaz; yakalama aşamasında dinlenir.
  document.addEventListener(
    "close",
    (event) => {
      if (!(event.target instanceof HTMLDialogElement)) return;
      const index = stack.indexOf(event.target);
      if (index >= 0) stack.splice(index, 1);
      moveFloatingLayers();
      restoreFocus(event.target);
    },
    true,
  );

  // --- data-confirm: form gönderimi --------------------------------------------------------------
  document.addEventListener(
    "submit",
    (event) => {
      const form = event.target;
      if (!(form instanceof HTMLFormElement)) return;
      const submitter = event.submitter;
      const source = submitter?.dataset.confirm !== undefined ? submitter : form.dataset.confirm !== undefined ? form : null;
      if (!source) return;
      if (form.dataset.confirmed === "1") {
        delete form.dataset.confirmed;
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      askConfirm(source).then((accepted) => {
        if (!accepted) return;
        form.dataset.confirmed = "1";
        if (submitter?.isConnected) form.requestSubmit(submitter);
        else form.requestSubmit();
      });
    },
    true,
  );

  // --- data-confirm: düz bağlantı ----------------------------------------------------------------
  document.addEventListener(
    "click",
    (event) => {
      const link = closestOf(event, "a[data-confirm]");
      if (!link || link.matches(HTMX_VERBS)) return;
      event.preventDefault();
      askConfirm(link).then((accepted) => {
        if (accepted) window.location.assign(link.href);
      });
    },
    true,
  );

  // --- data-confirm / hx-confirm: HTMX isteği (form dışındaki düğme ve bağlantılar) -----------------
  document.body.addEventListener("htmx:confirm", (event) => {
    const source = event.detail.elt;
    if (!(source instanceof Element)) return;
    const question = event.detail.question;
    const own = source.dataset.confirm !== undefined && !(source instanceof HTMLFormElement);
    if (!question && !own) return;
    event.preventDefault();
    const pending = own ? askConfirm(source) : confirmDialog(question);
    pending.then((accepted) => {
      if (accepted) event.detail.issueRequest(true);
    });
  });
}
