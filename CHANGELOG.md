# Sürüm notları

Sürüm numarası `BÜYÜK.KÜÇÜK.YAMA` biçimindedir ve sitenin alt çubuğunda görünür.

- **BÜYÜK** (2.x.x → 3.0.0): geriye dönük uyumu bozan ya da güncellerken elle adım isteyen değişiklik.
- **KÜÇÜK** (2.4.x → 2.5.0): yeni özellik; mevcut kullanım bozulmaz.
- **YAMA** (2.4.0 → 2.4.1): hata düzeltmesi; yeni özellik yok.

Sürümün tek kaynağı `app/version.py` dosyasıdır. 1.x sürümleri eski `mail-scheduler` aracıdır (`v1` dalı).

## 2.4.0 (2027-01-02)

- Şirket panosu olarak SAP SuccessFactors, Workday ve Oracle Recruiting eklendi.
- E-posta uyarılarından maaş, çalışma biçimi, çalışma türü ve "kolay başvuru" bilgisi alınıyor; Glassdoor,
  Yenibiris, Eleman.net, Youthall, Toptalent, Secretcv ve İşin Olsun uyarıları tanınıyor.
- Sayfa takibi, ilan verisini sayfaya gömen siteleri (JSON-LD, Next.js, Nuxt) okuyabiliyor ve bilinen
  başvuru sistemleri için pano öneriyor.
- Pano okumada ayrıntısı kayıtlı ilanlar yeniden çekilmiyor; kesilen listelerde ilanlar yanlış kapanmıyor.
- Sürüm numarası eklendi ve sitede gösteriliyor.

## 2.3.0 (2027-01-01)

- İki adımlı doğrulama zorunlu oldu; beş hatalı girişten sonra hesap kilitleniyor, kilidi yönetici açıyor.
- Sunucuda oturum açmış Claude, yapay zekâ sağlayıcısı olarak kullanılabiliyor; kimlerin kullanacağını
  yönetici belirliyor.

## 2.2.0 (2026-12-31)

- Sayfa takibi: kurumların kariyer sayfaları belirlenen aralıklarla denetleniyor, yeni ilan bildiriliyor.

## 2.1.0 (2026-12-30)

- CV sayfasına Düzenle ve Önizle sekmeleri ile CV silme eklendi.

## 2.0.1 (2026-12-27)

- Şifresiz (http) bağlantıda oturum çerezi hatası açık bir iletiyle bildiriliyor.

## 2.0.0 (2026-12-27)

- Baştan yazım: çok kullanıcılı, meslekten bağımsız kariyer platformu.
