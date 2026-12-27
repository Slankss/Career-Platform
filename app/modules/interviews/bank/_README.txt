Soru bankası veri dosyaları
===========================

Her dosya bir havuzdur. Dosya adı core.skills.DOMAINS anahtarıysa (cybersecurity, finance ...)
o alanın "alan bilgisi" havuzudur; general_* dosyaları her meslek için geçerlidir.
Adı "_" ile başlayan dosyalar okunmaz.

Biçim
-----

  # yorum satırı
  @ anahtar | Bölüm etiketi | tür | Beceri 1, Beceri 2
  [jm] Türkçe soru || English question || Yanıt için kısa ipucu

- Bölüm satırı "@" ile başlar. tür: technical (alan bilgisi), behavioral (davranışsal), company (şirket).
  Beceriler core.skills sözlüğündeki kanonik adlardır; ilanın aradığı becerilerle eşleşen bölümler öne alınır.
- Soru satırında kıdem etiketi isteğe bağlıdır: j (yeni başlayan), m (deneyimli), s (kıdemli / yönetici).
  Etiket yoksa soru her kıdem için geçerlidir.
- "||" ile ayrılan ikinci parça İngilizce karşılık, üçüncü parça ipucudur; ikisi de boş bırakılabilir.
- Davranışsal bölümlerin etiketleri aynı zamanda STAR hikâyelerinin kapsaması beklenen yetkinliklerdir.

Sorular gerçek bir görüşmeden alınmış gibi sunulmaz; arayüzde "tahmini" olarak işaretlenir.
