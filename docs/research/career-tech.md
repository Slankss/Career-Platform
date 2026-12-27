# Kariyer platformu yapı taşları araştırması (24.12.2026)

## Kısa sonuç
- **Stack:** Flask + SQLite + Jinja kalsın. Üzerine SQLAlchemy 2 + Alembic, HTMX 2.x + Alpine, Pydantic, FTS5 ve APScheduler 3.11 eklenebilir. Redis veya Celery gerekmiyor.
- **CV:** Okuma için `pypdf`/`pdfplumber` + `python-docx`. PDF üretimi için `typst` (Python binding). ATS analizi deterministik kontroller, anahtar kelime eşleme ve opsiyonel LLM'den oluşan hibrit yapı olsun.
- **LLM:** Anahtarı kullanıcı getirsin (BYOK), ince bir adaptör yazılsın. LLM kapalıyken de uygulama çalışsın.
- **Dikkat edilecek tuzaklar:**
  - PyMuPDF AGPL lisanslı.
  - RenderCV Python 3.12+ istiyor, proje 3.11.
  - Hazır Türkçe spaCy modeli spaCy `<3.5` istiyor.
  - Gemini ücretsiz katmanının şartları kişisel veri göndermeyi yasaklıyor.

Sürüm, tarih ve lisanslar aksi belirtilmedikçe PyPI, npm ve GitHub API'lerinden bugün çekildi. Kurulum ağırlığındaki "hafif/ağır" ifadeleri ve "karar" satırları benim değerlendirmemdir.

**Projede görülen:** `requirements.txt` içinde Flask 3.0.3, APScheduler 3.10.4, pandas 2.2.2, cryptography 43.0.1 var. Docker imajı `python:3.11-slim`.

---

## 1. CV okuma (PDF/DOCX)

| Paket | Sürüm (tarih) | Lisans | Ağırlık / sistem bağımlılığı | Karar |
|---|---|---|---|---|
| pypdf | 7.4.2 (19.12.2026) | BSD-3 | 0,4 MB, saf Python | **Kullan** (varsayılan) |
| pdfplumber | 0.11.11 (21.11.2026) | MIT | pdfminer.six, Pillow, pypdfium2 | **Kullan** (tablo ve kolon tespiti için) |
| PyMuPDF / pymupdf4llm | 2.3 (18.12.2026) | **AGPL-3.0 veya ticari** | yaklaşık 69 MB wheel | Kaçın. Kullanılacaksa AGPL yükümlülüğü kabul edilmeli |
| python-docx | 1.2.0 (16.06.2025) | MIT | hafif | **Kullan** |
| docx2txt | 0.10 (12.12.2026) | MIT | çok hafif | Gerekmez |
| markitdown | 0.1.10 (03.12.2026) | MIT | magika (ONNX tabanlı) çeker | Opsiyonel, LLM'e Markdown vermek için |
| unstructured | 0.27.40 (20.12.2026) | Apache-2.0 | ağır: spaCy, numba, numpy, libmagic | Gereksiz |
| docling | 2.159.2 (23.12.2026) | MIT | `docling-slim[standard]` çeker, ML modelleri ağır (boyut doğrulanmadı) | Ancak taranmış veya karmaşık PDF için |
| pyresparser | 1.0.6 (**2019**) | GPL-3.0 | eski NLP yığını | **Kullanma**, bakımsız |
| resume-parser | 0.8.4 (**2021**) | MIT | | **Kullanma** |

**LLM ile yapılandırılmış çıkarım:** Düz metni çıkar, Pydantic modeliyle JSON Resume şemasına eşlet, sonucu kullanıcıya onaylat. Her alanı kaynak metinde arayarak doğrula; e-posta ve telefonu regex ile çıkar.

**Türkçe CV uyarıları** (genel bilgi, kendi örneklerinizle test edin):
- `"İ".lower()` Python'da `i` + birleşik nokta üretir. Eşlemeden önce İ/I/ı için özel normalizasyon ve NFC uygulayın.
- Bazı PDF fontlarında ş, ğ, ı bozuk çıkar. "Metin katmanı bozuk" kontrolü ekleyin.
- Başlık sözlüğü iki dilli olmalı (Deneyim/İş Deneyimi, Eğitim, Yetenekler, Yetkinlikler).
- "Oca 2024 – Halen / Devam ediyor" tarih biçimleri ayrıca ele alınmalı.
- Askerlik durumu, doğum tarihi, fotoğraf gibi alanlar TR CV'lerinde sık görülür. Zorunlu tutmayın.

---

## 2. ATS kontrolü ve ilan eşleştirme

### Gerçek ve efsane
**Birincil kaynaktan doğrulanan**
- [Greenhouse](https://support.greenhouse.io/hc/en-us/articles/200989175-Unsuccessful-resume-parse): 2,5 MB üstü dosya parse edilmiyor. Riskler karmaşık tablo, header/footer, header veya metin kutusundaki iletişim bilgisi, kolonlu düzen, grafik/fotoğraf, görsel olarak yüklenen CV, harf aralıklı yazı. Parse başarısız olsa da dosya adaya eklenir.
- Workday HiredScore: ilan niteliklerine göre A–D notu verir. Workday'e göre son kararı insan verir. CV parse edilemezse not verilmez ([FAQ](https://doc.workday.com/hiredscore/en-us/workday-hiredscore/recruiter-productivity-/faq--hiredscore-general.html), [ürün özeti](https://doc.workday.com/content/dam/fmdita-outputs/pdfs/hiredscore/en-us/Workday-HiredScore.pdf); arama özetinden).

**Efsane veya kanıtsız**
- "ATS'lerin %75'i CV'yi otomatik reddeder" ya da evrensel bir "ATS skoru" diye bir şey için dayanak bulamadım. Eleme soruları (knockout) ise gerçek bir ret yoludur. "Otomatik ret yok" bilgisi ağırlıkla blog kaynaklıdır.

**Doğrulanamayan**
- Lever, Taleo ve iCIMS'in güncel sıralama mantığı.
- Kariyer.net: resmi ama **2012 tarihli** [dokümanda](https://www.kariyer.net/website/firma/teknikdestek/dokumanlar/kariyernette-neler-degisti.pdf) kriter filtreleme ve "kriter topları" geçiyor. Güncel bir AI uyum skoru için güvenilir kaynak yok.

### Deterministik kontroller
- Dosya: PDF veya DOCX, boyut 2,5 MB altı, şifresiz, metin katmanı var.
- İletişim: e-posta, telefon, LinkedIn/GitHub ayrıştırılabiliyor ve header/footer'da değil.
- Düzen: tablo, çok kolon, görsel, metin kutusu (DOCX'te XML'den), gömülü olmayan veya alışılmadık font.
- İçerik: standart bölümler, tutarlı tarih biçimi, ters kronoloji, açıklanabilir boşluklar.
- Üslup: madde yapısı, madde uzunluğu, eylem fiili, ölçülebilir sonuç (sayı, %, süre), toplam uzunluk (1–2 sayfa, sezgisel kural).

### Eşleştirme yaklaşımları

| Araç | Sürüm, lisans | Not |
|---|---|---|
| Elle derlenen teknoloji sözlüğü + alias | yok | **En yüksek getiri.** `k8s=Kubernetes`, `postgres=PostgreSQL` |
| rapidfuzz | 4.0.1, MIT, Py≥3.11 | **Kullan** (yazım varyantı; eş anlamlılık için alias tablosu gerekir) |
| bm25s | 0.3.17, MIT | FTS5'in BM25'i varken genelde gereksiz |
| rank-bm25 | 0.2.2 (2022), Apache | Bakımı zayıf |
| scikit-learn TF-IDF | BSD-3. 1.10.0 Py≥3.12 ister, 3.11'de 1.9.x | Tek CV–tek ilan için katkısı az |
| KeyBERT | 0.9.0 (02.2025), MIT | sentence-transformers ve torch çeker. Gereksiz |
| spaCy | 3.8.21, MIT | [tr_core_news_md](https://huggingface.co/turkish-nlp-suite/tr_core_news_md) **spaCy ≥3.4.2,<3.5** ister, CC BY-SA 4.0. 3.8 ile kullanmayın |

**Beceri taksonomileri**

| Kaynak | Lisans | Türkçe |
|---|---|---|
| [ESCO](https://esco.ec.europa.eu/en/use-esco/download) | Ücretsiz indirme; lisans metnini kontrol edin | **Yok** (28 dil) |
| [O*NET 31.1](https://www.onetcenter.org/license_db.html) | CC BY 4.0, atıf şart | İngilizce (İspanyolca kaynaklar ayrı) |
| [Lightcast Open Skills](https://lightcast.io/open-skills/faqs) | API sözleşmeli; kamu yararı için ayda 50 çağrılık [sınırlı seçenek](https://docs.lightcast.io/lightcast-api/docs/api-access) | Doğrulanmadı |

Karar: küçük bir TR/EN teknoloji sözlüğü yazın, gerekirse O*NET ile besleyin.

**Embedding**

| Model | Ağırlık dosyası | Lisans |
|---|---|---|
| paraphrase-multilingual-MiniLM-L12-v2 | 471 MB | Apache-2.0 |
| multilingual-e5-small | 471 MB | MIT |
| Qwen3-Embedding-0.6B | 1,19 GB | Apache-2.0 |
| embeddinggemma-300m | 1,21 GB | Gemma, erişim onaylı |
| bge-m3 | 2,27 GB | MIT |
| potion-multilingual-128M (model2vec) | 512 MB | MIT |

- `sentence-transformers` 6.3.0 torch ister. Linux torch wheel'i 547 MB ve varsayılan kurulum CUDA paketleri de çeker. Kullanılacaksa CPU index'i şart.
- **`fastembed` 0.10.0** (Apache-2.0, ONNX, onnxruntime yaklaşık 28 MB) daha uygun. Desteklediği listede paraphrase-multilingual-MiniLM-L12-v2 var.
- Türkçe kalitesini ölçmedim. İlk sürümde embedding koymayın.
- Barındırılan embedding fiyatlarını araştırmadım.

### Önerilen hibrit tasarım ve rubrik
1. Deterministik parse kontrolleri.
2. İlandan gereksinim çıkarımı (sözlük; LLM varsa "zorunlu/tercih" ayrımı).
3. Eşleşme tablosu: gereksinim, CV'deki kanıt cümlesi, durum (var / kısmi / yok).
4. LLM boşluk analizi (opsiyonel); her "var" iddiası CV'den birebir alıntı göstermek zorunda.

**Dürüst skorlama** (tek bir "%87 ATS skoru" vermeyin):

| Boyut | Gösterim |
|---|---|
| Okunabilirlik (parse) | Geçti / Uyarı / Sorun, maddeleriyle |
| Zorunlu gereksinimler | "9 gereksinimin 6'sı bulundu" |
| Tercih edilenler | "5'in 2'si" |
| İçerik kalitesi | Kontrol listesi |
| Genel | Güçlü / Orta / Zayıf eşleşme, "gerçek ATS sonucunu tahmin etmez" notuyla |

Referans olarak [Resume-Matcher](https://github.com/srbhr/Resume-Matcher) incelenebilir (Apache-2.0, aktif).

---

## 3. CV oluşturucu ve şablonlar

**Veri modeli:** [JSON Resume](https://github.com/jsonresume/jsonresume.org). 2026'da monorepo'ya taşındı; `@jsonresume/schema` npm 1.11.0 (23.11.2026), `resumed` 7.1.0, MIT. Temalar Node gerektirir. Öneri: şemayı veri modeli ve import/export biçimi olarak alın, temaları almayın. İki dil, proje etiketleri ve ilan varyantları için kendi alanlarınızı ekleyin.

| Render | Sürüm, lisans | Sistem bağımlılığı | ATS metin katmanı | Karar |
|---|---|---|---|---|
| **typst** (py) | 0.15.2 (11.2026); upstream Typst Apache-2.0 | yok, 37 MB wheel | İyi | **İlk tercih** |
| WeasyPrint | 70.0 (09.2026), BSD | Pango ≥1.44, HarfBuzz ([kurulum](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html)) | İyi | HTML/CSS şablon istenirse |
| Playwright Chromium PDF | 1.66.1, Apache-2.0 | tarayıcı ikilisi, yüzlerce MB | İyi | Sadece bu iş için ağır |
| [RenderCV](https://github.com/rendercv/rendercv) | 2.8 (03.2026), MIT | **Python ≥3.12** | İyi (Typst) | 3.11'de gömülemez. Belgelenmiş kararlı Python API bulamadım. Şablonlarından esinlenin veya imajı 3.12'ye yükseltip CLI çağırın |
| LaTeX (moderncv, Awesome-CV) | LPPL-1.3c | TeX dağıtımı, çok ağır | Değişken | Önermem |
| ReportLab | 5.2.0 (12.2026), BSD | hafif | İyi | Elle yerleşim zahmetli |
| docxtpl / python-docx | 0.20.2, LGPL-2.1 / MIT | hafif | DOCX, iyi | **DOCX export için kullan** |

- "ATS-safe" motordan çok şablona bağlıdır: tek kolon, ikon ve tablo yok, gömülü font. Her şablonu CI'da PDF üretip `pypdf` ile geri okuyarak test edin (Türkçe karakterler dahil).
- Kullanıcı metnini Typst veya LaTeX kaynağına string birleştirerek koymayın; veriyi JSON girdisi olarak geçirin. WeasyPrint'te harici URL erişimini kapatın.
- **Editör:** bölüm bazlı form, HTMX ile gecikmeli (500–800 ms) HTML önizleme, "PDF oluştur" ayrı buton, Sortable ile bölüm sıralama.

---

## 4. LLM özellikleri

### Fiyatlar (USD, 1M token, girdi/çıktı)

| Sağlayıcı / model | Fiyat | Batch | Kaynak |
|---|---|---|---|
| Claude Haiku 5.5 (≤100K istem) | 0,10 / 0,50 | 0,05 / 0,25 | [Anthropic](https://platform.claude.com/docs/en/about-claude/pricing) |
| Claude Sonnet 5.6 | 2 / 10 | 1 / 5 | aynı |
| Claude Opus 5.6 | 4 / 20 | 2 / 10 | aynı |
| GPT-6 Luna | 0,10 / 0,50 | %50 | [OpenAI](https://developers.openai.com/api/docs/pricing) |
| GPT-6.1 Terra | 1 / 5 | %50 | aynı |
| GPT-6.2 Sol | 2 / 10 | %50 | aynı |
| Gemini 3.8 Flash | 0,75 / 3,75; **01.01.2027'den itibaren 1,50 / 7,50**; ücretsiz katman var | daha ucuz | [Google](https://aistudio.google.com/docs/pricing) |
| Gemini 3.1 Flash-Lite | 0,25 / 1,50; ücretsiz katman var | | aynı |

- Claude prompt cache: 5 dk yazma 1,25x, 1 saat 2x, okuma Sonnet/Opus 5.6'da 0,05x, Haiku'da 0,1x. Batch ile birleşir. Kısa istemlerin minimum cache uzunluğunu doğrulamadım.
- Claude API'de ücretsiz katman yok; asgari kredi 5 USD.
- [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs):

```python
r = client.messages.parse(model="claude-haiku-5-5", max_tokens=4000,
                          messages=msgs, output_format=GapReport)  # Pydantic
# önce r.stop_reason kontrol edin (refusal / max_tokens), sonra r.parsed_output
```
Ham şema için parametre `output_config={"format": {"type": "json_schema", "schema": ...}}`.

### İşlem başına tahmini maliyet (USD)
Token varsayımları benim tahminim. Düşünme (thinking) tokenları çıktıya eklenir, Türkçe metin daha fazla token tutar; gerçek `usage` değerlerini kaydedin.

| İşlem (girdi/çıktı) | Haiku 5.5 / Luna | Flash-Lite 3.1 | Gemini 3.8 Flash (2027) | Sonnet 5.6 / Sol | Opus 5.6 |
|---|---|---|---|---|---|
| ATS analizi (6K/2K) | 0,0016 | 0,0045 | 0,024 | 0,032 | 0,064 |
| Ön yazı (4K/1K) | 0,0009 | 0,0025 | 0,014 | 0,018 | 0,036 |
| Mülakat seti (5K/3K) | 0,002 | 0,0058 | 0,030 | 0,040 | 0,080 |

Öneri: çıkarım ve sınıflandırmada küçük model, ön yazı ve boşluk analizinde Sonnet sınıfı.

### Yerel modeller (Ollama)
- [TurkBench](https://arxiv.org/html/2601.07020v1)'te büyük modeller genelde daha iyi; Gemma-3-27B yaklaşık 74,7, 12B yaklaşık 71, çok küçük Qwen3 modelleri 20–30 bandında (arama özetinden).
- 2026 küçük modellerinin Türkçe kalitesi için güvenilir ölçüm bulamadım. Aday olarak 12B sınıfı (Gemma) deneyin, 8B altına Türkçe metin üretimi vermeyin. Kendi 20 örnekli test setinizle karar verin.
- Python istemcisi `ollama` 0.6.5 (MIT).

### Adaptör tasarımı
- `LLMProvider.generate(schema, system, data) -> (model, usage)`; iki sürücü yeter: `anthropic` ve OpenAI-uyumlu (OpenAI, Ollama ve diğer uyumlu uçlar).
- `litellm` (yaklaşık 52 MB) bu ölçekte gereksiz.
- Anahtar `.env` veya mevcut `crypto.py` ile şifreli saklansın, loglanmasın. Ayrıca aylık bütçe sınırı ve sonuç cache'i (CV hash + ilan hash).

### Gizlilik
- Anthropic: API verisi varsayılan olarak eğitimde kullanılmaz, standart saklama 30 gün, ZDR talebe bağlı ([doküman](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention); arama özetinden, bazı modellerde istisna olabilir).
- **Gemini ücretsiz katman:** veri ürün geliştirmede kullanılır, insanlar okuyabilir, şartlar kişisel veri göndermemenizi söyler. AEA/İsviçre/UK kullanıcılarına yalnızca ücretli hizmet sunulabilir ([şartlar](https://aistudio.google.com/docs/terms)). **CV için kullanmayın.**
- KVKK: yurt dışı API'ye CV göndermek aktarımdır. Başkalarına hizmet verirseniz m.9 (standart sözleşme, 5 iş günü içinde bildirim) gündeme gelir. Yalnızca kendi verinizi kullanmanız halindeki istisna değerlendirmesi **doğrulanmadı**. [KVKK üretken YZ rehberi](https://www.kvkk.gov.tr/Icerik/8547/uretken-yapay-zeka-ve-kisisel-verilerin-korunmasi-rehberi-15-soruda) (11.2025) mevcut.
- Uygulamada: ilk kullanımda açık uyarı, ad/telefon/adresi maskeleyip sonradan yerine koyma, "yalnız yerel model" seçeneği.

### Uydurma ve prompt injection
- Modele yalnızca yapılandırılmış profil verin. Her madde bir `source_id` döndürsün.
- Çıktıdaki şirket, tarih, sayı ve teknolojileri profilde kodla doğrulayın; bulunmayanı işaretleyin. Kullanıcı onayı olmadan CV'ye yazmayın.
- İlan metni güvenilmez veridir: ayrı etiketli blokta verin, bu çağrılarda araç veya SMTP erişimi olmasın, çıktıyı HTML escape edin, **e-postayı otomatik göndermeyin** ([OWASP LLM01](https://genai.owasp.org/llm2026/llm012026-prompt-injection/), [cheat sheet](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)). Tam koruma garanti edilemez.

---

## 5. Başvuru takibi

**Aşama önerisi:** `kaydedildi → hazırlanıyor → başvuruldu → ön görüşme → teknik/mülakat → teklif → kabul`, yan durumlar `ret`, `çekildim`, `yanıt yok`.

Rakiplerin etiketleri: hatırladığım kadarıyla Teal "Bookmarked, Applying, Applied, Interviewing, Negotiating, Accepted", Huntr "Wishlist, Applied, Interview, Offer, Rejected". **Doğrulanmadı** (Teal yardım sayfası 403 verdi). Huntr özel durum oluşturmaya izin veriyor. Simplify ve Notion şablonlarını doğrulamadım.

**Veri modeli:** `company`, `contact`, `job` (kaynak URL, ilan metni anlık kopyası), `application` (stage, cv_version_id, cover_letter_id), `application_event` (tarihçe), `email_message` (Message-ID), `task/reminder`.

**Otomasyonlar**
- Gönderilen mailden başvuru oluşturma.
- IMAP yanıtını `Message-ID` / `In-Reply-To` / `References` ile eşleme (konu satırından daha güvenilir).
- Ret ve davet için TR/EN kural listesi, belirsizde LLM. **Aşama değişikliği öneri olsun**, kullanıcı onaylasın.
- N gün sonra takip hatırlatması (yanıt gelmişse iptal).
- ICS export: `icalendar` 7.3.3 (BSD-2).
- İlan kaydetme: önce bookmarklet (seçili metin + URL'yi onay formunda açar, CSRF'e dikkat), sonra MV3 uzantısı. Sayfa çıkarımı için `trafilatura` 2.4.0 (Apache-2.0) ve JSON-LD `JobPosting`.

---

## 6. Mülakat hazırlığı ve şirket araştırması

| Kaynak | Durum |
|---|---|
| Şirket sitesi, blog, kariyer sayfası | **En güvenilir**; robots.txt ve oran sınırına uyun |
| GitHub org API | Ücretsiz; dil ve repo'lardan teknoloji ipucu |
| LinkedIn | Kısıtlı; scraping yapmayın, yalnız link verin |
| Glassdoor | Açık public API olmadığı görev bilgisi; bugün **doğrulayamadım** |
| levels.fyi, Crunchbase | Ücretsiz API durumu **doğrulanmadı**; entegrasyon planlamayın |
| [OpenCorporates](https://opencorporates.com/pricing/) | API anahtarı şart; ticari plan pahalı (üçüncü taraf: yıllık 2.250 GBP'den) |
| MERSİS / Ticaret Sicili | [Web portalından, girişle sorgu](https://ticaret.gov.tr/ic-ticaret/sikca-sorulan-sorular/ticaret-sicili); public API bulamadım |
| Teknopark | [teknopark.sanayi.gov.tr](http://teknopark.sanayi.gov.tr); 114–115 teknopark ([Dünya](https://www.dunya.com/gundem/bakan-kacir-acikladi-turkiyedeki-teknopark-sayisi-115e-yukseldi-haberi-838043)). Tek resmi firma export'u bulamadım; teknopark sitelerinden CSV import |

- **Soru bankası:** ilan gereksinimleri + CV'den LLM ile soru üretin, "tahmini soru" diye etiketleyin.
- **STAR hikâye bankası:** durum, görev, eylem, sonuç, etiketler; sorulara eşleme.
- **Aralıklı tekrar:** basit Leitner kutuları yeterli, kütüphane gerekmez.

---

## 7. Hatırlatma ve bildirim

| Kanal | Araç | Karar |
|---|---|---|
| Uygulama içi | DB tablosu + HTMX polling | **İlk** |
| E-posta özeti | mevcut SMTP | **İlk** |
| ICS feed | `icalendar`; tahmin edilemez, iptal edilebilir token'lı URL | **İlk** |
| Telegram | Bot API'ye `requests` ile `sendMessage`; `python-telegram-bot` 22.8 (LGPL-3) gerekmez | Kolay opsiyon |
| Web Push | `pywebpush` 2.5.0 (MPL-2.0), VAPID, service worker | Sonra; **HTTPS şart** |

- iOS'ta Web Push yalnızca Ana Ekran'a eklenen web uygulamasında çalışır (16.4+) ve izin kullanıcı etkileşimiyle istenmeli ([WebKit](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/)).
- PWA: `manifest.webmanifest`, ikonlar, HTTPS. Güncel Chrome kurulum ölçütlerini doğrulamadım.

---

## 8. Front-end

| Paket | Güncel | Lisans | Karar |
|---|---|---|---|
| htmx | npm `latest` **2.0.11**; 4.0.2 `next` etiketinde (4.0.0: 28.08.2026) | | **2.x**. 4'te miras opt-in, hata yanıtları swap ediliyor ([duyuru](https://four.htmx.org/announcements/2026-08-28-htmx-4.0.0-is-released)) |
| Alpine.js | 3.17.6 | MIT | Kullan |
| Tailwind CSS | 4.3.5 | MIT | **Standalone CLI** (Node'suz, Docker build aşaması) |
| Bootstrap | 5.3.9 (6 alpha) | MIT | Mevcut şablonlar Bootstrap ise kalıp CSS değişkenleriyle temalamak daha ucuz |
| SortableJS | 1.15.7 (02.2026) | MIT | Kanban. Klavye ve mobil için "Aşamayı değiştir" menüsü de koyun |
| Chart.js | 4.6.4 | MIT | **Yeterli** |
| ECharts / uPlot | 6.1.0 / 1.6.32 | Apache / MIT | Gereksiz |
| Lucide | 1.96.0 | ISC (bilgime göre) | SVG'leri Jinja macro ile gömün |
| Tabler icons | 3.61.0 | MIT | Alternatif |
| ninja-keys | 1.2.2 (npm **2022**) | MIT | Bakımsız. `<dialog>` + Alpine ile kendi Ctrl/Cmd+K paletinizi yazın |

Varlıkları CDN yerine `static/` altında sürüm sabitleyerek sunun.

---

## 9. Backend

| Konu | Güncel | Karar |
|---|---|---|
| Flask | **3.1.3** | Yükseltin. 3.1.1 ve 3.1.3 güvenlik düzeltmeleri içeriyor; 3.1.0 ile `MAX_FORM_MEMORY_SIZE`, `MAX_FORM_PARTS`, `TRUSTED_HOSTS`, `SECRET_KEY_FALLBACKS`, Python 3.8 desteği kaldırıldı ([changes](https://flask.palletsprojects.com/en/stable/changes/)) |
| SQLAlchemy + Alembic | 2.1.10 + 1.20.1, MIT | **Evet**; tablo sayısı artacak. SQLite'ta `render_as_batch=True`, WAL açın. Flask-SQLAlchemy 3.1.1 (2023) zorunlu değil |
| FTS5 | SQLite içinde | `unicode61 remove_diacritics 2` + uygulama tarafında Türkçe normalize sütunu; Türkçe ekler için prefix veya `trigram` |
| sqlite-vec | 0.1.9, MIT/Apache, **1.0 öncesi** | Embedding eklenene kadar erteleyin |
| APScheduler | **3.11.4** (21.12.2026); 4.0 hâlâ alpha (a6) | 3.11.x. 4.0'ı [üretimde kullanmayın](https://apscheduler.readthedocs.io/en/master/versionhistory.html) |
| Huey | 3.5.5, MIT, SQLite backend | Uzun LLM/PDF işleri için gerekirse |
| RQ / Celery / Dramatiq | 3.1.0 / 5.7.0 / 2.2.1 | Broker ister (RQ: Redis). Gereksiz |
| Pydantic | 2.14.4, MIT | Evet |
| Güvenlik | Flask-WTF 1.3.0 (CSRF), Flask-Limiter 4.1.1 | Ekleyin |
| Sunucu | gunicorn 27.0.1 veya waitress 3.0.2 | `app.py` ile dev server yerine. Scheduler birden fazla worker'da **iki kez mail atar**: tek worker + thread veya ayrı süreç |
| Araçlar | pytest 9.2.0, ruff 0.17.8, mypy 2.5.0, uv 0.14.0, Playwright 1.66.1 | uv lockfile + ruff + pytest; mypy kademeli; Playwright yalnız geliştirme bağımlılığı |

cryptography 43.0.1 ve requests 2.32.3 eski; `pip-audit` çalıştırın (zafiyet taraması yapmadım).

---

## 10. Rekabet ve ayrışma

Fiyatlar çoğunlukla üçüncü taraf karşılaştırma sitelerinden, resmi sayfalarda teyit edilmedi.

| Ürün | Odak | Fiyat |
|---|---|---|
| Teal | takip + CV | Teal+ 13$/hafta, 29$/ay, 79$/90 gün |
| Huntr | kanban takip + CV | 40$/ay, 90$/3 ay; ücretsizde 100 ilan |
| Simplify | otomatik form doldurma + takip | 19,99$/hafta, 39,99$/ay, 89,99$/3 ay |
| Jobscan | ATS eşleşme | yaklaşık 49,95$/ay; ayda 5 ücretsiz tarama |
| Rezi | CV üretici | 29$/ay veya 149$ ömür boyu |
| Kickresume | şablonlu CV | 19–24$/ay (kaynaklar çelişiyor) |
| Careerflow | LinkedIn/CV/takip | yaklaşık 23,99$/ay |
| LazyApply | otomatik başvuru botu | **çelişkili** (yıllık 99$ veya tek sefer 99–999$) |

Otomatik başvuru botlarını kopyalamayın: platform şartları ve kalite riski.

**Ayrıştırıcı fikirler**
1. GitHub profilinden CV/proje import'u; her beceriye repo kanıtı.
2. İlan–teknoloji yığını eşleştirme ve beceri boşluğu trendi ("son 40 ilanda Docker 28 kez").
3. Soğuk erişim + ilan başvurusu için tek pipeline ve şirket/kişi CRM'i.
4. TR/EN CV varyantları, tek veri kaynağından, eksik çeviri uyarısıyla.
5. Teknopark şirket veritabanı (CSV import, teknoloji etiketi, son temas).
6. Referans takibi.
7. Başvuru hunisi analitiği: hangi CV sürümü ve kanal yanıt getiriyor (küçük örneklem uyarısıyla).
8. TL maaş kıyaslama: kullanıcının girdiği veri ve anket bağlantıları. 2026 medyanları kaynağa göre 95.000–132.500 TL net arasında değişiyor ([yazilimcimaaslari](https://yazilimcimaaslari.org/), [salaryinsights](https://salaryinsights.com.tr/yazilimci-maasi), [getSalary](https://getsalary.dev/tr/report/2026)). Yeniden kullanım lisansını kontrol edin.
9. Teslim edilebilirlik paneli.
10. Başvuru anındaki ilan ve CV'nin arşivi; mülakat öncesi tek sayfalık özet.

### Teslim edilebilirlik ve hukuk
- Gmail: kişisel hesapta günde 500, Workspace'te 2.000 sınırı ([yardım](https://support.google.com/mail/answer/12921167); mesaj mı alıcı mı sayıldığı belirsiz). Kişisel Gmail'e günde yaklaşık 5.000+ gönderende SPF, DKIM, DMARC ve tek tık abonelikten çıkma dahil toplu gönderici kuralları var ([FAQ](https://support.google.com/mail/answer/14229414)). Kendi domain'inizde SPF/DKIM/DMARC'ı yine de kurun. Outlook kurallarını ayrıntılı incelemedim.
- Uygulamaya: günlük limit, rastgele aralık, bounce takibi, suppression listesi, her mailde çıkış seçeneği, hacmi kademeli artırma. "Warm-up" için resmi bir reçete yok.
- **İYS / 6563:** tacir ve esnafa ticari iletide önceden onay gerekmez, ama ret hakkı geçerlidir ([yönetmelik](https://www.lexpera.com.tr/mevzuat/yonetmelikler/ticari-iletisim-ve-ticari-elektronik-iletiler-hakkinda-yonetmelik)). Uygulamada adresin İYS'ye TACIR olarak kaydedilip ret kontrolü yapılması gerektiği belirtiliyor (ikincil kaynak).
- İş başvurusunun "ticari ileti" sayılmaması makul, hizmet veya freelance tanıtımı ise sayılabilir. **Bu benim yorumum, hukukçuya teyit ettirin.**
- Kişi adı içeren adresler KVKK kapsamında kişisel veridir: kaynağını kaydedin, silme talebini destekleyin, toplu adres kazımayın.

---

## Özellik başına minimum bağımlılık

| Özellik | Ekle |
|---|---|
| Temel altyapı | `Flask==3.1.3`, `SQLAlchemy>=2.1`, `alembic`, `pydantic>=2`, `Flask-WTF`, `gunicorn`, `APScheduler==3.11.4` |
| CV okuma | `pypdf`, `pdfplumber`, `python-docx` |
| ATS analizi (LLM'siz) | `rapidfuzz` + kendi sözlüğünüz + FTS5 |
| CV üretimi | `typst`, `docxtpl` |
| LLM | `anthropic` ve/veya `openai` (Ollama OpenAI-uyumlu uçtan) |
| Başvuru takibi, ICS | SortableJS, `icalendar` |
| İlan kaydetme | `trafilatura` |
| Bildirim | mevcut SMTP; opsiyonel `pywebpush` |
| Front-end | htmx 2.x, Alpine, Tailwind 4 CLI (veya Bootstrap 5.3), Chart.js, Lucide |
| Sonraki faz | `fastembed`, `sqlite-vec`, `huey` |
| Geliştirme | `uv`, `ruff`, `pytest`, `playwright`, `mypy` |

**Not:** İş ilanı kaynakları/API'leri bu araştırma adımının maddeleri arasında değildi, ayrıca ele alınmadı.

## Doğrulanmayanlar (özet)
- Lever, Taleo, iCIMS ve güncel Kariyer.net sıralama mantığı.
- Glassdoor, levels.fyi ve Crunchbase API durumu.
- Rakiplerin aşama etiketleri ve resmi fiyatları.
- Küçük yerel modellerin Türkçe kalitesi.
- Chrome PWA kurulum ölçütleri.
- KVKK bireysel kullanım istisnası ve iş başvurusu mailinin İYS statüsü.
- ESCO lisans metni.

## Başvurulan URL'ler
- Paketler: [PyPI](https://pypi.org/), [npm](https://registry.npmjs.org/), [GitHub API](https://api.github.com/), [Hugging Face](https://huggingface.co/)
- [PyMuPDF lisansı](https://pymupdf.readthedocs.io/en/latest/about.html)
- [WeasyPrint kurulum](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html)
- [RenderCV](https://github.com/rendercv/rendercv), [JSON Resume](https://github.com/jsonresume/jsonresume.org), [JSON Resume CLI](https://jsonresume.org/cli), [Resume-Matcher](https://github.com/srbhr/Resume-Matcher)
- [Greenhouse parse](https://support.greenhouse.io/hc/en-us/articles/200989175-Unsuccessful-resume-parse)
- [Workday HiredScore FAQ](https://doc.workday.com/hiredscore/en-us/workday-hiredscore/recruiter-productivity-/faq--hiredscore-general.html), [ürün özeti](https://doc.workday.com/content/dam/fmdita-outputs/pdfs/hiredscore/en-us/Workday-HiredScore.pdf)
- [Kariyer.net 2012 dokümanı](https://www.kariyer.net/website/firma/teknikdestek/dokumanlar/kariyernette-neler-degisti.pdf)
- [ESCO](https://esco.ec.europa.eu/en/use-esco/download), [O*NET lisansı](https://www.onetcenter.org/license_db.html), [Lightcast FAQ](https://lightcast.io/open-skills/faqs), [Lightcast erişim](https://docs.lightcast.io/lightcast-api/docs/api-access)
- [tr_core_news_md](https://huggingface.co/turkish-nlp-suite/tr_core_news_md), [TurkBench](https://arxiv.org/html/2601.07020v1)
- [Claude fiyat](https://platform.claude.com/docs/en/about-claude/pricing), [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), [veri saklama](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)
- [OpenAI fiyat](https://developers.openai.com/api/docs/pricing), [Gemini fiyat](https://aistudio.google.com/docs/pricing), [Gemini şartlar](https://aistudio.google.com/docs/terms)
- [OWASP LLM01](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)
- [APScheduler geçmişi](https://apscheduler.readthedocs.io/en/master/versionhistory.html), [Flask changes](https://flask.palletsprojects.com/en/stable/changes/), [htmx 4](https://four.htmx.org/announcements/2026-08-28-htmx-4.0.0-is-released)
- [WebKit Web Push](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/)
- [OpenCorporates](https://opencorporates.com/pricing/), [Ticaret Bakanlığı SSS](https://ticaret.gov.tr/ic-ticaret/sikca-sorulan-sorular/ticaret-sicili)
- [İYS yönetmeliği](https://www.lexpera.com.tr/mevzuat/yonetmelikler/ticari-iletisim-ve-ticari-elektronik-iletiler-hakkinda-yonetmelik), [KVKK YZ rehberi](https://www.kvkk.gov.tr/Icerik/8547/uretken-yapay-zeka-ve-kisisel-verilerin-korunmasi-rehberi-15-soruda), [KVKK aktarım (ikincil)](https://www.isikoglupartners.com/makaleler/kvkk-kapsaminda-yurt-disina-kisisel-veri-aktarimi-yeni-kvkk-m-9-standart-sozlesme-ve-bildirim/)
- [Gmail gönderici FAQ](https://support.google.com/mail/answer/14229414), [Gmail limitleri](https://support.google.com/mail/answer/12921167)
- Fiyat karşılaştırmaları: [Simplify](https://simplify.jobs/blog/best-job-application-trackers-2026), [ClickRoles](https://www.clickroles.com/blog/huntr-alternatives), [Dupple](https://dupple.com/learn/best-ai-resume-builders), [Sprad](https://sprad.io/blog/jobscan-alternatives), [Applystead](https://applystead.com/compare)