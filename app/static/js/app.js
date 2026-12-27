// Workbench arayüz betiği (ES modülü). base.html bir kez yükler; davranışlar şablonlardaki `data-*`
// öznitelikleriyle bağlanır (liste: docs/DEVELOPING.md bölüm 6.2). Satır içi betik ve on...= özniteliği yoktur.
//
// Modül betikleri ortak yardımcıları buradan alır:
//
//   import { api, toast, confirmDialog, announce, onContent } from "../app.js";
//
//   const result = await api.post(url, {stage: "interview"});      // CSRF başlığı eklenir
//   if (result.ok) toast("Aşama güncellendi.", "success");
//   else toast(result.error, "danger");
//
//   if (await confirmDialog("3 kişi kalıcı olarak silinecek.", {danger: true, label: "Sil"})) { ... }
//
// Kurallar: veri HTML olarak yazılmaz (`el()` ve `textContent` kullanın), dinamik kod çalıştırılmaz.

import { api } from "./core/api.js";
import { askConfirm, closeDialog, confirmDialog, initDialogs, openDialog } from "./core/dialog.js";
import { announce, csrfToken, el, icon, initContent, onContent } from "./core/dom.js";
import { initHtmx } from "./core/htmx-setup.js";
import { initPalette, openPalette } from "./core/palette.js";
import { initSelection, selectedCount } from "./core/selection.js";
import { initShortcuts } from "./core/shortcuts.js";
import { initTaskLogs } from "./core/tasklog.js";
import { initToasts, toast } from "./core/toast.js";
import { copyText, initUi, relativeTime, setPreference } from "./core/ui.js";

export {
  announce,
  api,
  askConfirm,
  closeDialog,
  confirmDialog,
  copyText,
  csrfToken,
  el,
  icon,
  onContent,
  openDialog,
  openPalette,
  relativeTime,
  selectedCount,
  setPreference,
  toast,
};

/** @deprecated `confirmDialog` kullanın. */
export const confirmAction = confirmDialog;

initHtmx();
initToasts();
initDialogs();
initUi();
initSelection();
initTaskLogs();
initPalette();
initShortcuts();
initContent(document);
