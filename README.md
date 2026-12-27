# Mail Scheduler (v1)

> **Bu dal (`v1`) uygulamanın önceki sürümüdür ve artık geliştirilmiyor.** Hata düzeltmesi ve güvenlik
> güncellemesi almaz. Güncel uygulama, çok kullanıcılı kariyer platformu olan `v2` dalındadır ve deponun
> varsayılan dalıdır: <https://github.com/Slankss/Career-Platform/tree/v2>
>
> Bu README yalnızca `v1` dalını anlatır: <https://github.com/Slankss/Career-Platform/tree/v1>

## Ne işe yarar

Mail Scheduler, bir şirket listesine zamanlanmış soğuk e-posta (cold mail) gönderen tek kullanıcılı bir
Flask uygulamasıdır. Şirket adreslerini Excel'den ya da elle alır, ayarlanan aralık ve paket büyüklüğüyle
tek bir posta hesabından gönderir, günlük limite uyar ve Gmail üzerinden gelen yanıtları şirket bazında
işaretler.

Tek bir panel kullanıcısı ve tek bir gönderen posta hesabı vardır. Kullanıcı kaydı, rol ya da birden çok
hesap desteği yoktur.

Arayüz metinleri Türkçe karakter kullanılmadan yazılmıştır ("Sirketler", "Baslat" gibi). Bu belgede arayüz
etiketleri ekranda göründüğü biçimde verilir.

## İçindekiler

- [Özellikler](#özellikler)
- [Nasıl çalışır](#nasıl-çalışır)
- [Kurulum](#kurulum)
- [Yapılandırma](#yapılandırma)
- [Kullanım](#kullanım)
- [Veri ve yedekler](#veri-ve-yedekler)
- [Bilinen sınırlamalar ve güvenlik notları](#bilinen-sınırlamalar-ve-güvenlik-notları)
- [v2'ye geçiş](#v2ye-geçiş)
- [Doğrulanmamış noktalar](#doğrulanmamış-noktalar)

## Özellikler

### Şirketler ve adresler

- Her kayıt bir e-posta adresidir; adresler şirket adına göre gruplanır ve **Sirketler** sayfasında şirket
  başına bir satır olarak gösterilir. Adı boş olan kayıtlar "(Isimsiz)" adlı tek bir grupta toplanır.
- Durum filtreleri: tümü, beklemede, gönderildi, başarısız, geri dönüş yapanlar, pasifler. Şirket adı ya da
  adrese göre arama vardır (en az 3 karakter).
- Seçili şirketler için toplu işlemler: bekleyen ve başarısız adreslere hemen gönder, etiket ata ya da
  kaldır, öncelikli yap ya da önceliği kaldır, aktif ya da pasif et, sil.
- Pasif edilen şirketin adreslerine e-posta gönderilmez.
- Tüm liste için işlemler: geri dönüş kontrolü, adres doğrulama, aynı adresi taşıyan yinelenen kayıtları
  temizleme (gönderilmiş olan kayıt korunur), listenin tamamını silme.
- **Sirket Ekle** penceresinden elle ekleme: her satır bir şirket, biçim
  `firma_adi;firma_web_sitesi;mail_domaini`. Kısa biçimler de geçerlidir: `firma_adi;mail_domaini` ya da
  yalnızca `mail_domaini`. Ad verilmezse alan adından türetilir. Alan adı zaten kayıtlı olan satırlar
  atlanır.
- Mail varyantları (**Ayarlar** sayfası): `info`, `ik` gibi ön ekler tanımlanır. Elle eklenen her şirket
  için her ön ekle bir adres üretilir. Varyant tanımlı değilse yalnızca `info@alan-adi` eklenir.

### Excel'den içe aktarma

- Yükleme formu **Ayarlar** sayfasındadır. Dosyanın ilk sayfası okunur, ilk satır başlık kabul edilir.
- Adres sütunu veriye bakılarak seçilir: hücrelerinde en çok `@` geçen sütun kullanılır. Hiçbir sütunda
  adres yoksa başlığında "mail", "e-posta", "email" geçen sütuna bakılır.
- Şirket adı sütunu başlığa göre seçilir. Aranan ipuçları sırasıyla: firma, sirket, company, unvan, name,
  isim, ad.
- Bir hücrede virgülle ayrılmış birden çok adres olabilir. Aynı adres (büyük/küçük harf ayrımı olmadan)
  ikinci kez eklenmez.
- Sonuç iletisi hangi sütunların kullanıldığını, kaç kaydın eklendiğini ve kaçının atlandığını yazar.

### Şablonlar ve ekler

- **Mail** sayfasında birden çok şablon tutulur. Her şablonun adı, konusu, düz metin gövdesi ve kendi ek
  dosyaları vardır.
- "Genel" şablon ilk açılışta oluşturulur ve silinemez; etiketi olmayan şirketlere bu şablon gider.
- Gövde olduğu gibi gönderilir. Şirket adı gibi kişiselleştirme alanları (yer tutucu) yoktur; aynı şablonu
  alan herkes aynı metni alır.
- Ekler şablona bağlıdır: bir şablonun ekleri başka bir şablonun e-postasına eklenmez. Aynı adlı dosyayı
  aynı şablona yeniden yüklemek eskisinin yerine geçer.

### Etiketler ve etikete göre şablon

- Her etiket zorunlu olarak bir şablona bağlıdır. Bir şirketin en çok bir etiketi olur.
- Gönderim anında şablon etikete göre seçilir: etiketli şirket etiketinin şablonunu, etiketsiz şirket genel
  şablonu alır.
- Etiket silinirse o etiketi taşıyan şirketler genel şablona döner. Bir etikete bağlı şablon, etiket başka
  bir şablona taşınmadan silinemez.

### Gönderim sırası ve öncelik

Gönderilecek kayıtlar şu sırayla seçilir:

1. Öncelikli, henüz hiç e-posta almamış şirketler
2. Önceliksiz, henüz hiç e-posta almamış şirketler
3. Öncelikli, daha önce en az bir adresine e-posta gitmiş şirketler
4. Önceliksiz, daha önce en az bir adresine e-posta gitmiş şirketler

Her grubun içinde önce başarısız kayıtlar yeniden denenir, sonra kayıt sırasına göre bekleyenler gelir.

### Günlük limit ve durma nedenleri

- Günlük limit 0 ise sınır yoktur. Limit tanımlıysa bir pakette en çok kalan hak kadar e-posta gönderilir.
- Limit dolduğunda otomatik gönderim kendiliğinden durur ve ana sayfada durma nedeni gösterilir. Kodda
  kendiliğinden durmanın tek nedeni günlük limittir.
- Limit doluyken **Baslat** ve **Simdi Gonder** reddedilir; zamanlanmış bir başlangıç da başlamaz ve
  kaydına nedeni yazılır.
- "Bugün" sayımı, durumu gönderildi olan ve gönderim tarihi bugüne düşen kayıtlardan yapılır.

### Zamanlayıcı

- **Baslat**: ayarlardaki aralıkla (dakika) yinelenen gönderim işini kurar. Her turda paket büyüklüğü kadar
  kayıt işlenir.
- **Durdur**: yinelenen işi kaldırır.
- **Simdi Gonder (1 paket)**: aralığı beklemeden bir paket gönderir.
- **Zamanlanmis Baslangic**: gönderimin ileri bir tarih ve saatte kendiliğinden başlamasını planlar.
  Zamanlamalar listelenir ve bekleyenler iptal edilebilir. Kayıt durumları: bekliyor, tamamlandı, iptal
  edildi, kaçırıldı, başarısız.
- Ana sayfa gönderilen, bekleyen ve başarısız sayıları, e-posta ve şirket bazında iki pasta grafiği, geri
  dönüş oranını, ilerleme çubuğunu ve tahmini bitiş zamanını gösterir. İlerleme 3 saniyede bir yenilenir.

### Gmail ile işaretleme ve yanıt takibi

Bu özellikler Gmail'e IMAP ile (`imap.gmail.com`) bağlanır ve **Ayarlar** sayfasındaki adres ile uygulama
şifresini kullanır. Posta kutusu salt okunur açılır, yalnızca başlıklar okunur ve iletiler okundu olarak
işaretlenmez.

- **Gmail'den Isaretle** sayfası, iki kipte çalışır:
  - Sorgu: Gmail arama söz dizimiyle (`in:sent after:2026/01/01` gibi) arama yapar.
  - Tarama: kayıtlı adresleri Gmail'de arar; isteğe bağlı ek filtre verilebilir. Varsayılan olarak yalnızca
    henüz "gönderildi" olmayan kayıtların adresleri aranır.
- Bulunan adresler önce tam adresle, tutmazsa alan adıyla kayıtlı şirketlerle eşleştirilir. Seçilen
  satırlardaki şirketlerin tüm adresleri, yazışmanın tarihiyle "gönderildi" olarak işaretlenir. Bu sayfa
  yeni şirket ya da adres eklemez.
- **Geri donus kontrol et** (Sirketler sayfası): e-posta gönderilmiş şirketlerin alan adlarından gelen
  iletileri arar. Şirketin en erken gönderim tarihinden sonra gelen ileti geri dönüş sayılır ve şirketin
  tüm kayıtları işaretlenir. `gmail.com` gibi genel sağlayıcılarda alan adı yerine tam adres aranır.

### Adres doğrulama

- Zeruh API'siyle (`ZERUH_API_KEY` gerekir) listedeki tüm adresler tek seferde doğrulanır; istekler saniyede
  en çok 25 olacak biçimde koşut gönderilir.
- Yalnızca "undeliverable" dönen adresler geçersiz sayılır ve listelenir; kullanıcı isterse bunları siler.
  "risky" ve "unknown" sonuçlara dokunulmaz.

### Ayarlar

- SMTP sunucusu, portu, e-posta adresi ve şifresi; gönderim aralığı, paket büyüklüğü ve günlük limit.
- **Baglantiyi Test Et**: kaydetmeden, formdaki bilgilerle SMTP girişini dener. Hesap Gmail ise IMAP girişi
  de denenir. E-posta göndermez.
- Ayarları JSON olarak dışa ve içe aktarma. Şablonlar, etiketler ve ekler bu dosyada yer almaz.
  Dosyadaki `subject` ve `body` alanları şablonlardan önceki düzenden kalmadır; gönderimde kullanılmaz.
- Veritabanının tamamını SQLite dosyası olarak dışa ve içe aktarma.

### Giriş

- Giriş sayfası ve statik dosyalar dışındaki her uç oturum ister. Kullanıcı adı ve şifre ortam
  değişkenlerinden okunur; ikisinden biri eksikse uygulama açılmaz.
- Aynı IP adresinden 15 dakika içinde 5 hatalı denemeden sonra giriş 15 dakika kilitlenir.
- Oturum 2 saat işlem yapılmazsa ya da girişten 12 saat sonra düşer.
- Durum değiştiren tüm isteklerde CSRF belirteci denetlenir.
- Yanıtlara `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` ve `Referrer-Policy: same-origin`
  başlıkları eklenir.

## Nasıl çalışır

### Dosyalar

| Dosya | Görevi |
|---|---|
| `app.py` | Flask uygulaması: tüm sayfalar ve uçlar, Excel okuma, giriş filtresi |
| `auth.py` | Giriş, oturum, hatalı deneme sayacı, CSRF; `python auth.py hash` komutu |
| `crypto.py` | Posta şifresinin veritabanında şifrelenmesi (Fernet) |
| `database.py` | SQLite şeması ve tüm okuma/yazma işlemleri |
| `scheduler.py` | APScheduler işleri: yinelenen gönderim, zamanlanmış başlangıç, günlük limit |
| `mailer.py` | SMTP bağlantısı ve tek e-posta gönderimi |
| `gmail_client.py` | Gmail IMAP araması, adres ve yanıt eşleştirme |
| `verifier.py` | Zeruh API ile adres doğrulama |
| `templates/` | Ortak iskelet (`base`) ve sayfalar: `index`, `settings`, `mail`, `gmail`, `contacts`, `login` |

### Sayfalar

| Menü | Yol | İçerik |
|---|---|---|
| Anasayfa | `/` | Durum, grafikler, başlat/durdur, zamanlanmış başlangıç |
| Ayarlar | `/settings` | SMTP ve gönderim ayarları, Excel içe aktarma, mail varyantları, dışa/içe aktarma |
| Mail | `/mail` | Şablonlar, ekler, etiketler |
| Gmail'den Isaretle | `/gmail` | Gmail'de arama ve "gönderildi" işaretleme |
| Sirketler | `/contacts` | Şirket listesi ve toplu işlemler |
| (giriş) | `/login` | Kullanıcı adı ve şifre |

### Zamanlayıcı döngüsü

1. Uygulama açılırken web süreciyle aynı süreçte bir APScheduler `BackgroundScheduler` başlar. Ayrı bir
   işçi süreci ya da kuyruk yoktur.
2. **Baslat**, ayarlardaki aralıkla çalışan bir iş kurar. İlk tur, başlatmadan bir aralık sonra çalışır.
3. Her turda günlük limit denetlenir, öncelik sırasına göre paket büyüklüğü kadar kayıt seçilir ve her
   kayıt için ayrı bir SMTP bağlantısı açılıp e-posta gönderilir. Port 465 ise SSL, başka portlarda
   STARTTLS kullanılır.
4. Gönderim başarılıysa kayıt "gönderildi" olur ve zamanı yazılır; herhangi bir hata olursa kayıt
   "başarısız" olur ve sonraki turlarda yeniden denenir.
5. Paket günlük limiti doldurduysa iş kaldırılır ve durma nedeni kaydedilir.

İşler bellekte tutulur. Zamanlanmış başlangıçlar ayrıca veritabanına yazıldığı için açılışta yeniden
kurulur: saati geçmiş bir başlangıç en çok 1 saat gecikmişse açılışta hemen çalıştırılır, daha eskiyse
"kaçırıldı" olarak işaretlenir.

### Neyin nerede saklandığı

Her şey `DATA_DIR` klasöründe durur (Docker'da `/app/data`, yani sunucudaki `./data`):

- `mailer.db`: tek SQLite dosyası.
  - `settings`: tek satır. SMTP bilgileri, gönderim aralığı, paket büyüklüğü, günlük limit, çalışma durumu
    ve durma nedeni.
  - `contacts`: adres başına bir satır. Şirket adı, adres, durum (`pending`, `sent`, `failed`), gönderim
    zamanı, aktiflik, geri dönüş bilgisi, web sitesi, öncelik ve etiket.
  - `mail_templates`, `attachments`, `tags`, `mail_variants`, `schedules`.
- `uploads/`: yüklenen Excel dosyaları.
- `uploads/templates/<şablon no>/`: o şablonun ek dosyaları.

Şirket ayrı bir tablo değildir; şirket bilgileri (etiket, öncelik, aktiflik, geri dönüş) o şirketin tüm
adres satırlarına yazılır ve şirket, ad metniyle tanınır.

Giriş kullanıcı adı ve şifresi veritabanında değil, ortam değişkenlerindedir. Gönderilen e-postaların
metni ve gönderim hatalarının nedeni hiçbir yerde saklanmaz. Uygulama kendi günlüğünü (log) tutmaz;
konsola yalnızca Flask geliştirme sunucusunun istek satırları düşer.

## Kurulum

Gerekenler:

- Bir SMTP hesabı. Gmail kullanılacaksa hesapta iki adımlı doğrulama açık olmalı ve normal şifre yerine bir
  [uygulama şifresi](https://myaccount.google.com/apppasswords) kullanılmalıdır.
- İsteğe bağlı: adres doğrulama için bir Zeruh API anahtarı.

### Docker Compose ile

```bash
git clone -b v1 https://github.com/Slankss/Career-Platform.git
cd Career-Platform
cp .env-example .env
```

`.env` dosyasındaki `{APP_USERNAME}` gibi yer tutucuları kendi değerlerinizle değiştirin
(bkz. [Yapılandırma](#yapılandırma)). Sonra:

```bash
docker compose up -d --build
```

- Uygulama `http://localhost:8000` adresinde açılır (kapsayıcının 5000 portu sunucunun 8000 portuna
  bağlanır).
- Veritabanı ve yüklenen dosyalar sunucudaki `./data` klasöründe kalır.
- `docker-compose.yml` kapsayıcıya yalnızca şu değişkenleri geçirir: `DATA_DIR`, `ZERUH_API_KEY`,
  `APP_SECRET_KEY`, `APP_USERNAME`, `APP_PASSWORD_HASH`, `SESSION_COOKIE_SECURE`. `APP_PASSWORD` (düz metin
  şifre) ve `FLASK_DEBUG` geçirilmez; Docker kurulumunda şifre hash olarak verilmelidir.
- Saat dilimi tanımlanmaz; kapsayıcı UTC ile çalışır. Etkisi için
  [sınırlamalar](#bilinen-sınırlamalar-ve-güvenlik-notları) bölümüne bakın.
- `.dockerignore` dosyası `data/` klasörünü dışlamaz. Klasörde daha önceki bir çalıştırmadan kalan `data/`
  varken imaj yeniden oluşturulursa veritabanınız ve yüklediğiniz dosyalar imaj katmanına kopyalanır. Bu
  imajı başkasıyla paylaşmayın ve bir kayıt deposuna (registry) göndermeyin.

Şifre hash'i `$` karakterleri içerir. Docker Compose `.env` dosyasındaki `$` karakterlerini değişken olarak
yorumlayabildiği için değeri tek tırnak içinde yazmanız gerekebilir (`APP_PASSWORD_HASH='...'`). Bu davranış
bu README yazılırken denenmedi; giriş yapamıyorsanız ilk bakılacak yer burasıdır.

### Docker olmadan

Docker imajı Python 3.11 kullanır; başka sürümlerle denenmedi.

```bash
git clone -b v1 https://github.com/Slankss/Career-Platform.git
cd Career-Platform

python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env-example .env       # yer tutucuları doldurun
python app.py
```

- Uygulama `http://localhost:5000` adresinde açılır ve tüm ağ arayüzlerini dinler (`0.0.0.0`).
- `DATA_DIR` tanımlı değilse veritabanı (`mailer.db`) ve `uploads/` klasörü doğrudan proje klasörüne
  yazılır. Bu dalın `.gitignore` dosyası uygulama verisi olarak yalnızca `/data` klasörünü ve `.env`
  dosyasını dışlar; `mailer.db` ve `uploads/` için kural yoktur. Proje köküne yazılan veritabanı ve
  yüklenen dosyalar `git add .` ile depoya girebilir. Bunu önlemek için `.env` dosyasına `DATA_DIR=data`
  satırını ekleyin.
- Docker ile ve Docker olmadan çalıştırma, `DATA_DIR` aynı yeri göstermediği sürece ayrı veritabanları
  kullanır.

### Giriş şifresi ve gizli anahtar

Şifre hash'ini üretmek için (Flask ve python-dotenv kurulu bir ortam gerekir, yani yukarıdaki sanal ortam):

```bash
python auth.py hash
```

Komut şifreyi iki kez sorar ve `.env` dosyasına yapıştırılacak `APP_PASSWORD_HASH=...` satırını yazdırır.

`APP_SECRET_KEY` için rastgele bir değer üretin:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

## Yapılandırma

Ortam değişkenleri (`.env` dosyasından ya da ortamdan okunur):

| Değişken | Anlamı | Zorunlu mu |
|---|---|---|
| `APP_USERNAME` | Panele giriş kullanıcı adı | Evet |
| `APP_PASSWORD_HASH` | Giriş şifresinin hash'i (`python auth.py hash` çıktısı) | Evet (ya da `APP_PASSWORD`) |
| `APP_PASSWORD` | Giriş şifresi, düz metin. Yalnızca hash tanımlı değilse kullanılır; Docker Compose kapsayıcıya geçirmez | Hayır |
| `APP_SECRET_KEY` | Veritabanındaki posta şifresini şifreleyen ve oturum çerezini imzalayan anahtarların türetildiği değer | Evet |
| `SESSION_COOKIE_SECURE` | `1` ise oturum çerezi yalnızca HTTPS üzerinden gönderilir. Varsayılan `0`; düz HTTP ile (ör. `localhost`) `0` kalmalıdır | Hayır |
| `ZERUH_API_KEY` | Adres doğrulama için Zeruh API anahtarı | Hayır |
| `DATA_DIR` | Veritabanının ve yüklenen dosyaların klasörü. Varsayılan proje klasörü; Docker Compose `/app/data` verir. `.env-example` içinde yoktur | Hayır |
| `FLASK_DEBUG` | `1` ise Flask hata ayıklama kipinde çalışır. Varsayılan `0`. Docker Compose kapsayıcıya geçirmez | Hayır |

`APP_USERNAME`, şifre (hash ya da düz metin) ve `APP_SECRET_KEY` eksikse uygulama hata verip açılmaz.

Posta sunucusu bilgileri ortam değişkeni değildir; **Ayarlar** sayfasından girilir ve veritabanında
saklanır:

| Ayar | Anlamı | Varsayılan |
|---|---|---|
| SMTP Sunucu | Gönderen posta sunucusu (ör. `smtp.gmail.com`) | yok |
| SMTP Port | 465 ise SSL, diğer portlarda STARTTLS | formda 587 |
| E-posta Adresi | Gönderen adres; Gmail özelliklerinde IMAP girişi için de kullanılır | yok |
| Sifre / Uygulama Sifresi | Posta hesabının şifresi. Boş bırakılırsa kayıtlı şifre korunur | yok |
| Gonderim araligi (dakika) | İki paket arasındaki süre | 5 |
| Her seferinde kac kisiye gonderilsin | Paket büyüklüğü | 1 |
| Gunluk mail gonderme limiti | Günde en çok kaç e-posta; 0 sınırsız | 0 |

## Kullanım

1. `/login` sayfasından kullanıcı adı ve şifreyle girin.
2. **Ayarlar** sayfasında posta sunucusu bilgilerini, gönderim aralığını, paket büyüklüğünü ve günlük
   limiti girip kaydedin. **Baglantiyi Test Et** ile girişi sınayın.
3. **Mail** sayfasında "Genel" şablonun konusunu ve gövdesini yazın, gerekiyorsa ek yükleyin. Farklı
   şirket gruplarına farklı metin gidecekse yeni şablonlar ve bu şablonlara bağlı etiketler oluşturun.
4. Şirketleri ekleyin: **Ayarlar > Excel Import** ile bir `.xlsx` dosyası yükleyin ya da
   **Sirketler > Sirket Ekle** ile elle girin. Sonuç iletisindeki sütun adlarını denetleyin.
5. **Sirketler** sayfasında listeyi gözden geçirin: yazmak istemediğiniz şirketleri pasif edin, etiket
   atayın, öne almak istediklerinizi öncelikli yapın. İsterseniz adresleri doğrulayın.
6. Daha önce elle yazıştığınız şirketler varsa **Gmail'den Isaretle** ile bunları "gönderildi" olarak
   işaretleyin; işaretlenen şirketlerin kayıtlı adreslerine yeniden yazılmaz.
7. **Anasayfa**da **Baslat** ile gönderimi başlatın ya da **Zamanlanmis Baslangic** ile ileri bir tarihe
   planlayın. Günlük limit dolduğunda gönderim durur; ertesi gün yeniden başlatmanız gerekir.
8. Yanıtları görmek için **Sirketler > Geri donus kontrol et**'i çalıştırın. Bu denetim kendiliğinden
   çalışmaz.

Başarısız kayıtların neden başarısız olduğu arayüzde görünmez. Çok sayıda kayıt başarısız oluyorsa önce
**Baglantiyi Test Et** ile posta hesabını denetleyin.

## Veri ve yedekler

- Yedeklenecek her şey `DATA_DIR` klasöründedir: `mailer.db` ve `uploads/`. En güvenli yedek, uygulama
  durdurulmuşken bu klasörün tamamını kopyalamaktır.
- **Ayarlar > Veritabanini Disa Aktar** çalışan veritabanı dosyasını olduğu gibi indirir. Ek dosyalarının
  kendisi bu dosyada yoktur; yalnızca adları ve yolları vardır. Ekleri `uploads/` klasöründen ayrıca
  yedekleyin.
- Veritabanı dosyası, posta şifresinin şifreli halini içerir. Şifre yalnızca aynı `APP_SECRET_KEY` ile
  çözülür; anahtarı da ayrı ve güvenli bir yerde saklayın. Anahtar kaybolur ya da değişirse posta şifresini
  **Ayarlar** sayfasından yeniden girmeniz gerekir.
- **Veritabanini Ice/Disa Aktar > Ice Aktar** mevcut veritabanının tamamen yerini alır. Eski dosya aynı klasörde
  `mailer.db.bak-<tarih-saat>` adıyla bırakılır; bu yedekler kendiliğinden silinmez. Otomatik gönderim
  çalışıyorsa içe aktarmadan önce durdurulur.
- **Ayarlari Disa Aktar** SMTP ve gönderim ayarlarını içeren bir JSON dosyası verir (şifre şifreli
  haliyle). Şablonlar, etiketler, ekler ve şirket listesi bu dosyada yoktur.
- Veritabanı; şirket adlarını, e-posta adreslerini ve gönderim geçmişini içerir. Yedek dosyalarını ve
  `uploads/` klasöründeki Excel listelerini kişisel veri olarak koruyun. Yüklenen Excel dosyaları içe
  aktarmadan sonra silinmez; "Listeyi temizle" yalnızca veritabanı satırlarını siler.

## Bilinen sınırlamalar ve güvenlik notları

Bu bölüm, bu kod üzerinde yapılmış bir incelemenin (güvenlik, hata ve başarım) sonuçlarından derlenmiştir.
Her madde bu daldaki kodla karşılaştırılarak yazılmıştır. Bu dal geliştirilmediği için buradaki sorunlar
düzeltilmeyecektir; düzenli kullanım için `v2` dalına geçin.

### Kapsam

- **Tek hesap.** Tek bir panel kullanıcısı ve tek bir gönderen posta hesabı vardır. Veri modelinde kullanıcı
  ya da sahiplik kavramı yoktur.
- **Test yok.** Depoda otomatik test bulunmaz.
- **Günlük kaydı yok.** Uygulama kendi günlüğünü yazmaz; girişler, dışa aktarmalar, gönderimler ve hata
  nedenleri geriye dönük izlenemez.
- **Şema sürümlemesi yok.** Şema değişiklikleri açılışta eksik sütun eklenerek yapılır.

### Gönderim

- **Yeniden başlatmada gönderim durur.** Yinelenen gönderim işi yalnızca bellekte durur. Uygulama ya da
  kapsayıcı yeniden başlarsa gönderim bir neden gösterilmeden "durduruldu" görünür ve **Baslat** ile elle
  yeniden başlatılması gerekir. Yalnızca zamanlanmış başlangıçlar geri yüklenir.
- **Aynı adrese iki kez gönderim olabilir.** Yinelenen iş, **Simdi Gonder** ve "seçililere gönder" aynı
  bekleyen kayıtları okur ve aralarında kilit yoktur. Bir tur sürerken diğerlerinden biri tetiklenirse aynı
  adrese iki e-posta gidebilir ve günlük limit aşılabilir. Gönderim sürerken bu düğmeleri kullanmayın.
- **Durdur, sürmekte olan paketi kesmez.** O turda seçilmiş kayıtların kalanı gönderilir. "Seçililere
  gönder" başladıktan sonra iptal edilemez ve paket büyüklüğüyle sınırlanmaz (günlük limit yine geçerlidir).
- **Başarısız kayıtlar sayaçsız yeniden denenir.** Hata nedeni saklanmaz, deneme sayısı tutulmaz ve
  başarısız kayıtlar kendi öncelik grubunda en öne alınır. Kalıcı olarak hatalı adresler her turda yeniden
  denenir ve bekleyenlerin önünü tıkayabilir. Posta şifresi geçersizse her kayıt için yeniden giriş denenir
  ve kayıtlar "başarısız" olur; gönderim kendiliğinden durmaz.
- **Gönderilmiş bir e-posta "başarısız" görünebilir.** Sunucu iletiyi kabul ettikten sonra bağlantı
  kapanırken ya da kayıt güncellenirken hata olursa kayıt "başarısız" olur ve sonraki turda aynı adrese
  yeniden gönderilir.
- **Eksik ek dosyası uyarı vermez.** Ek dosyası diskte bulunamazsa e-posta eksiz gönderilir ve "gönderildi"
  sayılır. Ek yolları veritabanına yükleme anındaki `DATA_DIR` değeriyle birlikte yazılır (Docker'da
  `/app/data/uploads/...`); `DATA_DIR` değişirse, Docker ile Docker'sız kurulum arasında geçilirse ya da
  veritabanı başka bir kuruluma taşınırsa ekler bulunamaz. Taşımadan sonra ekleri **Mail** sayfasından
  yeniden yükleyin.
- **Gönderim geçmişi adres satırında durur.** Bir şirketi silmek ya da listeyi temizlemek geçmişi de siler:
  aynı liste yeniden içe aktarılırsa daha önce yazılmış adreslere yeniden yazılır. O gün gönderilmiş
  kayıtları silmek günlük sayacı da düşürür.
- **Geri dönüş yapan şirkete gönderim sürer.** Şirket "geri dönüş yaptı" işaretlense de henüz gönderilmemiş
  diğer adresleri sırada kalır.
- **Abonelikten çıkma yoktur.** E-postalara çıkış bağlantısı eklenmez ve "bir daha yazma" listesi tutulmaz.
  Toplu, talep edilmemiş e-posta gönderimi posta sağlayıcınızın kurallarına ve yürürlükteki mevzuata
  aykırı olabilir; sorumluluk kullanıcıdadır.

### Saat dilimi

- Tüm zamanlar saat dilimi bilgisi olmadan, sunucunun yerel saatiyle yazılır. Docker Compose kurulumunda
  saat dilimi tanımlı olmadığı için kapsayıcı UTC kullanır: zamanlanmış başlangıç seçtiğiniz saat UTC
  olarak yorumlanır (Türkiye'de 3 saat geç başlar), günlük limit yerel gece yarısında değil UTC gece
  yarısında sıfırlanır ve arayüzdeki saatler UTC görünür.
- Sunucu ya da kapsayıcı duraklarsa (ör. dizüstü bilgisayarın uykuya geçmesi) zamanlanmış başlangıç
  kaçabilir; kayıt, uygulama yeniden başlatılana kadar "bekliyor" görünür.

### Şirket ve adres verisi

- **Şirket kimliği ad metnidir.** Aynı adı taşıyan iki ayrı şirket birleşir. Adı boş kayıtların tümü
  "(Isimsiz)" altında tek şirket sayılır ve toplu işlemler (gönderildi işaretleme, pasif etme, silme)
  hepsini birden etkiler.
- **Excel'de şirket sütunu yanlış seçilebilir.** En gevşek başlık ipucu "ad"dır ve "Adres" başlıklı bir
  sütunla da eşleşir. Yalnızca ilk sayfa okunur. İçe aktarma iletisindeki sütun adlarını denetleyin.
- **Adres denetimi yalnızca `@` karakterine bakar.** Biçimi bozuk adresler listeye girer ve her turda
  başarısız olur. Bir hücredeki adresler yalnızca virgülle ayrılır.
- **Yükleme formu `.xls` dosyalarını da kabul eder**, ancak `requirements.txt` içinde bu biçim için gereken
  kitaplık yoktur. `.xlsx` kullanın.
- **Pasif şirkete sonradan eklenen adres aktif gelir.** Pasif edilmiş bir şirket için yeni bir adres içe
  aktarılırsa şirket listede pasif görünmeye devam eder, ama yeni adrese e-posta gider.
- **Elle eklemede tam adres girmek adresi korumaz.** Alan adı yerine `ad@alan-adi` yazılırsa yalnızca alan
  adı alınır ve varyant ön ekleriyle adres üretilir. `gmail.com` gibi genel sağlayıcılar için koruma
  yoktur; bu alana yalnızca şirketin kendi alan adını yazın.

### Gmail ve doğrulama

- **Yalnızca Gmail.** IMAP özellikleri `imap.gmail.com` adresine sabitlenmiştir. Kayıtlı hesap Gmail
  değilse "Gmail'den Isaretle" ve "Geri donus kontrol et" yine de bu hesabın adresi ve şifresiyle Gmail'e
  giriş dener. Gmail dışı bir hesapla bu iki özelliği kullanmayın.
- **Türkçe karakterli arama sorguları çalışmaz** ve hata iletisi sorunu sunucuya bağlar. Sorguları ASCII
  karakterlerle yazın.
- **Tarama sınırı sessizdir.** "En fazla mail" sınırına (Gmail'den Isaretle sayfasında varsayılan 200, geri
  dönüş kontrolünde 5000) ulaşılınca kalan adres grupları aranmaz; ekran yine de tüm adreslerin tarandığını yazar.
- **Geri dönüş tespiti alan adına dayanır.** Otomatik yanıtlar, "iletilemedi" bildirimleri ve aynı alan
  adından gelen ilgisiz iletiler geri dönüş sayılabilir. Bir alan adını paylaşan birden çok şirket varsa
  yanıt alfabetik olarak ilk şirkete yazılır.
- **Uzun işlemler tek istek içinde çalışır.** Gmail taraması, adres doğrulama ve "seçililere gönder"
  dakikalarca sürebilir; sayfa kapanırsa sonuç kaybolur.
- **Doğrulama sonuçları saklanmaz.** Her çalıştırmada listedeki tüm adresler yeniden Zeruh'a gönderilir.
  API anahtarı eksikse bu bildirilir; diğer API hataları yalnızca "belirsiz" sayısını artırır.
- **Doğrulama, adresleri üçüncü tarafa gönderir.** Listedeki tüm adresler Zeruh'un sunucusuna iletilir ve
  API anahtarı isteğin adres satırında (sorgu parametresi olarak) taşınır.

### Güvenlik

- **Posta şifresinin korunması.** Şifre veritabanında `APP_SECRET_KEY`'den türetilen bir anahtarla (Fernet)
  şifreli saklanır ve arayüzde gösterilmez. Sınırları:
  - Veritabanı dosyasını ve `APP_SECRET_KEY` değerini birlikte ele geçiren biri şifreyi çözer. Uygulamanın
    posta sunucusuna giriş yapabilmesi için şifre geri çözülebilir olmak zorundadır.
  - Çözülemeyen bir değer hata vermez, olduğu gibi şifre olarak kullanılır. Anahtar değişirse ya da başka
    bir kurulumun verisi içe aktarılırsa arayüz şifreyi kayıtlı gösterir ama giriş reddedilir; bu durumda
    şifreyi yeniden girin.
  - Şifreleme eklenmeden önce kaydedilmiş bir şifre, **Ayarlar** formundan yeniden kaydedilene kadar
    veritabanında düz metin kalır.
  - Ayar ve veritabanı dışa aktarımları şifrenin veritabanındaki halini içerir. Bu dosyaları şifre
    içeriyormuş gibi koruyun.
  - Gmail'de mümkünse yalnızca bu uygulama için üretilmiş bir uygulama şifresi kullanın ve kullanmayı
    bıraktığınızda Google hesabınızdan iptal edin.
- **Posta sunucusu sertifikası doğrulanmaz.** SMTP ve IMAP bağlantıları TLS kullanır, ancak kod bir
  sertifika doğrulama bağlamı vermez; Python'un standart kitaplığı bu durumda sunucu sertifikasını ve adını
  denetlemez. Uygulamayı güvenmediğiniz ağlarda çalıştırmayın.
- **Geliştirme sunucusu.** Uygulama Flask'ın geliştirme sunucusuyla, tüm ağ arayüzlerini dinleyerek ve
  kapsayıcıda root kullanıcısıyla çalışır. HTTPS sonlandırmaz. `FLASK_DEBUG=1` yalnızca kendi
  bilgisayarınızda kısa süreli hata ayıklama için kullanılmalıdır.
- **Ağa açmayın.** Docker Compose 8000 portunu düz HTTP olarak tüm arayüzlere açar. Uygulama yerel
  bilgisayar dışından erişilecekse TLS sonlandıran bir ters vekilin arkasına alınmalı, port yalnızca yerel
  arayüze bağlanmalı ve `SESSION_COOKIE_SECURE=1` yapılmalıdır; aksi halde giriş şifresi ve oturum çerezi
  ağda açık gider.
- **Giriş kilidi IP adresine göredir ve bellekte durur.** Ters vekil arkasında tüm istekler aynı adresten
  gelmiş görünür: hatalı denemeler herkesi birlikte kilitler. Yeniden başlatma sayacı sıfırlar. İki adımlı
  doğrulama yoktur.
- **Oturum sunucu tarafında iptal edilemez.** Oturum imzalı bir çerezdir; "Cikis" yalnızca tarayıcıdaki
  çerezi siler. Ana sayfa açık kaldıkça 3 saniyelik yenileme oturumu canlı tutar, bu durumda yalnızca 12
  saatlik üst sınır geçerlidir.
- **Kullanıcı adı ASCII olmalıdır.** `APP_USERNAME` ya da düz metin `APP_PASSWORD` ASCII dışı karakter
  içerirse giriş karşılaştırması hata verir. Hash ile verilen şifrede bu sorun yoktur.
- **İçe aktarılan dosyalara güvenilir.** Veritabanı içe aktarma yalnızca beklenen tabloların varlığını
  denetler; dosyadaki ayarlar, ek yolları ve bekleyen zamanlamalar olduğu gibi devralınır. İçe aktarılan
  veritabanında son bir saat içinde ya da ileride başlayacak bir zamanlama varsa gönderim kendiliğinden
  başlayabilir. Ayar içe aktarma değerlerin türünü ve aralığını denetlemez. **Yalnızca kendi dışa
  aktardığınız dosyaları içe aktarın.**
- **Yükleme sınırı yok.** Dosya boyutu ve türü denetlenmez.
- **Tarayıcı tarafı.** İçerik güvenlik politikası (CSP) başlığı yoktur; Bootstrap bir CDN'den bütünlük
  denetimi olmadan yüklenir, yani arayüz için internet erişimi gerekir. Bazı ekranlar sunucudan gelen
  metni HTML olarak sayfaya yazar.
- **Bağımlılıklar eski.** `requirements.txt` içindeki sürümler sabitlenmiştir ve güncellenmeyecektir;
  dolaylı bağımlılıklar (Werkzeug, Jinja2) sabitlenmemiştir ve kilit dosyası yoktur.
- **Kişisel veri.** Kaydın kaynağı, saklama süresi ya da silme talebi için bir düzen yoktur. Silinen bir
  kayıt yedek dosyalarında ve `uploads/` klasöründeki Excel dosyalarında kalır.

### Arayüz

- Şirketler sayfasında sayfalama yoktur; tüm şirketler ve adresler tek sayfada yüklenir.
- Ana sayfadaki tahmini bitiş zamanı günlük limiti hesaba katmaz ve gönderim durmuşken de gösterilir.
- İç sayfalarda mobil görünüm için gereken `viewport` etiketi yoktur; telefonlarda sayfalar masaüstü
  genişliğinde görünür.
- **Mail** sayfasında eki olan bir şablonun ad ya da konu alanında Enter'a basmak, "Kaydet" yerine ilk
  ekin "Sil" düğmesini tetikler (onay penceresi çıkar). Kaydetmek için "Kaydet" düğmesine tıklayın.

## v2'ye geçiş

`v2`, şirketleri, adresleri, etiketleri, şablonları ve gönderim geçmişini bir v2 hesabına aktaran bir komut
içerir. Komut v2 kurulumunda çalıştırılır:

```bash
# önce deneme: hiçbir şey yazmaz, neyin aktarılacağını raporlar
flask --app wsgi legacy-import run --db /yol/mailer.db --user siz@example.com --timezone UTC --dry-run

# sonra gerçek aktarım
flask --app wsgi legacy-import run --db /yol/mailer.db --user siz@example.com --timezone UTC
```

- `--db`: bu uygulamanın veritabanı dosyası, yani `DATA_DIR` altındaki `mailer.db` (Docker Compose
  kurulumunda `./data/mailer.db`). Dosyanın bir kopyası üzerinde çalışın.
- `--user`: verinin aktarılacağı, v2'de önceden oluşturulmuş hesabın e-posta adresi.
- `--timezone UTC`: v1, Docker altında saat dilimi (`TZ`) tanımlanmadan çalıştıysa verilir; bu durumda
  kayıtlardaki saatler UTC'dir. Verilmezse v2 hesabının saat dilimi kullanılır. v1'i Docker olmadan kendi
  bilgisayarınızda çalıştırdıysanız bu seçeneği o bilgisayarın saat dilimine göre belirleyin.
- `--uploads`: bu uygulamanın `uploads/` klasörü. Verilmezse şablon ekleri aktarılmaz.
- `--dry-run`: yazmadan deneme yapar.
- **Posta şifreleri aktarılmaz.** Aktarımdan sonra posta hesabının şifresini v2'de yeniden girmeniz gerekir.

Komutun v2 kurulumunda tam olarak nasıl çağrılacağı (sanal ortam, Docker), ek dosyalarının aktarımı ve
aktarılmayan veriler v2 README'sinin "Eski araçtan veri aktarma" bölümündedir:
<https://github.com/Slankss/Career-Platform/tree/v2>

## Doğrulanmamış noktalar

Bu README kod okunarak yazıldı; uygulama bu belge için çalıştırılmadı.

- Kurulum komutları (`docker compose up`, `pip install`, `python app.py`) ve `python auth.py hash` bu
  README yazılırken çalıştırılarak denenmedi.
- `.env` dosyasında `$` içeren hash değerinin Docker Compose tarafından nasıl okunduğu denenmedi.
- Python 3.11 dışındaki sürümlerle uyumluluk denenmedi.
- Sertifika doğrulamasının yapılmadığı, Python standart kitaplığının kaynağı okunarak belirlendi; bir ağ
  denemesi yapılmadı.
- APScheduler'ın davranışına dayanan maddeler (ilk turun bir aralık sonra çalışması, duraklama sonrası
  kaçan zamanlanmış başlangıç) kitaplığın belgelenmiş davranışına dayanır; çalıştırılarak doğrulanmadı.
- Arayüz davranışları (ör. Mail sayfasında Enter tuşunun ilk "Sil" düğmesini tetiklemesi) şablonlar
  okunarak çıkarıldı; tarayıcıda denenmedi.
- Zeruh API'sinin yanıt biçimi ve "undeliverable" dışındaki durumları yalnızca koddan okundu.
- v2'deki `legacy-import` komutu burada denenmedi; seçenekleri v2 dalındaki kod ve README ile
  karşılaştırıldı.
