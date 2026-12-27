// Bileşen kılavuzu sayfasının betiği. Modül betiği örneğidir: ortak yardımcılar app.js'ten alınır,
// öğeler `data-*` öznitelikleriyle bağlanır, olaylar belge düzeyinde dinlenir (HTMX yerleşimlerinden etkilenmez).

import { confirmDialog, toast } from "../app.js";

const SAMPLES = {
  info: ["Tercihiniz kaydedildi."],
  success: ["14 kişi içe aktarıldı."],
  warning: ["Günlük gönderim sınırına 5 ileti kaldı."],
  danger: ["Posta sunucusuna bağlanılamadı. Ayarları denetleyin."],
  undo: ["3 başvuru arşivlendi.", "info", { actionLabel: "Geri al", actionHref: "#bildirimler" }],
};

document.addEventListener("click", async (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const toastButton = target?.closest("[data-sg-toast]");
  if (toastButton) {
    const [message, tone, options] = SAMPLES[toastButton.dataset.sgToast] ?? SAMPLES.info;
    toast(message, tone ?? toastButton.dataset.sgToast, options);
    return;
  }
  if (target?.closest("[data-sg-confirm]")) {
    const accepted = await confirmDialog("Örnek kayıt ve 2 notu kalıcı olarak silinecek.", {
      title: "Kaydı sil",
      label: "Sil",
      danger: true,
    });
    toast(accepted ? "Onaylandı (örnek; hiçbir şey silinmedi)." : "Vazgeçildi.", accepted ? "success" : "info");
  }
});
