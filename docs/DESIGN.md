# Tasarım Yönü Önerisi: "Workbench" (sakin editör kabuğu)


---

## 0. Başlangıç noktası (şablonlardan doğrulanan bulgular)

Not: bu bölümdeki `legacy/...` yolları eski tek dosyalı uygulamaya aittir. O kod depodan kaldırıldı; dosyalar git
geçmişinde (yeniden yazım öncesi `main`) kök dizinde aynı adlarla durur.

| # | Bulgu | Kanıt |
|---|---|---|
| B1 | Ana şablonda `viewport` meta etiketi yok (login'de var). Mobilde tüm iç sayfalar masaüstü genişliğinde küçültülmüş çizilir. | `legacy/templates/base.html:3-8`, `legacy/templates/login.html:5` |
| B2 | Navbar `navbar-expand-lg` ama toggler/collapse yok; aktif sayfa işareti ve `aria-current` yok. | `legacy/templates/base.html:40-48` |
| B3 | Arayüz metinleri Türkçe karaktersiz yazılmış ("Gonderildi", "Sirketler", "Cikis"); yalnızca `settings.html` içinde 3 satırda Türkçe glif var. Tutarsız ve profesyonel görünmüyor. | `legacy/templates/base.html:44-53`, `legacy/templates/index.html:31-35`, `legacy/templates/settings.html:101,165,172` |
| B4 | `static/` klasörü yok; CSS ve JS her sayfada satır içi. `js-loading` işleyicisi iki sayfada kopya. | `legacy/templates/index.html:192-382`, `legacy/templates/contacts.html:261-551` ve `277-288`, `legacy/templates/gmail.html:198-220`, `legacy/templates/settings.html:113-151` |
| B5 | Bootstrap CDN'den, `integrity` (SRI) olmadan yükleniyor; sunucu CSP başlığı göndermiyor (yalnızca 3 başlık). | `legacy/templates/base.html:8,68`, `legacy/templates/login.html:7`, `app.py:93-99` |
| B6 | Durum renkleri tutarsız: "Beklemede" kişi satırında gri, şirket başlığında ve filtrede sarı, zamanlamada mavi; "Gönderildi" rozetlerde yeşil ama grafikte mavi, grafikte yeşil "Geri dönüş" iken rozet `bg-info`. | `legacy/templates/contacts.html:179,143,89,138,142`, `legacy/templates/index.html:159`, `app.py:263-266` |
| B7 | Onay ve hata için yerel `confirm()`/`alert()` kullanılıyor (en az 14 yerde). | `legacy/templates/contacts.html:52,65,74,378,392,408,427,442,456`, `legacy/templates/index.html:175`, `legacy/templates/settings.html:78,181,218,251`, `legacy/templates/gmail.html:126` |
| B8 | İkon yerine emoji/HTML varlığı kullanılıyor. | `legacy/templates/contacts.html:130`, `legacy/templates/settings.html:74,207,221,238,254` |
| B9 | Form etiketleri alanlara bağlı değil (`for`/`id` yok). | `legacy/templates/settings.html:9-10,13-14,20-21,24-25,35-36,39-40,46-47,53-54,58-59`, `legacy/templates/login.html:25-26,30-31` |
| B10 | İlerleme çubuğunda `aria-valuenow/min/max` yok; 3 sn'de bir sessizce güncelleniyor, canlı bölge yok. | `legacy/templates/index.html:84-87,342-381` |
| B11 | Şirket listesi sayfalama olmadan tek akordeonda basılıyor, arama istemcide DOM üzerinde yapılıyor; sunucu da sayfalamıyor. | `legacy/templates/contacts.html:118-190,294-304`, `app.py:994-1028` |
| B12 | Şirket başlık satırında onay kutusu + link + akordeon düğmesi + anahtar + "Sil" yan yana; yıkıcı eylem anahtarın hemen yanında. 6 düğmeli `btn-group` dar ekranda sarmıyor. | `legacy/templates/contacts.html:122-156,85-102` |
| B13 | Filtre düğmeleri `btn-outline-warning` ve `btn-outline-info`: Bootstrap 5.3 varsayılan değerleriyle (#ffc107, #0dcaf0, zemin #f8f9fa) metin kontrastı 1,55:1 ve 1,86:1 çıkıyor; outline primary/success/danger 4,27-4,30:1. | `legacy/templates/contacts.html:88-97`, `legacy/templates/base.html:39` |
| B14 | Grafik dilim renklerinin grafik yüzeyine (#fcfcfb) kontrastı: #eda100 2,11:1, #1baf7a 2,74:1 (3:1 altı); #2a78d6 4,30:1, #e34948 3,85:1. Etiketli lejant tablosu ve 2px ayırıcı bunu kısmen telafi ediyor. | `app.py:263-266`, `legacy/templates/index.html:196,262-263,274-277` |
| B15 | Uzun işlemler eşzamanlı ve kullanıcıya "Sayfayı kapatmayın" deniyor; ilerleme/günlük yok. | `legacy/templates/gmail.html:98-103`, `app.py:616-628,1122-1161`, `scheduler.py:62-73` (hata ayrıntısı yutuluyor) |
| B16 | Olumlu taraflar: `lang="tr"` var, tek noktadan CSRF fetch sarmalayıcısı var, bir Jinja makrosu (`stat_card`) zaten kullanılıyor, tabloda `tabular-nums` düşünülmüş, onay kutularında `aria-label` var. | `legacy/templates/base.html:2,14-36`, `legacy/templates/index.html:6-26,211-212`, `legacy/templates/contacts.html:124-125` |

---

## 1. Tasarım ilkeleri

1. **Önce iş, sonra tema.** Her ekranın bir birincil eylemi vardır ve klasik denetimlerle (düğme, form, liste) tek tıkla yapılır. Geliştirici teması bu akışın üstüne giydirilir; hiçbir görev temaya bağımlı değildir.
2. **Metafor yalnızca bilgi taşıyorsa kullanılır.** Diff, lint oluğu, git-log, pipeline, durum çubuğu gibi öğeler gerçek veri gösterir. Veri taşımayan satır numarası, sahte hash, sahte prompt yoktur.
3. **Mono veri içindir, sans okumak içindir.** Monospace: kimlikler, sayılar, tarih-saat, e-posta/alan adı/URL, anahtar kelime çipleri, filtre sorgusu, günlük, diff, durum çubuğu, klavye ipuçları. Sans: tüm gövde metni, form etiketleri, düğmeler, ilan açıklaması, ön yazı okuma modu, notlar.
4. **Renk tek başına anlam taşımaz.** Her durum: renk + ikon + Türkçe etiket. Tek bir durum-token haritası tüm sayfalarda geçerlidir (B6'nın çözümü).
5. **Klavye hızlandırır, fare ve dokunma her şeyi yapabilir.** Komut paleti ve kısayollar yalnızca kısayoldur; her komutun görünür bir menü/düğme karşılığı vardır.
6. **Sakinlik.** Düşük doygunluklu yüzeyler, tek vurgu rengi, kenarlıkla katmanlama, 120-180 ms geçişler. Parıltı, tarama çizgisi, yazı makinesi animasyonu yok.

**Korkuluklar (tema nerede süs, nerede işlev, nerede yasak)**

| Alan | Karar |
|---|---|
| Süs (izinli, düşük dozda) | Mono üst başlık etiketleri, breadcrumb'da `/` ayırıcı, boş durumlarda tek satır yorum tarzı ipucu (`// henüz başvuru yok`), giriş ekranında küçük imleç. |
| İşlev (teşvik edilir) | Diff, lint oluğu, zaman çizelgesi, pipeline, etkinlik günlüğü, durum çubuğu, komut paleti, sorgu sözdizimli filtre. |
| Yasak | 2 satırdan uzun okuma metninde mono; bir işi yapmanın tek yolu olarak sahte terminal girişi; etiketlerde jargon ("commit", "push", "deploy" yerine "Kaydet", "Gönder", "Başlat"); yalnızca ikonlu, etiketsiz ana gezinme; hata mesajlarında stack-trace estetiği; içerik üstünde yanıp sönen/akıp giden animasyon. |

---

## 2. Bilgi mimarisi ve gezinme

### 2.1 Masaüstü kabuğu (>= 1200 px)

- **Etkinlik çubuğu** (sol, 72 px): ikon + altında 11 px etiket (etiket her zaman görünür). Dört küme, ince ayırıcıyla:
  - Genel: **Pano**
  - Keşif: **İlanlar**, **Şirketler**
  - Başvuru: **Başvurular**, **CV**, **Ön yazı**
  - İletişim ve hazırlık: **Outreach**, **Mülakat**, **Hatırlatmalar**
  - Altta sabit: Komut paleti düğmesi, **Ayarlar**, kullanıcı menüsü (şu an `base.html:49-55`'teki kullanıcı adı + çıkış).
- **Bağlam kenar çubuğu** (240 px, daraltılabilir): seçili modülün alt görünümleri ve kayıtlı filtreler. Örnek İlanlar: Ara / Kaydedilenler / Kayıtlı aramalar. Örnek Başvurular: Pano (kanban) / Liste / Zaman çizelgesi / Arşiv.
- **Ana alan**: üstte 40 px breadcrumb satırı (`başvurular / acme / backend-developer`) + sağında sayfa eylemleri; altında isteğe bağlı sekme şeridi (detay sayfalarında: Özet / ATS / Ön yazı / Zaman çizelgesi / Notlar). Sekmeler gerçek URL'dir (geri tuşu ve paylaşılabilir bağlantı çalışır).
- **Durum çubuğu** (alt, 24 px, mono 12 px): solda zamanlayıcı durumu ve günlük kota, ortada arka plan işleri, sağda sorun sayacı, tema ve yoğunluk anahtarı. Veri kaynağı hazır: `/progress` ucu `running`, `sent_today`, `daily_limit`, `daily_remaining`, `eta`, `stop_reason` döndürüyor (`app.py:197-216,309-311`).
- 992-1199 px: bağlam kenar çubuğu üst katman (overlay) olur. 768-991 px: etkinlik çubuğu 56 px, etiketler tooltip + `aria-label`.

### 2.2 Mobil (< 768 px)

- Üst uygulama çubuğu (48 px): sayfa başlığı, arama/palet ikonu, zamanlayıcı durum çipi (durum çubuğunun mobil karşılığı; dokununca alt sayfa açar).
- **Alt sekme çubuğu (5 öğe)**: Pano · İlanlar · Başvurular · Outreach · Daha fazla.
- **"Daha fazla" alt sayfası**: CV, Ön yazı, Şirketler, Mülakat, Hatırlatmalar, Ayarlar, Tema, Çıkış.
- Bağlam kenar çubuğu yerine sayfa başında yatay kaydırılabilir segment/çip satırı.

### 2.3 Mevcut e-posta özelliğinin yeri: "Outreach"

| Outreach alt sayfası | Bugünkü karşılığı |
|---|---|
| Kampanya (başlat/durdur/şimdi gönder, zamanlama, etkinlik günlüğü) | `legacy/templates/index.html:55-190`, `app.py:553-628` |
| Alıcılar (şirket/adres listesi, toplu eylemler, içe aktarma) | `legacy/templates/contacts.html` tümü, Excel import `legacy/templates/settings.html:95-111`, varyantlar `legacy/templates/settings.html:161-192` |
| Yanıtlar (gelen dönüşler) | `legacy/templates/contacts.html:94-97,50-55`, `app.py:1122-1161` |
| Gmail eşitleme | `legacy/templates/gmail.html` tümü |
| Şablon ve ekler | `legacy/templates/settings.html:52-83` |

SMTP bağlantısı (`settings.html:7-31`) Ayarlar > Bağlantılar'a, yedekleme (`settings.html:196-257`) Ayarlar > Veri'ye taşınır. Bugünkü ana sayfanın istatistik kartları (`index.html:28-36`) Pano'da küçük bir "Outreach" bileşenine iner; Pano'nun ana konusu başvuru hattı olur. Uzun vadede Outreach'teki "şirket" ile Şirketler modülündeki şirket tek varlıkta birleşmeli (şu an şirket, `contacts.name` metninden türetiliyor: `database.py:38-47`).

### 2.4 Komut paleti (Ctrl/Cmd+K)

- Açılış: Ctrl/Cmd+K, etkinlik çubuğundaki düğme, mobilde üst çubuktaki arama ikonu.
- Tek giriş alanı, önek kipleri: öneksiz = her şeyde ara; `>` komutlar; `@` şirket; `#` başvuru/ilan; `?` yardım.
- Türkçe duyarsız bulanık eşleme (ı/i, ş/s, ğ/g, ö/o, ü/u, ç/c katlanır). Sunucuda benzer bir katlama zaten var: `app.py:636-646`.
- Her satır: ikon, Türkçe etiket, sağda kısayol ipucu (`kbd`), gruplar (Git, Oluştur, Outreach, Görünüm).
- Gönderim başlatan veya veri silen komutlar ikinci bir onay satırı ister; POST + CSRF ile çalışır (`app.py:62-84`).

Örnek komutlar:
```
Git: İlanlar                          g i
Git: Başvurular                       g b
Yeni başvuru ekle                     n
İlan ara: "python uzaktan"
CV'yi ilana göre denetle (ATS)
Ön yazı oluştur: seçili ilan için
Şirket ekle
Outreach: Gönderimi başlat            (onay ister)
Outreach: Gönderimi durdur
Outreach: Şimdi bir paket gönder      (onay ister)
Outreach: Yanıtları kontrol et
Hatırlatma ekle: "yarın 10:00 Acme takip"
Görünüm: Açık tema / Koyu tema
Görünüm: Sıkı yoğunluk / Rahat yoğunluk
Çıkış yap
```

### 2.5 Klavye kısayolları

| Kısayol | Eylem |
|---|---|
| Ctrl/Cmd+K | Komut paleti |
| `/` | Sayfadaki filtre/arama alanına odaklan |
| `g` sonra `p` `i` `b` `c` `o` `s` `m` `h` | Pano, İlanlar, Başvurular, CV, Outreach, Şirketler, Mülakat, Hatırlatmalar |
| `n` | Bağlama göre yeni kayıt |
| `j` / `k`, Enter | Listede aşağı/yukarı, aç |
| `x` | Satırı seç |
| `e` | Düzenle |
| Ctrl/Cmd+S | Editörlerde kaydet |
| `?` | Kısayol yardımı |
| Esc | Katmanı kapat |

Tek tuşlu kısayollar yalnızca odak bir giriş alanında değilken çalışır ve Ayarlar'dan kapatılabilir (WCAG 2.1.4).

---

## 3. Renk paleti

Çip zeminleri opak token olarak tanımlanır (alfa değil), böylece oran her zeminde sabittir. "bg-0..4" sütunları ilgili metin renginin o zemindeki oranıdır.

### 3.1 Koyu tema (varsayılan)

**Zemin ve kenarlık**

| Token | Hex | Kullanım |
|---|---|---|
| `--bg-0` | #0B0E14 | Etkinlik çubuğu, durum çubuğu, günlük, kod bloğu |
| `--bg-1` | #10141B | Sayfa zemini |
| `--bg-2` | #161B24 | Kart, kenar çubuğu, tablo |
| `--bg-3` | #1D2430 | Modal, açılır menü, satır hover |
| `--bg-4` | #263041 | Seçili/aktif satır |
| `--border-subtle` | #232B38 | Ayırıcı (dekoratif) |
| `--border-default` | #313B4B | Kart kenarı (dekoratif) |
| `--border-strong` | #66738A | Giriş alanı/denetim sınırı: bg-0 4,03 · bg-1 3,85 · bg-2 3,60 · bg-3 3,25 (>= 3:1) |

**Metin ve vurgu**

| Token | Hex | bg-0 | bg-1 | bg-2 | bg-3 | bg-4 |
|---|---|---|---|---|---|---|
| `--text-primary` | #E7ECF3 | 16,27 | 15,55 | 14,54 | 13,13 | 11,19 |
| `--text-secondary` | #B4BECC | 10,28 | 9,82 | 9,19 | 8,30 | 7,07 |
| `--text-muted` | #8D98A9 | 6,62 | 6,32 | 5,92 | 5,34 | 4,55 |
| `--text-disabled` | #5E6878 | - | - | 3,06 | - | - (devre dışı, muaf) |
| `--accent` (bağlantı, odak halkası, ikon) | #6CA8FF | 7,99 | 7,63 | 7,14 | 6,44 | 5,49 |

Birincil düğme: zemin #6CA8FF, metin #0B0E14 = 7,99:1; hover zemin #8ABAFF = 9,70:1.

**Anlamsal ve sözdizimi renkleri** (anlamsal renkler sözdizimi renklerinin takma adıdır)

| Token | Hex | bg-2 üstünde metin | Çip zemini | Çipte renkli metin | Çipte text-primary |
|---|---|---|---|---|---|
| `--syn-blue` = accent | #6CA8FF | 7,14 | #243247 | 5,35 | 10,90 |
| `--syn-cyan` = info | #56C7E8 | 8,82 | #203743 | 6,35 | 10,47 |
| `--syn-green` = success | #4CC38A | 7,79 | #1F3634 | 5,80 | 10,82 |
| `--syn-yellow` = warning | #E8B450 | 9,11 | #38332B | 6,61 | 10,55 |
| `--syn-orange` | #F0935A | 7,42 | #392E2D | 5,63 | 11,04 |
| `--syn-red` = danger | #F47067 | 6,05 | #3A292F | 4,79 | 11,50 |
| `--syn-purple` | #B794F6 | 7,05 | #302E46 | 5,35 | 11,02 |
| `--syn-gray` | #8D98A9 | 5,92 | #292F39 | 4,61 | 11,34 |

Dolu tehlike/başarı düğmesi: #0B0E14 metin, kırmızı üstünde 6,77:1, yeşil üstünde 8,72:1.

### 3.2 Açık tema

| Token | Hex | Kullanım |
|---|---|---|
| `--bg-0` | #E9EDF2 | Etkinlik çubuğu, durum çubuğu, günlük |
| `--bg-1` | #F5F7FA | Sayfa zemini |
| `--bg-2` | #FFFFFF | Kart, tablo |
| `--bg-3` | #EEF2F6 | Hover |
| `--bg-4` | #E1E9F5 | Seçili |
| `--border-subtle` | #E1E6EC | Dekoratif |
| `--border-default` | #CDD5DF | Dekoratif |
| `--border-strong` | #7A8696 | Denetim sınırı: 3,15 · 3,45 · 3,70 · 3,29 · 3,02 |

| Token | Hex | bg-0 | bg-1 | bg-2 | bg-3 | bg-4 |
|---|---|---|---|---|---|---|
| `--text-primary` | #18202B | 13,95 | 15,28 | 16,40 | 14,58 | 13,42 |
| `--text-secondary` | #45505F | 6,96 | 7,63 | 8,18 | 7,28 | 6,69 |
| `--text-muted` | #566273 | 5,27 | 5,77 | 6,19 | 5,51 | 5,07 |
| `--text-disabled` | #9AA4B1 | - | - | 2,52 | - | - (muaf) |
| `--accent` | #1A56C4 | 5,63 | 6,17 | 6,62 | 5,88 | 5,41 |

Birincil düğme: zemin #1A56C4, metin #FFFFFF = 6,62:1; hover #164AAB = 8,07:1.

| Token | Hex | Beyaz üstünde | Çip zemini | Çipte renkli metin | Dolu zeminde beyaz metin |
|---|---|---|---|---|---|
| `--syn-blue` | #1A56C4 | 6,62 | #E4EBF8 | 5,53 | 6,62 |
| `--syn-cyan` = info | #0A6A7C | 6,24 | #E2EDEF | 5,23 | 6,24 |
| `--syn-green` = success | #156F43 | 6,20 | #E3EEE8 | 5,21 | 6,20 |
| `--syn-yellow` = warning | #7D5800 | 6,43 | #EFEBE0 | 5,39 | 6,43 |
| `--syn-orange` | #A8470A | 5,88 | #F5E9E2 | 4,94 | 5,88 |
| `--syn-red` = danger | #BC2B25 | 5,98 | #F7E6E5 | 4,96 | 5,98 |
| `--syn-purple` | #6D3FC0 | 6,73 | #EDE8F7 | 5,60 | 6,73 |
| `--syn-gray` | #45505F | 8,18 | #E9EAEC | 6,80 | 8,18 |

Sonuç: her iki temada tanımlı tüm metin/zemin çiftleri >= 4,5:1; denetim sınırları ve odak halkası >= 3:1. Grafik dolguları için de aynı sözdizimi renkleri kullanılır (koyu temada bg-2'ye en düşük 5,92:1, açık temada beyaza en düşük 5,88:1), böylece B14 kapanır.

### 3.3 Durum haritası (renk + renk dışı ipucu)

**Başvuru durumları**

| Durum | Renk | İkon (Lucide) | Biçim ipucu | Etiket |
|---|---|---|---|---|
| kaydedildi | syn-gray | `bookmark` | içi boş çerçeveli çip | Kaydedildi |
| başvuruldu | syn-blue | `send` | dolu tonlu çip | Başvuruldu |
| görüşme | syn-purple | `messages-square` | dolu tonlu çip | Görüşme |
| teklif | syn-green | `badge-check` | dolu tonlu çip, kalın metin | Teklif |
| reddedildi | syn-red | `circle-x` | dolu tonlu çip | Reddedildi |
| yanıt yok | syn-orange | `hourglass` | kesik çizgili çerçeve + "14 gün" sayacı | Yanıt yok |

**Mail durumları** (bugünkü anlamlar korunur: `app.py:263-266`)

| Durum | Renk | İkon | Biçim ipucu | Etiket |
|---|---|---|---|---|
| bekliyor | syn-yellow | `clock` | kesik çizgili çerçeve | Bekliyor |
| gönderildi | syn-blue | `check` | dolu tonlu çip | Gönderildi |
| başarısız | syn-red | `triangle-alert` | dolu tonlu çip + hata nedeni tooltip/alt satır | Başarısız |
| yanıt geldi | syn-green | `reply` | dolu tonlu çip + tarih | Yanıt geldi |
| pasif (mevcut `enabled=0`, `contacts.html:136`) | syn-gray | `circle-slash` | soluk satır yerine çip; satır opaklığı düşürülmez | Pasif |

Zamanlayıcı (durum çubuğu): çalışıyor = yeşil dolu daire + "çalışıyor"; durduruldu = gri kare + "durduruldu"; limit doldu = sarı üçgen + "günlük limit doldu".

---

## 4. Tipografi

- **UI sans: Inter** (değişken, SIL OFL). Yedek: `"Inter", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`.
- **Mono: JetBrains Mono** (değişken, SIL OFL). Yedek: `"JetBrains Mono", ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, "Liberation Mono", monospace`.
- Alternatif tek aile çifti: IBM Plex Sans + IBM Plex Mono (daha karakterli, biraz daha geniş).
- **Türkçe kapsama uyarısı:** ğ, ş, İ Latin Extended-A bloğundadır. Alt küme (subset) üretirken yalnızca "latin" seçilirse bu glifler yedek fonta düşer; `latin` + `latin-ext` birlikte alınmalı. Entegrasyonda şu dizgi her ağırlıkta gözle sınanmalı: `İIıi ĞğÜüŞşÖöÇç fi fı`. `lang="tr"` mevcut (`base.html:2`); bu, `text-transform: uppercase` için i→İ dönüşümünü ve iyi yapılmış fontlarda "fi" bitişiğinin kapatılmasını sağlar. Büyük harfli mono etiketlerde buna güvenilecek.
- **Kendi sunucunda barındır (öneri), CDN değil:** `static/fonts/*.woff2`, `font-display: swap`, iki dosyaya `preload`. Gerekçe: CSP yok ve CDN SRI'sız (B5), uygulama oturum arkasında tek kullanıcılı, Docker'da çevrimdışı çalışabilmeli; ayrıca sonradan `default-src 'self'` CSP'ye geçişi mümkün kılar.
- Veri bağlamlarında (e-posta, URL, sorgu) mono için `font-variant-ligatures: none` (kod bitişikleri `!=`, `->` gibi dizileri değiştirmesin).
- Tablolar ve sayaçlar: `font-variant-numeric: tabular-nums` (Inter'de `tnum`), sayı sütunları sağa hizalı; tarih/saat ve kimlik sütunları mono.

**Ölçek**

| Rol | Masaüstü (px/rem, satır, ağırlık) | Mobil |
|---|---|---|
| Büyük sayı (KPI) | mono 28/1,75rem, 32, 600 | mono 24, 28, 600 |
| H1 sayfa başlığı | 22/1,375rem, 28, 600 | 20, 26, 600 |
| H2 bölüm | 18/1,125rem, 24, 600 | 17, 24, 600 |
| H3 kart başlığı | 15/0,9375rem, 20, 600 | 16, 22, 600 |
| Gövde (UI) | 14/0,875rem, 20, 400 | 16, 24, 400 |
| Uzun metin (ilan, ön yazı, not) | 16/1rem, 26, 400 | 16, 26, 400 |
| Küçük | 13/0,8125rem, 18, 400 | 14, 20, 400 |
| Üst etiket (overline) | mono 12/0,75rem, 16, 500, büyük harf, +0,04em | aynı |
| Mono veri | 13/0,8125rem, 20, 400 | 14, 20, 400 |
| Durum çubuğu | mono 12, 24, 400 | - |

En küçük boyut 12 px. Mobilde giriş alanları 16 px (iOS odak yakınlaştırmasını önler).

---

## 5. Düzen ve boşluk

- **Kırılma noktaları** (Bootstrap ile aynı tutulur): 576, 768, 992, 1200, 1400.
- **Izgara:** kabuk CSS Grid (`72px | 240px | 1fr` sütun, `1fr | 24px` satır). İçerik 12 sütun, oluk masaüstü 24 px, mobil 16 px. İçerik azami genişliği 1440 px; tablolar akışkan.
- **Boşluk ölçeği (4 px tabanlı):** 2, 4, 8, 12, 16, 20, 24, 32, 40, 48, 64.
- **Köşe yarıçapı:** 4 px (çip, giriş), 6 px (düğme, kart), 8 px (modal, palet). Hap biçimi yalnızca sayaç rozetinde.
- **Yükselti:** Koyu temada gölge yerine katman açıklığı + 1 px kenarlık; gölge yalnızca üst katmanlarda (`0 8px 24px rgba(0,0,0,.45)`). Açık temada kart `1px border` + `0 1px 2px rgba(16,24,40,.06)`, üst katman `0 12px 32px rgba(16,24,40,.16)`.
- **Yoğunluk:** `data-density="comfortable"` (satır 44 px; dokunmatikte zorunlu) ve `compact` (satır 32 px; yalnızca ince işaretçili masaüstünde seçilebilir).
- **Satır uzunluğu:** uzun metin 68-72ch; formlar azami 640 px; günlük ve diff tam genişlik.

---

## 6. Temel bileşenler

| Bileşen | Anatomi | Durumlar | Erişilebilirlik |
|---|---|---|---|
| Uygulama kabuğu | Etkinlik çubuğu, bağlam kenar çubuğu, breadcrumb, ana alan, durum çubuğu | Kenar çubuğu açık/kapalı (tercih saklanır) | `nav`/`main`/`footer` işaretleri, "içeriğe geç" bağlantısı, aktif öğede `aria-current="page"` (bugün yok: B2), her sayfada benzersiz `<title>` (bugün sabit: `base.html:7`) |
| Düğme | Birincil (dolu vurgu), ikincil (kenarlıklı), hayalet, tehlike; 32/40 px; ikon + metin | hover, active, focus-visible, disabled, loading (genişlik sabit kalır, spinner + `aria-busy`) | Yalnız ikonlu düğmede `aria-label`; yıkıcı eylem birincil eylemden ayrık konumda (B12) |
| Giriş/form | Üstte etiket, alan, altta yardım/hata; gizli değerlerde göster/gizle | focus, invalid, disabled, readonly | `label for` zorunlu (B9), hata `aria-describedby`, zorunlu alan metinle; parola alanında kopyala/yapıştır engeli kaldırılmalı (`settings.html:28`) |
| Tablo/veri ızgarası | Yapışkan başlık, seçim sütunu, sıralanabilir başlık, satır eylem menüsü, altta sayfalama + toplu eylem çubuğu | hover, seçili (bg-4 + sol 2 px vurgu çizgisi), yükleniyor (iskelet satır), boş | `th scope`, `aria-sort`, seçim sayısı `aria-live="polite"`; sunucu taraflı sayfalama/arama (B11) |
| Durum çipi | İkon 14 px + etiket, 22 px yükseklik, 4 px yarıçap, opak ton zemin | varsayılan, etkileşimli (filtre) ise seçili | Renk + ikon + metin; ikon `aria-hidden` |
| İlan kartı | Unvan, şirket, konum/çalışma şekli, teknoloji çipleri (mono), kaynak ve yaş, eşleşme yüzdesi, kaydet/başvur | hover, kaydedildi, başvuruldu, süresi dolmuş | Kartın tamamı tek bağlantı değil; başlık bağlantı, eylemler ayrı düğme |
| Kanban sütunu/kartı | Sütun başlığı (durum çipi + sayı), kartlar (unvan, şirket, son hareket, sonraki adım) | sürükleniyor, bırakma hedefi, WIP uyarısı | Sürüklemeye klavye/tek dokunuş alternatifi: kart menüsünde "Aşamayı değiştir" (WCAG 2.5.7); taşıma sonucu canlı bölgede okunur |
| Sekmeler | Editör sekmesi görünümü, aktif sekmede üst 2 px vurgu çizgisi | aktif, hover, kirli (kaydedilmemiş nokta + metin) | `role="tablist/tab/tabpanel"`, ok tuşlarıyla gezinme; `gmail.html:19-28` işaretlemesinde `role="tab"`/`aria-controls` yok |
| Modal / çekmece | Başlık, gövde, altta eylemler; çekmece sağdan 480 px (mobilde tam ekran alt sayfa) | açık/kapalı | Odak tuzağı, Esc, kapanınca odak tetikleyiciye döner; `confirm()` çağrılarının yerini alır (B7) |
| Toast | Sağ alt (mobilde üstte), ikon + metin + "Geri al" | bilgi, başarı, uyarı, hata | `role="status"`; hata `role="alert"` ve otomatik kapanmaz; flash mesajlarının yerini alır (`base.html:59-65`) |
| Boş durum | Tek satır mono yorum, 1 cümle açıklama, birincil eylem | - | Süs ikonları `aria-hidden` |
| İskelet/yükleme | Gerçek yerleşimi taklit eden bloklar; 400 ms altında gösterilmez | - | Kapsayıcıda `aria-busy="true"`; hareket azaltmada parıltı yok |
| Komut paleti | Giriş, gruplu sonuç listesi, alt bilgi ipuçları | boş, sonuç, sonuç yok, onay adımı | `role="dialog" aria-modal`, giriş `role="combobox"` + `aria-activedescendant`, liste `role="listbox"` |
| Etkinlik günlüğü (terminal tarzı) | bg-0 zemin, mono 13 px; sütunlar: saat, düzey çipi, mesaj; üstte özet satırı (12/40) ve Duraklat / Kopyala / Yalnız hatalar | akıyor, duraklatıldı, tamamlandı, hata | Bölüm 8'e bakın. Girdi kabul etmez; prompt yoktur |
| Diff görünümü | Sol oluk `+`/`-` glifi, satır zemini yeşil/kırmızı ton, sağda sayaç; iki kip: yan yana, birleşik | eşleşen (+, yeşil), eksik (-, kırmızı), kısmi (~, sarı) | Glif + ekran okuyucu metni ("eksik: Docker"); renk tek başına değil |
| Durum çubuğu | Zamanlayıcı, kota (`37/50`), sonraki çalışma, arka plan işi, sorun sayacı | normal, uyarı, hata | Öğeler düğmedir (ilgili sayfayı/çekmeceyi açar); durum değişimi `role="status"` ile bir kez okunur |
| Ön yazı önizlemesi (kod bloğu tarzı) | Düzenleme kipi: Markdown, satır numaralı, değişken vurgusu (`{{sirket}}`); Okuma kipi: sans 16/26, 68ch | düzenle/oku, kaydedilmemiş | Varsayılan okuma kipidir; satır numaraları `aria-hidden` |
| Grafikler | Huni (hat dönüşümü), yığılmış çubuk (mail durumları), ısı haritası (etkinlik), sparkline | hover/odakta değer | Her grafiğin altında veri tablosu veya `aria-label` özeti (mevcut donut bunu yapıyor: `index.html:281-285`); seri rengi metin rengi olarak kullanılmaz |

---

## 7. Yazılımcı temasının işlevsel kullanımları

1. **Git-log tarzı başvuru zaman çizelgesi.** Dikey çizgi üzerinde düğümler: "başvuruldu", "takip maili gönderildi", "yanıt geldi", "görüşme planlandı". Her düğümde göreli zaman ve kaynak (elle, Outreach, Gmail). Fayda: "en son ne oldu, sıra kimde" tek bakışta.
2. **CV'ye karşı ilan anahtar kelime diff'i.** `+ Python`, `+ PostgreSQL`, `- Kubernetes`, `~ CI/CD (kısmi)`. Eksik satırda "CV'ye ekle" hızlı eylemi.
3. **CV sürümleri arası diff ve "dal" mantığı.** Temel CV'den ilana özel türev; iki sürüm yan yana karşılaştırılır, hangi başvuruya hangi sürümün gittiği kaydedilir.
4. **Lint tarzı ATS uyarıları.** Sol olukta önem işareti (hata/uyarı/bilgi), kural kimliği (`ATS-012`), tek cümle açıklama, "Düzelt" eylemi. Örnek: tablo/sütun düzeni, eksik iletişim alanı, ölçülemeyen madde.
5. **Grep benzeri filtre sözdizimi.** `konum:istanbul çalışma:uzaktan maaş:>80000 teknoloji:python,django -staj`. Her belirteç anında çipe dönüşür; yanında görsel filtre paneli her zaman vardır, ikisi eşzamanlı güncellenir. Bugünkü Gmail sorgu alanı aynı alışkanlığı zaten kullanıyor (`gmail.html:39-57`).
6. **Derleme hattı (pipeline) görseli.** Kaydedildi → Başvuruldu → Görüşme → Teklif adımları CI kontrolü gibi; geçilen adım dolu, bekleyen boş, takılan sarı, reddedilen kırmızı. Liste satırında mini sürümü.
7. **`.env` tarzı ayar bölümleri.** `ANAHTAR  değer  açıklama` hizası, gizli değerler maskeli, bölüm başına "Bağlantıyı test et" sağlık denetimi. Mevcut test ucu zaten denetim listesi döndürüyor (`app.py:351-414`, `settings.html:137-142`).
8. **Terminal tarzı etkinlik günlüğü.** Gönderim, Gmail taraması, adres doğrulama için satır satır ilerleme. Bugünkü "sayfayı kapatmayın" beklemesinin (B15) yerini alır.
9. **Durum çubuğu.** Zamanlayıcı, kota ve sonraki çalışma her sayfada görünür; bugün yalnızca ana sayfada (`index.html:55-102`).
10. **"Sorunlar" paneli.** Başarısız mailler, gecikmiş takipler, ATS hataları, süresi dolan ilanlar tek listede; durum çubuğunda sayaç.
11. **TODO tarzı hatırlatmalar.** `TODO(2 gün) Acme: takip maili` biçiminde tek satır; tamamlanınca üstü çizilir. Başvuru detayında ilgili satırlar görünür.
12. **Katkı ısı haritası.** Günlük başvuru/outreach etkinliği; düzenliliği görünür kılar.
13. **Editör sekmeleri ve yol breadcrumb'ı.** Birden çok başvuru/ilan arasında hızlı geçiş, paylaşılabilir URL.
14. **Cron benzeri zamanlama özeti.** "Her 5 dk · 3 alıcı · günde en çok 50" tek satır mono (`index.html:64-67`'deki cümlenin yoğun hali), yanında düz Türkçe açıklama.

**Kaçınılacak anti-desenler**

1. Bir işi yapmanın tek yolu olarak sahte terminal/komut girişi (palet her zaman kısayoldur).
2. Uzun okuma metnini (ilan açıklaması, ön yazı, mülakat notu) monospace göstermek.
3. "Hacker" estetiği: neon yeşil, parıltı, tarama çizgisi, yazı makinesi efekti, açılış "boot" animasyonu.
4. Düğme ve menülerde jargon: "commit", "push", "deploy", "merge". Metafor görselde kalır, kelime Türkçe ve düzdür.
5. Sözdizimi renklerini anlamsız süs olarak dağıtmak (her renk durum haritasındaki tek bir anlama bağlıdır).
6. Etiketsiz, yalnızca ikonlu ana gezinme ve anlam taşımayan satır numaraları/sahte hash'ler.

---

## 8. Erişilebilirlik ve mobil kuralları

- **Odak:** `:focus-visible` için `outline: 2px solid var(--accent); outline-offset: 2px` (box-shadow değil; zorunlu renk kipinde de görünür). Vurgu rengi tüm zeminlerde >= 5,41:1.
- **Hareket azaltma:** `prefers-reduced-motion: reduce` altında imleç yanıp sönmez, iskelet parıltısı ve şeritli/animasyonlu ilerleme (`index.html:85`) kapanır, geçişler anlık olur, günlük otomatik kaydırmaz.
- **Hedef boyutu:** mobilde en az 44x44 px; masaüstünde 32 px, mutlak alt sınır 24x24 px (WCAG 2.2, 2.5.8). Bitişik yıkıcı eylemler arasında en az 8 px ve farklı hizalama (B12).
- **Kontrast:** Bölüm 3'teki çiftler dışında metin/zemin birleşimi kullanılmaz; devre dışı metin yalnızca gerçekten devre dışı denetimde. Bootstrap `btn-outline-warning/info` kullanımı kaldırılır (B13).
- **Canlı günlük ve ekran okuyucu:** kapsayıcı `role="log"` + `aria-label`; her satır okunmaz. Ayrı bir `role="status"` özet bölgesi yalnızca durum değişiminde veya en sık 10 sn'de bir güncellenir ("40 alıcıdan 12'si gönderildi"). Hata bir kez `role="alert"` ile duyurulur. "Duraklat" düğmesi akışı durdurur; günlük `tabindex="0"` ile klavyeyle kaydırılabilir. İlerleme çubuğuna `aria-valuenow/min/max` eklenir (B10).
- **Klavye tuzakları:** modal, çekmece ve palette odak tuzağı + Esc + odağın geri dönmesi. Günlük ve diff tuş yakalamaz. Editör alanlarında Tab odağı ilerletir (girinti için ayrı düğme/kısayol); tek tuşlu kısayollar kapatılabilir.
- **Tablolar (mobil):** < 768 px'te satırlar karta dönüşür: birincil alan + durum çipi + iki meta satırı + eylem menüsü. Birincil görev için yatay kaydırma yok. Gmail eşleştirme tablosu (6 sütun, satır içi giriş: `gmail.html:143-190`) kartta tam genişlik şirket seçimiyle sunulur. Tablet: ilk sütun yapışkan, düşük öncelikli sütunlar gizlenir.
- **Kanban (mobil):** sütunlar yerine sayaçlı aşama segmenti + tek liste; aşama değişimi alt sayfadan seçilir. Sürükleme yalnızca ince işaretçide ek kolaylıktır.
- **Dil ve metin:** tüm arayüz metinleri gerçek Türkçe karakterlerle yeniden yazılır (B3); tarih `24.12.2026 14:30`, sayı `1.234`, yüzde `%42` biçiminde.
- **Temel düzeltme:** `base.html`'e `viewport` meta eklenmeden hiçbir mobil kural çalışmaz (B1).

---

## 9. Uygulama yaklaşımı

| Ölçüt | (a) Bootstrap 5.3 + tasarım token'ları + `static/` | (b) Tailwind CLI + Jinja makroları | (c) Bileşen çatısı SPA |
|---|---|---|---|
| Mevcut şablonlarla uyum | Yüksek: 1561 satır şablon Bootstrap sınıfı ve JS eklentisi kullanıyor (modal `contacts.html:475`, dropdown `contacts.html:18-19`, tab `gmail.html:21`, collapse `contacts.html:133`) | Düşük: tüm işaretleme ve JS bileşenleri yeniden yazılır | Yok: şablonlar atılır |
| Derleme adımı | Yok. `Dockerfile:1-13` yalnızca Python; değişmez | Var (bağımsız CLI ikilisi ya da Node aşaması) | Var (Node, paketleyici) |
| Arka uç etkisi | Yok | Yok | Büyük: rotaların çoğu yönlendirme + flash döndürüyor (ör. `app.py:616-628`); tümü için JSON API ve yeni oturum/CSRF akışı gerekir |
| Tema/koyu kip | `data-bs-theme` + CSS değişkenleri | Çok iyi | Çok iyi |
| Uzun vadeli esneklik | Orta | Yüksek | En yüksek |
| Risk/maliyet | Düşük | Orta-yüksek | Yüksek (tek geliştirici için iki kod tabanı) |

**Öneri: (a) + HTMX + Alpine.js.**

- Bootstrap 5.3 depoya alınır (`static/vendor/`), CDN bağımlılığı ve SRI sorunu kalkar (B5).
- `static/css/tokens.css` (Bölüm 3-5 token'ları, `[data-bs-theme="dark"|"light"]` altında), `static/css/app.css` (kabuk ve özel bileşenler), `static/js/app.js`, `static/fonts/`, `static/icons/`. Token'lar Bootstrap değişkenlerine bağlanır (`--bs-body-bg: var(--bg-1)`, `.btn-primary { --bs-btn-bg: var(--accent) }` vb.).
- Jinja parçaları: `legacy/templates/components/*.html` makroları (çip, düğme, alan, boş durum, ikon). Desen zaten kullanılıyor (`index.html:6-26`).
- **HTMX**: kısmi güncelleme ve sunucu taraflı arama/sayfalama; 3 sn'lik elle yazılmış yoklama (`index.html:342-381`) `hx-trigger="every 3s"` ile parça döndüren uca iner. İki entegrasyon notu: (1) mevcut CSRF sarmalayıcı yalnızca `window.fetch`'i kapsıyor (`base.html:19`), HTMX istekleri için `htmx:configRequest` ile `X-CSRF-Token` başlığı eklenmeli (sunucu bu başlığı kabul ediyor: `auth.py:199`); (2) oturum düşünce 401 dönüşü (`auth.py:209-237`) için `htmx:responseError` içinde girişe yönlendirme yazılmalı.
- **Alpine.js**: yerel durum (palet, seçim sayacı, tema/yoğunluk, çekmece). `contacts.html:306-340`'taki seçim kodu birkaç satıra iner.
- Kanban sürükle-bırak için SortableJS, CV editörü için ileride tek bir "ada" bileşeni; SPA'ya geçmeden.
- **İkon seti: Lucide** (ISC lisansı; `terminal`, `git-branch`, `git-commit-horizontal`, `file-diff`, `braces` gibi tema ikonları var). Yalnızca kullanılan ikonlar SVG sprite olarak depoda, `{{ icon('send') }}` makrosuyla; ikon fontu yok. Tabler eşdeğer bir alternatiftir.
- **Grafik:** basit grafikler (huni, yığılmış çubuk, ısı haritası, sparkline) mevcut el yapımı SVG yaklaşımıyla (`index.html:220-326`) Jinja/JS makrosu olarak kalır ve renkleri CSS değişkenlerinden okur. Eksenli zaman serisi gerektiğinde Chart.js eklenir (uPlot daha hafif ama daha düşük seviyeli bir alternatiftir).
- (b) yalnızca ileride Bootstrap'ın görsel kalıpları sınırlayıcı hale gelirse, (c) yalnızca çok kullanıcılı/çevrimdışı bir ürün hedeflenirse yeniden değerlendirilmeli.

**Sayfa sayfa geçiş sırası**

1. **Temel:** `static/` iskeleti, Bootstrap ve fontların yerelleştirilmesi, token dosyası, `viewport` meta, Türkçe metinlerin düzeltilmesi, ikon makrosu. Davranış değişmez.
2. **`login.html`** (40 satır): token'ların ilk gerçek sınaması.
3. **`base.html` kabuğu:** etkinlik çubuğu, breadcrumb, mobil alt sekme çubuğu, `/progress`'e bağlı durum çubuğu, toast (flash yerine), tema anahtarı.
4. **`index.html`:** Outreach > Kampanya sayfasına dönüşür; yeni Pano iskeleti açılır. Etkinlik günlüğü arka uçta bir gönderim günlüğü tablosu gerektirir (bugün hata nedeni saklanmıyor: `scheduler.py:71-73`).
5. **`contacts.html`** (552 satır, en büyük): veri ızgarası, sunucu taraflı sayfalama/arama, toplu eylem çubuğu, modal onaylar; JS `static/js/outreach.js`'e taşınır.
6. **`gmail.html`:** Outreach > Gmail eşitleme; arka plan işi + günlük.
7. **`settings.html`:** bölümlere ayrılmış `.env` tarzı ayarlar; şablon/ekler ve içe aktarma Outreach'e taşınır.
8. **Yeni modüller:** Başvurular (kanban + zaman çizelgesi) → İlanlar → CV/ATS diff → Ön yazı → Şirketler → Mülakat → Hatırlatmalar. Komut paleti, rota yapısı oturduktan sonra (bir komut/rota kaydı gerektirir).

---

## ASCII tel kafesler

### A. Masaüstü pano

```
+------+----------------------+------------------------------------------------------------------+
| [>_] | PANO                 | pano                                        [Ctrl K  Ara...]     |
|      |----------------------|------------------------------------------------------------------|
| Pano | Bugün                | Bugün  24.12.2026                              [+ Yeni başvuru]  |
|      | Bu hafta             |                                                                  |
| İlan | Sorunlar (3)         | +-------------+ +-------------+ +-------------+ +-------------+  |
| Şrkt |                      | | AKTİF       | | GÖRÜŞME     | | YANIT ORANI | | BU HAFTA    |  |
|------| KAYITLI FİLTRELER    | | 18          | | 3           | | %12         | | 7 başvuru   |  |
| Başv | > uzaktan python     | | başvuru     | | planlı      | | 6/50 mail   | | +2 geçen h. |  |
| CV   | > istanbul backend   | +-------------+ +-------------+ +-------------+ +-------------+  |
| Ön y |                      |                                                                  |
|------|                      | BAŞVURU HATTI                                                    |
| Outr |                      | (o) Kaydedildi 12 --> (o) Başvuruldu 18 --> (o) Görüşme 3 --> ( ) Teklif 0 |
| Mülk |                      |                                                                  |
| Htrl |                      | +-------------------------------+ +----------------------------+ |
|      |                      | | SIRADAKİ ADIMLAR              | | SON HAREKETLER             | |
|      |                      | | TODO(bugün) Acme: takip maili | | o 14:02 yanıt geldi  Beta  | |
|      |                      | | TODO(2 gün) Beta: teknik gör. | | o 11:40 başvuruldu   Gama  | |
|      |                      | | TODO(5 gün) Gama: yanıt yok   | | o dün   CV v4 kaydedildi   | |
|------|                      | +-------------------------------+ +----------------------------+ |
| [K]  |                      | +-------------------------------+ +----------------------------+ |
| Ayar |                      | | ETKİNLİK (son 12 hafta)       | | OUTREACH                   | |
| (k)  |                      | | . : # : . # # . : . # :       | | [#######---] 37/50 bugün   | |
|      |                      | | . . : # . : # # . . : #       | | [Durdur] [Günlüğü aç]      | |
|      |                      | +-------------------------------+ +----------------------------+ |
+------+----------------------+------------------------------------------------------------------+
| (*) zamanlayıcı: çalışıyor | kota 37/50 | sonraki 14:35 |        ! 3 sorun | koyu | rahat    |
+------------------------------------------------------------------------------------------------+
```

### B. Masaüstü ilan detayı + ATS diff

```
+------+----------------------+------------------------------------------------------------------+
| [>_] | İLANLAR              | ilanlar / acme / backend-developer          [Kaydet] [Başvur]    |
|      |----------------------|------------------------------------------------------------------|
| Pano | Ara                  | [ Özet ] [ ATS denetimi* ] [ Ön yazı ] [ Şirket ] [ Notlar ]     |
| İlan | Kaydedilenler (12)   |------------------------------------------------------------------|
| Şrkt | Kayıtlı aramalar     | Backend Developer  ·  Acme  ·  İstanbul / Uzaktan                |
|------|                      | [bookmark Kaydedildi]   kaynak: kariyer sayfası   3 gün önce     |
| Başv | SONUÇLAR             |                                                                  |
| CV   | > Backend Dev  Acme  | EŞLEŞME  %68   [=============-------]   CV: v4 (backend)  [değiştir] |
| Ön y |   Python Dev   Beta  |                                                                  |
|------|   Fullstack    Gama  | +--- ANAHTAR KELİMELER (ilan <-> CV) ----------+ +- SORUNLAR --+ |
| Outr |                      | |  1  + Python                    eşleşti      | | E ATS-003   | |
| Mülk |                      | |  2  + Django                    eşleşti      | |   İletişim  | |
| Htrl |                      | |  3  + PostgreSQL                eşleşti      | |   bilgisi   | |
|      |                      | |  4  ~ CI/CD            kısmi: "GitHub Actions"| |   başlıkta  | |
|      |                      | |  5  - Kubernetes                eksik  [Ekle]| | W ATS-012   | |
|      |                      | |  6  - Redis                     eksik  [Ekle]| |   Ölçüsüz   | |
|      |                      | |  7  - "mikroservis"             eksik  [Ekle]| |   3 madde   | |
|      |                      | |                                              | | I ATS-020   | |
|      |                      | |  +3 eşleşen   ~1 kısmi   -3 eksik            | |   2 sayfa   | |
|      |                      | +----------------------------------------------+ +-------------+ |
|      |                      |                                                                  |
|------|                      | İLAN METNİ (okuma kipi, sans, 68ch)                              |
| [K]  |                      | Ekibimize katılacak, Python ve Django deneyimi olan ...          |
| Ayar |                      |                                                                  |
+------+----------------------+------------------------------------------------------------------+
| (*) zamanlayıcı: çalışıyor | kota 37/50 | sonraki 14:35 |        ! 3 sorun | koyu | rahat    |
+------------------------------------------------------------------------------------------------+
  Oluk: E = hata (kırmızı + ikon), W = uyarı (sarı + ikon), I = bilgi (camgöbeği + ikon)
```

### C. Mobil başvuru listesi

```
+--------------------------------------+
| Başvurular            (*) 37/50  [Q] |
+--------------------------------------+
| [ / filtrele...                    ] |
| [Tümü 33] [Başvuruldu 18] [Görüşme 3]|  <- yatay kaydırılır
+--------------------------------------+
| Backend Developer                    |
| Acme · İstanbul / Uzaktan            |
| [send Başvuruldu]      3 gün önce    |
| (o)--(o)--( )--( )   sonraki: takip  |
|                               [ ... ]|
+--------------------------------------+
| Python Developer                     |
| Beta · Ankara                        |
| [messages Görüşme]     yarın 10:00   |
| (o)--(o)--(o)--( )   sonraki: teknik |
|                               [ ... ]|
+--------------------------------------+
| Fullstack Developer                  |
| Gama · Uzaktan                       |
| [hourglass Yanıt yok]  14 gün        |
| (o)--(o)--( )--( )   sonraki: hatırlat|
|                               [ ... ]|
+--------------------------------------+
|                         [+ Başvuru]  |
+--------------------------------------+
|  Pano   İlanlar  Başvuru  Outreach  ...  |
|                  ^^^^^^^  (aktif)   Daha |
+--------------------------------------+
  [ ... ] menüsü: Aşamayı değiştir / Not ekle / Hatırlatma / Arşivle
```

---

## Doğrulayamadıklarım ve varsayımlar

- Uygulama çalıştırılmadı, ekran görüntüsü alınmadı; görsel bulgular yalnızca şablon kaynağından çıkarıldı.
- B13'teki Bootstrap renkleri (#ffc107, #0dcaf0, #f8f9fa vb.) Bootstrap 5.3 varsayılanlarına dair bilgime dayanıyor; CDN'deki CSS dosyası okunmadı.
- Inter ve JetBrains Mono'nun Türkçe glif kapsamı ve `locl` davranışı font dosyalarından doğrulanmadı; entegrasyonda Bölüm 4'teki sınama dizgisiyle kontrol edilmeli.
- HTMX'in varsayılan istek başlıkları ve 401 davranışı belgeden doğrulanmadı; Bölüm 9'daki iki entegrasyon notu uygulama sırasında sınanmalı.
- Lucide ikon adları ve kütüphane lisans/boyut bilgileri hafızadan; sürüm seçilirken teyit edilmeli.
- Önerilen palet yeni bir tasarımdır; oranlar hesaplandı ama gerçek ekranda (özellikle koyu temada ince mono metin) gözle doğrulanmadı.

