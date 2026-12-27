Beceri sözlüğü verisi. Her alan için bir dosya: <alan anahtarı>.txt (anahtarlar core/skills.py içindeki DOMAINS).

Satır biçimi:
    Kanonik ad | takma ad, takma ad, ...
    [Grup adı]          -> sonraki satırların alt grubu (arayüzde gruplama için)
    # yorum

Bir terimin başına konan işaretler (kanonik ada ya da tek tek takma adlara konabilir, birleştirilebilir):
    =   Harfi harfine eşleşir (büyük/küçük harf dahil). Kısa kısaltmalar için: =SOC, =HR, =Go
    ~   Belirsiz terim: yalnız metinde aynı aileden (teknik alanlar / iş alanları / kendi alanı)
        kesin bir beceri daha varsa kabul edilir. Örnek: =~Go, =~R, =~IR
        general.txt içinde bağlam aynı [grup]tan aranır (genel yetkinlikler her metinde geçer).
    +   Kısa olsa da Türkçe ek / İngilizce çoğul eki alabilir.

Kurallar:
- Kanonik adlar tüm dosyalarda tekildir. Aynı takma ad iki farklı kesin beceriye verilemez
  (tests/foundation/test_skills.py bunu denetler); ikisi de "~" ise bağlam ayırır.
- İşaretsiz terimler büyük/küçük harfe ve Türkçe İ/ı, ş/s, ğ/g, ö/o, ü/u, ç/c farklarına duyarsız eşleşir;
  tire ve alt çizgi boşluk sayılır. 7 harf ve üstü, çok sözcüklü ya da Türkçe harf içeren terimler ek alabilir
  ("muhasebede", "proje yönetiminde", "firewalls").
- Günlük dilde başka anlamı olan sözcükleri işaretsiz eklemeyin (excel, word, go, chef, spring ...).
- Tek sözcüklü ürün/araç adı aynı zamanda sıradan bir İngilizce sözcükse "=" yetmez; cümle başında
  büyük harfle de yazılır ("Rust prevention", "Flask handling", "React to incidents", "Slack in the
  schedule"). Bunlar "=~" ile işaretlenir: Rust, React, Flask, Helm, Blender, Slack, Zoom, Workday, Notion ...
- Takma adlarda virgül kullanılamaz (ayırıcıdır).

_stopwords.txt: anahtar sözcük çıkarımında (extract_keywords) atlanan Türkçe/İngilizce sözcükler.
