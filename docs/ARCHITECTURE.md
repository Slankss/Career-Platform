# Mimari sözleşme

Bu belge kariyer platformunun bağlayıcı mimari sözleşmesidir. Her modül bu belgedeki
adlara, sınırlara ve kurallara uyar. Tasarım dili için `docs/DESIGN.md`, kaynak
araştırmaları için `docs/research/` okunur.

## 1. Ürün ve kapsam

Her meslekten iş arayanlar için iş arama ve başvuru platformu. Çok kullanıcılıdır: her kullanıcının
verisi yalnızca kendisine görünür; bir kayıt **yayınlanırsa** (publish) tüm kullanıcılar
onu salt-okunur görür ve kendi alanına kopyalayabilir.

**Meslekten bağımsızlık (bağlayıcı):** İlk iki kullanıcı bir siber güvenlik uzmanı ve bir yazılımcıdır;
platform sonradan başka mesleklere de açılacaktır. "Workbench" yazılımcı teması yalnızca görsel dildir.

- Hiçbir metin, varsayılan değer, örnek ya da kural kullanıcının yazılımcı olduğunu varsaymaz
  ("kod", "repo", "stack" gibi sözcükler arayüz metninde meslek varsayımı olarak kullanılmaz).
- Kullanıcının alanı, hedef unvanları, kıdemi, becerileri, konum ve çalışma biçimi tercihleri
  **kariyer profilinde** tutulur (`core/profile.py`, bkz. bölüm 8). İlan önerisi, eşleşme, beceri boşluğu,
  ön yazı ve mülakat içeriği bu profile göre çalışır; sabit kodlu "yazılım" filtresi yoktur.
- Beceri sözlüğü alanlara ayrılmıştır (`core/skills.py`): yazılım, siber güvenlik, veri/yapay zekâ,
  bulut/altyapı, tasarım, ürün/proje, pazarlama, satış, finans/muhasebe, insan kaynakları, hukuk,
  operasyon/lojistik, mühendislik (yazılım dışı), sağlık, eğitim, genel yetkinlikler, diller ve
  **sertifikalar** (CISSP, OSCP, PMP, CFA, ISO 27001 LA vb.). Kullanıcı kendi terimlerini ekleyebilir.
  Sözlükte olmayan alanlar için istatistiksel anahtar sözcük çıkarımı yedek olarak çalışır.
- İlan kaynaklarında genel kaynaklar (ATS panoları, Jooble, Careerjet, Adzuna, e-posta uyarıları, yapıştırma)
  birinci sınıftır; yalnız teknoloji ilanı veren kaynaklar `audience="tech"` ile işaretlenir ve kullanıcının
  profiline göre açılıp kapanır.
- CV şablonları ve bölümleri mesleğe göre uyarlanabilir (sertifikalar, projeler, yayınlar, portföy isteğe bağlı).
- `Company.tech_stack` arayüzde "Araçlar ve teknolojiler", `Question.category = technical` "Alan bilgisi" olarak adlandırılır.

Modüller: Pano, Şirketler, Outreach (toplu e-posta + yanıt takibi), İlanlar, Başvurular,
CV, ATS denetimi, Ön yazı, Mülakat, Hatırlatmalar, Topluluk (yayınlananlar), Ayarlar, Yönetim.

## 2. Teknoloji

| Katman | Seçim |
|---|---|
| Dil / çatı | Python 3.12+ (yerelde 3.14), Flask 3.1 |
| Veri | SQLite (WAL, foreign_keys=ON, busy_timeout), Flask-SQLAlchemy 3.1 + SQLAlchemy 2.x, Flask-Migrate (Alembic) |
| Kimlik | Flask-Login, werkzeug scrypt hash, Flask-WTF (CSRFProtect + FlaskForm) |
| Arka plan | Huey (`SqliteHuey`), ayrı tüketici süreci; test/geliştirmede `immediate` kipi |
| Doğrulama | Pydantic 2 (entegrasyon ve LLM şemaları) |
| Ön yüz | Sunucu taraflı Jinja2, HTMX 2.x, Bootstrap 5.3 (depoda), vanilya ES modülleri. Alpine yok. Derleme adımı yok. |
| Belgeler | pypdf, pdfplumber, python-docx, typst (PDF), openpyxl (pandas yok) |
| Diğer | requests, nh3 (HTML temizleme), rapidfuzz, icalendar, trafilatura, cryptography |
| Sunum | gunicorn (web) + huey_consumer (worker), Docker Compose |
| Araçlar | uv, ruff, pytest |

Yerel ortam: depo kökünde `.venv` (uv ile). Komutlar: `.venv/bin/python -m pytest`,
`.venv/bin/ruff check`, `.venv/bin/flask --app wsgi ...`.

## 3. Dizin yapısı

```
wsgi.py                      # app = create_app()
pyproject.toml, requirements.txt, Dockerfile, docker-compose.yml, .env-example
migrations/                  # Alembic: env.py + versions/0001_baslangic.py (tek başlangıç göçü; FTS5 dizini dahil)
app/
  __init__.py                # create_app(config=None): eklentiler, blueprint'ler, hata sayfaları
  config.py                  # Config / TestConfig: ortam değişkenleri YALNIZ burada okunur
  extensions.py              # db, migrate, login_manager, csrf
  db.py                      # UTCDateTime, TimestampMixin, OwnedMixin, PublishableMixin
  cli.py                     # flask users|invites ..., flask tick, flask init-db (+ Flask-Migrate: flask db ...),
                             # flask legacy-import run (eski aracın verisini bir hesaba aktarır)
  legacy_import/             # source.py (eski SQLite'ı salt-okunur okur) importer.py (servislerle yazar) report.py (özet)
  security/                  # crypto.py (Fernet/HKDF), ratelimit.py, headers.py (CSP), mfa.py (TOTP)
  core/                      # text.py, timeutil.py, tenancy.py, pagination.py, events.py, enums.py, errors.py, profile.py,
                             # tasks.py, files.py, credentials.py, skills.py, http.py, nav.py
  models/                    # user.py system.py company.py outreach.py job.py application.py
                             # reminder.py cv.py cover_letter.py interview.py  (+ __init__ hepsini içe aktarır)
  integrations/
    mail/        base.py (Protocol + FakeTransport) smtp.py imap.py
    verification/ zeruh.py
    llm/         base.py fake.py service.py anthropic_provider.py openai_compat.py claude_cli.py
    job_sources/ base.py (NormalizedJob, JobProvider) registry.py detect.py + kaynak başına bir dosya
  tasks/__init__.py          # huey örneği, uygulama bağlamı sarmalayıcısı, periyodik kayıt
  modules/<ad>/              # __init__.py (bp, init_app, NAV, COMMANDS) routes.py forms.py
                             # service.py tasks.py templates/<ad>/*.html
  templates/                 # base.html, layouts/, components/*.html (makrolar), errors/
  static/                    # css/tokens.css css/app.css css/modules/<ad>.css
                             # js/app.js js/modules/<ad>.js vendor/ fonts/ icons/sprite.svg
tests/                       # conftest.py factories.py foundation/ modules/<ad>/
```

Modül adları (blueprint adı = klasör adı): `auth`, `dashboard`, `companies`, `outreach`,
`jobs`, `applications`, `cv`, `ats`, `cover_letters`, `interviews`, `reminders`,
`community`, `settings`, `admin`, `system`.

**Eski veri aktarımı (`app/legacy_import`).** `flask legacy-import run --db ESKİ.db --user E-POSTA [--dry-run]
[--uploads KLASÖR] [--timezone DİLİM] [--verbose]` eski tek kullanıcılı aracın verisini var olan bir hesaba
aktarır. Blueprint değildir, arayüzü yoktur; eski aracın kodunu içe aktarmaz (eski kod depodan kaldırıldı, git geçmişinde durur). Bağlayıcı kurallar:

- Kaynak `mode=ro` + `PRAGMA query_only` ile açılır, hiçbir koşulda yazılmaz; eski şema sürümlerinde eksik tablo
  ve sütunlar varsayılanla okunur. Yeni platformun veritabanı ve eski şemaya benzemeyen dosya reddedilir.
- Yazma yeni modüllerin servisleriyle ve hedef kullanıcının `user_id` değeriyle yapılır. Servisler kendi içinde
  commit ettiği için aktarım boyunca oturumun `commit`'i `flush`'a çevrilir (`importer._deferred_commits`): tek
  işlem, hata ya da `--dry-run` durumunda tam geri alma (diske yazılan ek dosyaları dahil). Bir servis içeride
  `rollback` çağırırsa aktarım bütünüyle iptal edilir.
- Eşleme: eski `contacts.name` grubu → `Company` (kimlik: `companies.service.find_company`), satır → `Contact`
  (normalleştirilmiş e-posta), `mail_templates`/`attachments`/`tags` → `MailTemplate`/`Attachment`/`Tag`
  (ek dosyası yalnız `--uploads` içinden, `core.files` ile kopyalanır), `status='sent'|'failed'` satır →
  `OutreachMessage` (`source="legacy"`, `campaign_id` boş, özgün `sent_at`/`replied_at`; kalıcı anahtar
  `smtp_message_id = "legacy-import:" + sha256(adres)`), yazılmış şirket → `get_or_create_for_outreach` başvurusu
  (aşama doğrudan yazılır; `change_stage` çağrılmaz, hatırlatma ve bildirim oluşmaz), `mail_variants` → adres
  önekleri, `settings` → parolasız `MailAccount`. Bekleyen satırlar yalnız kişi olur; hiçbir ileti `queued`
  yazılmaz, kampanya, görev ya da zamanlama oluşturulmaz.
- **Sır aktarılmaz:** `smtp_password` sütunu hiç okunmaz (eski anahtar yönetimi güvenilir değildir ve eski parola
  git geçmişinde açığa çıkmıştır; iptal edilip ayarlardan yenisi girilir). Çıktı `--verbose` verilmedikçe adres
  ve ad içermez.

## 4. Katman kuralları

- **routes.py**: girdi ayrıştır, yetki/sahiplik denetle, servis çağır, şablon döndür. İş kuralı ve SQL yok.
- **service.py**: iş kuralı. `user_id` açık parametredir (görevlerden de çağrılır); `current_user`'a bakmaz.
  Arayüz metni üretmez; sonuç nesnesi döner ya da `core.errors.DomainError(message_tr)` fırlatır.
- **tasks.py**: Huey görevleri; yalnızca servis çağırır.
- **integrations/**: dış dünya. Kimlik bilgisini parametre alır, veritabanına dokunmaz.
- Bir modül başka modülün **modelini okuyabilir**, ama başka modülün tablosuna **yazmak** için o modülün
  `service.py` işlevini çağırır ya da olay (events) yayar.
- İçe aktarma anında yan etki yok: iş parçacığı, ağ, dosya oluşturma yalnızca `create_app` / açık `init` içinde.
- `datetime.now()` çağrılmaz; `core.timeutil.utcnow()` kullanılır (testte dondurulabilir).

## 5. Çok kullanıcılılık ve yayınlama

`OwnedMixin`: `user_id` (FK `users.id`, NOT NULL, indeksli). `PublishableMixin`: `visibility`
(`"private"` | `"published"`), `published_at`, `origin_id`, `origin_user_id`.

`core/tenancy.py` (tek yetki kapısı; modüller sahipli modeli bunlarsız sorgulamaz):

```python
owned(Model, user_id=None) -> Select            # WHERE user_id = mevcut kullanıcı
get_owned_or_404(Model, id, user_id=None)       # başkasının kaydı için 404 (403 değil)
visible(Model, user_id=None) -> Select          # sahibi VEYA visibility == "published"
get_visible_or_404(Model, id, user_id=None)
```

Yayınlama `community` modülünde geneldir. Modül, yayınlanabilir türünü `init_app` içinde kaydeder:

```python
from app.modules.community.registry import register_publishable
register_publishable(kind="company", model=Company, label="Şirket", icon="building-2",
                     title_attr="name", summary_fn=..., detail_endpoint="companies.detail",
                     clone_fn=clone_company)   # clone_fn(obj, user_id) -> yeni kayıt (çağıran commit eder)
```

Uçlar (hepsi POST, yalnız sahibi yayınlar): `community.publish(kind, id)`, `community.unpublish(kind, id)`,
`community.clone(kind, id)`. Şablonlarda `{{ ui.publish_button(kind, obj) }}` makrosu kullanılır.

Yayınlanabilir türler: `company` (kişi adresleriyle), `mail_template`, `job` (özel ilan), `question_set`,
`company_note`, `cover_letter`, `saved_search`. **Asla yayınlanmaz:** CV, başvuru, gönderim/yanıt geçmişi,
posta hesabı, kimlik bilgileri, hatırlatma. Yayınlanan şirkette sahibinin notları, gönderim durumu ve yanıtları görünmez.

Dosyalar: `DATA_DIR/users/<user_id>/<alan>/<uuid><uzantı>`; veritabanında yalnız göreli ad saklanır
(`core.files`). Her indirme ucu sahipliği denetler.

## 6. Veri modeli

Tüm zaman alanları `UTCDateTime` (UTC, timezone-aware). Gösterim Jinja `|dt` / `|reltime` süzgeçleriyle
kullanıcının saat diliminde (`User.timezone`, varsayılan `Europe/Istanbul`). Durum alanları `core.enums`
içindeki `StrEnum`'lardır; serbest metin karşılaştırması yapılmaz.

**user.py** — `User` (email benzersiz, display_name, password_hash, is_admin, is_active, timezone, theme,
density, ics_token, session_nonce [değişince tüm oturumlar ve parola sıfırlama bağlantıları geçersiz olur],
last_login_at, mfa_secret_enc / mfa_recovery_enc [şifreli; kurtarma kodları özet olarak], mfa_enabled_at,
mfa_last_step [son kabul edilen zaman dilimi: kod yeniden kullanılamaz], failed_logins, locked_at [dolu ise
hesap kilitli; yalnız yönetici ya da `flask users unlock` açar], ai_terminal_allowed) · `Invite` (token, created_by_id, email, expires_at, used_by_id, used_at, created_at) ·
`LoginAttempt` (ip, email, success, at; `#register` / `#reset` gibi `#` ile başlayan e-posta değeri girişsiz
eylemlerin deneme sayacıdır) · `Credential` (user_id, service, payload_enc; benzersiz user+service) ·
`Preference` (user_id, key, value JSON; benzersiz user+key) · `SystemSetting` (key, value_enc, updated_at) ·
`AuditLog` (user_id, action, target_type, target_id, ip, data JSON, at).

**system.py** — `TaskRun` (user_id, kind, title, status queued|running|done|failed|cancelled, progress_current,
progress_total, log JSON satırları, result JSON, error, cancel_requested, started_at, finished_at) ·
`Notification` (user_id, kind, title, body, url, read_at) · `LLMCall` (user_id, feature, provider, model,
input_tokens, output_tokens, cost_usd, status, cache_key, response_text [önbellek; yalnız çağıran kullanıcıya
döner], error [yalnız hata sınıfının adı], created_at).

**company.py** — `Company` (Owned+Publishable: name, name_norm, domain, website, careers_url, city, description,
tech_stack JSON, notes, priority int, is_enabled, ats_type, ats_slug, ats_checked_at, github_org) ·
`Contact` (Owned: company_id, name, email, email_norm, role, source, verify_status, verify_checked_at, is_enabled;
benzersiz user+email_norm) · `Tag` (Owned: name, color, template_id boş olabilir) · `company_tags` (çoktan çoğa) ·
`CompanyNote` (Owned+Publishable: company_id, title, body, source_url).

**outreach.py** — `MailAccount` (Owned: label, email, smtp_host, smtp_port, imap_host, imap_port, password_enc,
daily_limit, verified_at, reply_checked_at [yanıt taramasının kaldığı yer]; benzersiz user+email) ·
`MailTemplate` (Owned+Publishable: name, subject, body, language, is_default) ·
`Attachment` (Owned: filename, stored_name, size, mime) · `template_attachments` (çoktan çoğa) ·
`Campaign` (Owned: name, mail_account_id, template_id, interval_minutes, batch_size, status
draft|scheduled|running|paused|stopped|done, stop_reason, start_at, next_run_at, last_run_at,
allow_recontact [önceden yazılmış şirketlere bilerek yeniden yaz], activity JSON [etkinlik günlüğü satırları]) ·
`OutreachMessage` (Owned: campaign_id, company_id, contact_id, to_email, template_id, subject, body, status
queued|sending|sent|failed|cancelled|skipped, attempts, last_error, error_kind
temporary|permanent|auth|attachment|unknown|bounce, next_attempt_at, claimed_at, sent_at, smtp_message_id,
mail_account_id [gönderen hesap; günlük limit buradan sayılır], replied_at, reply_from, reply_subject,
auto_reply_at [otomatik yanıt; gerçek yanıt sayılmaz], source campaign|mailbox, application_id) ·
`Suppression` (Owned: email_norm ya da domain, reason; benzersiz user+email_norm ve user+domain).

**job.py** — `JobPosting` (source, source_job_id [sahip başına benzersiz çift: ortak katalogda ve her kullanıcının özel ilanlarında ayrı ayrı], owner_user_id boşsa ortak katalog, Publishable alanları,
url, apply_url, title, title_norm, company_name, company_name_norm, company_id boş olabilir, location_raw,
location_norm [katlanmış konum + şehir; arama için, kayıtta kendiliğinden dolar], country, city,
workplace_type onsite|hybrid|remote|unknown, tr_eligible yes|no|unknown, employment_type, seniority, salary_min/max/currency/period,
description_html [temizlenmiş], description_text, is_snippet, skills JSON, tags JSON, posted_at, expires_at,
first_seen_at, last_seen_at, status open|closed, dedupe_hash, attribution, raw JSON,
board_id [ilanın geldiği `AtsBoard`; pano listesinde artık yoksa ilan kapatılır]) ·
`AtsBoard` (ats_type, slug [benzersiz çift], company_name, last_polled_at, last_status, last_error, job_count,
enabled, added_by_user_id [pano ortaktır; yalnız ekleyen ve yönetici değiştirir]) ·
`SavedJob` (Owned: job_id, state saved|hidden|applied, note, match JSON; benzersiz user+job) ·
`SavedSearch` (Owned+Publishable: name, query, filters JSON, notify, last_checked_at) ·
`PageWatch` (Owned, tablo `page_watches`: name, url [benzersiz user+url], interval_minutes, keywords [virgüllü süzgeç],
notify_email, enabled, baseline_at [ilk başarılı denetim; bildirim ondan sonra başlar], last_checked_at, next_check_at,
last_status ok|error|unreadable, last_error, page_kind links|json|text, item_count, text_hash, last_found_at,
last_unseen_at + churn_count [adresleri her açılışta değişen sayfayı saptar], notice [kullanıcıya kalıcı not]) ·
`PageWatchItem` (Owned, tablo `page_watch_items`: watch_id, key [bağlantının özeti; benzersiz watch+key], title, url,
is_new [ilk denetimden sonra çıkan ve süzgeçten geçen bağlantı], found_at, last_seen_at) ·
`JobSourceState` (source benzersiz, enabled, last_run_at, last_status, last_error, fetched_count) ·
`SkillTrendSnapshot` (Owned, tablo `skill_trend_snapshots`: period week|day, period_start, skill [`day`
satırlarında boş], count, sample_size [dönemdeki uygun ilan sayısı], in_cv, computed_at; benzersiz
user+period+period_start+skill; periyodik iş yazar, sayfa yalnız okur).

**application.py** — `Application` (Owned: company_id, job_id, title, title_norm, company_name [düz metin şirket adı:
şirket kaydı olmadan (hızlı ekleme) da dolabilir; servis `company_id` verilince şirketin, yoksa ilanın adını
yazar], company_name_norm [`fold(company_name)`],
channel job_posting|cold_email|referral|other,
stage, stage_changed_at, applied_at, resume_version_id, cover_letter_id, source_url, location, salary_note, notes,
next_action, next_action_at, referrer, archived_at) · `ApplicationEvent` (application_id, user_id, kind, data JSON,
source manual|outreach|gmail|system, occurred_at, created_at) · `ApplicationSnapshot` (application_id, user_id,
job_title, company_name, company_name_norm, job_url, job_description_text, resume_version_id, resume_data JSON,
resume_pdf, cover_letter_text, search_norm [`fold(job_title + company_name)`; arşiv araması], created_at) ·
`Interview` (Owned: application_id, scheduled_at, duration_minutes, kind, location, notes, outcome).

Olay türleri (`ApplicationEvent.kind`, serbest metin sütunu; sözlük `applications.service.EventKind`):
`created`, `stage_changed`, `note`, `email_sent`, `reply_received`, `interview_scheduled`, `interview_updated`,
`interview_removed`, `interview_debrief` (mülakat sonrası değerlendirme; `interviews` modülü yazar),
`reminder_created`, `reminder_done`, `snapshot`, `document_linked`, `archived`, `unarchived`,
`no_response_suggested`. Bilinmeyen tür zaman çizelgesinde genel satır olarak görünür.

Aşamalar (`ApplicationStage`): `saved` Kaydedildi → `preparing` Hazırlanıyor → `applied` Başvuruldu →
`screening` Ön görüşme → `interview` Mülakat → `offer` Teklif → `accepted` Kabul; yan durumlar
`rejected` Reddedildi, `withdrawn` Çekildim, `no_response` Yanıt yok.

**reminder.py** — `Reminder` (Owned: application_id, company_id, interview_id [mülakat başına tek otomatik
hatırlatma], title, title_norm, note, due_at, done_at, kind follow_up|interview|custom, auto, notified_at).

**cv.py** — `Resume` (Owned: name, language tr|en, is_base, parent_id, template_key, data JSON [JSON Resume + uzantılar]) ·
`ResumeVersion` (Owned: resume_id, label, data JSON, pdf_file, değişmez) · `ResumeUpload` (Owned: filename, stored_name,
text, parsed JSON, parse_warnings JSON) · `AtsReport` (Owned: resume_id, resume_version_id, upload_id, job_id, job_text,
result JSON, llm_used).

**cover_letter.py** — `CoverLetter` (Owned+Publishable: application_id, job_id, company_id, title, title_norm,
language, tone, length, body, generated_by manual|template|llm, model, is_template [`{{sirket}}` gibi değişkenli
şablon], history JSON [önceki sürümler], proposal JSON [onay bekleyen LLM önerisi]).

**interview.py** — `QuestionSet` (Owned+Publishable: application_id, job_id, company_id, title, description,
language tr|en, checklist JSON [hazırlık listesi], research JSON [şirket araştırması]; son ikisi sahibine özeldir,
kopyaya taşınmaz) ·
`Question` (set_id, user_id, text, category technical|behavioral|company, answer_notes, box 1-5, next_review_at,
estimated, position, hint, source manual|bank|llm|debrief, topic, story_id [bağlı STAR hikâyesi; kopyaya
taşınmaz], review_count, last_grade, last_reviewed_at) ·
`StarStory` (Owned: title, situation, task, action, result, tags JSON).

Arama sütunları: `*_norm` sütunları `core.text.fold()` (`Company.name_norm` ve `JobPosting.company_name_norm`
için `normalize_company_name()`) çıktısını taşır; Türkçe duyarsız arama bunlar üzerinde ya da
`core.search` yardımcılarıyla yapılır (SQLite `LIKE` yalnız ASCII harflerde büyük/küçük ayrımını yok sayar).

Model dosyasının sahibi ilgili modüldür ve sütun ekleyebilir; başka modülün model dosyasına dokunulmaz.

**Şema göçleri.** Şemanın kaynağı modellerdir; kurulu veritabanı `migrations/versions/` altındaki Alembic
göçleriyle kurulur ve yükseltilir (`flask --app wsgi init-db` ya da `flask --app wsgi db upgrade`). Tek başlangıç
göçü `0001_baslangic` tüm tabloları, `job_postings_fts` FTS5 dizinini ve üç tetikleyicisini kurar. Model değişikliği
yeni bir göç dosyasıyla gelir (`flask --app wsgi db migrate -m "..."`, elle gözden geçirilir); var olan göç
değiştirilmez. Testler hız için `db.create_all()` kullanır; `tests/foundation/test_migrations.py` göçle kurulan
şemanın modellerle birebir aynı olduğunu (tablo, sütun, dizin, benzersizlik ve denetim kısıtı, `ON DELETE` kuralıyla
yabancı anahtar) ve `flask db check` komutunun fark bulmadığını doğrular. FTS5 dizini modellerde yoktur:
`migrations/env.py` onu karşılaştırmanın dışında tutar, deyimler `jobs.search._FTS_DDL` ile aynıdır ve
`jobs.search.fts_ready()` dizin yoksa (yalnız `create_all` ile kurulmuş veritabanı) onu ilk aramada kendisi kurar.
SQLite FTS5'siz derlenmişse dizin atlanır, açıklama araması `LIKE` ile sürer.

`users` ve `task_runs` tabloları `sqlite_autoincrement` ile kurulur: silinen satırın kimliği yeniden verilmez
(kullanıcı klasörü, kuyruktaki iş iletisi ve denetim kaydı kimlikle anahtarlanır). Alembic autogenerate bunu
yazmaz; başlangıç göçüne elle eklenmiştir ve ileride bu tabloları yeniden kuran bir göçte de elle korunmalıdır.
`auth.service.create_user` ayrıca yeni kimlikte kalmış klasörü kaldırır (`core.files.discard_stale_user_dir`);
silinen hesaptan diskte kalan klasörleri `system.purge_deleted_user_files` periyodik işi temizler.

Aynı tabloda adlandırma kuralının aynı adı üreteceği iki kısıt varsa (ilk sütunu aynı iki `UniqueConstraint`)
adlar açık verilir (`suppressions`: `uq_suppressions_user_id_email_norm`, `uq_suppressions_user_id_domain`).

## 7. Olaylar (`core/events.py`, blinker)

| Sinyal | Yük |
|---|---|
| `outreach_message_sent` | user_id, message_id, company_id, contact_id |
| `outreach_reply_received` | user_id, message_id, company_id, reply_at, from_email, subject |
| `application_created` | user_id, application_id |
| `application_stage_changed` | user_id, application_id, old, new, source |
| `job_saved` | user_id, job_id |
| `interview_scheduled` | user_id, interview_id, application_id |
| `resume_version_created` | user_id, resume_version_id |

Aboneler modülün `init_app(app)` işlevinde bağlanır. Abone hata verirse loglanır, yayan işlemi bozmaz.

## 8. Modüller arası servis arayüzleri

```python
# app/modules/applications/service.py
create_application(user_id, *, title, company_id=None, job_id=None, channel="other", stage="saved", **alanlar) -> Application
change_stage(user_id, application_id, new_stage, source="manual", note=None) -> Application
add_event(user_id, application_id, kind, data=None, source="manual", occurred_at=None) -> ApplicationEvent
get_or_create_for_outreach(user_id, company_id) -> Application      # kanal cold_email, şirket başına tek kayıt
create_snapshot(user_id, application_id) -> ApplicationSnapshot      # başvuru anı arşivi
timeline_events(user_id, application_id, limit=200) -> list[ApplicationEvent]
visible_job(user_id, application) -> JobPosting | None               # ilan artık görünmüyorsa None
tailor_resume_id(user_id, version: ResumeVersion | None) -> int | None   # uyarlanacak CV; hiç CV yoksa None

# app/modules/cv/service.py
resume_plain_text(data: dict) -> str                # JSON Resume verisinden düz metin
resume_skills(data: dict) -> list[str]              # kanonik beceri adları (core.skills)
create_version(user_id, resume_id, label=None) -> ResumeVersion
render_pdf(user_id, resume_version_id) -> Path      # typst ile; dosya sahibin alanında saklanır
default_resume(user_id) -> Resume | None
create_resume(user_id, *, name, language=None, template_key="classic", data=None) -> Resume
# language None ise belge dili ayardan gelir (settings.service.document_language)

# app/modules/cover_letters/service.py
create_letter(user_id, *, title=None, job_id=None, application_id=None, company_id=None, language=None,
              tone="formal", length="medium", mode="draft", template_id=None) -> CoverLetter   # language None: ayardaki dil
personalise_snippet(user_id, company_id, job_id=None, *, language="tr") -> str
# şirkete özel tek cümle; LLM açıkken saniyeler sürebilir: istek içinde değil görevde çağrılır (outreach.opening)

# app/modules/jobs/service.py
job_requirements(job: JobPosting) -> dict           # {"skills": [...], "text": ...}
recommended(user_id, limit=5) -> list[tuple[JobPosting, MatchResult]]     # pano için profile göre öneri
new_match_counts(rows: Iterable[SavedSearch]) -> dict[int, int]           # kayıtlı arama başına yeni ilan sayısı
applications_for(user_id, job_id, limit=10) -> list[Application]          # ilana bağlı kendi başvuruları
link_host(job) -> str                               # dış bağlantının gösterilecek alan adı
job_preview(job) / search_preview(row) -> list[tuple[str, str]]           # yayın onayında gösterilen alanlar
ingest.upsert_jobs(jobs: list[NormalizedJob], owner_user_id=None, *, board_id=None) -> IngestStats   # jobs/ingest.py
ingest.OWNER_ONLY_SOURCES                           # e-posta uyarısı kaynakları: ortak kataloğa asla yazılmaz
# app/integrations/job_sources/email_alerts.py: ALERT_DOMAINS (gönderen alan adı -> kaynak adı)

# app/modules/companies/service.py
find_or_create_company(user_id, name, domain=None, website=None, *, commit=True) -> Company
company_brief(user_id, company_id) -> dict          # ön yazı / mülakat için şirket özeti (yalnız sahibin verisi)
open_jobs_for(user_id, company, limit=25) -> list[JobPosting]
create_note(user_id, company_id, title, body="", source_url=None) -> CompanyNote
update_note(user_id, note_id, title, body="", source_url=None) -> CompanyNote
set_ats(user_id, company_id, ats_type, slug) -> Company     # bulunamadıysa yalnız ats_checked_at ilerler
sendable_contacts(user_id, company_ids=None) -> Select[tuple[Contact]]    # etkin, bastırılmamış adresler
template_id_for_company(user_id, company_id) -> int | None  # etiketten gelen şablon
template_ids_for_companies(user_id, company_ids) -> dict[int, int]
safe_source_url(value) -> str | None                # yalnız http/https

# app/modules/reminders/service.py
resolve_follow_up(user_id, application_id) -> int   # açık takip hatırlatmalarını kapatır; kapatılan sayısı

# app/modules/settings/service.py
document_language(user_id) -> str                   # yeni CV ve ön yazının varsayılan dili ("tr" | "en")
AI_SETTINGS_ENDPOINT = "settings.ai" ; AI_SETTINGS_ANCHOR = "ayarlar"     # "LLM'i açın" bağlantıları buraya gider

# app/integrations/llm/service.py
is_enabled(user_id) -> bool
generate_text(user_id, feature, system, prompt, *, smart=False, max_tokens=2000) -> LLMText
generate_structured(user_id, feature, system, prompt, schema: type[BaseModel], *, smart=False, max_tokens=2000) -> BaseModel
wrap_untrusted(label, text) -> str                  # dış metni <untrusted> bloğuna alır; etiket benzerleri etkisizleşir
# LLM kapalıysa LLMDisabled fırlatır; her özellik LLM olmadan da çalışır.
# feature adları (LLMCall.feature): cv_import, ats_analysis, cover_letter, outreach_intro, interview_questions,
#   interview_company_summary, connection_test

# app/core/notify.py
notify(user_id, kind, title, body="", url=None, *, commit=False) -> Notification | None
# Bildirim yazmanın TEK yolu: kullanıcının kapattığı grup için satır yazmaz (None döner). Modüller
# Notification(...) kurmaz; settings modülünde dinleyici ya da init_app yoktur.

# app/core/text.py
formula_safe(value: str) -> str                     # CSV / XLSX hücresi için formül koruması (tüm dışa aktarımlar)

# app/core/skills.py
extract_skills(text, user_id=None) -> list[SkillHit]   # kanonik ad + alan + eşleşen metin + konum; user_id verilirse
                                                       # kullanıcının özel terimleri (Preference "custom_skills") de eşleşir
extract_keywords(text, limit=30) -> list[str]          # sözlük dışı alanlar için yedek (TR/EN durak sözcükleri ayıklanır)
canonical(name) -> str | None ;  domain_of(name) -> str | None ;  DOMAINS: dict[str, str]   # anahtar -> Türkçe etiket

# app/core/profile.py
get_career_profile(user_id) -> CareerProfile        # Pydantic; Preference "career_profile" içinde saklanır, yoksa boş profil
set_career_profile(user_id, profile: CareerProfile) -> None
# CareerProfile: domains[list[str]], target_titles[list[str]], seniority, skills[list[str]], locations[list[str]],
#   countries[list[str]], workplace_types[list[str]], employment_types[list[str]], languages[list[str]],
#   salary_min, salary_currency, exclude_keywords[list[str]], is_complete (hesaplanan)

# app/core/credentials.py
get_credential(user_id, service) -> dict | None ;  set_credential(user_id, service, payload: dict) ;  delete_credential(...)
get_system_setting(key) -> dict | None ;  set_system_setting(key, value: dict)
```

Kimlik bilgisi servis adları: kullanıcı düzeyi `llm` (provider, api_key, base_url, model_fast, model_smart,
monthly_budget_usd), `zeruh` (api_key). Sistem düzeyi (yönetici girer, ortak ilan kataloğu için):
`jobs.jooble`, `jobs.adzuna`, `jobs.careerjet`, `jobs.himalayas`, `jobs.reed`, `jobs.recruitee`
(adlar `core.credentials.SYSTEM_SETTING_KEYS` içinde sabittir).

Modüller arası bağlantılar (uç adları sabittir): `applications.new?job_id=&company_id=`,
`ats.new?job_id=&version_id=&resume_id=`, `cv.tailor` (`/cv/<resume_id>/tailor?job_id=`), `cv.version_detail`,
`cover_letters.new?job_id=&application_id=&company_id=`, `interviews.new_set?application_id=&job_id=&company_id=`,
`interviews.day` (`/interviews/day/<interview_id>`), `reminders.new?application_id=&company_id=`,
`jobs.index?company_id=`, `jobs.detect_ats` (POST, company_id), `outreach.new_campaign?company_ids=`,
`companies.detail`, `companies.notes_publish` (POST `/companies/<id>/notes/publish`), `outreach.template_opening`
(POST `/outreach/templates/<id>/opening`; `outreach.opening` görevini başlatır), `jobs.detail`,
`applications.detail`, `GET /applications/<id>/card?board=` (pano kartının HTMX parçası), `cv.edit`.
Görünmeyen ilanın kimliği bağlantıya yazılmaz (`applications.links.detail_links(..., job=visible_job(...))`).

Modül, başka modülde çağırdığı adları kendi `bridge.py` dosyasında toplar ve doğrudan çağırır (`getattr` ile
yedekli çağrı yoktur); `cover_letters.bridge.CONTRACT` bu adların listesidir ve testle doğrulanır.

Arka plan iş türleri (`start_task(kind=...)`) `admin.service.TASK_KIND_LABELS` içinde etiketlenir; yeni tür oraya
eklenmezse test kırılır. ATS kural kimlikleri: biçim ve içerik kuralları `ATS-001`–`ATS-012`, ilanla karşılaştırma
kuralları `ATS-020`–`ATS-026`.

## 9. Arka plan görevleri

`app/tasks/__init__.py` tek `huey` örneğini verir. Uzun işler `core.tasks` ile başlatılır:

```python
run = start_task(user_id, kind="companies.verify", title="Adres doğrulama", fn=verify_contacts_task, **parametreler)
# görev gövdesi: def verify_contacts_task(ctx: TaskContext, **parametreler)
#   ctx.log("mesaj", level="info"|"warn"|"error") ; ctx.progress(i, toplam) ; ctx.cancelled -> bool ; ctx.result = {...}
```

`TaskRun` kaydı arayüzde terminal tarzı günlük olarak gösterilir: `{{ ui.task_log(run) }}` (HTMX ile `system.task_log`
ucunu yoklar). Çalışan işler durum çubuğunda görünür. İstek içinde 2 saniyeden uzun sürebilecek hiçbir iş yapılmaz.

Periyodik işler modülün `tasks.py` dosyasında `@periodic(minutes=N)` ile tanımlanır. `immediate` kipinde
(test, `TASKS_IMMEDIATE=1`) görevler eşzamanlı çalışır; periyodik işler `flask tick` ile elle tetiklenir.

**Posta güvenliği:** `MAIL_BACKEND` yapılandırması `smtp` | `fake`. Test ve geliştirmede varsayılan `fake`
(hiçbir gerçek SMTP/IMAP bağlantısı kurulmaz). Gerçek gönderim yalnızca üretimde `MAIL_BACKEND=smtp` iken yapılır.

## 10. Güvenlik kuralları

- Her uç varsayılan olarak giriş ister (`before_request`); açık uçlar: `auth.*`, `static`, `system.healthz`, ICS beslemesi (token'lı).
- Kayıt: `REGISTRATION_MODE` = `invite` (varsayılan) | `closed` | `open`. İlk yönetici `flask users create --admin` ile oluşturulur.
- CSRF: tüm POST'lar (form ve HTMX). HTMX başlığı `app.js` içinde eklenir. Durum değiştiren GET yoktur.
- CSP: `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;
  base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'`.
  **Satır içi `<script>` ve `on...=` öznitelikleri yasaktır.** Davranış `data-` öznitelikleri + `static/js` ile bağlanır.
- XSS: Jinja otomatik kaçış; `|safe` yalnızca `nh3` ile temizlenmiş HTML için. JS'te `innerHTML` yerine `textContent`
  ya da sunucudan gelen HTMX parçası.
- Sırlar: `security.crypto` (Fernet; anahtar `APP_SECRET_KEY`'den HKDF ile, amaç etiketli). Çözülemeyen değer hata verir, düz metne düşülmez.
  Sırlar şablon bağlamına ve loglara girmez.
- Dış istekler: yalnızca `core.http` (yalnız http/https, DNS sonrası özel/loopback IP engeli, yönlendirme denetimi, boyut ve zaman sınırı,
  kişisel bilgi içermeyen User-Agent). SMTP/IMAP: `ssl.create_default_context()` ile sertifika doğrulaması.
- Yükleme: `MAX_CONTENT_LENGTH`, uzantı ve içerik türü beyaz listesi, rastgele saklama adı.
- Giriş denemesi sınırı veritabanında (`LoginAttempt`), IP + e-posta bazlı; vekil arkasında `PROXY_FIX=1`.
- Hesap kilidi: art arda 5 hatalı deneme (parola ya da doğrulama kodu, `auth.service.MAX_FAILED_LOGINS`) `User.locked_at`'i doldurur.
  Kilit süresizdir; yalnız yönetici (`admin.user_unlock`) ya da `flask users unlock` açar. Başarılı giriş sayacı sıfırlar.
- İki adımlı doğrulama (TOTP, `security/mfa.py`) zorunludur (`Config.MFA_REQUIRED`; ortam değişkeni değildir, yalnız `TestConfig` kapatır).
  Giriş iki adımdır: `auth.service.check_password_step` → (`auth.mfa_verify` | `auth.mfa_setup`) → `finish_login`. Parola adımından sonra
  oturum açılmaz; oturumda yalnız 10 dakikalık "bekleyen" kaydı durur. Doğrulaması olmayan açık oturum `_login_gate` tarafından kapatılır.
  Testlerde `login(client, user)` oturumu doğrudan kurar; doğrulama akışını sınayan testler `app_factory(MFA_REQUIRED=True)` kullanır.
- Sunucudaki Claude (`llm/claude_cli.py`): `CLAUDE_CLI_ENABLED` + kullanıcı bazlı `User.ai_terminal_allowed` (sağlayıcı kapısı, `ProviderSpec.gate`).
  Araç alet olmadan, boş klasörde, yalnız `config.CLAUDE_CLI_ENV_NAMES` içindeki ortam değişkenleriyle çalışır; istem standart girdiden verilir.
- LLM: ilan metni güvenilmez veridir; ayrı etiketli blokta verilir, çıktı kaçışla gösterilir, LLM çıktısıyla otomatik e-posta gönderilmez,
  CV'de olmayan deneyim uydurulmaz (çıktı CV verisine karşı kodla denetlenir).

## 11. Arayüz kuralları

Tasarım: `docs/DESIGN.md` ("Workbench"). Kabuk: sol etkinlik çubuğu, bağlam kenar çubuğu, yol satırı, ana alan, alt durum çubuğu;
mobilde üst çubuk + 5 öğeli alt sekme çubuğu. Koyu tema varsayılan, açık tema seçilebilir (`data-bs-theme`).

- Her sayfa `layouts/app.html`'i genişletir; bloklar: `title`, `breadcrumb`, `actions`, `sidebar`, `content`, `scripts`.
- Modül `__init__.py` içinde `NAV` (etkinlik çubuğu girdisi + kenar çubuğu bağlantıları) ve `COMMANDS` (komut paleti) tanımlar.
- Ortak bileşenler `templates/components/ui.html` makrolarıdır ve doğrudan HTML yazmak yerine bunlar kullanılır:
  `icon`, `button`, `status_chip`, `field` (WTForms alanı: etiket + yardım + hata, `aria-describedby`), `card`, `stat`,
  `empty_state`, `data_table`/`pagination`, `tabs`, `modal`, `confirm` (`data-confirm`), `toast`, `task_log`, `diff_list`,
  `lint_list`, `pipeline`, `timeline`, `publish_button`, `filter_bar`, `kbd`.
- Durum → renk + ikon + etiket eşlemesi tek yerdedir (`core/enums.py` içindeki `STATUS_META`); şablonlar renk seçmez.
- Metinler doğru Türkçe karakterlerle, cümle düzeninde; terimler: Şirket, Kişi, E-posta, Yanıt, İçe aktar, Kampanya, İlan, Başvuru.
  Düğmelerde jargon yok ("Kaydet", "Gönder", "Başlat").
- Eş aralıklı yazı yalnız veri içindir (kimlik, sayı, tarih, e-posta, URL, beceri çipi, günlük, fark görünümü). Okuma metni sans.
- Erişilebilirlik: her alanın etiketi, `aria-current`, `aria-live` durum bölgeleri, klavyeyle tam kullanım, 44 px dokunma hedefi (mobil),
  sürükle-bırak her zaman menü alternatifiyle, renk tek başına anlam taşımaz, benzersiz `<title>`.
- Listeler sunucu taraflı sayfalanır ve aranır (`core.pagination`). Yıkıcı ve gönderim başlatan eylemler onay ister ve ne olacağını sayıyla söyler.
- Mobil: 768 px altında tablolar karta dönüşür; kanban aşama segmenti + listeye iner.
- CSS: renk/boşluk için yalnız `tokens.css` değişkenleri; modül CSS'i `css/modules/<ad>.css`. JS: `js/modules/<ad>.js` (ES modülü),
  ortak yardımcılar `js/app.js` (`api.post`, `toast`, `confirm`, onay kutusu seçimi, komut paleti).

## 12. Test kuralları

`tests/conftest.py`: `app` (geçici `DATA_DIR`, `TASKS_IMMEDIATE`, `MAIL_BACKEND=fake`), `client`, `user`, `other_user`,
`login(client, user)`, `fake_mail` (gönderilenleri toplar), `fake_llm`, `frozen_time`. `tests/factories.py`: model üreticileri.

Her modül en az şunları içerir: sayfaların 200 döndüğü duman testleri, **kiracı yalıtımı testi** (başka kullanıcının kaydı 404),
servis birim testleri, varsa yayınlama/kopyalama testi. Gerçek ağ, gerçek SMTP/IMAP ve gerçek `data/` klasörü testte kullanılmaz;
HTTP yanıtları sahte verilir.
