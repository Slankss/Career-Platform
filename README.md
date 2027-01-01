# Kariyer Workbench

> **Bu README `v2` dalını anlatır:** deponun varsayılan dalı ve geliştirilen güncel uygulama.
> Önceki tek kullanıcılı toplu e-posta aracı (Mail Scheduler) artık geliştirilmiyor; kodu ve kendi README'si
> [`v1` dalındadır](https://github.com/Slankss/Career-Platform/tree/v1).
> Bu dal: [`v2`](https://github.com/Slankss/Career-Platform/tree/v2).

Her meslekten iş arayanlar için çok kullanıcılı iş arama ve başvuru platformu. İlanları toplar, başvuruları
izler, CV ve ön yazı hazırlamaya, mülakata çalışmaya ve şirketlere e-posta göndermeye yardım eder. Kendi
sunucunuzda çalışır; veriler tek bir klasörde (SQLite veritabanı ve dosyalar) durur.

Arayüz Türkçedir. Platform belirli bir mesleği varsaymaz: alan, hedef unvan, kıdem, beceri ve konum tercihleri
her kullanıcının kariyer profilinde tutulur; ilan önerisi, eşleşme ve içerik üretimi bu profile göre çalışır.

Deponun adı Career-Platform, uygulamanın arayüzde görünen adı Kariyer Workbench'tir (`APP_NAME` ile
değiştirilebilir). Uygulama, `v1` dalındaki aracın sıfırdan yeniden yazımıdır; bu dalda eski araçtan kod
yoktur, yalnız verisini içe aktaran bir komut vardır (bkz. [Eski araçtan veri aktarma](#eski-araçtan-veri-aktarma)).

## İçindekiler

- [Özellikler](#özellikler)
- [Gizlilik modeli](#gizlilik-modeli)
- [Kurulum](#kurulum)
  - [Linux](#linux)
  - [macOS](#macos)
  - [Windows](#windows)
  - [İlk yönetici ve davetler](#i̇lk-yönetici-ve-davetler)
  - [İki adımlı doğrulama ve hesap kilidi](#i̇ki-adımlı-doğrulama-ve-hesap-kilidi)
- [Geliştirme için yerelde çalıştırma](#geliştirme-için-yerelde-çalıştırma)
- [Yapılandırma](#yapılandırma)
- [İlan kaynakları](#i̇lan-kaynakları)
- [Yapay zekâ (isteğe bağlı)](#yapay-zekâ-isteğe-bağlı)
  - [Sunucudaki Claude](#sunucudaki-claude)
- [E-posta güvenliği](#e-posta-güvenliği)
- [Yedekleme](#yedekleme)
- [Sürümler](#sürümler)
- [Yükseltme](#yükseltme)
- [Eski araçtan veri aktarma](#eski-araçtan-veri-aktarma)
- [Sorun giderme](#sorun-giderme)
- [Güvenlik notları](#güvenlik-notları)
- [Testler ve kod denetimi](#testler-ve-kod-denetimi)
- [Proje yapısı](#proje-yapısı)
- [Doğrulanmamış noktalar](#doğrulanmamış-noktalar)

## Özellikler

**İlanlar**

- Ortak ilan kataloğu: şirket panoları (Greenhouse, Lever, Ashby, Workable ve benzeri) ile anahtarsız ilan
  beslemeleri arka planda düzenli taranır.
- Canlı arama: anahtarlı arama kaynaklarında (Jooble, Adzuna, Careerjet, Reed) anlık sorgu.
- Elle ekleme: ilan metnini yapıştırma ya da ilan adresinden içe aktarma; e-posta iş uyarılarından ilan çıkarma.
- Kariyer profiline göre öneri ("Size uygun"), kaydetme, gizleme, not, kayıtlı arama ve yeni ilan bildirimi.
- Beceri boşluğu trendi: ilanlarda aranan becerilerle CV'nizdeki becerilerin karşılaştırması.

**Başvurular**

- Aşamalı başvuru panosu (Kaydedildi, Hazırlanıyor, Başvuruldu, Ön görüşme, Mülakat, Teklif, Kabul; ayrıca
  Reddedildi, Çekildim, Yanıt yok).
- Her başvuru için zaman çizelgesi, mülakat kayıtları, sonraki adım ve başvuru anı arşivi (ilan metni, CV
  sürümü, ön yazı).
- Hatırlatmalar ve takvim beslemesi (ICS), başvuru analizi.

**CV ve ATS**

- CV düzenleyici, değişmez sürümler, PDF ve DOCX çıktısı; var olan PDF ya da DOCX dosyasından içe aktarma.
- İlana göre CV uyarlama ve sürümler arası fark görünümü.
- ATS denetimi: biçim ve içerik kuralları ile ilanla karşılaştırma (eksik beceri ve anahtar sözcükler).

**Ön yazı**

- Taslak, değişkenli şablon ve isteğe bağlı yapay zekâ önerisi; ton, uzunluk ve dil (Türkçe ya da İngilizce)
  seçimi, sürüm geçmişi.

**Mülakat**

- Soru setleri (hazır soru bankasından ya da elle), aralıklı tekrar, STAR hikâyeleri.
- Hazırlık listesi, şirket araştırması notları, mülakat günü sayfası ve mülakat sonrası değerlendirme.

**Şirketler ve e-posta gönderimi**

- Şirket ve kişi kayıtları, etiketler, notlar; Excel (`.xlsx`) ya da CSV dosyasından içe aktarma, yinelenen
  kayıt bulma, isteğe bağlı adres doğrulama (Zeruh; kullanıcı kendi anahtarını girer).
- Kampanyalar: şablon, ek, gönderim aralığı, parti büyüklüğü ve posta hesabı başına günlük limit ile
  zamanlanmış gönderim.
- Yanıt takibi (IMAP), geri dönen iletilerin ayrılması ve "Gönderilmeyecekler" listesi.

**Topluluk**

- Seçtiğiniz kayıtları diğer kullanıcılara salt-okunur olarak yayınlama; yayınlanan kaydı kendi alanınıza
  kopyalama.

## Gizlilik modeli

- Her hesabın verisi yalnız sahibine görünür. Başka bir kullanıcının kaydına giden adres "bulunamadı" (404)
  döner.
- Bir kayıt yalnız sahibi **yayınlarsa** diğer kullanıcılara salt-okunur görünür. Yayın geri alınabilir.
  Kopyalayan kullanıcı kendi bağımsız kopyasını alır.
- Ortak ilan kataloğu (şirket panoları ve beslemelerden gelen ilanlar) tüm kullanıcılara açıktır. Elle
  eklediğiniz ve e-posta uyarılarından gelen ilanlar size özeldir.

Yayınlanabilen türler ve yayınlandığında paylaşılanlar:

| Tür | Paylaşılan | Paylaşılmayan |
|---|---|---|
| Şirket | Ad, alan adı, şehir, web sitesi, kariyer sayfası, tanım, araçlar ve teknolojiler, başvuru sistemi; etkin ve geçersiz çıkmamış kişi adresleri (adres ve rol) | Notlar, öncelik, etiketler, kişi adları, gönderim geçmişi, yanıtlar |
| Şirket notu | Başlık, not metni, kaynak bağlantısı, şirketin adı | Şirketin diğer kayıtları |
| E-posta şablonu | Dil, konu, ileti metni | Ekler, posta hesabı, kullanım bilgisi |
| İlan (size özel olan) | İlanın kendi içeriği: kurum, konum, çalışma biçimi, kıdem, beceriler, ilan metni, kaynak | Kendi notunuz, kayıt durumu, eşleşme özeti, bağlı şirket kaydı ve başvurular |
| Kayıtlı arama | Sorgu ve süzgeçler | Bildirim tercihi |
| Ön yazı | Metin, dil, ton, uzunluk | Bağlı ilan, şirket ve başvuru; sürüm geçmişi; bekleyen yapay zekâ önerisi |
| Soru seti | Açıklama, dil, sorular | Yanıt notları, hikâye bağlantıları, tekrar durumu, hazırlık listesi, şirket araştırması, bağlı başvuru |

**Hiçbir zaman yayınlanmaz:** CV, başvurular, gönderim ve yanıt geçmişi, posta hesapları, API anahtarları
ve diğer kimlik bilgileri, hatırlatmalar.

Şirket yayınlarken kişi adreslerinin de paylaşıldığını unutmayın; yayınlamadan önce Topluluk önizlemesi neyin
görüneceğini gösterir.

## Kurulum

Uygulama Docker Compose ile çalışır. İşletim sisteminizin adımlarını izleyin; adımlar birbirinin yerine
kullanılmaz (özellikle `chown` komutu yalnız Linux içindir).

| Sistem | Ne için | Gerekenler | `chown` adımı |
|---|---|---|---|
| [Linux](#linux) | Sunucu, internete açık kurulum | Docker Engine, Compose eklentisi, HTTPS ters vekil | **Gerekli** |
| [macOS](#macos) | Kendi bilgisayarınızda kullanım | Docker Desktop | **Çalıştırmayın** |
| [Windows](#windows) | Kendi bilgisayarınızda kullanım | Docker Desktop (WSL 2) | Gerekmez |

**`APP_SECRET_KEY` hakkında (her sistemde):** Compose kurulumu `APP_ENV=production` ile çalışır; anahtar en
az 32 karakter olmalıdır, yoksa uygulama açılmaz. Bu anahtar oturum çerezini imzalar ve veritabanındaki
sırları (posta parolası, API anahtarları) şifreler. **Sonradan değiştirirseniz kayıtlı sırlar çözülemez**;
güvenli bir yerde ayrıca saklayın. Başka zorunlu sır yoktur: posta hesapları ve API anahtarları arayüzden
girilir.

### Linux

Sunucu kurulumu HTTPS sonlandıran bir ters vekil (nginx, Caddy, Traefik) varsayar; `web` servisi yalnız
`127.0.0.1:8000` üzerinde dinler.

1. Depoyu indirin ve ortam dosyasını oluşturun:

   ```bash
   git clone -b v2 https://github.com/Slankss/Career-Platform.git
   cd Career-Platform
   cp .env-example .env
   ```

2. Anahtar üretip `.env` içindeki `APP_SECRET_KEY` satırına yazın:

   ```bash
   docker run --rm python:3.14-slim python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

3. Veri klasörünü kapsayıcı kullanıcısına (uid 10001) yazılabilir yapın:

   ```bash
   mkdir -p data && sudo chown -R 10001:10001 data
   ```

4. Başlatın:

   ```bash
   docker compose up -d --build
   ```

5. Ters vekilinizi `http://127.0.0.1:8000` adresine yönlendirin ve sitenize HTTPS adresinden girin. `.env`
   içinde `PROXY_FIX=1` kalmalı, `SESSION_COOKIE_SECURE` satırına dokunulmamalıdır.

6. [İlk yöneticiyi oluşturun](#i̇lk-yönetici-ve-davetler).

Ters vekil olmadan yalnız aynı makineden deneyecekseniz `.env` içinde `SESSION_COOKIE_SECURE=0` ve
`PROXY_FIX=0` yazıp `http://127.0.0.1:8000` adresini açın.

### macOS

1. [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/) kurup açın.

2. Terminal'de depoyu indirin ve ortam dosyasını oluşturun:

   ```bash
   git clone -b v2 https://github.com/Slankss/Career-Platform.git
   cd Career-Platform
   cp .env-example .env
   ```

3. Anahtar üretin:

   ```bash
   docker run --rm python:3.14-slim python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

4. `.env` dosyasını açıp (`open -e .env`) şu satırları düzenleyin:

   ```
   APP_SECRET_KEY=<ürettiğiniz anahtar>
   SESSION_COOKIE_SECURE=0
   PROXY_FIX=0
   ```

   `.env-example` içinde `SESSION_COOKIE_SECURE` satırı yorumdadır; başındaki `#` işaretini kaldırın. Bu iki
   ayar yalnız kendi bilgisayarınızdan `http://` ile girmek içindir, internete açık kurulumda kullanılmaz.

5. Başlatın:

   ```bash
   mkdir -p data
   docker compose up -d --build
   ```

   **`chown 10001:10001` komutunu çalıştırmayın.** Docker Desktop dosyalara sizin macOS kullanıcınızla erişir;
   klasör size ait olmalıdır. Çalıştırdıysanız düzeltmesi: [Sorun giderme](#sorun-giderme).

6. `http://127.0.0.1:8000` adresini açın ve [ilk yöneticiyi oluşturun](#i̇lk-yönetici-ve-davetler).

### Windows

1. [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) (WSL 2 seçeneğiyle) ve
   [Git](https://git-scm.com/downloads/win) kurun, Docker Desktop'ı açın.

2. PowerShell'de depoyu indirin ve ortam dosyasını oluşturun:

   ```powershell
   git clone -b v2 https://github.com/Slankss/Career-Platform.git
   cd Career-Platform
   Copy-Item .env-example .env
   ```

3. Anahtar üretin:

   ```powershell
   docker run --rm python:3.14-slim python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

4. `.env` dosyasını açıp (`notepad .env`) şu satırları düzenleyin:

   ```
   APP_SECRET_KEY=<ürettiğiniz anahtar>
   SESSION_COOKIE_SECURE=0
   PROXY_FIX=0
   ```

   `.env-example` içinde `SESSION_COOKIE_SECURE` satırı yorumdadır; başındaki `#` işaretini kaldırın. Bu iki
   ayar yalnız kendi bilgisayarınızdan `http://` ile girmek içindir, internete açık kurulumda kullanılmaz.

5. Başlatın (`chown` adımı yoktur):

   ```powershell
   New-Item -ItemType Directory -Force data
   docker compose up -d --build
   ```

6. `http://127.0.0.1:8000` adresini açın ve [ilk yöneticiyi oluşturun](#i̇lk-yönetici-ve-davetler).

Projeyi WSL içindeki bir Linux dağıtımının kendi klasörüne (ör. `~/Career-Platform`) indirdiyseniz oradaki
dosyalar Linux izinleriyle çalışır: komutları WSL terminalinde verin ve [Linux](#linux) bölümündeki `chown`
adımını da uygulayın; `.env` ayarları yukarıdaki gibi kalır.

### İlk yönetici ve davetler

Bu komutlar üç sistemde de aynıdır ve proje klasöründe çalıştırılır.

`docker compose up` önce tek seferlik `init` servisiyle veritabanı şemasını kurar
(`flask --app wsgi init-db`); bittiğinde `web` (gunicorn) ve `worker` (arka plan işleri ve periyodik görevler)
başlar. Durumu `docker compose ps`, hataları `docker compose logs web` gösterir.

İlk yöneticiyi oluşturun (parola etkileşimli sorulur, komut satırına yazılmaz):

```bash
docker compose run --rm web flask --app wsgi users create --admin siz@example.com
```

İkinci kullanıcıyı davet edin. Kayıt varsayılan olarak yalnız davetle yapılır (`REGISTRATION_MODE=invite`).
Yönetici olarak **Yönetim > Davetler** sayfasından ya da komut satırından tek kullanımlık davet üretin:

```bash
docker compose run --rm web flask --app wsgi invites create --email kisi@example.com --days 7
```

Komut `/auth/register/<belirteç>` biçiminde bir yol yazdırır; başına sitenizin adresini ekleyip davet
edeceğiniz kişiye iletin. `--email` verilirse davet yalnız o adresle kullanılabilir.

Diğer yönetim komutları:

```bash
docker compose run --rm web flask --app wsgi users list
docker compose run --rm web flask --app wsgi users set-password kisi@example.com
```

Uygulama parola sıfırlama e-postası göndermez; yönetici **Yönetim > Kullanıcılar** sayfasından sıfırlama
bağlantısı üretir ya da yukarıdaki `set-password` komutunu kullanır.

### İki adımlı doğrulama ve hesap kilidi

**İki adımlı doğrulama zorunludur.** Parolasını doğru giren ama doğrulaması kurulu olmayan kullanıcı
içeri alınmaz; karşısına kurulum ekranı çıkar ve kurulum bitmeden hiçbir sayfa açılmaz. Yükseltmeden sonra
var olan hesaplar da ilk girişlerinde kurulumu yapar.

1. Telefona bir doğrulama uygulaması kurulur (Google Authenticator, Microsoft Authenticator, Authy,
   1Password ve benzeri; zamana dayalı 6 haneli kod, TOTP).
2. Kurulum ekranındaki karekod okutulur (ya da anahtar elle girilir) ve uygulamanın gösterdiği kod yazılır.
3. Ekranda bir kez gösterilen 10 kurtarma kodu saklanır. Telefon kaybolursa her kod bir kez giriş sağlar.

Sonraki her girişte paroladan sonra uygulamadaki kod sorulur. Kurtarma kodlarını yenilemek ve doğrulama
uygulamasını değiştirmek **Ayarlar > Güvenlik** sayfasındadır (ikisi de parola ister).

**Hesap kilidi:** Bir hesaba art arda 5 hatalı giriş denemesi yapılırsa (hatalı parola ya da hatalı
doğrulama kodu; hangi adresten geldiği fark etmez) hesap kilitlenir. Kilit kendiliğinden açılmaz ve doğru
parola da kabul edilmez; kilidi yalnız yönetici **Yönetim > Kullanıcılar** sayfasındaki
**Hesap kilidini kaldır** ile açar. Başarılı giriş sayacı sıfırlar. Kilit açık oturumları kapatmaz.

Yönetici aynı sayfadan telefonunu ve kurtarma kodlarını kaybeden kullanıcının doğrulamasını sıfırlar
(**İki adımlı doğrulamayı sıfırla**); kullanıcı sonraki girişinde yeniden kurar.

Tek yönetici kilitlenirse ya da telefonunu kaybederse arayüzden açacak kimse kalmaz. Bu durumda sunucuda:

```bash
docker compose run --rm web flask --app wsgi users unlock siz@example.com
```

```bash
docker compose run --rm web flask --app wsgi users reset-mfa siz@example.com
```

Bilmeniz gerekenler:

- E-posta adresinizi bilen biri 5 hatalı denemeyle hesabınızı kilitleyebilir. Bu, seçilen kuralın doğal
  sonucudur; yönetici kilidi açana kadar giriş yapılamaz. Aynı adresten gelen denemeler ayrıca süreli olarak
  yavaşlatılır.
- Kilitli bir hesaba giriş denendiğinde "hesap kilitli" iletisi gösterilir; bu, o e-postayla bir hesap
  bulunduğunu da belli eder.

## Geliştirme için yerelde çalıştırma

Gerekenler: Python 3.12 ya da üstü ve [uv](https://docs.astral.sh/uv/).

```bash
git clone -b v2 https://github.com/Slankss/Career-Platform.git
cd Career-Platform
uv venv .venv
uv pip install -r requirements.txt
uv pip install -e . --no-deps
uv pip install pytest responses ruff
```

Uygulamayı elle başlatırken geçici bir veri klasörü ve sahte posta kullanın. Depo kökündeki `data/` klasörü
gerçek veri içerebilir; `FLASK_SKIP_DOTENV=1` depo kökündeki `.env` dosyasının okunmasını engeller.

```bash
export DATA_DIR=$(mktemp -d) MAIL_BACKEND=fake TASKS_IMMEDIATE=1 \
       APP_ENV=development APP_SECRET_KEY=dev-only-not-secret FLASK_SKIP_DOTENV=1

.venv/bin/flask --app wsgi init-db
.venv/bin/flask --app wsgi users create ben@example.com --admin
.venv/bin/flask --app wsgi run --port 5055 --no-reload
```

Yukarıdaki komutlar Linux ve macOS içindir. Windows'ta (PowerShell) kurulum satırları aynıdır, çalıştırma
şöyledir:

```powershell
$env:DATA_DIR = Join-Path $env:TEMP "kariyer-dev"; $env:MAIL_BACKEND = "fake"; $env:TASKS_IMMEDIATE = "1"
$env:APP_ENV = "development"; $env:APP_SECRET_KEY = "dev-only-not-secret"; $env:FLASK_SKIP_DOTENV = "1"

.venv\Scripts\flask --app wsgi init-db
.venv\Scripts\flask --app wsgi users create ben@example.com --admin
.venv\Scripts\flask --app wsgi run --port 5055 --no-reload
```

Ardından `http://127.0.0.1:5055` adresini açın. Aşağıdaki `.venv/bin/...` komutlarının Windows karşılığı
`.venv\Scripts\...` biçimindedir.

- `TASKS_IMMEDIATE=1` iken arka plan görevleri isteğin içinde çalışır ve zamanlayıcı yoktur. Periyodik işleri
  (ilan taraması, zamanı gelen gönderimler, yanıt denetimi, hatırlatma bildirimleri) elle tetiklemek için:

  ```bash
  .venv/bin/flask --app wsgi tick          # hepsini bir kez çalıştırır
  .venv/bin/flask --app wsgi tick --list   # kayıtlı periyodik işler
  ```

- Kuyruklu kipi denemek için `TASKS_IMMEDIATE=0` yapın ve ayrı bir terminalde işçiyi başlatın:
  `.venv/bin/huey_consumer wsgi.huey -w 2`.
- Geliştirme ve test ortamında gerçek e-posta gönderilmez (bkz. [E-posta güvenliği](#e-posta-güvenliği)).
- `requirements.txt`, `pyproject.toml` içindeki bağımlılık listesinden üretilir:
  `uv pip compile pyproject.toml -o requirements.txt`.

Ayrıntılı geliştirici bilgisi: [docs/DEVELOPING.md](docs/DEVELOPING.md). Bağlayıcı mimari sözleşme:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Tasarım dili: [docs/DESIGN.md](docs/DESIGN.md).

## Yapılandırma

Ortam değişkenleri yalnız `app/config.py` içinde okunur; tam liste ve açıklamalar `.env-example`
dosyasındadır. Geçersiz ya da eksik değer verilirse uygulama açılmaz ve nedenini söyler.

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `APP_SECRET_KEY` | yok (zorunlu) | Oturum çerezini imzalar, veritabanındaki sırları şifreleyen anahtar bundan türetilir. Üretimde en az 32 karakter. |
| `APP_ENV` | `development` | `development`, `production` ya da `testing`. Compose kurulumu `production` olarak ayarlar. |
| `APP_NAME` | `Kariyer Workbench` | Arayüzde ve sayfa başlıklarında görünen ad. |
| `DATA_DIR` | `./data` | Veritabanı, kullanıcı dosyaları, kuyruk ve günlükler. Göreli yol depo köküne göre çözülür. Docker'da `/app/data`. |
| `MAIL_BACKEND` | üretimde `smtp`, diğerlerinde `fake` | Gerçek gönderim yalnız `APP_ENV=production` ve `smtp` iken yapılır; başka ortamda `smtp` yazılsa da `fake` geçerli olur. |
| `TASKS_IMMEDIATE` | üretimde `0`, diğerlerinde `1` | `1`: görevler isteğin içinde çalışır. `0`: görevler `DATA_DIR/huey.db` kuyruğuna yazılır, ayrı `worker` süreci çalıştırır. |
| `REGISTRATION_MODE` | `invite` | `invite` (davet bağlantısıyla), `closed` (kayıt kapalı) ya da `open` (herkese açık). |
| `SESSION_COOKIE_SECURE` | üretimde `1`, diğerlerinde `0` | `1`: oturum çerezi yalnız HTTPS üzerinden gönderilir, HSTS başlığı eklenir. |
| `SESSION_DAYS` | `14` | Oturumun geçerlilik süresi (gün, 1-365). |
| `PROXY_FIX` | kodda `0`; `.env-example` ve Compose'da `1` | Uygulamanın önündeki ters vekil sayısı (0-5). Bkz. [Güvenlik notları](#güvenlik-notları). |
| `MAX_UPLOAD_MB` | `20` | Tek istekte yüklenebilecek en büyük gövde (MB, 1-200). |
| `HTTP_USER_AGENT` | `KariyerWorkbench/0.1` | Dış HTTP isteklerinde gönderilen kimlik; kişisel bilgi içermemelidir. |
| `DEFAULT_TIMEZONE` | `Europe/Istanbul` | Yeni kullanıcıların varsayılan saat dilimi. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` ya da `ERROR`. |
| `LOG_TO_FILE` | üretimde `0`, diğerlerinde `1` | `1`: günlük ayrıca `DATA_DIR/logs/app.log` dosyasına yazılır (dosya uygulama içinde döndürülmez). |
| `STATIC_MAX_AGE` | üretimde `3600`, diğerlerinde `0` | Durağan dosyaların tarayıcıda saklanma süresi (saniye). |
| `CLAUDE_CLI_ENABLED` | `0` | `1`: "Sunucudaki Claude" sağlayıcısı açılır. Bkz. [Sunucudaki Claude](#sunucudaki-claude). |
| `CLAUDE_CLI_PATH` | `claude` | Claude Code aracının yolu. |
| `CLAUDE_CLI_TIMEOUT` | `180` | Tek bir isteğin en uzun süresi (saniye, 30-900). |
| `CLAUDE_CLI_DAILY_CALLS` | `100` | Bir kullanıcının 24 saatte "Sunucudaki Claude"ya yapabileceği istek sayısı (1-100000). |
| `CLAUDE_CODE_OAUTH_TOKEN` | tanımsız | `claude setup-token` ile üretilen belirteç; kapsayıcıda giriş yapmanın alternatifi. Yalnız Claude Code'a aktarılır. |
| `INSTALL_CLAUDE_CLI` | `0` | Uygulama okumaz; `docker compose build` okur. `1`: imaja Claude Code kurulur. |
| `FLASK_SKIP_DOTENV` | tanımsız | `1`: depo kökündeki `.env` dosyası okunmaz (geliştirme ve test için). `.env` içine yazılmaz, kabukta verilir. |

`.env-example` içindeki `MAIL_BACKEND`, `TASKS_IMMEDIATE`, `SESSION_COOKIE_SECURE`, `LOG_TO_FILE`,
`STATIC_MAX_AGE` ve Claude satırları bilerek yorum olarak bırakılmıştır: ortamın varsayılanı geçerli olur. Compose
dosyası `APP_ENV`, `DATA_DIR` ve `TASKS_IMMEDIATE` değerlerini `.env` içindekilerden bağımsız olarak kendisi
belirler.

Posta hesapları (SMTP ve IMAP), yapay zekâ anahtarı, adres doğrulama anahtarı ve ilan kaynağı anahtarları
ortam değişkeni değildir; arayüzden girilir ve veritabanında şifreli saklanır.

## İlan kaynakları

Kaynakların durumu **İlanlar > Kaynaklar** sayfasında görünür. Bir kaynağı tüm kullanıcılar için açıp
kapatmak ve anahtar girmek yöneticinin işidir.

**Anahtar gerektirmeyenler (varsayılan açık)**

- Şirket panoları: Greenhouse, Lever (ABD ve AB), Ashby, Workable, SmartRecruiters, Teamtailor, Personio,
  Recruitee, SAP SuccessFactors, Workday ve Oracle Recruiting. Bunlar şirket başına bir pano ister; panolar **İlanlar > Şirket panoları** sayfasından eklenir
  (kariyer sayfası adresinden başvuru sistemi bulunabilir). Recruitee için anahtar zorunlu değildir, yönetici
  isterse girebilir; kaynağın koddaki açıklamasına göre 10 Şubat 2027'den sonra anahtar isteyecektir.
- **Türkiye'deki büyük kurumlar** çoğunlukla SAP SuccessFactors kullanır (holdingler, ilaç, perakende,
  sağlık grupları). Pano eklerken kurumun kariyer sitesinin adresini (örnek: `https://kariyer.kurum.com.tr`)
  yapıştırmanız yeterlidir; sistem sayfadan tanınır. Workday ve Oracle daha çok çok uluslu şirketlerin
  Türkiye ofislerinde görülür; adresi yapıştırınca pano adı kendiliğinden çıkarılır.
  - Bu üç sistem günde en çok iki kez okunur ve her okumada sınırlı sayıda ilanın tam metni alınır; kalabalık
    panolarda açıklamalar birkaç okumada tamamlanır.
  - Bazı Workday kullanan işverenler otomatik okumayı bot korumasıyla engeller. Uygulama bu korumayı aşmaya
    çalışmaz; panoda "bu işveren otomatik okumayı engelliyor" iletisi görünür. Böyle kurumları sayfa takibi
    ya da e-posta uyarısıyla izleyin.
  - SuccessFactors sitelerinde kurumun robots.txt dosyasına uyulur.
- Toplu beslemeler: Arbeitnow, Himalayas, Jobicy, Remote OK, Remotive, Working Nomads. Himalayas anahtarsız
  çalışır; isteğe bağlı anahtar girilirse istek sınırı yükselir.
- Hacker News "Who is hiring?": yalnız teknoloji şirketlerinin ilanlarını içerir ve bu yüzden "teknoloji"
  kaynağı olarak işaretlidir.

**Ücretsiz anahtar gerektirenler (canlı arama)**

Anahtarı kaynağın kendi sitesinden alırsınız; yönetici **Yönetim > İlan kaynakları** sayfasına girer. Anahtar
girilmeden bu kaynaklar çalışmaz.

| Kaynak | Kapsam | Anahtar nereden alınır | Girilen alanlar |
|---|---|---|---|
| Jooble | Çok ülkeli; Türkiye ilanları için tr.jooble.org anahtarı gerekir | https://jooble.org/api/about | API anahtarı, alan adı |
| Adzuna | Avrupa ve bazı başka ülkeler; Türkiye kapsam dışı | https://developer.adzuna.com | Uygulama kimliği, uygulama anahtarı, ülke |
| Careerjet | Çok ülkeli, Türkiye dahil; sonuçlar saklanmaz | https://www.careerjet.com.tr/partners/api | API anahtarı, yerel ayar |
| Reed | Yalnız Birleşik Krallık | https://www.reed.co.uk/developers/jobseeker | API anahtarı |

Bu kaynakların ücretsiz kullanım koşulları ve sınırları sağlayıcıya aittir ve değişebilir; anahtar almadan
önce sağlayıcının sayfasını okuyun.

**Varsayılan kapalı olan**

- We Work Remotely (RSS): kullanım koşulları belirsiz olduğu için kapalı gelir. Yönetici, sitenin koşullarını
  okuduktan sonra **İlanlar > Kaynaklar** sayfasından açabilir.

**Sayfa takibi (kurumların kendi kariyer sayfaları)**

Bilinen bir başvuru sistemi kullanmayan kurumlar (örneğin bankalar) için **İlanlar > Sayfa takibi** sayfasından
kurumun açık pozisyonlar sayfasının adresini ve denetim aralığını (30 dakika ile günde bir arası) verin.

- İlk denetimde sayfadaki bağlantılar "bilinen" olarak kaydedilir; bildirim üretilmez. Sonraki denetimlerde
  sayfada ilk kez görülen her bağlantı yeni ilan sayılır, uygulama içinde bildirilir ve e-postayla gönderilir.
- E-posta, **Gönderim > Posta hesapları** altında kayıtlı ilk posta hesabınızdan yine o hesabın adresine
  gider. Posta hesabınız yoksa bildirim yalnız uygulama içinde görünür.
- İsteğe bağlı sözcük süzgeci (örnek: `güvenlik, yazılım`) yalnız başlığında bu sözcüklerden biri geçen
  ilanların bildirilmesini sağlar.
- İlanları sayfanın içinde bağlantı olarak veren sayfalar ve ilan verisini sayfaya gömen sayfalar (JSON-LD,
  Next.js / Nuxt durum verisi) okunabilir; gömülü veri tarayıcı çalıştırılmadan okunur. İlanları yalnız sonradan
  ayrı bir istekle yükleyen sayfalar okunamaz; ekleme sırasında bu söylenir. Sayfa bilinen bir başvuru sistemi
  kullanıyorsa uygulama bunu söyler ve **Şirket panoları**na eklemenizi önerir. robots.txt'e uyulur; LinkedIn, Indeed ve
  kariyer.net gibi siteler takip edilemez.
- Denetimleri `worker` süreci yapar; çalışmıyorsa takipler denetlenmez.

**LinkedIn, Indeed ve kariyer.net**

Bu siteler taranmaz (scraping yapılmaz) ve uygulama bu sitelere otomatik istek göndermez. İki yol vardır:

- **E-posta uyarıları:** Bu sitelerde iş uyarısı e-postası kurun. **İlanlar > E-posta uyarıları** sayfasından
  özelliği açıp bir posta hesabı seçtiğinizde uygulama posta kutunuzdaki uyarı iletilerini okur ve içlerindeki
  ilanları size özel ilan olarak kaydeder. İletiden alınanlar: unvan, şirket, konum, bağlantı ve iletide
  yazıyorsa maaş, çalışma biçimi (uzaktan / hibrit), çalışma türü ve "kolay başvuru" işareti. Tanınan siteler:
  LinkedIn, Indeed, kariyer.net, Glassdoor, Yenibiris, Eleman.net, Youthall, Toptalent, Secretcv, İşin Olsun.
  Posta kutusu yalnız okunur; ileti silinmez ya da işaretlenmez, iletideki bağlantılar sunucudan açılmaz.
  Özellik siz açana kadar kapalıdır ve bu ilanlar ortak kataloğa yazılmaz.
  - **İlanın tam metni e-postada yoktur** (görev tanımı, aranan nitelikler); uygulama bağlantıyı açmadığı için
    bunlar alınamaz. Tam metni isterseniz ilanı tarayıcınızda açıp metnini ilana yapıştırın.
- **Yapıştırma:** İlan metnini kopyalayıp **İlanlar > Eklediklerim** altındaki ilan ekleme sayfasına
  yapıştırın.

## Yapay zekâ (isteğe bağlı)

- Platform yapay zekâ olmadan eksiksiz çalışır. Her özelliğin kural tabanlı bir yolu vardır.
- Kendi anahtarınızı getirirsiniz: her kullanıcı **Ayarlar > Yapay zekâ** sayfasından kendi sağlayıcısını
  ve anahtarını girer. Desteklenen sağlayıcılar: Anthropic (Claude) ve OpenAI uyumlu uçlar (OpenAI,
  OpenRouter, Groq ve benzeri; uç adresi sizin girdiğiniz adrestir). Ücret sağlayıcı tarafından doğrudan
  size yansıtılır; isterseniz aylık bütçe sınırı koyabilirsiniz.
- Anahtar veritabanında şifreli saklanır ve yalnız sizin isteklerinizde kullanılır.
- Kullanıldığı yerler: CV içe aktarma, ATS analizi, ön yazı önerisi, e-posta şablonu için şirkete özel
  açılış cümlesi, mülakat soruları ve şirket özeti.
- **Çıktı hiçbir zaman kendiliğinden gönderilmez ya da kaydedilmez.** Ön yazı önerisi siz onaylayana kadar
  öneri olarak bekler; yapay zekâ çıktısıyla otomatik e-posta gönderilmez. Ön yazı önerisindeki iddialar
  CV'nizdeki veriye karşı denetlenir.
- Anahtar girdiğinizde ilgili içerik (ör. CV metniniz, ilan metni) seçtiğiniz sağlayıcıya gönderilir. İlan
  metni güvenilmez veri olarak ayrı bir blokta verilir.

### Sunucudaki Claude

Kendi anahtarını getirmek yerine, sunucuda oturumu açık **Claude Code** (yöneticinin Claude aboneliği)
üzerinden de yapay zekâ kullanılabilir. Varsayılan olarak kapalıdır ve iki kapının ardındadır: kurulumda
açılmış olmalı ve yönetici kullanıcıya **tek tek** izin vermiş olmalıdır.

> **Kullanım koşulları:** Anthropic, abonelik (Pro/Max) girişinin başka kullanıcılar adına istek
> yönlendirmek için kullanılmasına izin vermediğini belirtir
> ([kaynak](https://code.claude.com/docs/en/legal-and-compliance)). Bu özelliği açmak abonelik sahibinin
> sorumluluğundadır; hesabın sınırlanması ya da kapatılması riskini taşır. Birden çok kişi kullanacaksa
> koşullara uygun yol, her kullanıcının kendi API anahtarını girmesidir.

Kurulum (Compose):

1. `.env` dosyasına şunları ekleyin:

   ```
   INSTALL_CLAUDE_CLI=1
   CLAUDE_CLI_ENABLED=1
   ```

2. İmajı yeniden derleyip başlatın:

   ```bash
   docker compose up -d --build
   ```

3. Claude hesabıyla giriş yapın. İki yoldan biri yeterlidir:

   - **Kapsayıcının terminalinde giriş:** aşağıdaki komut Claude Code'u açar; içinde `/login` yazıp
     gösterilen bağlantıyı tarayıcınızda açın ve kodu yapıştırın, sonra `/exit` ile çıkın. Oturum
     `data/claude/` klasörüne yazılır ve yeniden başlatmalarda korunur.

     ```bash
     docker compose exec worker claude
     ```

   - **Belirteçle:** Claude Code kurulu herhangi bir bilgisayarda `claude setup-token` çalıştırın, verdiği
     bir yıllık belirteci `.env` içine `CLAUDE_CODE_OAUTH_TOKEN=...` olarak yazın ve
     `docker compose up -d` ile yeniden başlatın.

4. **Yönetim > Kullanıcılar** sayfasında, kullanmasını istediğiniz her kullanıcının menüsünden
   **Terminal yapay zekâ izni ver**'i seçin (kendi hesabınız dahil; izin kimsede varsayılan olarak yoktur).
5. İzin verilen kullanıcı **Ayarlar > Yapay zekâ** sayfasında sağlayıcı olarak **Sunucudaki Claude**'u
   seçip kaydeder. API anahtarı gerekmez. **Bağlantıyı sına** düğmesi kurulumu denetler.

Nasıl çalışır ve neyi korur:

- İzni olmayan kullanıcı bu sağlayıcıyı listede görmez, seçemez ve kullanamaz. İzin kaldırılırsa kayıtlı
  ayar durur ama o andan sonra hiçbir istek gitmez.
- Her istek tek seferlik bir `claude -p` çağrısıdır: **hiçbir araç yoktur** (dosya, kabuk, web, MCP
  kapalı), ayar ve bellek dosyaları okunmaz, oturum kaydı tutulmaz, boş bir geçici klasörde ve yalnız izin
  verilen ortam değişkenleriyle çalışır. İlan ya da CV metnine gizlenmiş bir talimat sunucuda komut
  çalıştıramaz, dosya okuyamaz.
- `ANTHROPIC_API_KEY` bilerek aktarılmaz (tanımlı olsaydı abonelik yerine o kullanılırdı). Uygulamanın
  gizli anahtarı ve posta parolaları da araca geçmez.
- İstekler abonelik sahibinin hesabından gider: kullanıcıların metinleri (CV, ilan) o hesap üzerinden
  işlenir ve aboneliğin kullanım sınırı ortaktır. Arayüzdeki tutar, aracın API fiyatlarıyla verdiği
  **tahmindir**; abonelikten ayrıca ücret kesilmez.
- Ortak sınırı tek bir kişi tüketmesin diye her kullanıcı 24 saatte en çok `CLAUDE_CLI_DAILY_CALLS` (varsayılan
  100) istek yapabilir; bu sınırı kullanıcı değiştiremez ve başarısız istekler de sayılır. Kullanıcının kendi
  koyduğu aylık bütçe buna ek bir sınırdır.
- `data/claude/` klasörü Claude hesabınızın oturum bilgisini içerir; yedeklerinizi buna göre koruyun.
  İmajdaki araç kendini güncellemez; yeni sürüm için `docker compose build --no-cache` ile yeniden derleyin.
- Docker dışı kurulumda: uygulamayı çalıştıran kullanıcıyla `claude` kurup giriş yapın ve
  `CLAUDE_CLI_ENABLED=1` yazın; araç `PATH` içinde değilse `CLAUDE_CLI_PATH` ile yolunu verin.

## E-posta güvenliği

- **Üretim dışında sahte posta:** Gerçek SMTP ve IMAP bağlantısı yalnız `APP_ENV=production` ve
  `MAIL_BACKEND=smtp` iken kurulur. Geliştirme ve test ortamında `MAIL_BACKEND=smtp` yazılsa bile sahte
  arka uç kullanılır; iletiler bellekte toplanır, hiçbir sunucuya bağlanılmaz. Üretimde `MAIL_BACKEND=fake`
  ise uygulama açılışta uyarı yazar.
- **Günlük limit:** Her posta hesabının günlük gönderim limiti vardır (varsayılan 50, en çok 2000). Limit
  dolunca o hesaptan gönderim ertesi güne kalır. Kampanyada ayrıca gönderim aralığı ve parti büyüklüğü
  belirlenir.
- **Gönderilmeyecekler listesi:** **Outreach > Gönderilmeyecekler** sayfasına eklenen adreslere ve alan
  adlarına hiçbir kampanya ileti göndermez. Liste kullanıcıya özeldir.
- **Yeniden yazmama:** Daha önce yazdığınız ya da yanıt almış olduğunuz şirketler, siz açıkça izin
  vermedikçe yeni kampanyanın alıcı listesine girmez.
- **Onay:** Gönderim başlatan eylemler onay ister ve kaç ileti gideceğini söyler.
- **Hata ve geri dönüşler:** Geçici hatalarda ileti artan aralıklarla yeniden denenir (en çok 4 deneme).
  Geri dönen (bounce) iletiler başarısız olarak işaretlenir; otomatik yanıtlar gerçek yanıt sayılmaz.
- Posta hesabı parolaları veritabanında şifreli saklanır; SMTP ve IMAP bağlantılarında sertifika doğrulanır.
  Gmail gibi sağlayıcılarda hesap parolası yerine uygulama parolası kullanın.

Toplu e-posta göndermenin yasal ve sağlayıcı kaynaklı sınırları (istenmeyen ileti kuralları, sağlayıcının
günlük kotası) sizin sorumluluğunuzdadır; günlük limiti sağlayıcınızın kotasının altında tutun.

## Yedekleme

Kalıcı verinin tamamı `DATA_DIR` klasöründedir (Compose kurulumunda depo kökündeki `./data`):

| Yol | İçerik |
|---|---|
| `app.db` (ve `app.db-wal`, `app.db-shm`) | SQLite veritabanı: hesaplar, tüm kayıtlar, şifreli sırlar |
| `users/<kullanıcı kimliği>/` | Kullanıcı dosyaları: yüklenen CV'ler, üretilen PDF'ler, e-posta ekleri, dışa aktarımlar |
| `huey.db` | Arka plan görev kuyruğu (yalnız `TASKS_IMMEDIATE=0` iken) |
| `logs/app.log` | Günlük dosyası (yalnız `LOG_TO_FILE=1` iken) |
| `claude/` | Claude Code oturumu (yalnız [Sunucudaki Claude](#sunucudaki-claude) kuruluysa); hesap girişi içerir |

- Tutarlı bir yedek için servisleri durdurup klasörün tamamını kopyalayın:

  ```bash
  docker compose stop
  tar czf yedek-$(date +%F).tar.gz data
  docker compose start
  ```

  Windows'ta (PowerShell) ortadaki satır: `tar czf "yedek-$(Get-Date -Format yyyy-MM-dd).tar.gz" data`.

  Veritabanı WAL kipinde çalışır; servisler çalışırken yalnız `app.db` dosyasını kopyalamak eksik yedek
  üretebilir.
- **`APP_SECRET_KEY` değerini de ayrıca yedekleyin.** Anahtar olmadan veritabanındaki posta parolaları ve
  API anahtarları çözülemez.
- Geri yükleme: servisler kapalıyken klasörü yerine koyun, aynı `APP_SECRET_KEY` ile başlatın.
- Yedek kişisel veri ve şifreli sırlar içerir; şifreli ve erişimi sınırlı bir yerde saklayın.

Her kullanıcı kendi verisini **Ayarlar > Verilerim** sayfasından ZIP arşivi (JSON ve dosyalar) olarak dışa
aktarabilir ve hesabını silebilir. Bu, sunucu yedeğinin yerine geçmez.

## Sürümler

Uygulamanın sürümü `BÜYÜK.KÜÇÜK.YAMA` biçimindedir (örnek: 2.4.0) ve sitenin alt çubuğunda, giriş sayfasında
da sayfanın altında görünür. Büyük sayı elle adım isteyen değişiklikte, küçük sayı yeni özellikte, yama sayısı
hata düzeltmesinde artar. Her sürümde ne değiştiği [CHANGELOG.md](CHANGELOG.md) dosyasında yazar.

## Yükseltme

Şema Alembic göçleriyle (`migrations/`) yönetilir. `init-db` boş veritabanını kurar, kurulu olanı son
sürüme getirir ve var olan veriye dokunmaz.

Docker Compose:

```bash
# önce yedek alın (bkz. Yedekleme)
git pull origin v2
docker compose up -d --build
```

`init` servisi her başlatmada `flask --app wsgi init-db` çalıştırır; `web` ve `worker` göçler bitince başlar.

Yerel kurulum:

```bash
uv pip install -r requirements.txt
.venv/bin/flask --app wsgi init-db      # ya da: .venv/bin/flask --app wsgi db upgrade
```

Göç sisteminden önce kurulmuş, sürüm kaydı olmayan bir veritabanı şeması güncel modellerle birebir aynıysa
son sürüm olarak işaretlenir; değilse `init-db` hiçbir şeyi değiştirmeden hata verir.

Geliştiriciler için: model değişikliği yeni bir göç dosyasıyla gelir
(`.venv/bin/flask --app wsgi db migrate -m "özet"`, taslak elle gözden geçirilir);
`.venv/bin/flask --app wsgi db check` modellerle şema arasındaki farkı denetler.

## Eski araçtan veri aktarma

Eski tek kullanıcılı aracın kodu [`v1` dalındadır](https://github.com/Slankss/Career-Platform/tree/v1); bu
dalda yoktur. O aracın SQLite veritabanındaki (`mailer.db`) veriler, bu platformdaki var olan bir hesaba
`legacy-import run` komutuyla aktarılır. Komut eski aracın kodunu çalıştırmaz, kaynak dosyayı salt-okunur
açar ve e-posta göndermez.

Önce eski aracı durdurun, veritabanının bir kopyasını alın ve yeni kurulumu yedekleyin. Sonra:

```bash
# deneme: aynı özeti yazdırır, hiçbir şey yazmaz
.venv/bin/flask --app wsgi legacy-import run --db /yol/kopya/mailer.db --user siz@example.com --dry-run

# gerçek aktarım
.venv/bin/flask --app wsgi legacy-import run --db /yol/kopya/mailer.db --user siz@example.com \
       --uploads /yol/kopya/uploads
```

| Seçenek | Açıklama |
|---|---|
| `--db` (zorunlu) | Eski aracın SQLite dosyası (`mailer.db`). |
| `--user` (zorunlu) | Verinin aktarılacağı, önceden oluşturulmuş hesabın e-posta adresi. |
| `--dry-run` | Aynı özeti yazdırır, hiçbir şey yazmaz. |
| `--uploads` | Eski ek dosyalarının klasörü (eski `data/uploads`). Verilmezse şablon ekleri atlanır. |
| `--timezone` | Eski kayıtlardaki dilimsiz saatlerin saat dilimi. Varsayılan, hesabın saat dilimidir. Eski araç Docker içinde `TZ` tanımlanmadan çalıştıysa `UTC` verin. |
| `--verbose` | Atlanan kayıtları adres ve adlarıyla listeler. Verilmezse çıktı adres ve ad içermez. |

- **Aktarılanlar:** şirketler, kişi adresleri, etiketler, e-posta şablonları ve ekleri, gönderim geçmişi,
  yanıt işaretleri, adres önekleri. Gönderim geçmişi olan şirketler için başvuru kaydı açılır.
- **Posta hesabı parolasız aktarılır; parola ve API anahtarları aktarılmaz.** Eski uygulama parolasını
  sağlayıcınızda iptal edip yenisini üretin ve **Outreach > Posta hesapları** sayfasından girin; parola
  girilene kadar o hesaptan gönderim ve yanıt taraması yapılmaz. Adres doğrulama (Zeruh) anahtarı da
  **Ayarlar > Entegrasyonlar** sayfasından yeniden girilir.
- **Aktarılmayanlar:** bekleyen gönderimler (adresler kişi olarak gelir, ileti kuyruğa alınmaz), zamanlanmış
  başlatmalar, gönderim aralığı ve parti büyüklüğü (yeni platformda kampanya başına ayarlanır), gönderilmiş
  iletilerin metni (geçmiş kayıtları metinsiz oluşur).
- Komut tek işlemdir: hata olursa hiçbir şey yazılmaz. Yinelenebilir: ikinci çalıştırma yeni kayıt açmaz.
  Yanlış saat dilimiyle aktarılmış saatler ise yeniden çalıştırmayla düzelmez; `--timezone` değerini ilk
  aktarımdan önce `--dry-run` ile netleştirin.
- Docker kurulumunda eski dosyaların kopyasını `data/` altına koyun (kapsayıcıda `/app/data/...`) ve komutu
  `docker compose run --rm web flask --app wsgi legacy-import run --db /app/data/... --user ...` biçiminde
  çalıştırın.

## Sorun giderme

### Girişte "Geçersiz istek: Oturum doğrulaması başarısız oldu" (hata 400)

**Belirti:** Giriş ya da kayıt formunu gönderince 400 hata sayfası açılır; sayfayı yenilemek işe yaramaz.
Kapsayıcı günlüğünde (`docker compose logs web`) her denemede şu satır görülür:

```
INFO flask_wtf.csrf The CSRF session token is missing.
```

**Neden:** `SESSION_COOKIE_SECURE=1` iken (üretimde varsayılan) siteye şifresiz `http://` adresinden
giriyorsunuz. Oturum çerezi yalnız HTTPS için işaretlendiğinden tarayıcı onu saklamaz ve form denetimi her
seferinde başarısız olur. Genellikle ters vekil kurmadan `http://127.0.0.1:8000` adresi açıldığında yaşanır.

**Çözüm (internete açık kurulum):** Siteye ters vekilinizin HTTPS adresinden girin; ayarlara dokunmayın.

**Çözüm (ters vekil olmadan, yalnız aynı makineden deneme):** `.env` içinde şu iki satırı yazın:

```
SESSION_COOKIE_SECURE=0
PROXY_FIX=0
```

Ardından kapsayıcıları yeniden oluşturun (yalnız `restart` yetmez, `.env` yeniden okunmalıdır):

```bash
docker compose up -d --force-recreate
```

Bu iki ayar internete açık kurulumda kullanılmaz: oturum çerezi şifresiz taşınır. HTTPS arkasına
geçtiğinizde ikisini de yeniden `1` yapın.

### Dosya yüklerken "Dosya kaydedilemedi" ya da "beklenmeyen hata" (CV içe aktarma)

**Belirti:** CV ya da başka bir dosya yüklenemez. Günlükte (`docker compose logs web`) şu hata görülür:

```
PermissionError: [Errno 13] Permission denied: '/app/data/users/1'
```

**Neden:** Kapsayıcı `data/` altındaki klasörlere yazamıyor. macOS'ta en sık nedeni, yalnız Linux için olan
`chown 10001:10001` komutunun çalıştırılmış olmasıdır: Docker Desktop dosyalara sizin macOS kullanıcınızla
erişir, 10001'e ait klasöre yazamaz.

**Çözüm (macOS, Docker Desktop):** Klasörü kendi kullanıcınıza verin:

```bash
sudo chown -R "$(id -u):$(id -g)" data
```

**Çözüm (Linux):** Klasörü kapsayıcı kullanıcısına verin:

```bash
sudo chown -R 10001:10001 data
```

Ardından veritabanı dosyalarının da doğru izinlerle açılması için servisleri yeniden başlatın ve dosyayı
yeniden yükleyin:

```bash
docker compose restart web worker
```

## Güvenlik notları

- **Ters vekil ve `PROXY_FIX`:** Uygulama HTTPS sonlandırmaz. İnternete açık kurulumda HTTPS sonlandıran bir
  ters vekilin arkasında çalıştırın. Vekil arkasında `PROXY_FIX=1` zorunludur (iki vekil varsa 2): yoksa bütün
  ziyaretçiler vekilin adresiyle görünür ve bir kişinin hatalı giriş denemeleri herkesi kilitler. Vekil yokken
  `PROXY_FIX=1` yazmayın; `X-Forwarded-For` başlığıyla sahte adres verilebilir. Üretimde `PROXY_FIX=0` ise
  uygulama açılışta uyarı yazar.
- **HTTPS:** Üretimde `SESSION_COOKIE_SECURE` varsayılan olarak açıktır; oturum çerezi yalnız HTTPS üzerinden
  gönderilir ve HSTS başlığı eklenir. Düz HTTP ile kullanmak parola ve oturum çerezini ağda şifresiz taşır.
- **Gizli anahtar:** `APP_SECRET_KEY` rastgele ve uzun olmalı, depoya ya da imaja girmemeli, kimseyle
  paylaşılmamalıdır. Sızarsa oturumlar taklit edilebilir ve veritabanı yedeğindeki sırlar çözülebilir.
- **`data/` ve `.env` asla depoya girmez.** İkisi de `.gitignore` ve `.dockerignore` içindedir; `git add -f`
  ile zorlamayın. `data/` kişisel veri ve şifreli sırlar, `.env` gizli anahtarı içerir.
- **Kayıt kipi:** `REGISTRATION_MODE=open` herkesin hesap açmasına izin verir; internete açık kurulumda
  `invite` ya da `closed` kullanın.
- Giriş gerektirmeyen uçlar yalnız giriş, kayıt, parola sıfırlama ve girişin ikinci adımı (doğrulama kodu
  ve kurulumu; yalnız parolası doğrulanmış kişiye yanıt verir) sayfaları, durağan dosyalar, sağlık
  denetimi (`/healthz`) ve belirteçli takvim beslemesidir. Durum değiştiren tüm istekler CSRF belirteci ister.
- **İki adımlı doğrulama ve hesap kilidi:** Doğrulama zorunludur; anahtar veritabanında şifreli, kurtarma
  kodları özet olarak saklanır ve kullanılan kod ikinci kez kabul edilmez. Art arda 5 hatalı denemede hesap
  kilitlenir, kilidi yalnız yönetici açar. Bkz.
  [İki adımlı doğrulama ve hesap kilidi](#i̇ki-adımlı-doğrulama-ve-hesap-kilidi).
- Dış HTTP istekleri tek bir katmandan geçer: yalnız http/https, özel ve yerel IP adreslerine istek engeli,
  yönlendirme denetimi, boyut ve zaman sınırı.
- Kapsayıcı kök olmayan bir kullanıcıyla (uid 10001) çalışır; gunicorn erişim günlüğü kapalıdır (istek
  yolları davet belirteci gibi sırlar taşır).

## Testler ve kod denetimi

```bash
FLASK_SKIP_DOTENV=1 .venv/bin/python -m pytest -q                      # tüm testler
FLASK_SKIP_DOTENV=1 .venv/bin/python -m pytest -q tests/modules/jobs   # tek modül
.venv/bin/ruff check app tests
.venv/bin/ruff format app tests
```

Testler `.env` dosyasını ve `data/` klasörünü kullanmaz: her test boş bir veritabanı ve geçici bir veri
klasörü alır. Gerçek ağ kapalıdır (soket bağlantısı ve DNS sorgusu hata verir); HTTP yanıtları ve posta
sahte verilir.

## Proje yapısı

```
wsgi.py                 # giriş noktası: gunicorn wsgi:app, huey_consumer wsgi.huey, flask --app wsgi
pyproject.toml          # bağımlılıklar, ruff ve pytest ayarları
requirements.txt        # sabitlenmiş çalışma zamanı bağımlılıkları (Docker imajı bunu kurar)
Dockerfile, docker-compose.yml, .env-example
migrations/             # Alembic göçleri
app/
  __init__.py           # create_app
  config.py             # ortam değişkenlerinin okunduğu tek yer
  cli.py                # flask users | invites | tick | init-db | legacy-import
  db.py, extensions.py, web.py, logging_config.py
  security/             # şifreleme, giriş denemesi sınırı, güvenlik başlıkları
  core/                 # ortak yardımcılar: kiracı yalıtımı, görevler, dosyalar, beceri sözlüğü, HTTP
  models/               # veri modeli
  integrations/         # dış dünya: mail/, llm/, job_sources/, verification/
  legacy_import/        # v1 aracının veritabanını içe aktaran komutun kodu (v1 kodunu içermez)
  tasks/                # Huey örneği ve periyodik iş kaydı
  modules/              # auth, dashboard, companies, outreach, jobs, applications, cv, ats,
                        # cover_letters, interviews, reminders, community, settings, admin, system
  templates/, static/   # ortak şablonlar, CSS, JS, yazı tipleri, ikonlar (derleme adımı yok)
tests/                  # foundation/, modules/<ad>/, integration/, legacy_import/
docs/                   # ARCHITECTURE.md, DESIGN.md, DEVELOPING.md, research/
scripts/                # build_icon_sprite.py (ikon dosyasını üretir)
data/                   # çalışma zamanı verisi; depoya girmez
```

Teknoloji: Python 3.12+ (Docker imajı `python:3.14-slim` tabanlıdır), Flask 3.1, SQLAlchemy 2 ve SQLite,
Flask-Migrate (Alembic), Flask-Login, Flask-WTF, Huey, Jinja2 ile sunucu taraflı şablonlar, HTMX ve Bootstrap
(depoda gömülü), Typst (PDF), gunicorn.

## Doğrulanmamış noktalar

- **SAP SuccessFactors, Workday ve Oracle bağlayıcıları** gerçek sitelerden alınmış örnek yanıtlarla yazıldı
  ve sahte yanıtlarla sınandı; uygulamanın kendisi bu sitelere karşı çalıştırılmadı. SuccessFactors tek bir
  kurumun sayfa düzenine göre doğrulandı; farklı şablon kullanan kurumlarda okunamayabilir.
- **Yeni e-posta uyarısı türleri** (Glassdoor, Yenibiris, Eleman.net, Youthall, Toptalent, Secretcv, İşin Olsun)
  elle yazılmış örnek iletilerle sınandı; bu sitelerin gerçek uyarı iletileri görülmedi. Gönderen adresleri ve
  kart düzenleri farklıysa ilanlar eksik çıkar ya da hiç çıkmaz.
- **Bilinen sınırlar (yeni pano türleri):** bir panodan okumada en çok 500 ilan alınır; daha kalabalık panolarda
  liste kesilmiş sayılır ve ilan ancak 7 gün görülmezse kapatılır. Ayrıntı sayfası sürekli hata veren ilanlar
  her okumada yeniden denenir ve o okumanın ayrıntı hakkından yer.
- **"Sunucudaki Claude" yalnız macOS'ta, elle tek bir çağrıyla denendi.** İmaja kurulum adımı
  (`INSTALL_CLAUDE_CLI=1`), kapsayıcı içinde giriş ve aboneliğin kapsayıcıda çalışması denenmedi; testlerde
  araç hiç çalıştırılmaz, sahtesi kullanılır. Açtıktan sonra **Ayarlar > Yapay zekâ > Bağlantıyı sına** ile
  denetleyin. Claude Code'un komut satırı seçenekleri sürümden sürüme değişebilir.
- **Docker kurulumu yalnız macOS'ta (Docker Desktop) çalıştırıldı.** Linux ve Windows adımları denenmedi; ilk
  kurulumda `docker compose ps` ile servislerin durumunu denetleyin ve bir dosya yükleyerek veri klasörüne
  yazılabildiğini doğrulayın.
- `legacy-import run` yalnızca `v1` şemasıyla kurulmuş yapay veritabanlarıyla sınandı; gerçek bir `v1`
  veritabanıyla çalıştırılmadı. Her zaman önce `--dry-run` ile çalıştırın ve özeti denetleyin.
- İlan kaynakları ve yapay zekâ sağlayıcıları testlerde sahte yanıtlarla sınanır; gerçek servislere karşı
  otomatik test yoktur. Bir kaynağın adresi ya da yanıt biçimi değişirse o kaynak hata verir, diğerleri
  çalışmayı sürdürür.
- Gerçek SMTP ve IMAP sunucularına karşı otomatik test yoktur; üretimde ilk kampanyadan önce posta hesabı
  sayfasındaki bağlantı sınamasını kullanın ve kendi adresinize küçük bir deneme gönderimi yapın.
