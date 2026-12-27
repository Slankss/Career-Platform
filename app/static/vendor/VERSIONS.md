# Depodaki üçüncü taraf varlıklar

Çalışma anında CDN kullanılmaz; her şey bu depodan sunulur (CSP: `default-src 'self'`).
Dosyalar npm kayıt defterinden `npm pack <paket>@<sürüm>` ile alındı (npm, paketi kayıt defterindeki
`dist.integrity` değerine karşı doğrular) ve değiştirilmeden kopyalandı. Alınma tarihi: 2026-12-24.

| Varlık | Sürüm | Lisans | Kaynak (npm tarball) | Depodaki dosyalar |
|---|---|---|---|---|
| Bootstrap | 5.3.9 | MIT | `https://registry.npmjs.org/bootstrap/-/bootstrap-5.3.9.tgz` | `vendor/bootstrap/bootstrap.min.css`, `vendor/bootstrap/bootstrap.bundle.min.js` (Popper dahil), `LICENSE` |
| htmx | 2.0.11 | 0BSD | `https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz` | `vendor/htmx/htmx.min.js`, `LICENSE` |
| SortableJS | 1.15.7 | MIT | `https://registry.npmjs.org/sortablejs/-/sortablejs-1.15.7.tgz` | `vendor/sortable/Sortable.min.js`, `LICENSE` |
| Inter (değişken) | @fontsource-variable/inter 5.3.2 | SIL OFL 1.1 | `https://registry.npmjs.org/@fontsource-variable/inter/-/inter-5.3.2.tgz` | `fonts/inter-latin-wght-normal.woff2`, `fonts/inter-latin-ext-wght-normal.woff2`, `fonts/LICENSE-Inter.txt` |
| JetBrains Mono (değişken) | @fontsource-variable/jetbrains-mono 5.3.1 | SIL OFL 1.1 | `https://registry.npmjs.org/@fontsource-variable/jetbrains-mono/-/jetbrains-mono-5.3.1.tgz` | `fonts/jetbrains-mono-latin-wght-normal.woff2`, `fonts/jetbrains-mono-latin-ext-wght-normal.woff2`, `fonts/LICENSE-JetBrainsMono.txt` |
| Lucide ikonları | lucide-static 1.96.0 | ISC | `https://registry.npmjs.org/lucide-static/-/lucide-static-1.96.0.tgz` | `icons/sprite.svg` (`icons/icons.txt` listesindeki 302 ikon; `scripts/build_icon_sprite.py` üretir), `icons/LICENSE-Lucide.txt` |

## SHA-256

```
9caac977a0af0c2229abd397eee3345899c4020da2a1a0b711c1cc543fe3719d  vendor/bootstrap/bootstrap.min.css
4ad2ad30a7df1fa0a615c4cfeb1aeffbe92019a8dff0262c99464acbd56dca5c  vendor/bootstrap/bootstrap.bundle.min.js
d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717  vendor/htmx/htmx.min.js
bf4241bc73fef7f11c59a283a69fe8051cdd31c6d8ff5a2b9ba219e7831fcf76  vendor/sortable/Sortable.min.js
7607354f1c7c3affaa83d5efbc70b35528d5f4a9d2976f5537c21a5ffc9caa90  fonts/inter-latin-wght-normal.woff2
8bfb02595f5ea5b0869793008207c2b3cd9f8bebb4760c53f761c23c5d80b110  fonts/inter-latin-ext-wght-normal.woff2
18be452724bfdc236c074ca94a249a7f41a86752c7d04ab258ce9ed5651f6a7e  fonts/jetbrains-mono-latin-wght-normal.woff2
79bfdab9ba467e26eea4122e6f2567e188dd8a09a8c730d501fc487c4ab99c6e  fonts/jetbrains-mono-latin-ext-wght-normal.woff2
```

## Notlar

- **htmx 2.x** kullanılır (4.x değil). Yapılandırma `base.html` içindeki `htmx-config` meta etiketindedir:
  `allowEval: false` (tetikleyici süzgeçleri ve `hx-on` çalışmaz), `includeIndicatorStyles: false`
  (gösterge stilleri `app.css` içindedir), `historyCacheSize: 0` (kişisel veri `localStorage`'a yazılmaz).
- **Bootstrap JS** yalnız açılır menü, daraltma ve ipucu gibi hazır davranışlar için yüklenir. Modal, çekmece,
  bildirim ve sekmeler Bootstrap'ınkiler değildir (`ui.modal`, `ui.drawer`, `ui.toast`, `ui.tabs`).
- **SortableJS** kabukta yüklenmez; gereken sayfa `scripts` bloğunda kendi modülünden önce ekler
  (bkz. `docs/DEVELOPING.md` bölüm 6.3). Sürükle-bırak her zaman menü alternatifiyle sunulur.
- **Yazı tipleri**: yalnız dik (normal) değişken dosyalar alındı; eğik yazı tarayıcı tarafından üretilir.
  `latin` + `latin-ext` alt kümeleri birlikte Türkçe harflerin tamamını kapsar (İ, ğ, ş `latin-ext` içindedir);
  `İIıi ĞğÜüŞşÖöÇç` dizgisi dört dosyanın `cmap` tablolarına karşı doğrulandı. JetBrains Mono'da `₺` yoktur
  (yedek yazı tipine düşer); `→` ve `✓` gibi simgeler alt kümelerde yoktur, metin yerine ikon kullanın.
- Küçültülmüş dosyalardaki `sourceMappingURL` satırları yerinde bırakıldı; `.map` dosyaları depoda yoktur
  (yalnız geliştirici araçları açıkken zararsız bir 404 üretir).
- Güncelleme: yeni sürümü `npm pack` ile alın, dosyaları değiştirin, bu tabloyu ve özetleri güncelleyin.
