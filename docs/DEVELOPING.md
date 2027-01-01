# Geliştirici kılavuzu

Bağlayıcı sözleşme `docs/ARCHITECTURE.md`, görsel yön `docs/DESIGN.md` dosyasıdır. Bu belge temel katmanın
nasıl kullanılacağını gösterir. Platform meslekten bağımsızdır: hiçbir metin, varsayılan ya da örnek
kullanıcının yazılımcı olduğunu varsaymaz (siber güvenlik uzmanı, muhasebeci, hemşire de aynı ekranı kullanır).

## 1. Kurulum ve çalıştırma

```bash
uv venv .venv                          # Python 3.12 ve üstü (Docker imajı 3.14)
uv pip install -r requirements.txt
uv pip install -e . --no-deps
uv pip install pytest responses ruff   # geliştirme araçları (pyproject.toml: [project.optional-dependencies] dev)
```

`requirements.txt` çalışma zamanı bağımlılıklarının sabitlenmiş tam listesidir (`pyproject.toml` içindeki
`dependencies` listesinden `uv pip compile pyproject.toml -o requirements.txt` ile üretilir); Docker imajı yalnız
bunu kurar. Kodun doğrudan içe aktardığı her paket `pyproject.toml` içinde bildirilir.

Uygulama elle başlatılırken **her zaman** geçici veri klasörü ve sahte posta kullanılır. `data/` gerçek kişisel
veri içerir. Eski tek dosyalı uygulama depodan kaldırıldı (git geçmişinde durur).

```bash
export DATA_DIR=$(mktemp -d) MAIL_BACKEND=fake TASKS_IMMEDIATE=1 \
       APP_ENV=development APP_SECRET_KEY=dev-only-not-secret FLASK_SKIP_DOTENV=1

.venv/bin/flask --app wsgi init-db                       # şemayı göçlerle kurar / son sürüme getirir
.venv/bin/flask --app wsgi users create ben@example.com --admin   # parolayı sorar
.venv/bin/flask --app wsgi run --port 5055 --no-reload   # web
.venv/bin/flask --app wsgi tick                          # periyodik işleri bir kez çalıştırır
.venv/bin/flask --app wsgi tick --list                   # kayıtlı periyodik işler
.venv/bin/flask --app wsgi invites create --email kisi@example.com --days 7
.venv/bin/flask --app wsgi users list | set-password E-POSTA
```

| Süreç | Komut | Not |
|---|---|---|
| web (geliştirme) | `flask --app wsgi run` | `TASKS_IMMEDIATE=1`: görevler isteğin içinde biter |
| web (üretim) | `gunicorn wsgi:app` | `APP_ENV=production`, en az 32 karakterlik anahtar |
| worker | `huey_consumer wsgi.huey -w 2` | yalnız `TASKS_IMMEDIATE=0` iken; kuyruk `DATA_DIR/huey.db` |
| tick | `flask --app wsgi tick` | `TASKS_IMMEDIATE=1` iken zamanlayıcı yoktur |

**Eski aracın verisini aktarma (`flask legacy-import run`).** Eski tek kullanıcılı aracın `mailer.db` dosyası
var olan bir hesaba aktarılır. Önce eski aracı durdurun ve dosyanın bir KOPYASI üzerinde çalışın; komut kaynağı
salt-okunur açar ama eski araç çalışırken gönderim sürer ve sayılar kayar.

```bash
.venv/bin/flask --app wsgi legacy-import run --db /yol/kopya/mailer.db --user ben@example.com --dry-run
.venv/bin/flask --app wsgi legacy-import run --db /yol/kopya/mailer.db --user ben@example.com \
       --uploads /yol/kopya/uploads        # eski data/uploads klasörünün kopyası; verilmezse ekler atlanır
```

- `--dry-run` aynı özet tablosunu yazdırır, hiçbir şey yazmaz. Tablo tür başına bulunan / aktarılan / zaten var /
  atlanan sayılarını ve atlama nedenini verir; adres ve ad yalnız `--verbose` ile listelenir.
- Yinelenebilir: ikinci çalıştırma yeni kayıt açmaz. İlk aktarımdan sonra eski araçla gönderilmiş bir adres,
  yeniden çalıştırmada "gönderildi"ye yükseltilir. Tek işlemdir: hata olursa hiçbir şey yazılmaz.
- Eski kayıtlardaki saatler dilimsiz yerel saattir; kullanıcının saat diliminde yorumlanır (`--timezone` ile
  değiştirilir).
- **Parola ve API anahtarı aktarılmaz.** Posta hesabı parolasız oluşur; eski uygulama parolasını sağlayıcıda iptal
  edin (git geçmişinde açığa çıkmıştır), yenisini posta hesabı ayarlarından girin. Zeruh anahtarı da yeniden girilir.
- Aktarılmayanlar: bekleyen kuyruk (adresler kişi olarak gelir, ileti sıraya alınmaz), zamanlanmış başlatmalar,
  gönderim aralığı ve paket boyutu (kampanya başına ayarlanır), konusu ya da metni boş şablonlar, adı ve kurumsal
  alan adı olmayan satırlar. Eski araç gönderilmeyecekler listesi ve doğrulama sonucu saklamıyordu.
- Testler `tests/legacy_import/` altındadır; sentetik eski veritabanı `legacy_db.py` içinde, eski `CREATE TABLE`
  deyimlerinin metin kopyasıyla kurulur (eski kod içe aktarılmaz).

Ortam değişkenleri yalnız `app/config.py` içinde okunur (`.env-example` listeler). `FLASK_SKIP_DOTENV=1`
depo kökündeki `.env` dosyasının okunmasını engeller. `MAIL_BACKEND=smtp` yalnız `APP_ENV=production` iken
etkilidir; başka ortamda sessizce `fake` olur. `create_app()` tablo ya da kullanıcı oluşturmaz, iş parçacığı
başlatmaz, `DATA_DIR` dışına yazmaz.

Üretim ayarları:

- `.env-example` içindeki `MAIL_BACKEND`, `TASKS_IMMEDIATE`, `SESSION_COOKIE_SECURE`, `LOG_TO_FILE` ve
  `STATIC_MAX_AGE` satırları bilerek yorumdur: ortamın varsayılanı geçerli olur (üretimde gerçek posta, kuyruk,
  yalnız HTTPS çerezi + HSTS, günlük stderr'e, durağan dosyalar 1 saat ön bellekte). Üretimde `SESSION_COOKIE_SECURE`
  kapalıysa ya da posta sahteyse `create_app` açılışta uyarı loglar.
- Günlük dosyası (`DATA_DIR/logs/app.log`, `LOG_TO_FILE=1`) uygulama içinde döndürülmez; birden çok süreç aynı
  dosyaya yazdığı için döndürme dışarıdan (logrotate) yapılır. Biçimleyici satırın tamamını, hata izi dahil,
  maskeler (`logging_config.RedactingFormatter`); yine de sır değerleri log çağrısına verilmez.
- gunicorn erişim günlüğü kapalıdır: istek yolları davet belirteci gibi sırlar taşır.

### Veritabanı göçleri

Şema Alembic göçleriyle (Flask-Migrate) kurulur ve yükseltilir; göç klasörü depo kökündeki `migrations/`
klasörüdür (çalışma dizininden bağımsız bulunur, imajda `/app/migrations`).

```bash
.venv/bin/flask --app wsgi init-db               # boş veritabanını kurar, kurulu olanı son sürüme getirir
.venv/bin/flask --app wsgi db upgrade            # aynı işin yalın Alembic komutu
.venv/bin/flask --app wsgi db check              # modeller ile şema arasında fark var mı (fark varsa çıkış kodu 1)
.venv/bin/flask --app wsgi db migrate -m "özet"  # model değişikliğinden yeni göç taslağı
```

- `init-db` var olan veriye dokunmaz. Sürüm kaydı olmayan ama tabloları olan bir veritabanı (göç sisteminden önce
  `create_all` ile kurulmuş) şeması modellerle birebir aynıysa son sürüm olarak işaretlenir; değilse hiçbir şey
  değiştirilmeden hata verilir.
- Model değiştiren her iş yeni bir göç dosyası getirir; `0001_baslangic.py` değiştirilmez. Taslak elle gözden
  geçirilir: SQLite'ta sütun değişikliği `batch_alter_table` ile yapılır (`render_as_batch` açıktır),
  `sqlite_autoincrement` (`users`, `task_runs`) ve FTS5 dizini (`job_postings_fts`) otomatik üretilmez.
- `migrations/env.py` uygulamanın günlük ayarına dokunmaz, `job_postings_fts` ve gölge tablolarını
  karşılaştırmanın dışında tutar, `UTCDateTime` sütunlarını göç dosyasına `sa.DateTime()` olarak yazar (göçler
  uygulama kodunu içe aktarmaz).
- `tests/foundation/test_migrations.py` göçle kurulan şemayı `db.create_all()` ile kurulanla karşılaştırır ve
  `flask db check` çıktısını doğrular: göç yazmayı unutan model değişikliği bu testi kırar.
- Testler hız için `db.create_all()` kullanır; ilan açıklaması dizinini o durumda `jobs.search.fts_ready()` ilk
  aramada kurar (göçteki deyimlerle aynı: `_FTS_DDL`).

### Docker

`docker compose up -d` önce tek seferlik `init` servisini (`flask --app wsgi init-db`: göçleri uygular) çalıştırır;
`web` ve `worker` o bitince başlar. İlk yönetici: `docker compose run --rm web flask --app wsgi users create --admin E-POSTA`.

- İmaj: `python:3.14-slim`, kök olmayan `app` kullanıcısı (uid/gid 10001), `app/` (şablonlar, durağan dosyalar,
  Typst şablonları, soru bankası, beceri sözlüğü dahil) ve `migrations/` kopyalanır; `tests/`, `docs/`,
  `data/` ve `.env` imaja girmez (`.dockerignore`). CV ve ön yazı PDF'inin "Serifsiz" seçeneği için imaja
  `fonts-inter` ve `fonts-liberation` kurulur; diğer iki seçenek Typst'e gömülü yazı tipleriyle basılır.
- Veri: `./data` klasörü `/app/data` olarak bağlanır (veritabanı, kullanıcı dosyaları, kuyruk, günlükler).
  Linux sunucuda klasör kapsayıcı kullanıcısına yazılabilir olmalıdır: `sudo chown -R 10001:10001 data`.
- `web`: gunicorn, 2 süreç × 4 iş parçacığı; sağlık denetimi `GET /healthz`. `worker`:
  `huey_consumer wsgi.huey` (2 iş parçacığı), periyodik işleri de o çalıştırır; `web` ile aynı veri klasörünü kullanır.
- `web` yalnız `127.0.0.1:8000` üzerinde dinler; dışarıya HTTPS sonlandıran bir ters vekil açar. Vekil arkasında
  `PROXY_FIX=1` **zorunludur**: yoksa her ziyaretçi vekilin adresiyle görünür ve tek kişinin 30 hatalı giriş
  denemesi herkesi kilitler (uygulama açılışta uyarı yazar). `docker-compose.yml` değeri `.env` dosyasından alır,
  yazılmamışsa 1 sayar; `.env-example` de 1 ile gelir. `PROXY_FIX=0` yalnız uygulamaya doğrudan erişilen kurulum
  içindir; vekil yokken 1 yapılırsa `X-Forwarded-For` başlığıyla sahte adres verilebilir.
- Bu depodaki Docker dosyaları okunarak gözden geçirilmiştir; imaj bu makinede derlenmemiştir (ilk derlemede
  `docker compose build` çıktısını denetleyin).

Sorun giderme: zsh'ta döngü değişkenine `path` adı vermeyin (`PATH`'i ezer).

### Sürüm numarası

Sürümün tek kaynağı `app/version.py` dosyasıdır (`BÜYÜK.KÜÇÜK.YAMA`). Kullanıcıya görünen bir değişiklik
gönderirken üç yer birlikte güncellenir; `tests/foundation/test_version.py` eşleşmeyi denetler:

1. `app/version.py` içindeki `__version__`: hata düzeltmesinde YAMA, yeni özellikte KÜÇÜK (YAMA sıfırlanır),
   uyumu bozan ya da güncellerken elle adım isteyen değişiklikte BÜYÜK (diğerleri sıfırlanır) artar.
2. `pyproject.toml` içindeki `version`.
3. `CHANGELOG.md` başına yeni sürüm başlığı ve değişenlerin kısa dökümü.

Gönderilen sürüm `vX.Y.Z` adıyla etiketlenir (`git tag v2.4.0`).

## 2. Testler ve kod denetimi

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/modules/companies -k import
.venv/bin/ruff check app tests && .venv/bin/ruff format app tests
```

Modül testleri `tests/modules/<ad>/test_*.py` dosyalarına yazılır (sözleşme bölüm 3 ve 12); her klasöre boş bir
`__init__.py` konur, yoksa farklı modüllerdeki aynı adlı test dosyaları pytest toplamasını bozar. Her test boş bir veritabanı ve kendi geçici
`DATA_DIR` klasörünü alır. Gerçek ağ kapalıdır: soket bağlantısı ve DNS sorgusu `RuntimeError` verir;
HTTP yanıtları `responses` ile sahte verilir.

### Fikstürler (`tests/conftest.py`)

| Fikstür | Ne verir |
|---|---|
| `app` | Test uygulaması; bağlamı test boyunca açıktır (`db.session` doğrudan kullanılır) |
| `app_factory(**overrides)` | Farklı ayarla uygulama: `app_factory(REGISTRATION_MODE="open", WTF_CSRF_ENABLED=True)` |
| `client` | `app.test_client()`; CSRF testte kapalıdır |
| `user`, `other_user`, `admin_user` | `ayse@example.com`, `mehmet@example.com`, yönetici |
| `login(client, user)` | İstemciyi oturum açmış yapar (parola doğrulamadan) |
| `app_factory(MFA_REQUIRED=True)` | Canlıdaki gibi zorunlu iki adımlı doğrulama (testte varsayılan kapalıdır ki `/auth/login` tek adımda oturum açsın); akışı sınayan sınıf `app` fikstürünü bununla ezer |
| `fake_mail` | `FakeMailState`: `.sent`, `.last`, `.fail_next(exc)`, `.fail_for(adres, exc)`, `.add_reply(...)`, `.connection_error`; Gönderilenler klasörü `.sent_folder` (her başarılı gönderim buraya da düşer), `.add_sent(to_email, subject="", **alanlar)` |
| `fake_llm` | `user` için sahte LLM'i açar: `.queue("yanıt" \| dict \| Exception)`, `.calls`, `.last` |
| `frozen_time` | Saat 2026-01-15 09:00 UTC'de durur: `.now`, `.tick(saniye \| timedelta)`, `.move_to(an)` |
| `dns` | Sahte DNS: `dns["ic.ornek"] = ["10.0.0.5"]`; bilinmeyen adlar genel bir adrese çözülür |

### Fabrikalar (`tests/factories.py`)

Hepsi kaydı commit edip döndürür; ek sütunlar anahtar sözcükle verilir.

`make_user(email=None, *, password=None, display_name="", is_admin=False, **alanlar)`, `make_invite(created_by=None, *, email=None, days=7)`,
`enable_fake_llm(user, **ayarlar)`, `make_career_profile(user, **alanlar)` (varsayılan: finans alanı, "Muhasebe uzmanı"),
`make_task_run(user, **alanlar)`, `make_notification(user)`,
`make_company(user, name=None)`, `make_contact(company, email=None)`, `make_tag(user, name=None)`, `make_company_note(company)`,
`make_mail_account(user, *, password=...)`, `make_mail_template(user)`, `make_attachment(user)`, `make_campaign(user)`,
`make_outreach_message(user, to_email=None)`, `make_suppression(user, email=None)`,
`make_job(owner=None, title=None)` (`owner=None` ortak katalog; varsayılan ilan meslekten bağımsızdır:
`DEFAULT_JOB_TITLE`, `DEFAULT_JOB_COMPANY`, `DEFAULT_JOB_DESCRIPTION`; belirli bir meslek ya da beceri gereken test
`title=` / `company_name=` / `description_text=` / `skills=` değerini kendisi verir), `make_ats_board()`,
`make_saved_job(user, job=None)`, `make_saved_search(user)`, `make_skill_trend_snapshot(user)`,
`make_application(user, title=None)`, `make_application_event(application, kind="note")`, `make_application_snapshot(application)`,
`make_interview(application)`, `make_reminder(user)`, `make_resume(user)`, `make_resume_version(resume)`, `make_resume_upload(user)`,
`make_ats_report(user)` (`result` varsayılanı gerçek şema 2 biçimindedir: `ats_result(**ezilecekler)`; eski biçim
için `result=LEGACY_ATS_RESULT`), `make_cover_letter(user)`, `make_question_set(user)`,
`make_question(question_set, text=None)`,
`make_star_story(user)`, `publish(kayıt)`, `SAMPLE_RESUME_DATA`, `DEFAULT_PASSWORD`.

```python
def test_company_list_is_scoped(client, user, other_user, login):
    factories.make_company(user, "Benim şirketim")
    factories.make_company(other_user, "Başkasının şirketi")
    login(client, user)
    html = client.get("/companies/").get_data(as_text=True)
    assert "Benim şirketim" in html
    assert "Başkasının şirketi" not in html
```

Bilinmesi gerekenler:

- Test gövdesi ile istekler **aynı veritabanı oturumunu** paylaşır. İstek bir kaydı değiştirdiyse
  `db.session.refresh(kayit)` çağırın. Canlıda her isteğin oturumu ayrıdır.
- `flask.g` her istekte boşaltılır (canlıdaki davranışla aynı olsun diye).
- Beklenmeyen hata testte de 500 sayfası döndürür; ayrıntı pytest'in yakaladığı günlükte görünür.
- Süreç geneli kayıtlar: `nav` ve `community.registry` her `create_app` öncesi sıfırlanır; periyodik işler,
  ilan kaynakları, dosya alanları ve olay aboneleri sıfırlanmaz. Testte eklediğinizi testte geri alın.
- Her modülün `index` ucu için giriş kapısı testi `tests/foundation/test_login_gate.py` içinde otomatik çalışır;
  diğer uçlarınız için "oturumsuz 302, başka kullanıcı 404" testlerini modül testine siz yazarsınız.
- `flash("Kaydedildi.", "success")` iletileri `#toast-region` içinde görünür (tonlar: `info`, `success`,
  `warning`, `danger`).

## 3. Yemek kitabı

### 3.1 Sayfa, NAV ve COMMANDS

Modül dosyaları: `app/modules/<ad>/{__init__,routes,service,forms,tasks}.py` ve
`app/modules/<ad>/templates/<ad>/*.html`. Yükleyici `bp`, `NAV`, `COMMANDS` adlarını ve `init_app(app)`
işlevini `__init__.py` içinde arar.

```python
# app/modules/companies/__init__.py
bp = Blueprint("companies", __name__, url_prefix="/companies", template_folder="templates")

NAV = NavEntry(
    key="companies", label="Şirketler", icon="building-2", endpoint="companies.index",
    group="discover", order=20, shortcut="g s",
    links=(NavLink("Tüm şirketler", "companies.index", match=("companies.detail",)),
           NavLink("Kişiler", "companies.contacts")),
)
COMMANDS = (
    Command(id="companies.new", label="Şirket ekle", endpoint="companies.new", group="Oluştur",
            keywords=("firma ekle",)),
)

def init_app(app: Flask) -> None:
    """Olay aboneleri, yayınlanabilir türler, arama ve durum sağlayıcıları burada kaydedilir."""

from app.modules.companies import routes  # noqa: E402, F401
```

```python
# app/modules/companies/routes.py  — rota: form doğrula, servisi çağır, şablonu döndür
@bp.get("/")
def index() -> str:
    page = paginate(service.list_query(current_user.id, request.args.get("q")))
    return render_template("companies/index.html", page=page, q=request.args.get("q", ""))
```

```jinja
{# app/modules/companies/templates/companies/index.html #}
{% extends "layouts/app.html" %}
{% import "components/ui.html" as ui %}
{% block title %}Şirketler{% endblock %}
{% block breadcrumb %}<span aria-current="page">Şirketler</span>{% endblock %}
{% block actions %}{{ ui.button("Şirket ekle", href=url_for("companies.new"), variant="primary", icon="plus") }}{% endblock %}
{% block content %}
  {% call ui.filter_bar(q=q, placeholder="Şirket ara") %}{% endcall %}
  {% if page %}
    {% call ui.data_table(["Ad", "Şehir", "Durum"], caption="Şirketler") %}
      {% for company in page %}
      <tr><td><a href="{{ url_for('companies.detail', id=company.id) }}">{{ company.name }}</a></td>
          <td>{{ company.city or "—" }}</td><td>{{ ui.status_chip("visibility", company.visibility) }}</td></tr>
      {% endfor %}
    {% endcall %}
    {{ ui.pagination(page) }}
  {% else %}
    {{ ui.empty_state("Henüz şirket yok", "İlk şirketinizi ekleyin.", icon="building-2",
                      action_label="Şirket ekle", action_href=url_for("companies.new")) }}
  {% endif %}
{% endblock %}
```

- Her uç varsayılan olarak oturum ister. Açık uç için `@public` (`app.web`) kullanılır; `@bp.get` satırının
  **altına** yazılır. Yalnız yöneticiler için `@admin_required`.
- Kenar çubuğu ve komut paleti, ucu kayıtlı olmayan bağlantıları gizler (hata vermez). Bugün modüllerin
  `NAV`/`COMMANDS` tanımlarındaki bütün uçlar kayıtlıdır; yeni bir girdi eklerken ucunu da yazın, yoksa bağlantı
  sessizce görünmez.
- Durum değiştiren uçlar yalnız POST kabul eder; her formda `{{ form.hidden_tag() }}` ya da
  `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">` bulunur. HTMX istekleri belirteci
  `app.js` sayesinde başlıkta taşır.
- Satır içi `<script>`, `on...=` özniteliği ve veriyle `innerHTML` yasaktır (CSP `script-src 'self'`).
  Davranış `static/js/` içindeki modüllere, veri `data-*` özniteliklerine yazılır.
- Şablon blokları: `title`, `head`, `breadcrumb`, `actions`, `tabs`, `sidebar`, `content`, `scripts` (bölüm 6.3).
  Şablon değişkenleri: `current_user`, `current_module`, `active_nav`, `is_admin`, `ui_theme`, `ui_density`,
  `registration_mode`, `app_name`, `nav`, `nav_url`, `endpoint_exists`, `status_meta`, `status_choices`,
  `STATUS_META`, `is_htmx`.
- Süzgeçler: `dt` (`"datetime"|"date"|"time"|"long"|"full"|"iso"`), `dt_iso`, `reltime`,
  `number` (`1234.5|number(1)` → `1.234,5`), `percent` (`0.42|percent` → `%42`, `21|percent(50)` → `%42`).

### 3.2 Form ve `ui.field`

```python
from app.core.forms import BaseForm, EmailAddress, collapse_ws, none_if_empty, strip

class CompanyForm(BaseForm):
    name = StringField("Şirket adı", validators=[DataRequired(), Length(max=200)], filters=[collapse_ws])
    email = StringField("E-posta", validators=[Optional(), EmailAddress()], filters=[strip],
                        description="İlk iletişim adresi.")
    city = StringField("Şehir", filters=[strip, none_if_empty])
```

```jinja
<form method="post" novalidate>
  {{ form.hidden_tag() }}
  {{ ui.field(form.name) }}
  {{ ui.field(form.email, help="Boş bırakabilirsiniz.") }}
  {{ ui.button("Kaydet", type="submit", variant="primary") }}
</form>
```

```python
@bp.route("/new", methods=["GET", "POST"])
def new() -> Response | tuple[str, int] | str:
    form = CompanyForm()
    if form.validate_on_submit():
        company = service.create_company(current_user.id, name=form.name.data, city=form.city.data)
        flash("Şirket eklendi.", "success")
        return redirect(url_for("companies.detail", id=company.id))
    return render_template("companies/form.html", form=form), (400 if form.is_submitted() else 200)
```

Doğrulama iletileri Türkçedir (`Bu alan zorunludur.`). `form.first_error()` ilk iletiyi verir.

### 3.3 Kiracı yalıtımı

Sahipli modeller **yalnız** `core.tenancy` yardımcılarıyla sorgulanır; `db.session.get(Model, id)` ile kullanıcı
verisi okunmaz. İstek içinde `user_id` verilmezse `current_user` kullanılır; istek dışında (görev, CLI) açıkça
verilmelidir. Görev ve periyodik iş içinde `user_id` vermeden çağırmak `immediate` kipte de `RuntimeError`
verir ("Görev içinde user_id açıkça verilmelidir."); böylece hata testte yakalanır, yalnız işçi sürecinde çıkmaz.

```python
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, owned_ids, visible

stmt = owned(Company, user_id).where(Company.city == "İzmir").order_by(Company.name)
company = get_owned_or_404(Company, company_id, user_id)        # başkasının kaydı -> 404
shared = get_visible_or_404(Company, company_id, user_id)       # kendi kaydı ya da yayınlanmış kayıt
jobs = db.session.scalars(visible(JobPosting, user_id))         # kendi + ortak katalog (owner_user_id boş)
ids = owned_ids(Company, form_ids, user_id)                     # toplu işlemde yabancı kimlikleri ayıklar
```

Başka kullanıcının kaydına erişim 403 değil **404** döndürür (varlığı da sızdırılmaz).

### 3.4 Servis ve `DomainError`

Servisler arayüz üretmez, `request` okumaz; `user_id` ilk parametredir. Kural ihlalinde `DomainError`
fırlatılır: hata işleyici iletiyi sayfa, HTMX parçası (`#toast-region`) ya da JSON
(`{"ok": false, "error", "code"}`) olarak döndürür.

```python
def rename_company(user_id: int, company_id: int, name: str) -> Company:
    company = get_owned_or_404(Company, company_id, user_id)
    name_norm = normalize_company_name(name)
    if not name_norm:
        raise DomainError("Şirket adı boş olamaz.", code="company_name_empty")
    clash = db.session.scalar(
        owned(Company, user_id).where(Company.name_norm == name_norm, Company.id != company.id)
    )
    if clash is not None:
        raise DomainError("Bu adla başka bir şirket var.", code="company_duplicate", status_code=409)
    company.name, company.name_norm = normalize_ws(name), name_norm
    db.session.commit()
    return company
```

`NotFoundError` (404) ve `PermissionDeniedError` (403) hazır alt türlerdir. Denetim kaydı:
`audit.record("company.renamed", user_id=..., target_type="company", target_id=...)` (çağıranın işlemine katılır).

### 3.5 Arka plan görevi ve günlük

2 saniyeyi aşabilecek her iş (ağ isteği, toplu gönderim, içe aktarma, PDF) görevdir.

```python
# app/modules/companies/tasks.py — gövde modül düzeyinde tanımlanır
def import_companies(ctx: TaskContext, rows: list[dict], owner_id: int) -> None:
    for index, row in enumerate(rows, start=1):
        ctx.check_cancelled()                    # ya da: if ctx.cancelled: break
        service.upsert_company(owner_id, row)
        ctx.progress(index, len(rows))
    ctx.log(f"{len(rows)} satır işlendi.")       # level: "info" | "warn" | "error"
    ctx.result["imported"] = len(rows)

# rota
run = start_task(current_user.id, "companies.import", "Şirket içe aktarma", tasks.import_companies,
                 rows=rows, owner_id=current_user.id)
return redirect(url_for("system.task_detail", run_id=run.id))
```

```jinja
{{ ui.task_log(run) }}   {# çalışırken iki saniyede bir kendini yeniler, bitince durur #}
```

- Parametreler serileştirilebilir olmalı (kimlik, metin, sayı, liste, sözlük); ORM nesnesi verilmez.
  Parametre adı olarak `user_id`, `kind`, `title`, `fn` kullanılamaz (`ctx.user_id` zaten vardır).
- `start_task` açık oturumu **commit eder**. Görev ayrı bir uygulama bağlamında ve ayrı oturumda çalışır:
  yalnız commit edilmiş veriyi görür. `ctx.log` ve `ctx.progress` de commit eder.
- `DomainError` iletisi kullanıcıya gösterilir; diğer hatalar `Beklenmeyen hata: <Tür>` olarak kaydedilir ve
  ayrıntı günlüğe yazılır. Görevin commit etmediği yazmalar geri alınır.
- Durumlar: `queued → running → done | failed | cancelled`. İptal: `request_cancel(run_id, user_id)`.
- Kapalı hesap adına iş çalışmaz: sıradaki iş sahibi etkin değilse başlamadan `cancelled` olur, süren işte
  `ctx.cancelled` True döner. Hesabı kapatan kod ayrıca `cancel_user_runs(user_id)` çağırır. Bu yüzden döngüler
  her adımda `ctx.cancelled` denetlemelidir (özellikle e-posta gönderenler).
- Görev gövdesi ve çağırdığı servisler kimliği `ctx.user_id` ile açıkça verir: `owned(Company, ctx.user_id)`.
  `owned(Company)` görev içinde hata verir (bkz. 3.3).
- İşçi süreci yeniden başlarsa yarıda kalan `running` kayıtları açılışta başarısız sayılır; 6 saattir
  güncellenmeyen kayıtları `system.fail_stale_task_runs` periyodik işi kapatır (aynı modülün
  `purge_deleted_user_files` işi silinmiş hesaplardan diskte kalan klasörleri 12 saatte bir temizler). Uzun işler arada `ctx.progress`
  ya da `ctx.log` çağırmalıdır. Bitmiş bir kayıt yeniden yazılmaz.

Günlük tutmayan basit Huey görevi: `from app.tasks import task` → `@task(retries=2, retry_delay=30)`.

### 3.6 Periyodik iş

```python
# app/modules/outreach/tasks.py
from app.core.tasks import periodic

@periodic(minutes=5)                 # ad: "outreach.send_due"; name="..." ile değiştirilebilir
def send_due() -> None:
    service.send_due_messages()      # uygulama bağlamında, parametresiz çalışır
```

Üretimde Huey tüketicisi zamanı gelince çalıştırır; `TASKS_IMMEDIATE=1` iken yalnız `flask tick`.
Hata veren iş diğerlerini durdurmaz. İş **idempotent** olmalı ve tüm kullanıcılar için çalıştığını unutmamalıdır.

- `minutes` 1440'ı tam bölmelidir (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720, 1440);
  başka değer `ValueError` verir. Zamanlama gece yarısından (UTC) sayılır; günlük iş 00:00 UTC'de çalışır ve
  tüketici o dakikada kapalıysa o günü atlar.
- Önceki tur bitmeden zamanı gelen tur **atlanır** (`run_periodic_job` "skipped" döner); aynı iş iki işçide
  eşzamanlı çalışmaz. Bu yalnız aynı işin kendisiyle çakışmasını önler: gönderim gibi işler satırı yine atomik
  sahiplenmelidir (`UPDATE ... SET status='sending' WHERE id=:id AND status='queued'`, `rowcount` denetimi).
- İş, görev bağlamında çalışır: `tenancy` yardımcılarına `user_id` açıkça verilir.

### 3.7 Olaylar

Modüller birbirinin modeline yazmaz; olay yayar ya da karşı modülün servisini çağırır.

```python
from app.core import events

def on_reply(sender, *, user_id, company_id, **_):          # modül düzeyinde işlev
    service.mark_replied(user_id, company_id)

def init_app(app):                                           # abonelik init_app içinde
    events.subscribe(events.outreach_reply_received, on_reply)

db.session.commit()                                          # önce commit, sonra yay
events.emit(events.application_created, user_id=user_id, application_id=application.id)
```

Sinyaller ve zorunlu alanlar (`events.PAYLOADS`): `outreach_message_sent(user_id, message_id, company_id,
contact_id)`, `outreach_reply_received(user_id, message_id, company_id, reply_at, from_email, subject)`,
`application_created(user_id, application_id)`, `application_stage_changed(user_id, application_id, old, new,
source)`, `job_saved(user_id, job_id)`, `interview_scheduled(user_id, interview_id, application_id)`,
`resume_version_created(user_id, resume_version_id)`. Abone hatası loglanır, oturumu geri alınır; yayan ve
diğer aboneler etkilenmez. Abone kendi işini commit eder.

### 3.8 Yayınlanabilir tür ve kopyalama

Model `PublishableMixin` taşır (`visibility`, `published_at`, `origin_id`, `origin_user_id`, `is_published`).

```python
def clone_company(source: Company, user_id: int) -> Company:
    """Yeni kullanıcı için kopya üretir; özel notlar ve iletişim geçmişi taşınmaz. Commit etmez."""
    copy = Company(user_id=user_id, name=source.name, name_norm=source.name_norm, city=source.city)
    db.session.add(copy)
    db.session.flush()
    return copy

def init_app(app: Flask) -> None:
    register_publishable(
        kind="company", model=Company, label="Şirket", label_plural="Şirketler", icon="building-2",
        title_attr="name", summary_fn=lambda c: c.city or "", detail_endpoint="companies.detail",
        detail_arg="id", clone_fn=clone_company,
    )
```

```jinja
{{ ui.publish_button("company", company) }}  {# sahibine yayınla/kaldır, başkasına "Kendi alanıma kopyala" #}
```

Uçlar hazırdır: `POST /community/<kind>/<id>/{publish,unpublish,clone}`. Servis: `community.service.publish /
unpublish / clone(user_id, kind, record_id)`. Kopya özeldir, `origin_id`/`origin_user_id` otomatik dolar;
kendi kaydını kopyalamak `DomainError(code="clone_own")` verir. Aynı kaydın ikinci kopyası açılmaz, var olan
kopya döner (`force=True` bilerek yeni kopya açar). Kayıt `init_app` içinde yapılır (içe aktarma anında yapılan
kayıt testler arasında kaybolur).

`register_publishable(..., preview_fn=...)` isteğe bağlıdır: `preview_fn(obj) -> [(etiket, düz metin), ...]`
Topluluk önizleme sayfasında, kopyalamadan önce gösterilecek alanları verir (boş değerler atılır; örnek:
`jobs.service.job_preview`, `search_preview`). Yalnız yayınlanması uygun alanlar döndürülür; sahibin notu, gönderim
geçmişi ya da kişisel verisi önizlemeye konmaz. Türe özel onay metni `ui.publish_button(kind, obj,
confirm_message=..., next=...)` ile verilir ve HTMX yer değiştirmesinden sonra da korunur.

### 3.9 Dosya saklama

```python
from app.core import files

stored = files.save_upload(user_id, "attachments", request.files["file"])   # doğrular, rastgele adla yazar
attachment = Attachment(user_id=user_id, filename=stored.filename, stored_name=stored.stored_name,
                        size=stored.size, mime=stored.mime)
path = files.resolve(user_id, "attachments", attachment.stored_name)        # yoksa FileError (404)
return send_file(path, download_name=attachment.filename, as_attachment=True)
files.delete(user_id, "attachments", attachment.stored_name)
pdf = files.save_bytes(user_id, "resume_pdf", pdf_bytes, "cv.pdf")           # uygulamanın ürettiği içerik
```

Dosyalar `DATA_DIR/users/<user_id>/<alan>/<uuid>.<uzantı>` altında durur; veritabanına yalnız `stored_name`
yazılır. Hazır alanlar: `attachments`, `resume_uploads`, `resume_pdf`, `snapshots`, `imports`, `exports`.
Yeni alan: `files.register_area("ad", {".pdf"}, max_bytes=None)` (`init_app` içinde). Uzantı beyaz listede
olmalı ve içerik imzası uzantıyla uyuşmalıdır. Kullanıcının verdiği ad asla yol olarak kullanılmaz.

### 3.10 Kimlik bilgileri, tercihler, kariyer profili

```python
from app.core import credentials, prefs
from app.core.profile import CareerProfile, get_career_profile, set_career_profile

credentials.set_credential(user_id, "zeruh", {"api_key": key})     # şifreli saklanır
secret = credentials.get_credential(user_id, "zeruh")              # dict | None; çözülemezse CredentialError
credentials.set_system_setting("jobs.adzuna", {"app_id": a, "app_key": k})   # sistem düzeyi (yönetici)

prefs.set_pref(user_id, "jobs.last_filter", {"q": "muhasebe"})
last = prefs.get_pref(user_id, "jobs.last_filter", {})

profile = get_career_profile(user_id)        # boş profil geçerlidir; profile.is_complete
profile.skills = ["Splunk", "SIEM"]; set_career_profile(user_id, profile)
```

Bilinen servis adları (`credentials.USER_SERVICES`): `llm` (`provider`, `api_key`, `model_fast`, `model_smart`,
`monthly_budget_usd`), `zeruh`. Sistem anahtarları (`credentials.SYSTEM_SETTING_KEYS`): `jobs.jooble`,
`jobs.adzuna`, `jobs.careerjet`, `jobs.himalayas`, `jobs.reed`, `jobs.recruitee`. Posta parolası `MailAccount.set_password()` / `get_password()` ile şifrelenir. Çözülemeyen değer
**asla** düz metin gibi kullanılmaz: `CryptoError` / `CredentialError` yükselir. Sır değerleri şablona,
günlüğe ve `repr` çıktısına konmaz; gösterim için `crypto.mask_secret(value)`.

Öneri, eşleşme, beceri boşluğu, ön yazı ve mülakat içeriği `CareerProfile`'a göre çalışır. Alanlar:
`domains`, `target_titles`, `seniority`, `skills`, `locations`, `countries`, `workplace_types`,
`employment_types`, `languages`, `salary_min`, `salary_currency`, `exclude_keywords`.

### 3.11 Beceriler

```python
from app.core import skills

hits = skills.extract_skills(job_text, user_id)        # SkillHit(name, domain, matched, start, end, group, count)
names = skills.skill_names(resume_text, user_id)       # yalnız kanonik adlar
if not hits:
    keywords = skills.extract_keywords(job_text, 20)   # sözlük dışı meslekler için istatistiksel yedek
skills.search_skills("muh", limit=10)                  # otomatik tamamlama
```

Sözlük `app/core/skills_data/<alan>.txt` dosyalarındadır (18 alan, yaklaşık 1.500 beceri; biçim
`_README.txt` içinde). Kullanıcının kendi terimleri `Preference "custom_skills"` içindedir:
`["Terim", {"name": "Terim", "aliases": ["eş anlam"]}]`. Yeni beceri eklerken
`skills.dictionary_conflicts() == []` kalmalıdır (test denetler).

### 3.12 Dış istekler (`core.http`)

Uygulamada `requests`/`urllib` doğrudan çağrılmaz.

```python
from app.core import http

data = http.get_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs", params={"content": "true"})
response = http.get(url, headers={"Accept": "text/html"}, timeout=10, max_bytes=2_000_000)
if response.ok:
    html = response.text          # .status_code .headers .content .url .history .json() .raise_for_status()
```

Özel/yerel adresler (yönlendirme sonrası dahil) `BlockedUrlError` verir; ağ hatası `HttpError`, büyük yanıt
`ResponseTooLargeError`. 4xx/5xx yanıt döner, fırlatılmaz. GET için 429/502/503/504'te yeniden dener.
Bağlanılan gerçek adres, istek gönderilmeden önce soket düzeyinde yeniden denetlenir (DNS yeniden bağlama).
Yeniden denemeler ve yönlendirmeler dahil toplam süre `max_seconds` (varsayılan 60) ile sınırlıdır. Şema, ana
makine ya da kapı değişen yönlendirmede `Authorization`/`Cookie` başlıkları ve `auth` düşürülür. `HttpError`
adresi taşımaz ve özgün istisnayı zincirlemez (sorgu dizesindeki API anahtarı loga girmesin); hata iletisine
adresi siz de yazmayın.
Kullanıcının verdiği adresi saklamadan önce `http.is_public_url(url)` ile denetleyin.

```python
@responses.activate
def test_fetch_board(dns):
    responses.get("https://boards.example.com/acme", json={"jobs": []})
    assert service.fetch_board("acme") == []
```

### 3.13 Sayfalama

```python
page = paginate(owned(Company, user_id).order_by(Company.name), default_per_page=25)
# page.items .page .pages .total .per_page .has_prev .has_next .prev_num .next_num .first .last .args
```

`?page=` ve `?per_page=` (en çok 100) istekten okunur; diğer sorgu parametreleri bağlantılarda korunur.
Çok sütunlu seçim için `scalars=False`. Şablonda `{{ ui.pagination(page) }}`. Listeler her zaman sayfalanır.

### 3.14 Durum çipleri

```jinja
{{ ui.status_chip("application_stage", application.stage) }}
{{ ui.pipeline(["saved", "applied", "interview", "offer"], current=application.stage) }}
```

```python
from app.core.enums import STATUS_META, status_choices, status_meta
stage = SelectField("Aşama", choices=status_choices("application_stage"))
status_meta("message", "sent").label        # "Gönderildi"; ayrıca .color ("syn-blue") ve .icon
```

`STATUS_META` anahtarı `(tür, değer)` ikilisidir. Türler: `application_stage`, `message`, `campaign`, `task`,
`verify`, `saved_job`, `workplace`, `visibility`, `job`, `tr_eligible`, `channel`, `reminder_kind`,
`question_category`, `log_level`, `interview_kind`, `interview_outcome`, `employment_type`, `seniority`,
`llm_call`. Durum yalnız renkle değil metin ve ikonla da gösterilir. Yeni durum eklerken enum ve
`STATUS_META` birlikte güncellenir.

### 3.15 Posta ve LLM

```python
from app.integrations import mail
from app.integrations.llm import service as llm

transport = mail.get_transport(account)          # MAIL_BACKEND=smtp değilse her zaman sahte
result = transport.send(mail.OutboundMail(to_email=to, subject=subject, body_text=body))
# MailAuthError | MailTemporaryError (yeniden denenir) | MailPermanentError
replies = mail.get_mailbox(account).search(since=since, from_addresses=[to])

if llm.is_enabled(user_id):
    text = llm.generate_text(user_id, "cover_letter", system, prompt, smart=True).text
    verdict = llm.generate_structured(user_id, "ats", system, prompt, VerdictModel)   # Pydantic modeli
prompt = llm.wrap_untrusted("ilan", job.description_text)     # dış metin veri olarak sarılır
```

LLM isteğe bağlıdır: her özellik LLM olmadan da (kural tabanlı yolla) çalışmalıdır. `LLMDisabled` (ve alt
türü `LLMBudgetExceeded`) yakalanıp kural tabanlı yola düşülür. Sistem istemine `llm.UNTRUSTED_NOTICE` eklenir.
Gerçek SMTP/IMAP taşıyıcıları (`mail/smtp.py`, `mail/imap.py`), LLM sağlayıcıları (`llm/anthropic_provider.py`,
`llm/openai_compat.py`), ATS algılama (`job_sources/detect.py`), ilan kaynakları ve adres doğrulama
(`verification/zeruh.py`) yazılmıştır; testlerde ağ kapalıdır, hepsi sahte/taklit yanıtla sınanır.

Posta kutusu okuma (sahte ve IMAP okuyucu aynı sözleşmeyi uygular):

```python
box = mail.get_mailbox(account)
replies = box.search(since=since, from_addresses=["ik@acme.example", "mailer-daemon"])
alerts = box.search(since=since, from_domains=["ilan.example"], body_bytes=mail.ALERT_BODY_BYTES)
sent = box.search_sent(since=since)            # Gönderilenler; alıcılar `to_emails` içinde
if box.truncated: ...                          # sınır aşıldı, eski iletiler okunmadı
```

- Gönderen süzgeci (`mail.sender_filter` / `SenderFilter.matches`): tam adres (`ad@alan`) **birebir**, adres
  olmayan terim (`mailer-daemon`) **alt dize**, `from_domains` öğesi alan adının **kendisi ve alt alan adları**
  (`acme.example` → `ik@is.acme.example` evet, `ik@notacme.example` hayır). Süzgeç istenip hiçbir öğesi
  geçerli çıkmazsa sonuç boştur (sunucuya bağlanılmaz). `supports_from_terms` iki okuyucuda da `True`'dur.
- `InboundMail.body_text` aktarım kodlaması (base64, quoted-printable) ve karakter kümesi çözülmüş düz metindir;
  yalnız HTML gövdeli iletide HTML'den çıkarılır. `InboundMail.body_html` HTML gövdedir (yoksa `None`);
  dış kaynaklı HTML'dir, şablona `|safe` ile basılmaz, yalnız ayrıştırılır. Varsayılan pencere ileti başına
  4096 bayttır; HTML ayrıştıracak çağıran `body_bytes=mail.ALERT_BODY_BYTES` verir (üst sınır `MAX_BODY_BYTES`).
- SMTP ve IMAP bağlantısında sunucu adı **bir kez** çözülür, adreslerin hepsi genel (iç ağ dışı) olmalıdır ve
  bağlantı o denetlenmiş IP'ye kurulur; TLS el sıkışması ve sertifika doğrulaması sunucu adıyla yapılır
  (`smtp.ensure_public_host(host) -> list[str]`, `open_pinned_socket`, `pinned_class`). Kendi taşıyıcınızı
  yazarsanız `smtplib.SMTP(host)` / `imaplib.IMAP4_SSL(host)` çağrısını doğrudan kullanmayın.

LLM sağlayıcısı yazarken: dosyadaki `register()` işlevi `llm.register_provider("ad", fabrika, default_fast=...,
default_smart=...)` çağırır; dosya adı `llm.service.PROVIDER_MODULES` içindedir ve `create_app`
`load_providers()` ile hepsini kaydeder. `fake` sağlayıcı üretimde (`APP_ENV=production`) kullanılamaz ve
listelenmez.

### 3.16 İlan kaynağı

```python
from app.integrations import job_sources
from app.integrations.job_sources.base import JobQuery, NormalizedJob

class AcmeBoard:
    name, label = "acme_board", "Acme ilan panosu"
    audience, mode = "general", "poll"          # "tech": yalnız teknoloji ilanı veren kaynak
    min_interval_minutes, needs_key, attribution = 60, False, None

    def fetch(self, *, query: JobQuery | None = None, credentials=None, target=None) -> list[NormalizedJob]:
        return [NormalizedJob(source=self.name, source_job_id="42", url="https://...", title="Muhasebe uzmanı")]

PROVIDERS = (AcmeBoard(),)      # app/integrations/job_sources/acme_board.py
```

Dosya adı `job_sources.SOURCE_MODULES` listesine eklenir; `create_app` `job_sources.load_sources()` ile
`PROVIDERS` içindekileri kaydeder (içe aktarma anında kayıt yapılmaz). Testte `job_sources.register(...)` ve
`job_sources.unregister(ad)` doğrudan kullanılabilir.
Genel kaynaklar herkese açılır; `audience="tech"` kaynaklar kullanıcının profiline göre gösterilir.

### 3.17 Palet araması ve durum çubuğu

```python
def search_companies(user_id: int, query: str, limit: int) -> list[SearchResult]:
    rows = db.session.scalars(owned(Company, user_id).where(...).limit(limit))
    return [SearchResult(label=c.name, url=url_for("companies.detail", id=c.id), kind="Şirket") for c in rows]

def init_app(app):
    nav.register_search_provider("companies", search_companies, label="Şirketler", prefix="@")
    nav.register_status_provider("outreach.quota", lambda user_id: StatusItem(
        key="quota", label="Bugün", value="12/40", tone="syn-green", url=url_for("outreach.index")))
```

Sağlayıcılar her istekte çağrılır: ucuz olmalı ve yalnız kullanıcının görebildiği kayıtları döndürmelidir.

## 4. Yardımcı başvurusu

### `app.web`

| İmza | Açıklama |
|---|---|
| `public(view)` | Ucu giriş kapısından muaf tutar |
| `register_public_endpoint(endpoint)` | Aynı muafiyet, uç adıyla |
| `is_public_endpoint(endpoint) -> bool` | |
| `admin_required(view)` | Yönetici değilse 403 |
| `is_htmx() -> bool`, `wants_json() -> bool` | İstek türü |
| `safe_next_url(target, default=None) -> str` | Yalnız yerel yol; değilse `default` ya da `/` |
| `endpoint_exists(endpoint) -> bool`, `nav_url(item) -> str \| None` | Uç kayıtlı değilse `None` |
| `format_number(value, decimals=0)`, `format_percent(value, total=None, decimals=0)` | Türkçe sayı biçimi |
| `flashes_domain_errors(default_endpoint=None, **values)` | Görünüm bezeyicisi: düz form POST'unda `DomainError` çıplak hata sayfası yerine flash iletisi + 303 ile forma dönüş olur. JSON ve HTMX yanıtları değişmez; 401/403/404/405/413/429 hata sayfası olarak kalır |
| `domain_error_redirect(error, default=None) -> Response \| None` | Aynı davranış, elle: `except DomainError as exc: return domain_error_redirect(exc, url_for(...)) or (...)`. Oturumu geri alır |
| `form_error(form, error, field=None) -> int` | Hatayı forma (ya da `field` alanına) ekler, oturumu geri alır, durum kodunu döner: `return render_template(...), form_error(form, exc)`. Alana bağlı olmayan hatalar `form.form_errors` içindedir; şablonda `{% if form.form_errors %}{{ ui.alert(form.form_errors\|join(" "), tone="danger", role="alert", class_="form-error") }}{% endif %}` |
| `form_back_url(default=None) -> str`, `is_plain_form_post() -> bool` | Formun geldiği yerel adres (`next` alanı ya da aynı kökenli Referer); istek düz (JSON/HTMX olmayan) form POST'u mu |
| `BoundedIntegerConverter` | `<int:id>` dönüştürücüsü: 1..`tenancy.MAX_ID` dışındaki kimlik 404 olur (SQLite `OverflowError` yerine). Tüm uçlarda kendiliğinden etkindir |

Bezeyicisiz uçlarda da güvenlik ağı vardır: genel `DomainError` işleyicisi, düz form POST'unda aynı kökenli
Referer ya da güvenli `next` varsa flash + 303 ile geri döner; yoksa eskisi gibi hata sayfası verir.
Jinja süzgeçleri: `tr_capitalize`, `tr_upper`, `tr_lower`, `tr_title` (yerleşik `capitalize` / `title` /
`upper` / `lower` Türkçede `i`/`ı` hatası yapar: "ilan" → "Ilan"; şablonlarda kullanılmaz).

### `app.core.tenancy`

`current_user_id() -> int`, `owned(model, user_id=None) -> Select`, `get_owned_or_404(model, id, user_id=None)`,
`visible(model, user_id=None) -> Select`, `get_visible_or_404(model, id, user_id=None)`,
`is_owner(obj, user_id=None) -> bool`, `owned_ids(model, ids, user_id=None) -> list[int]`,
`MAX_ID` (2**63-1), `to_id(value) -> int | None`, `to_ids(values) -> list[int]`.

Kimlikler her yerde 1..`MAX_ID` aralığında doğrulanır: `get_owned_or_404` / `get_visible_or_404` aralık dışı,
sayı olmayan ya da boş kimlikte 404 verir; `owned_ids` bunları sessizce atar. Formdan ya da sorgu dizgesinden
gelen kimliği kendiniz sorguya koyacaksanız önce `to_id()` / `to_ids()` ile süzün (modülde ayrı bir
"çok büyük sayı" denetimi yazmayın).

### `app.core.search`

SQLite `LIKE` yalnız ASCII harflerde büyük/küçük ayrımını yok sayar ("İZMİR" ile "izmir" eşleşmez). Türkçe
duyarsız, joker karakterleri kaçışlı arama:

`like_pattern(needle, *, prefix=False) -> str` (`%`, `_`, `\` kaçışlı; `LIKE_ESCAPE` ile kullanılır),
`case_variants(needle) -> list[str]`, `text_match(column, needle)` (sütunda Türkçe büyük/küçük biçimlerinin
herhangi biri), `any_text_match(columns, needle)`, `fold_match(column, needle)` (iki taraf da `fold()` edilir:
aksan ve büyük/küçük farkı yok sayılır; SQL işlevi `tr_fold` her SQLite bağlantısında kayıtlıdır).

```python
stmt = owned(Company, user_id).where(search.any_text_match([Company.name, Company.city], q))
```

Çok satırlı tablolarda dizinli `*_norm` sütunu (`fold()` çıktısı) + `like_pattern(fold(q))` daha hızlıdır.

### `app.core.notify`

`notify(user_id, kind, title, body="", url=None, *, commit=False) -> Notification | None`: bildirimi oturuma
ekler. Kullanıcı o türü kapattıysa (`Preference "notifications.muted"`, tür öbeği = `kind`'in noktadan önceki
kısmı) `None` döner ve kayıt oluşmaz. `title` 200 karaktere kesilir; `url` yalnız site içi yol (`/...`) ise
saklanır. Yardımcılar: `wants_notification(user_id, kind)`, `muted_groups(user_id)`, `notification_group(kind)`,
`site_path(endpoint, **values)` (görev bağlamında, istek olmadan yol üretir), `MUTED_PREF_KEY`.

```python
notify(user_id, "jobs.alert", "3 yeni ilan", url=site_path("jobs.index", saved_search=row.id), commit=True)
```

### `app.core.errors`

`DomainError(message_tr, *, code=None, status_code=None)` (`.message`, `.code`, `.status_code=400`),
`NotFoundError` (404), `PermissionDeniedError` (403).

### `app.core.pagination`

`paginate(stmt, *, page=None, per_page=None, default_per_page=25, max_per_page=100, scalars=True) -> Page`,
`page_args(args=None, *, default_per_page=25, max_per_page=100) -> (page, per_page)`,
`Page(items, page, per_page, total, args)` ve `.iter_pages(edge=1, around=2)`.

### `app.core.timeutil`

`utcnow()`, `ensure_utc(value)`, `freeze(moment)`, `unfreeze()`, `frozen(moment)` (bağlam yöneticisi),
`get_timezone(tz=None)`, `is_valid_timezone(name)`, `to_user_tz(value, tz=None)`, `from_user_tz(value, tz=None)`,
`local_today(tz=None) -> date`, `day_bounds(day=None, tz=None) -> (başlangıç, bitiş)`,
`month_bounds(moment=None, tz=None)`, `format_dt(value, tz=None, fmt="datetime")`,
`reltime(value, now=None, tz=None)`, `parse_iso(value) -> datetime | None`,
`SANE_MIN_DAY` (1970-01-01), `SANE_MAX_DAY` (2200-12-31), `is_sane_day(value) -> bool`,
`parse_day(raw) -> date | None` (ISO gün; bozuk ya da makul aralık dışıysa `None`).

`to_user_tz`, `from_user_tz`, `day_bounds`, `month_bounds` uç tarihlerde (`0001-01-01`, `9999-12-31`)
`OverflowError` vermez; sonuç temsil edilebilir sınıra sıkıştırılır. Kullanıcıdan gelen tarih yine de formda
`SaneDate()` ile (ya da `parse_day` ile) sınırlanmalıdır.

`datetime.now()` çağrılmaz. Sütunlar `UTCDateTime` türündedir: dilimsiz değer yazmak hata verir, okunan değer
UTC ve dilimlidir. "Bugün" sınırları kullanıcının dilimine göre `day_bounds(tz=user.timezone)` ile hesaplanır.

### `app.core.text`

`tr_lower`, `tr_upper`, `tr_title`, `tr_capitalize` (yalnız ilk harf), `tr_sort_key(value)` (`sorted(adlar, key=tr_sort_key)`), `normalize_ws`,
`fold(value)` (arama için: `fold("İSTANBUL Şişli") == "istanbul sisli"`), `fold_contains(haystack, needle)`,
`slugify(value, max_length=80)`, `truncate(value, length=120, suffix="…")`, `normalize_email`,
`is_valid_email`, `email_domain`, `is_free_mail`, `is_noreply`, `extract_domain`, `registrable_domain`,
`derive_company_name(domain)`, `normalize_website`, `normalize_company_name`, `initials(value, limit=2)`,
`formula_safe(value)` (CSV / XLSX hücresi: sekme ya da satır başı ile, ya da baştaki boşluklar atlanınca
`= + - @` ile başlayan metnin başına kesme işareti koyar; her dışa aktarım bunu kullanır).

Türkçe metinde `str.lower()` / `str.upper()` kullanılmaz (I/ı, İ/i hatası).

### `app.core.files`

`register_area(name, extensions, max_bytes=None)`, `areas()`, `user_dir(user_id, area=None, *, create=False)`,
`safe_filename(filename, default="dosya")`, `save_upload(user_id, area, upload, *, max_bytes=None) -> StoredFile`,
`save_bytes(user_id, area, data, filename) -> StoredFile`, `resolve(user_id, area, stored_name) -> Path`,
`exists(...)`, `read_bytes(...)`, `delete(...) -> bool`, `delete_user_files(user_id) -> bool` (silinemeyen klasörü
`.silinen-…` adına taşır; diskte artık kaldıysa False, taşınamadıysa `OSError`),
`purge_leftover_user_dirs(known_user_ids) -> int` (`.silinen-…` artıklarını ve kullanıcısı kalmamış kimlik
klasörlerini kaldırır; `system.purge_deleted_user_files` periyodik işi çağırır),
`discard_stale_user_dir(user_id) -> bool` (yeni kullanıcı kimliğinde kalmış klasör), `mime_for(filename)`,
`StoredFile(area, stored_name, filename, size, mime, path)`, `FileError` (`code`: `file_type`,
`file_content_mismatch`, `file_empty`, `file_missing`, `file_too_large`, `file_not_found`).

### `app.core.http`

`fetch(url, *, method="GET", params=None, headers=None, json=None, data=None, auth=None, timeout=..., max_bytes=...,
max_redirects=..., retries=2, allow_private=False, max_seconds=60) -> HttpResponse`, `get(url, **kw)`, `post(url, **kw)`,
`get_json(url, **kw)`, `validate_url(url, *, allow_private=False) -> str`, `is_public_url(url) -> bool`,
`user_agent()`, hatalar: `HttpError` > `BlockedUrlError`, `ResponseTooLargeError`, `HttpStatusError`.

### `app.core.credentials`, `app.core.prefs`, `app.core.profile`

`get_credential(user_id, service) -> dict | None`, `has_credential(user_id, service)`,
`set_credential(user_id, service, payload, *, commit=True)`, `delete_credential(user_id, service, *, commit=True)`,
`get_system_setting(key)`, `set_system_setting(key, value, *, commit=True)`, `delete_system_setting(key, *, commit=True)`,
`CredentialError`.
`get_pref(user_id, key, default=None)`, `set_pref(user_id, key, value, *, commit=True)`, `delete_pref(user_id, key, *, commit=True)`.
`CareerProfile`, `get_career_profile(user_id)`, `set_career_profile(user_id, profile)`.

### `app.core.skills`

`extract_skills(text, user_id=None, *, all_occurrences=False) -> list[SkillHit]`, `skill_names(text, user_id=None)`,
`canonical(name)`, `domain_of(name)`, `domain_label(domain)`, `all_skills(domain=None)`,
`search_skills(query, limit=20, domain=None)`, `extract_keywords(text, limit=30)`, `dictionary_conflicts()`,
`DOMAINS` (anahtar → Türkçe etiket), `CUSTOM_PREFERENCE_KEY`.

### `app.core.events`

`subscribe(signal, receiver)`, `emit(signal, **payload) -> int`, `SIGNALS`, `PAYLOADS` ve sinyal nesneleri.

### `app.core.tasks` ve `app.tasks`

`start_task(user_id, kind, title, fn, **params) -> TaskRun`, `TaskContext` (`.run_id`, `.user_id`, `.result`,
`.log(message, level="info")`, `.progress(current, total=None)`, `.cancelled`, `.check_cancelled()`),
`TaskCancelled`, `request_cancel(run_id, user_id) -> bool`, `cancel_user_runs(user_id, *, commit=True) -> int`,
`active_runs(user_id, limit=5)`,
`fail_stale_runs(max_age_hours=6)`, `fail_interrupted_runs()` (işçi açılışında), `periodic(minutes, name=None)`
(`minutes` 1440'ı bölmeli), `periodic_jobs()`, `run_periodic_once(names=None) -> dict`,
`run_periodic_job(job) -> "ok" | "skipped" | "error: ..."`, `periodic_lock_name(job_name)`,
`execute_run(run_id, fn_ref, params)`.
`app.tasks`: `huey`, `task(**huey_kwargs)`, `with_app_context(fn)` (bağlamı "görev içi" olarak işaretler).

### `app.core.nav`

`NavEntry(key, label, icon, endpoint, group="general", order=100, links=(), admin_only=False, in_activity_bar=True,
parent=None, mobile_tab=None, shortcut=None)`; kümeler: `general`, `discover`, `apply`, `outreach`, `bottom`.
`NavLink(label, endpoint, icon=None, kwargs={}, match=(), admin_only=False)`.
`Command(id, label, endpoint=None, kwargs={}, group="Git", icon=None, shortcut=None, keywords=(), method="GET",
confirm=None, action=None, admin_only=False)`; kümeler: `Git`, `Oluştur`, `Outreach`, `Görünüm`, `Hesap`.
`SearchResult(label, url, kind, icon=None, detail=None)`,
`StatusItem(key, label, value=None, icon=None, tone="syn-gray", url=None, title=None)`.
`register_nav`, `register_command`, `register_commands`,
`register_search_provider(key, fn, *, label, prefix=None, icon=None)`,
`register_status_provider(key, fn, *, order=100)`, `nav_entries(is_admin=False)`, `nav_groups`, `mobile_tabs`,
`mobile_more`, `get_nav(key)`, `active_entry(module_key)`, `sidebar_links(module_key, is_admin=False)`,
`commands(is_admin=False)`, `search_providers(prefix=None)`, `search_prefixes()`, `status_providers()`, `reset()`.

### `app.core.forms`, `app.core.audit`

`BaseForm` (`.first_error()`), `EmailAddress(message=...)`, süzgeçler `strip`, `collapse_ws`, `none_if_empty`,
`SaneDate(message=None, *, min_day=None, max_day=None)` (`DateField` / `DateTimeField` doğrulayıcısı: 1970-2200
dışını "Tarih 1970 ile 2200 yılları arasında olmalı." iletisiyle reddeder; boş değer geçer, zorunluluk için
`DataRequired` ekleyin).
`audit.record(action, *, user_id=None, target_type=None, target_id=None, ip=None, data=None, commit=False)`.

### `app.db`

`Base`, `UTCDateTime`, `enum_column(enum_cls, **kw)`, `json_dict(**kw)`, `json_list(**kw)`, `TimestampMixin`,
`OwnedMixin` (`user_id`), `PublishableMixin`, `short_repr(obj, *fields)`. `json_dict`/`json_list` sütunlarında
**üst düzey** yerinde değişiklik izlenir (`run.log.append(satir)`, `resume.data["basics"] = {...}`); **iç içe**
değişiklik izlenmez ve sessizce kaybolur (`resume.data["basics"]["name"] = "..."`). İç içe değiştirirken ya yeni
nesne atayın (`resume.data = {**resume.data, "basics": yeni}`) ya da
`sqlalchemy.orm.attributes.flag_modified(resume, "data")` çağırın. `Preference.value` hiç izlenmez; `prefs.set_pref`
kullanın. Modeller `from app.models import Company` biçiminde
içe aktarılır. Şema değişikliği sözleşmede (`ARCHITECTURE.md` bölüm 6) yoksa yapılmaz.

### `app.security`

`crypto`: `encrypt_text(plaintext, purpose, *, secret=None)`, `decrypt_text(token, purpose, *, secret=None)`,
`encrypt_json`, `decrypt_json`, `derive_key(purpose, secret=None) -> bytes`, `mask_secret(value, visible=4)`,
`CryptoError`. `purpose` aynı sırrın başka alanda kullanılmasını önler.
`ratelimit`: `check(ip, email) -> ThrottleState(allowed, retry_after, soft)`, `record(ip, email, success)`,
`purge(now=None) -> int`. `soft=True`: yalnız e-posta anahtarı kilitli (dağıtık deneme); `auth.service.authenticate`
parolayı yine doğrular ve doğruysa girişe izin verir, böylece başkası hesabı sahibine kapatamaz.
Girişsiz eylemler için (IP başına; aynı tablo, e-posta sütununda `#eylem`): `check_action(ip, action) ->
ThrottleState`, `record_action(ip, action, success=False)`. Açık kayıt (`"register"`) ve parola sıfırlama
(`"reset"`) bunu kullanır; `auth.service.throttle_action(ip, action)` sınır aşılmışsa `ActionThrottled` (429)
fırlatır.
`headers.CONTENT_SECURITY_POLICY`: sözleşmedeki politika (`base-uri`, `form-action`, `frame-ancestors`,
`object-src` dahil). Çıkış (`auth.logout`) `User.rotate_session_nonce()` ile kullanıcının **tüm** oturumlarını kapatır.

### `app.integrations`

`mail`: `get_transport(mail_account)`, `get_mailbox(mail_account)`, `account_config(mail_account)`, `fake_state()`,
`OutboundMail`, `InboundMail`, `MailAttachment`, `MailAccountConfig`, `SendResult`, `MailTransport`,
`MailboxReader` (`search(*, since=None, from_addresses=None, query=None, limit=500, from_domains=None,
body_bytes=None)`, `search_sent(*, since=None, limit=2000)`, `supports_from_terms`, `truncated`),
`SenderFilter`, `sender_filter(from_addresses, from_domains)`, `clean_term`, `clean_domain`, `ALERT_BODY_BYTES`,
`MAX_BODY_BYTES`, `MailError` > `MailAuthError`, `MailTemporaryError`, `MailPermanentError`.
`InboundMail`: `uid`, `from_email`, `from_name`, `to_emails`, `subject`, `date`, `message_id`, `in_reply_to`, `references`,
`body_text`, `body_html`, `headers`.
`llm.service`: `is_enabled(user_id)`, `generate_text(user_id, feature, system, prompt, *, smart=False,
max_tokens=2000) -> LLMText`, `generate_structured(user_id, feature, system, prompt, schema, *, smart=False,
max_tokens=2000)`, `wrap_untrusted(label, text)`, `UNTRUSTED_NOTICE`, `month_spend(user_id)`,
`monthly_budget(user_id)`, `register_provider(name, factory, *, default_fast="", default_smart="",
needs_key=True, label="")`, `providers()`, `load_providers()`, `PROVIDER_MODULES`, `fake_state()`; hatalar `LLMError`, `LLMDisabled`, `LLMBudgetExceeded`.
`job_sources`: `register(provider)`, `get(name)`, `list_providers(audience=None, mode=None)`, `unregister(name)`,
`load_sources()`, `SOURCE_MODULES`, `NormalizedJob`, `JobQuery`, `JobProvider`; `job_sources.detect.detect_ats(url, *,
html=None) -> AtsMatch | None`.
`verification.zeruh`: `verify_email(api_key, email, *, timeout=10.0) -> VerifyResult`; anahtar boşsa ağa
çıkmadan `ZeruhAuthError` verir.

### Modüller arası servisler

Hazır: `auth.service` (`create_user`, `set_password`, `authenticate`, `create_invite`, `get_usable_invite`,
`register`, `validate_password`, `get_user_by_email`, `check_password_reset(token, ip) -> User`,
`reset_password(token, new_password, ip) -> User`, `throttle_action(ip, action)`), `community.service`
(`publish`, `unpublish`, `clone(user_id, kind, record_id, *, force=False)` [aynı kaydın ikinci kopyası açılmaz,
var olan döner; `force=True` bilerek yeni kopya açar], `published_counts`), `community.registry`
(`register_publishable`, `get_kind`, `kinds`, `kind_of`).

Parola sıfırlama: yönetici `admin.service.issue_password_reset(actor_id, user_id)` ile 24 saat geçerli, tek
kullanımlık belirteç üretir; kullanıcı girişsiz `GET/POST /auth/reset/<token>` (`auth.reset_password`) ucunda
yeni parolasını belirler. Geçersiz belirteç 404'tür ve IP başına sayılır (5 denemeden sonra 429).

Aşağıdaki servisler yazılmıştır; imzaları sözleşmedir (başka modüller bu imzayla çağırır):
`jobs.service.job_requirements(job) -> dict`,
`jobs.ingest.upsert_jobs(jobs, owner_user_id=None, *, board_id=None) -> IngestStats`,
`applications.service.create_application(user_id, *, title, company_id=None, job_id=None, channel="other",
stage="saved", **fields)`, `change_stage(user_id, application_id, new_stage, source="manual", note=None)`,
`add_event(user_id, application_id, kind, data=None, source="manual", occurred_at=None)`,
`get_or_create_for_outreach(user_id, company_id)`, `create_snapshot(user_id, application_id)`,
`cv.service.resume_plain_text(data)`, `resume_skills(data)`, `create_version(user_id, resume_id, label=None)`,
`render_pdf(user_id, resume_version_id) -> Path`, `default_resume(user_id)`. Tam liste (şirketler, hatırlatmalar,
ön yazı, ayarlar, bildirim) `docs/ARCHITECTURE.md` bölüm 8'dedir.

Modüller arası çağrı kuralları:

- Başka modülün adı doğrudan çağrılır; `getattr(..., None)` ile "varsa çağır" yedeği yazılmaz. Modül bu adları
  kendi `bridge.py` dosyasında toplar (`cover_letters.bridge.CONTRACT` listesi testle doğrulanır).
- Bildirim yalnız `core.notify.notify(...)` ile yazılır; `Notification(...)` kurmak yasaktır
  (`tests/modules/settings/test_service.py` başka yazıcı bulursa kırılır). `factories.make_notification` satırı
  doğrudan ekler ve sessize alma tercihine bakmaz; sessize almayı sınarken `notify` kullanın.
- Yeni `start_task(kind=...)` türü `admin.service.TASK_KIND_LABELS` içine eklenir (yönetici listesi başlığı değil
  bu etiketi gösterir).
- Yeni CV ve ön yazının dili `settings.service.document_language(user_id)` değeridir
  (`cv.service.create_resume` / `cover_letters.service.create_letter` `language=None` iken bunu kullanır).
- "Yapay zekâyı açın" bağlantıları `settings.service.AI_SETTINGS_ENDPOINT` / `AI_SETTINGS_ANCHOR` ile kurulur.
- LLM özellik adları: `cv_import`, `ats_analysis`, `cover_letter`, `outreach_intro`, `interview_questions`,
  `interview_company_summary`, `connection_test`. Saniyeler sürebilen LLM çağrısı (`personalise_snippet` dahil)
  istek içinde değil görevde yapılır.
- ATS kural kimlikleri: `ATS-001`–`ATS-012` biçim ve içerik, `ATS-020`–`ATS-026` ilanla karşılaştırma.
- Yönetimdeki ilan kaynağı anahtar adları (`API_KEY` gibi) ASCII tanımlayıcıdır ve bilerek `str.upper()` ile
  yazılır; `tr_upper` "APİ_KEY" üretirdi.
- İlan e-posta uyarılarından gelen ilanlar (`jobs.ingest.OWNER_ONLY_SOURCES`) yalnız sahibine yazılır.

### Arayüz makroları (`components/ui.html`) ve `static/js/app.js`

Makro başvurusu, `data-*` öznitelikleri, JS dışa aktarımları ve ikon adları **bölüm 6**'dadır. Hepsinin canlı
örneği `/system/styleguide` sayfasındadır (hesap menüsü → "Bileşen kılavuzu"; canlıda yalnız yöneticiye görünür,
koşul `web.developer_pages_visible()`).

## 5. Metin kuralları

- Kullanıcıya görünen her metin Türkçedir, doğru Türkçe karakterlerle ve cümle düzeniyle yazılır
  ("Şirket ekle", "Şirket Ekle" değil). Tanımlayıcılar İngilizcedir.
- `Company.tech_stack` alanının etiketi "Araçlar ve teknolojiler", `Question.category=technical` etiketi
  "Alan bilgisi"dir. Örnek veri ve yer tutucu metinlerde tek bir mesleğe yaslanmayın.
- Yorum ve belge dizgileri kısa ve Türkçedir; yalnız açık olmayan bir nedeni açıklamak için yazılır.

## 6. Tasarım sistemi ("Workbench")

Ekranlar hazır parçalarla kurulur: `components/ui.html` makroları, `static/css/tokens.css` değişkenleri ve
`static/js/app.js` davranışları. Canlı örnekler ve her makronun çağrısı `/system/styleguide` sayfasındadır
(hesap menüsü → "Bileşen kılavuzu"; `APP_ENV=production` iken yalnız yöneticinin menüsünde; beş sekme: Temeller, Bileşenler, Tablo ve form, Workbench, Veri gösterimi).

Kurallar:

- Şablon **renk ve ölçü seçmez**. Durumlar `ui.status_chip` ile (`STATUS_META`), tonlar adla verilir:
  `blue`, `cyan`, `green`, `yellow`, `orange`, `red`, `purple`, `gray`. Yeni stil gerekiyorsa
  `static/css/modules/<ad>.css` yazılır ve yalnız `tokens.css` değişkenleri kullanılır (`var(--sp-16)`,
  `var(--bg-2)`, `var(--syn-green)`); renk ya da `px`/`rem` sabiti yazılmaz (test bunu denetler).
- Satır içi `<script>`, `on...=` özniteliği ve veriyle `innerHTML` yoktur. Davranış `data-*` özniteliğiyle
  bağlanır (6.2); modüle özgü davranış `static/js/modules/<ad>.js` dosyasına yazılır.
- Anlam yalnız renkle verilmez: durum çipinde ikon + metin, fark listesinde glif, grafikte tablo bulunur.
- Eş aralıklı yazı yalnız **veri** içindir (sayı, tarih, kimlik, e-posta, günlük, çip). Okuma metni sans yazılır.
- Örnek ve yer tutucu metinler tek bir mesleğe yaslanmaz (kılavuzdaki örnekler: hemşire, muhasebe uzmanı,
  öğretmen, siber güvenlik uzmanı, lojistik planlama uzmanı, geliştirici).

### 6.1 Makro başvurusu

```jinja
{% import "components/ui.html" as ui %}
```

Gövde alan makrolar `{% call ui.x(...) %}...{% endcall %}` ile çağrılır. İkinci bir bölge (kart başlığı
eylemleri, modal alt bilgisi) `{% set parca %}...{% endset %}` ile hazırlanıp parametre olarak verilir.
Sözlük öğelerinde `items`, `values`, `keys`, `get` adları anahtar olarak kullanılmaz (Jinja bunları sözlük
yöntemi sayar). Aşağıda **G** sütunu makronun gövde alıp almadığını gösterir.

**İkon, düğme, çip**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.icon(name, label=None, class_="", size=None)` | | Sprite ikonu (adlar: 6.5). `label` verilirse okunur, yoksa süstür. `size`: `sm`, `lg`, `xl`, `2xl`. `{{ ui.icon("send") }}` |
| `ui.button(label, href=None, variant="secondary", icon=None, type="button", size=None, disabled=False, attrs={}, loading=False, icon_only=False, icon_end=None, class_="")` | | `href` varsa `<a>`, yoksa `<button>`. `variant`: `primary`, `secondary`, `ghost`, `danger`. `size`: `sm`, `lg`. `icon_only=True` etiketi yalnız ekran okuyucuya ve ipucuna verir. `attrs` ek özniteliklerdir. `{{ ui.button("Şirket ekle", href=url_for("companies.new"), variant="primary", icon="plus") }}` |
| `ui.copy_button(text=None, target=None, label="Kopyala", icon_only=True, variant="ghost", size="sm")` | | Panoya kopyalar ve sonucu bildirir. `text` doğrudan değer, `target` içeriği kopyalanacak öğenin seçicisi. `{{ ui.copy_button(text=invite_url) }}` |
| `ui.status_chip(kind, value, label=None, class_="")` | | Renk + ikon + Türkçe etiket `STATUS_META`'dan gelir. `{{ ui.status_chip("application_stage", application.stage) }}` |
| `ui.chip(label, tone="gray", icon=None, href=None, count=None, active=False, mono=False, class_="", attrs={})` | | Genel çip; `href` verilirse süzgeç bağlantısıdır (`active` → `aria-current`). `{{ ui.chip("Uzaktan", tone="green", icon="globe") }}` |
| `ui.tag(label, tone="gray", href=None)` | | Kullanıcının verdiği etiket: renkli nokta + metin. `{{ ui.tag(tag.name, tone=tag.color) }}` |
| `ui.skill_chip(name, state=None, href=None, title=None)` | | Beceri / anahtar sözcük çipi. `state`: `match` (+), `missing` (−), `partial` (~). `{{ ui.skill_chip("Bordro", state="missing") }}` |
| `ui.chip_group(chips, label="Süzgeçler")` | | Bağlantı çipleri; dar ekranda yatay kayar. Öğe: `{"label", "href", "count", "active", "icon", "tone"}`. `{{ ui.chip_group([{"label": "Tümü", "href": "?", "count": 33, "active": True}], label="Aşama") }}` |

**Form**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.csrf()` | | Gizli CSRF alanı (FlaskForm varsa `form.hidden_tag()` yeterlidir). `<form method="post">{{ ui.csrf() }}...</form>` |
| `ui.field(field, help=None, attrs={}, label=None, switch=False, mono=False, reveal=True, hide_label=False, class_="")` | | WTForms alanı: etiket + denetim + yardım + hata (`aria-describedby`, `aria-invalid`, etikette "(zorunlu)"). Türler: metin, e-posta, sayı, tarih, select, çoklu select, textarea, onay kutusu, anahtar (`switch=True`), radyo grubu, dosya, parola (göster/gizle; `reveal=False` kapatır). `mono=True` veri alanı. `{{ ui.field(form.notes, attrs={"rows": 6}) }}` |
| `ui.form_actions(sticky=False, class_="")` | ✓ | Eylem satırı; birincil eylem başta. `sticky=True` uzun formda alta yapışır. `{% call ui.form_actions() %}{{ ui.button("Kaydet", type="submit", variant="primary") }}{{ ui.spacer() }}{{ ui.button("Sil", variant="danger") }}{% endcall %}` |
| `ui.spacer()` | | Esnek satırda sonraki öğeleri karşı uca iter (yıkıcı düğmeyi ayırmak için). |

**Sayfa iskeleti**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.page_header(title, subtitle=None, overline=None)` | ✓ | Sayfanın `<h1>` başlığı; gövde sağdaki eylemlerdir. `{% call ui.page_header("Şirketler", subtitle="Takip ettiğiniz kurumlar") %}{% endcall %}` |
| `ui.breadcrumb(crumbs)` | | `breadcrumb` bloğunun içeriği; son öğe geçerli sayfa. `{{ ui.breadcrumb([{"label": "Şirketler", "href": url_for("companies.index")}, {"label": company.name}]) }}` |
| `ui.card(title=None, subtitle=None, id=None, class_="", actions=None, flush=False, overline=False, level=2)` | ✓ | Bölüm kartı. `actions` başlığın sağına yerleşir; `flush=True` gövde boşluğunu kaldırır (tablo, `list-rows`); `level` başlık düzeyi (2-4). `{% call ui.card("Son başvurular") %}...{% endcall %}` |
| `ui.stat(label, value, hint=None, icon=None, tone=None, href=None, trend=None)` | | Gösterge kutusu. `trend`: `up`, `down`. `<div class="grid-cards">` içinde kullanılır. `{{ ui.stat("Aktif başvuru", 18, hint="3 mülakat planlı", icon="kanban") }}` |
| `ui.empty_state(title, message=None, icon=None, action_label=None, action_href=None, action_icon="plus", compact=False)` | ✓ | Boş durum: başlık + bir cümle + birincil eylem; gövde ek eylemdir. `{{ ui.empty_state("Henüz şirket yok", "İlk şirketinizi ekleyin.", icon="building-2", action_label="Şirket ekle", action_href=url_for("companies.new")) }}` |
| `ui.alert(message=None, tone="info", title=None, icon=None, role=None, class_="")` | ✓ | Sayfa içi bilgi kutusu. `tone`: `info`, `success`, `warning`, `danger`. Yeni beliren hata için `role="alert"`. `{{ ui.alert("Posta hesabı doğrulanmadı.", tone="warning", title="Bağlantı eksik") }}` |
| `ui.avatar(name, size=None, label=None)` | | Baş harfli avatar (Türkçe büyük harf). `size`: `sm`, `lg`. `{{ ui.avatar(current_user.label) }}` |
| `ui.time(value, mode="relative", class_="")` | | `<time>`. `mode`: `relative` (kendiliğinden güncellenir), `datetime`, `date`, `time`. `{{ ui.time(application.applied_at) }}` |
| `ui.kbd(keys)` | | `{{ ui.kbd("g p") }}` → `<kbd>g</kbd> <kbd>p</kbd>` |
| `ui.skeleton(lines=3)` | | Yükleme iskeleti; kapsayıcıya `aria-busy="true"` verin. |

**Sekme, tablo, süzgeç, toplu eylem**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.tabs(tab_items, active=None, label="Sekmeler")` | | Editör sekmesi görünümünde gezinme (gerçek bağlantılar). Öğe: `{"key", "label", "href", "count", "icon", "dirty"}`. Sayfanın `tabs` bloğuna konursa yol satırının altında sabit durur. `{{ ui.tabs([{"key": "overview", "label": "Özet", "href": "..."}], active="overview") }}` |
| `ui.data_table(columns, caption=None, id=None, class_="", cards=True, selectable=False, sticky=False)` | ✓ | Veri tablosu; gövde `<tr>` satırlarıdır. `columns`: metin ya da `{"label", "class", "numeric", "low", "hidden", "sort_href", "sort_dir", "width"}`. 768 px altında satırlar karta dönüşür (`cards=False` kapatır). Ayrıntı aşağıda. |
| `ui.row_select(value, label, name="ids", checked=False)` | | Seçim hücresi (`selectable=True` tabloda her satırın ilk hücresi). Kutu 16 px'tir, tıklama alanı etiketle 32 px'e (mobilde 44 px) büyür. Mobilde "tümünü seç" ve sıralama bağlantıları kartların üstünde görünür kalır. `{{ ui.row_select(company.id, company.name) }}` |
| `ui.pagination(page, endpoint=None, params=None)` | | `core.pagination.Page` bağlantıları; diğer sorgu parametreleri korunur, tek sayfada hiçbir şey çizmez. `{{ ui.pagination(page) }}` |
| `ui.filter_bar(action=None, q=None, placeholder="Ara", label="Ara", chips=None, syntax_hint=None, name="q", id="filter-q", submit_label="Uygula")` | ✓ | Arama + süzgeç (GET formu). `/` arama kutusuna odaklanır. `chips`: `ui.chip_group` öğeleri. Gövde ek denetimlerdir. `{% call ui.filter_bar(q=q, placeholder="Şirket ara") %}<select name="city" class="form-select" aria-label="Şehir" data-autosubmit>...</select>{% endcall %}` |
| `ui.bulk_bar(noun="kayıt")` | ✓ | Toplu eylem çubuğu: seçim varken görünür, sayıyı canlı bölgede okur. `data-select-scope` kapsayıcısının içinde olmalıdır. `{% call ui.bulk_bar(noun="şirket") %}{{ ui.button("Sil", type="submit", variant="danger", attrs={"data-confirm": "{count} şirket silinecek."}) }}{% endcall %}` |
| `ui.dropdown(label, menu_items=None, icon=None, variant="ghost", size=None, align="end", icon_only=False, class_="")` | ✓ | Açılır menü. Öğe: `{"label", "href", "icon", "post", "confirm", "danger", "disabled", "attrs"}`, `{"divider": True}` ya da `{"header": "Başlık"}`; `post` CSRF'li form gönderir. Gövde verilirse menü içeriği odur. `{{ ui.dropdown("Eylemler", [{"label": "Düzenle", "href": "...", "icon": "pencil"}], icon="ellipsis", icon_only=True) }}` |

Tablo, toplu seçimle birlikte:

```jinja
<form method="post" action="{{ url_for('companies.bulk') }}" data-select-scope>
  {{ ui.csrf() }}
  {% call ui.data_table([{"label": "Şirket"}, {"label": "Şehir", "low": True}, {"label": "Kişi", "numeric": True},
                         "Durum", {"label": "Eylemler", "hidden": True}], caption="Şirketler", selectable=True) %}
    {% for company in page %}
    <tr>
      {{ ui.row_select(company.id, company.name) }}
      <td class="cell-primary"><a href="{{ url_for('companies.detail', id=company.id) }}">{{ company.name }}</a></td>
      <td class="col-low">{{ company.city or "—" }}</td>
      <td class="num">{{ company.contact_count|number }}</td>
      <td>{{ ui.status_chip("visibility", company.visibility) }}</td>
      <td class="cell-actions">{{ ui.dropdown("Eylemler", menu, icon="ellipsis", icon_only=True) }}</td>
    </tr>
    {% endfor %}
  {% endcall %}
  {% call ui.bulk_bar(noun="şirket") %}
    {{ ui.button("Sil", type="submit", variant="danger", icon="trash-2",
                 attrs={"data-confirm": "{count} şirket silinecek.", "data-confirm-danger": ""}) }}
  {% endcall %}
</form>
{{ ui.pagination(page) }}
```

Sütun anahtarları: `numeric` sağa hizalı eş aralıklı rakam; `low` 992 px altında gizlenir (hücreye de `col-low`
verin); `hidden` başlığı yalnız ekran okuyucuya okutur; `sort_href` + `sort_dir` (`asc`, `desc`, `None`)
sıralama bağlantısı ve `aria-sort` üretir. Hücre sınıfları: `cell-primary` (mobil kartın başlığı),
`cell-actions` (kartın sağ üstü), `cell-wide` (kartta tam genişlik), `col-low`, `num`, `mono`. Mobil kartta
hücre etiketi sütun başlığından gelir (`app.js` `data-label` ekler); elle bir şey yazmak gerekmez.

**Katmanlar ve bildirim**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.modal(id, title, size=None, footer=None)` | ✓ | `<dialog>`: odak içeride kalır, Esc ve arka plan kapatır, odak tetikleyiciye döner. `size`: `sm`, `lg`. Açan `data-dialog-open="id"`, kapatan `data-dialog-close`. `{% call ui.modal("yeni-not", "Yeni not") %}...{% endcall %}` |
| `ui.drawer(id, title, footer=None)` | ✓ | Sağdan açılan panel (mobilde alt sayfa). `{% call ui.drawer("basvuru-ozeti", "Başvuru özeti") %}...{% endcall %}` |
| `ui.sheet(id, title)` | ✓ | Alttan açılan sayfa (mobil menü, aşama seçimi); geniş ekranda dar modal. `{% call ui.sheet("asama-sec", "Aşamayı değiştir") %}...{% endcall %}` |
| `ui.confirm(message, title=None, danger=False, label=None)` | | Onay **öznitelikleri** üretir (form, gönder düğmesi, bağlantı ya da HTMX öğesine). `<button type="submit" class="btn btn-danger" {{ ui.confirm("3 kişi kalıcı olarak silinecek.", title="Kişileri sil", danger=True, label="Sil") }}>Sil</button>` |
| `ui.toast(message, tone="info", action_label=None, action_href=None)` | | Bildirim satırı (sunucu parçalarında). `tone`: `info`, `success`, `warning`, `danger`; hata ve eylem (`action_label`) taşıyan bildirim kendiliğinden kapanmaz. Sayfada `flash()` ya da JS `toast()` kullanın. `{{ ui.toast("Kaydedildi.", tone="success") }}` |
| `ui.toast_region()` | | Bildirim alanı ve `flash()` iletileri; `base.html` bir kez çizer, sayfalar çağırmaz. |

**Workbench bileşenleri**

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.task_log(run, poll=True)` | | `TaskRun` terminal günlüğü; çalışırken 2 saniyede bir yenilenir, bitince durur. Düğmeler: Duraklat, Yalnız hatalar, Kopyala, İptal et. Odaklanabilir öğelerin `id`'si sabittir (`task-log-<id>-pause` ...); yenilemede klavye odağı korunur. `{{ ui.task_log(run) }}` |
| `ui.diff_list(diff_items, summary=True, label="Fark listesi")` | | Sol olukta glif (+ − ~). `kind`: `match`, `missing`, `partial` (eşleşme) ya da `add`, `remove`, `change`, `same` (sürüm farkı). Öğe: `{"kind", "text", "detail", "action": {"label", "href" ya da "post", "icon"}}`. `{{ ui.diff_list([{"kind": "missing", "text": "ISO 27001"}], label="İlan ile CV karşılaştırması") }}` |
| `ui.lint_list(lint_items, label="Bulgular")` | | Denetim bulguları. `level`: `error`, `warn`, `info`, `ok`. Öğe: `{"level", "message", "detail", "ref", "fix": {"label", "href" ya da "post"}}`. `{{ ui.lint_list([{"level": "warn", "ref": "ATS-012", "message": "3 madde ölçülebilir sonuç içermiyor"}]) }}` |
| `ui.pipeline(stages, current=None, counts=None, kind="application_stage", compact=False, outcome=None, label="Aşamalar")` | | Aşama hattı. `outcome`: `stalled` (yanıt bekleniyor), `failed` (olumsuz). `counts` panoda aşama başına sayı; `compact=True` liste satırı için mini sürüm. `{{ ui.pipeline(["saved", "applied", "interview", "offer"], current=application.stage) }}` |
| `ui.timeline(events, label="Zaman çizelgesi")` | | Öğe: `{"at", "title", "body", "icon", "tone", "url", "source"}`. `{{ ui.timeline([{"at": event.occurred_at, "title": "Mülakat planlandı", "icon": "calendar", "tone": "purple"}]) }}` |
| `ui.progress(value, max=100, label="İlerleme", text=None, tone=None, size=None, show_value=True)` | | `<progress>`. `text` verilmezse yüzde gösterilir. `tone`: `blue`, `green`, `yellow`, `red`. `size`: `sm`. `{{ ui.progress(37, 50, label="Bugünkü gönderim", text="37 / 50") }}` |
| `ui.key_value(rows, label="Ayarlar")` | | `.env` görünümlü ayar satırları. Öğe: `{"key", "value", "hint", "secret", "href", "action_label", "status": (tür, değer)}`. Gizli değer **maskeli** verilir (`crypto.mask_secret`). `{{ ui.key_value([{"key": "SMTP_SUNUCU", "value": account.smtp_host, "hint": "Giden posta sunucusu"}]) }}` |
| `ui.meta_list(pairs, inline=False)` | | Etiket-değer listesi. Öğe: `(etiket, değer)` ya da `{"label", "value", "mono", "href"}`. `{{ ui.meta_list([("Tür", run.kind), ("Oluşturulma", run.created_at\|dt)]) }}` |
| `ui.code_block(text, mode="read", title=None, name=None, id=None, label=None, rows=12, variables=None, copy=True, attrs={})` | | Şablon metni; `{{degisken}}` yer tutucuları vurgulanır. `mode`: `read` (sans, 70 karakter), `source` (eş aralıklı, satır numaralı), `edit` (`<textarea>`; `variables=[("sirket", "Şirket adı")]` düğmeleri imlece ekler). `{{ ui.code_block(template.body, mode="source", title="Şablon gövdesi") }}` |
| `ui.publish_button(kind, obj, next=None, confirm_message=None)` | | Sahibine "Yayınla" / "Yayından kaldır", başkasının yayınlanmış kaydında "Kendi alanıma kopyala". `confirm_message`: yayınlama onayında gösterilecek, türe özgü metin (neyin paylaşılıp neyin paylaşılmadığı); verilmezse genel metin. `{{ ui.publish_button("company", company) }}` |
**Grafikler** (CSS ile çizilir; her biri gerçek bir tablo ya da metin karşılığı taşır)

| Makro | G | Parametreler ve örnek |
|---|---|---|
| `ui.heatmap(days, label="Etkinlik", unit="etkinlik", header=None)` | | `days`: tarihe göre sıralı `{"date": date, "count": int}` listesi (boş günler dahil). Ekran okuyucu tablosunun sütun başlığı `header`, verilmezse `unit`'in Türkçe kurallarıyla büyütülmüş hâlidir ("ilan" → "İlan"). `{{ ui.heatmap(days, label="Son 12 haftanın etkinliği") }}` |
| `ui.bar_list(rows, caption, label_header="Ad", value_header="Sayı", show_caption=False)` | | Yatay çubuk listesi. Öğe: `{"label", "value", "display", "tone", "href"}`. `{{ ui.bar_list([{"label": "İlan", "value": 18, "tone": "blue"}], caption="Kanala göre başvurular") }}` |
| `ui.funnel(stages, caption, show_caption=False)` | | Huni: aşama sayısı ve bir öncekinden geçiş oranı. Öğe: `{"label", "value", "tone"}`. `{{ ui.funnel([{"label": "Kaydedildi", "value": 40}, {"label": "Başvuruldu", "value": 24, "tone": "blue"}], caption="Başvuru hattı dönüşümü") }}` |

### 6.2 Davranış öznitelikleri (`data-*`)

`app.js` her sayfada yüklüdür; aşağıdaki öznitelikler betik yazmadan çalışır. HTMX ile sonradan gelen
içerikte de geçerlidir.

| Öznitelik | Nerede | Ne yapar |
|---|---|---|
| `data-confirm="ileti"` | form, gönder düğmesi, bağlantı, `hx-*` öğesi | Onay penceresi açar; onaylanınca eylem sürer. Ek: `data-confirm-title`, `data-confirm-label`, `data-confirm-danger` (kırmızı düğme, odak "Vazgeç"te). İletideki `{count}` seçili kayıt sayısıyla değişir. `ui.confirm(...)` bunları üretir. |
| `data-dialog-open="id"` / `data-dialog-close` | düğme | `ui.modal`, `ui.drawer`, `ui.sheet` açar / içindeki katmanı kapatır |
| `data-palette-open` | düğme | Komut paletini açar (Ctrl/Cmd+K ile aynı) |
| `data-select-scope` | form ya da kapsayıcı | Toplu seçim alanı; içinde `ui.data_table(selectable=True)`, `ui.row_select`, `ui.bulk_bar` bulunur. Shift ile tıklama aralığı seçer. |
| `data-shortcut="n"` | düğme, bağlantı | Tek tuşlu kısayol: `n` (yeni), `e` (düzenle), `g x` (bölüme git; NAV kendisi ekler). `data-shortcut="save"` Ctrl/Cmd+S ile tetiklenir (yoksa odaktaki POST formu gönderilir). Desteklenen değerler yalnız bunlardır: `n`, `e`, `save`, `g <harf>`; `s`, `mod+s` gibi başka değerler hiçbir tuşa bağlanmaz (tam liste `static/js/core/shortcuts.js` başındadır). |
| `data-shortcut-row="e"` | satır içindeki bağlantı | `j`/`k` ile seçili satırdayken `e` bu öğeyi açar |
| `data-row` | liste öğesi | Tablo dışındaki listeleri `j`/`k`/`Enter`/`x` gezinmesine katar (tablolar kendiliğinden katılır; `Enter` satırdaki ilk bağlantıyı açar) |
| `data-autosubmit` | select, onay kutusu, radyo | Değer değişince formunu gönderir (süzgeçler) |
| `data-toggle-target="#secici"` | düğme, onay kutusu, radyo | Hedefi gösterir/gizler (`hidden`); `aria-expanded` güncellenir |
| `data-copy="metin"` / `data-copy-target="#secici"` | düğme | Panoya kopyalar ve bildirir (`ui.copy_button`) |
| `data-insert-text` + `data-insert-target` | düğme | Metni hedef `<textarea>`da imlecin olduğu yere ekler |
| `data-toggle-pref="theme"` / `"density"` | düğme | Tercihi değiştirir ve kaydeder |
| `data-set-pref="theme:light"` | düğme | Tercihi belirli değere ayarlar (`theme:dark`, `density:compact`, `density:comfortable`) |
| `data-shortcuts-toggle` | onay kutusu | Tek tuşlu kısayolları açar/kapatır (tercih anahtarı `shortcuts`) |
| `data-sidebar-toggle` | düğme | Bağlam kenar çubuğunu daraltır/açar (çerez `kw_sidebar`) |
| `data-password-toggle` | düğme | Yanındaki parola alanını gösterir/gizler (`ui.field` kendisi ekler) |
| `data-no-loading` | form | Gönderimde düğmenin bekleme durumuna geçmesini kapatır (dosya indiren formlar) |
| `data-reltime` | `<time datetime>` | Göreli zamanı dakikada bir günceller (`ui.time` kendisi ekler) |
| `data-toast-close` | düğme | İçinde bulunduğu bildirimi kapatır |

Klavye: Ctrl/Cmd+K palet, Ctrl/Cmd+S kaydet, `/` arama, `?` kısayol yardımı, `g` + harf bölüme git, `n` yeni,
`e` düzenle, `j`/`k` satır, `Enter` aç, `x` seç. Tek tuşlu olanlar yazı alanında ve açık katman varken çalışmaz;
kullanıcı kısayol penceresinden hepsini kapatabilir. Palette `>` yalnız komutları, `@` şirket ve kişileri,
`#` başvuru ve ilanları arar; `?` yardımı gösterir.

Modül betiği ve stili:

```jinja
{% block head %}<link rel="stylesheet" href="{{ url_for('static', filename='css/modules/applications.css') }}">{% endblock %}
{% block scripts %}<script type="module" src="{{ url_for('static', filename='js/modules/applications.js') }}"></script>{% endblock %}
```

```js
// app/static/js/modules/applications.js
import { api, toast, confirmDialog, onContent } from "../app.js";

onContent((root) => {                       // sayfa yüklenince ve her HTMX takasından sonra, yeni içerikle
  for (const board of root.querySelectorAll("[data-board]")) bind(board);
});

async function move(card, stage) {
  const result = await api.post(card.dataset.moveUrl, { stage });   // CSRF başlığı eklenir
  if (result.ok) toast("Aşama güncellendi.", "success");
  else toast(result.error, "danger");
}
```

`app.js` dışa aktarımları:

| Ad | Açıklama |
|---|---|
| `api.post(url, data={}, {signal})`, `api.get(url, params={}, {signal})` | JSON isteği. Hata fırlatmaz: `{ok: true, ...}` ya da `{ok: false, error, code}` döner; 401'de giriş sayfasına yönlendirir |
| `toast(message, tone="info", {actionLabel, actionHref})` | Bildirim. `tone`: `info`, `success`, `warning`, `danger` (hata ve `actionLabel` verilen bildirim kapanmaz; diğerleri 6-10 saniyede kapanır) |
| `confirmDialog(message, {title, label, danger}) -> Promise<boolean>` | Onay penceresi |
| `openDialog(target)`, `closeDialog(target)` | Katmanı açar / kapatır (`target`: kimlik ya da `<dialog>` öğesi) |
| `announce(message, {assertive})` | Ekran okuyucuya duyurur (`aria-live`) |
| `onContent(hook)` | `hook(root)`: ilk yüklemede `document`, HTMX takasından sonra yeni parça ile çağrılır |
| `el(tag, props, ...children)`, `icon(name, {size, className, label})` | Güvenli DOM kurucuları (`innerHTML` yerine) |
| `setPreference(key, value)` | `theme`, `density`, `shortcuts` tercihini uygular ve kaydeder |
| `copyText(text)`, `relativeTime(date)`, `selectedCount(scope)`, `csrfToken()`, `openPalette(prefill="")`, `askConfirm(element)` | Yardımcılar |

HTMX: CSRF başlığı kendiliğinden eklenir; hata yanıtları bildirime dönüşür; 401 giriş sayfasına yönlendirir;
gönderen düğme istek boyunca bekleme durumundadır. Sunucu bildirim göstermek için
`HX-Trigger: {"toast": {"message": "Kaydedildi.", "tone": "success"}}` başlığını döndürebilir. Yükleme
göstergesi için öğeye `class="htmx-indicator"` verin. `hx-on`, `hx-vals="js:..."` ve `hx-trigger` süzgeç
ifadeleri (`[...]`) kullanılamaz (`allowEval` kapalıdır); koşul gerekiyorsa modül betiğinde yazılır.

### 6.3 Yerleşim, bloklar ve yardımcı sınıflar

`layouts/app.html` blokları:

| Blok | İçerik |
|---|---|
| `title` | Sekme başlığı ve mobil üst çubuk başlığı |
| `breadcrumb` | Yol satırı (`ui.breadcrumb(...)`) |
| `actions` | Yol satırının sağındaki sayfa eylemleri (tek birincil düğme) |
| `tabs` | `ui.tabs(...)`; yol satırının altında sabit sekme şeridi |
| `sidebar` | Bağlam kenar çubuğu. Blok yazılmazsa NAV girdisinin `links` listesi çizilir; liste de blok da boşsa çubuk hiç çizilmez |
| `content` | Sayfa gövdesi (kayan tek alan) |
| `head`, `scripts` | Modül stili ve betiği |

Geniş ekranda kabuk sabittir ve yalnız `content` alanı kayar; 768 px altında üst çubuk + alt sekme çubuğu
("Pano, İlanlar, Başvurular, Outreach, Daha fazla") görünür ve belge kayar. Kenar çubuğu bağlantıları mobilde
yatay çip şeridine dönüşür. Giriş/kayıt sayfaları `layouts/auth.html` kullanır (`content` bloğu, `.auth-card`).

Yardımcı sınıflar: `stack` (dikey aralıklı), `cluster` (yatay, sarmalı), `grid-cards` (gösterge ve kart
ızgarası), `grid-2` (iki sütun; mobilde tek), `list-rows` (kart içinde ayraçlı satırlar), `prose` (uzun okuma
metni, 70 karakter), `mono`, `num` (sağa hizalı rakam), `overline` (eş aralıklı üst etiket), `text-muted`,
`text-secondary`, `visually-hidden`, `no-print`, `btn-block`, `btn-solid` (dolu tehlike düğmesi; yalnız onayda).

Kendi kaydırma alanınızı (`overflow: auto`) tanımlarsanız `position: relative` de verin; aksi halde içindeki
`visually-hidden` öğeler belgenin kaydırma alanını büyütür ve kabuk kayar.

Çerezler ve tercihler: `kw_sidebar` (`open`, `collapsed`; kenar çubuğu), `kw_theme` (giriş sayfasının teması).
Tema ve yoğunluk kullanıcı kaydında, tek tuşlu kısayol tercihi `prefs` içinde `ui.shortcuts` anahtarında durur;
üçü de `POST /system/prefs` (`key`: `theme`, `density`, `shortcuts`) ile değişir.

### 6.4 Gömülü kitaplıklar

Çalışma anında CDN yoktur; sürümler, kaynaklar, lisanslar ve SHA-256 özetleri `app/static/vendor/VERSIONS.md`
dosyasındadır. `base.html` Bootstrap (CSS + paket JS) ile HTMX'i yükler. **SortableJS** yalnız gereken
sayfada, modül betiğinden önce yüklenir:

```jinja
{% block scripts %}
<script src="{{ url_for('static', filename='vendor/sortable/Sortable.min.js') }}" defer></script>
<script type="module" src="{{ url_for('static', filename='js/modules/applications.js') }}"></script>
{% endblock %}
```

```js
window.Sortable.create(list, { animation: 150, handle: "[data-drag-handle]", onEnd: (event) => save(event) });
```

Sürüklemenin klavye karşılığı her zaman bulunmalıdır (ör. "Aşamayı değiştir" menüsü ya da yukarı/aşağı düğmeleri).

### 6.5 İkonlar

İkonlar tek bir sprite dosyasındadır (`app/static/icons/sprite.svg`, Lucide). `ui.icon("ad")`, makroların
`icon=` parametreleri, `NAV`/`COMMANDS` ve `STATUS_META` bu adları kullanır; listede olmayan ad boş çizilir ve
`tests/foundation/test_design_system.py` hata verir.

Yeni ikon eklemek: adı (https://lucide.dev/icons adresindeki ad) `app/static/icons/icons.txt` dosyasına ve
aşağıdaki listeye ekleyin, sonra sprite'ı yeniden üretin:

```bash
npm pack lucide-static@1.96.0 --pack-destination /tmp/lucide && tar -xzf /tmp/lucide/*.tgz -C /tmp/lucide
.venv/bin/python -I scripts/build_icon_sprite.py /tmp/lucide/package/icons
```

Sprite'taki 302 ikon (gruplar `icons.txt` ile aynıdır):

**Gezinme ve düzen** (47): `menu`, `x`, `chevron-down`, `chevron-up`, `chevron-left`, `chevron-right`, `chevrons-left`, `chevrons-right`, `chevrons-up-down`, `arrow-left`, `arrow-right`, `arrow-up`, `arrow-down`, `arrow-up-right`, `arrow-left-right`, `arrow-up-down`, `arrow-down-up`, `corner-up-right`, `corner-down-right`, `external-link`, `house`, `panel-left`, `panel-left-close`, `panel-left-open`, `panel-right`, `ellipsis`, `ellipsis-vertical`, `grip-vertical`, `search`, `command`, `keyboard`, `layout-dashboard`, `layout-grid`, `layout-list`, `list`, `list-checks`, `list-todo`, `list-ordered`, `list-filter`, `kanban`, `columns-3`, `rows-2`, `rows-3`, `table`, `table-2`, `maximize-2`, `minimize-2`

**Eylemler** (60): `plus`, `minus`, `check`, `check-check`, `pencil`, `pencil-line`, `pen-line`, `square-pen`, `trash-2`, `copy`, `clipboard`, `clipboard-check`, `clipboard-list`, `save`, `download`, `upload`, `import`, `share-2`, `link`, `link-2`, `unlink`, `refresh-cw`, `rotate-ccw`, `undo-2`, `redo-2`, `repeat`, `play`, `pause`, `square`, `square-check`, `skip-forward`, `power`, `log-in`, `log-out`, `filter`, `sliders-horizontal`, `settings`, `settings-2`, `eye`, `eye-off`, `lock`, `lock-open`, `star`, `bookmark`, `bookmark-check`, `pin`, `flag`, `tag`, `tags`, `archive`, `archive-restore`, `send`, `reply`, `forward`, `wand-sparkles`, `sparkles`, `zap`, `scan-search`, `target`, `rocket`

**Dosya ve belge** (29): `file`, `file-text`, `file-plus`, `file-pen`, `file-check`, `file-x`, `file-stack`, `file-diff`, `file-code`, `file-json`, `file-spreadsheet`, `file-signature`, `file-search`, `file-down`, `file-up`, `files`, `folder`, `folder-open`, `folder-plus`, `paperclip`, `image`, `scroll-text`, `notebook-pen`, `sticky-note`, `book-open`, `library`, `newspaper`, `quote`, `text`

**Posta ve iletişim** (19): `mail`, `mail-plus`, `mail-open`, `mail-check`, `mail-x`, `mail-search`, `mails`, `inbox`, `at-sign`, `message-square`, `messages-square`, `message-circle`, `phone`, `video`, `bell`, `bell-off`, `bell-ring`, `rss`, `megaphone`

**Takvim ve zaman** (12): `calendar`, `calendar-clock`, `calendar-check`, `calendar-plus`, `calendar-range`, `calendar-days`, `clock`, `clock-4`, `alarm-clock`, `timer`, `hourglass`, `history`

**Durum** (35): `circle`, `circle-dot`, `circle-check`, `circle-x`, `circle-alert`, `circle-help`, `circle-slash`, `circle-off`, `circle-ellipsis`, `circle-plus`, `circle-minus`, `circle-dashed`, `triangle-alert`, `octagon-alert`, `info`, `ban`, `loader`, `loader-circle`, `badge`, `badge-check`, `badge-alert`, `shield`, `shield-check`, `shield-alert`, `thumbs-up`, `thumbs-down`, `party-popper`, `signal`, `signal-low`, `signal-medium`, `signal-high`, `activity`, `trending-up`, `trending-down`, `gauge`

**Kişi ve kurum** (25): `user`, `users`, `user-plus`, `user-check`, `user-x`, `user-cog`, `contact`, `id-card`, `building`, `building-2`, `briefcase`, `briefcase-business`, `graduation-cap`, `award`, `trophy`, `handshake`, `landmark`, `factory`, `store`, `stethoscope`, `scale`, `pen-tool`, `presentation`, `wrench`, `hammer`

**Konum** (8): `map-pin`, `map-pin-check`, `map-pin-off`, `map`, `globe`, `navigation`, `compass`, `plane`

**Veri ve grafik** (12): `chart-column`, `chart-bar`, `chart-line`, `chart-pie`, `chart-no-axes-column`, `database`, `hash`, `percent`, `banknote`, `wallet`, `coins`, `calculator`

**Workbench teması (yalnız görsel dil; etiketlerde jargon kullanılmaz)** (44): `terminal`, `square-terminal`, `git-branch`, `git-commit-horizontal`, `git-merge`, `git-pull-request`, `git-compare`, `git-fork`, `diff`, `braces`, `brackets`, `code`, `code-xml`, `bug`, `cpu`, `server`, `hard-drive`, `cloud`, `cloud-upload`, `cloud-download`, `key`, `key-round`, `plug`, `plug-zap`, `webhook`, `workflow`, `package`, `box`, `boxes`, `layers`, `puzzle`, `bot`, `brain`, `fingerprint`, `scan`, `qr-code`, `binary`, `regex`, `variable`, `monitor`, `smartphone`, `laptop`, `network`, `radar`

**Görünüm ve çeşitli** (11): `sun`, `moon`, `sun-moon`, `palette`, `contrast`, `languages`, `type`, `heart`, `lightbulb`, `life-buoy`, `milestone`
