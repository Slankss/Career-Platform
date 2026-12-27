"""Eski aracın verisini hedef kullanıcının hesabına yazar.

Kurallar:

- **Tek işlem.** Çağrılan servis işlevlerinin çoğu kendi içinde `commit` eder. İçe aktarma boyunca
  oturumun `commit`'i `flush`'a çevrilir (`_deferred_commits`), gerçek commit en sonda bir kez yapılır.
  Hata olursa ya da `dry_run` ise her şey geri alınır, diske yazılmış ek dosyaları silinir.
- **Yinelenebilir.** Şirket, şirketler modülünün kimlik kuralıyla (`find_company`: alan adı, sonra
  normalleştirilmiş ad); adres normalleştirilmiş e-postayla; ileti `legacy_message_key` anahtarıyla
  (`OutreachMessage.smtp_message_id`) eşleştirilir. İkinci çalıştırma yeni kayıt açmaz.
- **Gönderim yok.** Hiçbir ileti `queued` yazılmaz, kampanya ya da görev oluşturulmaz, olay yayılmaz
  (başvuru kuralının kendi `application_created` olayı dışında; o aşamada abone hatırlatma kurmaz).
- **Sır yok.** Posta hesabı parolasız aktarılır (bkz. `_Import._mail_account`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import event, select
from werkzeug.datastructures import FileStorage

from app.core import files
from app.core.enums import ApplicationStage, EventSource, MessageStatus
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.text import (
    email_domain,
    extract_domain,
    fold,
    is_valid_email,
    normalize_email,
    normalize_ws,
)
from app.core.timeutil import (
    DEFAULT_TIMEZONE,
    ensure_utc,
    from_user_tz,
    is_sane_day,
    is_valid_timezone,
    utcnow,
)
from app.extensions import db
from app.legacy_import.report import Summary
from app.legacy_import.source import (
    LegacyAttachment,
    LegacyContact,
    LegacyData,
    LegacyImportError,
    read_legacy_database,
)
from app.models.application import Application, ApplicationEvent
from app.models.company import Company, Contact, Tag
from app.models.outreach import Attachment, MailAccount, MailTemplate, OutreachMessage
from app.models.user import User
from app.modules.applications import service as applications_service
from app.modules.applications.service import EventKind
from app.modules.companies import service as companies_service
from app.modules.outreach import campaigns, template_service
from app.modules.outreach import service as outreach_service
from app.modules.outreach.sender import ERROR_PERMANENT

#: `OutreachMessage.smtp_message_id` içindeki kalıcı eski-kayıt anahtarının öneki.
LEGACY_KEY_PREFIX = "legacy-import:"
#: `OutreachMessage.source` değeri (campaign | mailbox | legacy).
MESSAGE_SOURCE = "legacy"
ACCOUNT_LABEL = "Eski araçtan aktarıldı"
FAILED_TEXT = "Eski araçta gönderilemedi."
REPLY_MARKER_TEXT = "Eski araçta şirket yanıt vermiş olarak işaretliydi; gönderim kaydı kalmamış."
_LEGACY_DEFAULT_SMTP_PORT = 587

_FILE_REASONS = {
    "file_type": "dosya türü kabul edilmiyor",
    "file_empty": "dosya boş",
    "file_content_mismatch": "dosya içeriği uzantısıyla uyuşmuyor",
    "file_too_large": "dosya çok büyük",
}


def legacy_message_key(email_norm: str) -> str:
    """Eski araçta adres başına tek satır ve tek gönderim vardı: anahtar normalleştirilmiş adresten türer.

    Anahtar adresi açık taşımaz ve eski satır kimliğine bağlı değildir; aynı veritabanının sonraki bir
    yedeği (kimlikler değişmiş olsa da) aynı iletiyle eşleşir.
    """
    return LEGACY_KEY_PREFIX + hashlib.sha256(email_norm.encode("utf-8")).hexdigest()[:40]


@dataclass(frozen=True, slots=True)
class ImportOptions:
    db_path: Path
    user_id: int
    dry_run: bool = False
    #: Eski `data/uploads` klasörü; verilmezse şablon ekleri atlanır.
    uploads: Path | None = None
    #: Eski araç zamanları dilimsiz yerel saatle yazıyordu; verilmezse kullanıcının saat dilimi kullanılır.
    timezone: str | None = None


@dataclass(slots=True)
class _Guard:
    rolled_back: bool = False


@contextmanager
def _deferred_commits() -> Iterator[_Guard]:
    """Blok boyunca `db.session.commit()` yalnız `flush` yapar; beklenmeyen geri alma işaretlenir.

    Servisler kendi içinde commit ettiği için "tek işlem, hata olursa hiçbir şey yazılmaz" kuralı ancak
    böyle sağlanır. Bir servis hata yolunda `rollback` çağırırsa o ana kadarki her şey gitmiş olur;
    `guard.rolled_back` bunu yakalar ve içe aktarma bütünüyle iptal edilir (yarım veri yazılmaz).
    """
    session = db.session()
    guard = _Guard()

    def _on_rollback(_session: object, _previous: object) -> None:
        guard.rolled_back = True

    event.listen(session, "after_soft_rollback", _on_rollback)
    session.commit = session.flush  # type: ignore[method-assign]
    try:
        yield guard
    finally:
        del session.commit  # type: ignore[attr-defined]
        event.remove(session, "after_soft_rollback", _on_rollback)


def run_import(options: ImportOptions) -> Summary:
    """Eski veritabanını okur ve hedef kullanıcıya aktarır.

    `dry_run` ise aynı özeti üretir, hiçbir şey yazmaz.
    """
    if options.uploads is not None and not options.uploads.is_dir():
        raise LegacyImportError("Ek klasörü (--uploads) bulunamadı.", code="legacy_uploads")
    own = db.engine.url.database
    if (
        own
        and own != ":memory:"
        and Path(own).exists()
        and options.db_path.exists()
        and Path(own).samefile(options.db_path)
    ):
        raise LegacyImportError(
            "Bu dosya platformun kendi veritabanı; eski aracın dosyasını verin.", code="legacy_new_schema"
        )
    # Kaynak, hedefe tek satır yazılmadan önce bütünüyle okunur ve bağlantısı kapatılır.
    data = read_legacy_database(options.db_path)

    user = db.session.get(User, options.user_id)
    if user is None:
        raise LegacyImportError("Kullanıcı bulunamadı.", code="legacy_user")
    tz = options.timezone or user.timezone or DEFAULT_TIMEZONE
    if not is_valid_timezone(tz):
        raise LegacyImportError("Saat dilimi tanınmıyor (ör. Europe/Istanbul).", code="legacy_timezone")

    summary = Summary(dry_run=options.dry_run)
    job = _Import(options=options, data=data, summary=summary, tz=tz)
    try:
        with _deferred_commits() as guard:
            job.run()
            db.session.flush()
            if guard.rolled_back:
                raise LegacyImportError(
                    "Aktarım sırasında bir işlem geri alındı; tutarlılık için hiçbir şey yazılmadı.",
                    code="legacy_rollback",
                )
        if options.dry_run:
            db.session.rollback()
        else:
            db.session.commit()
    except BaseException:
        db.session.rollback()
        job.discard_files()
        raise
    return summary


@dataclass(slots=True)
class _Import:
    options: ImportOptions
    data: LegacyData
    summary: Summary
    tz: str
    #: Eski şablon / etiket kimliği -> yeni kayıt.
    templates: dict[int, MailTemplate] = field(default_factory=dict)
    tags: dict[int, Tag] = field(default_factory=dict)
    #: Normalleştirilmiş adres -> seçilen eski satır / yeni kayıtlar.
    rows: dict[str, LegacyContact] = field(default_factory=dict)
    contact_of: dict[str, Contact] = field(default_factory=dict)
    company_of: dict[str, Company] = field(default_factory=dict)
    messages: dict[str, OutreachMessage] = field(default_factory=dict)
    #: Bu çalıştırmada eklenen ya da değişen iletiler (başvuru olayları yalnız bunlar için yazılır).
    touched: list[OutreachMessage] = field(default_factory=list)
    account: MailAccount | None = None
    stored_files: list[str] = field(default_factory=list)
    #: Aktarım anı: gelecekteki eski zaman damgaları buna kırpılır.
    now: datetime = field(default_factory=utcnow)
    #: `self.tz` diliminde yorumlanan dilimsiz zaman damgası sayısı.
    naive_stamps: int = 0

    @property
    def user_id(self) -> int:
        return self.options.user_id

    def run(self) -> None:
        self._templates()
        self._attachments()
        self._tags()
        self._companies_and_contacts()
        self._mail_account()
        self._messages()
        self._applications()
        self._prefixes()
        self._not_imported()
        self._timezone_note()

    def discard_files(self) -> None:
        """Geri alınan aktarımın diske yazdığı ek dosyalarını siler."""
        for stored_name in self.stored_files:
            files.delete(self.user_id, template_service.ATTACHMENT_AREA, stored_name)
        self.stored_files.clear()

    def _moment(self, raw: str | None) -> datetime | None:
        """Eski aracın ISO metnini UTC'ye çevirir; gelecekteki değer aktarım anına kırpılır.

        Eski araç iki biçim yazıyordu: kendi gönderimlerinde sürecin o anki saatini (DİLİMSİZ, eski sürecin
        yerel saati; Docker'da TZ tanımsızsa bu UTC'dir) ve "Gmail'den işaretle" / yanıt taramasında
        iletinin kendi tarihini (saat DİLİMLİ, ör. `+03:00`). Dilimli değer olduğu gibi çevrilir; dilimsiz
        değer `self.tz` diliminde yorumlanır ve sayılır (`_timezone_note` varsayımı çıktıya yazar).
        """
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
        if not is_sane_day(value):
            return None
        if value.tzinfo is None:
            self.naive_stamps += 1
            moment = from_user_tz(value, self.tz)
        else:
            moment = ensure_utc(value)
        return min(moment, self.now)

    def _timezone_note(self) -> None:
        if not self.naive_stamps:
            return
        text = f"Saat dilimi yazılmamış {self.naive_stamps} eski zaman damgası {self.tz} saati sayıldı."
        if self.options.timezone is None:
            text += (
                " Eski araç saati kendi sunucusunun yerel saatiyle yazıyordu; Docker içinde (TZ tanımsız)"
                " çalıştıysa bu UTC'dir: o durumda gerçek aktarımı `--timezone UTC` ile yapın."
                " Yeniden çalıştırma, aktarılmış kayıtların saatini değiştirmez."
            )
        self.summary.note(text)

    # --- Şablonlar, ekler, etiketler --------------------------------------------------------------

    def _templates(self) -> None:
        summary = self.summary
        existing = {fold(item.name): item for item in template_service.list_templates(self.user_id)}
        # Genel şablon önce: hesabın varsayılan şablonu yoksa o olur.
        for item in sorted(self.data.templates, key=lambda row: (not row.is_general, row.id)):
            summary.found("templates")
            name = normalize_ws(item.name)[:120]
            if not name:
                summary.skipped("templates", "adı boş")
                continue
            hit = existing.get(fold(name))
            if hit is not None:
                summary.present("templates")
                self.templates[item.id] = hit
                continue
            if not normalize_ws(item.subject) or not item.body.strip():
                summary.skipped("templates", "konu ya da metin boş", name)
                continue
            template = template_service.create_template(
                self.user_id,
                template_service.TemplateInput(
                    name=name,
                    subject=item.subject,
                    body=item.body,
                    is_default=item.is_general and template_service.default_template(self.user_id) is None,
                ),
            )
            created_at = self._moment(item.created_at)
            if created_at is not None:
                template.created_at = created_at
            existing[fold(name)] = template
            self.templates[item.id] = template
            summary.imported("templates")

    def _locate(self, root: Path, item: LegacyAttachment) -> Path | None:
        """Ek dosyasını yalnız `--uploads` klasörünün içinde arar; kayıtlı mutlak yol olduğu gibi açılmaz."""
        legacy_path = item.path.replace("\\", "/")
        candidates: list[str] = []
        if item.template_id is not None and item.template_id >= 0 and item.filename:
            candidates.append(f"templates/{item.template_id}/{item.filename}")
        if "/uploads/" in legacy_path:
            candidates.append(legacy_path.rsplit("/uploads/", 1)[1])
        candidates.extend(name for name in (item.filename, PurePosixPath(legacy_path).name) if name)
        for relative in candidates:
            if relative.startswith("/"):
                continue
            path = (root / relative).resolve()
            if path.is_relative_to(root) and path.is_file():
                return path
        return None

    def _attachments(self) -> None:
        summary = self.summary
        root = self.options.uploads.resolve() if self.options.uploads is not None else None
        allowed = files.areas()[template_service.ATTACHMENT_AREA].extensions
        limit = template_service.MAX_ATTACHMENTS_PER_TEMPLATE
        names_by_template: dict[int, set[str]] = {}
        for item in self.data.attachments:
            summary.found("attachments")
            filename = files.safe_filename(item.filename or PurePosixPath(item.path.replace("\\", "/")).name)
            filename = filename[:255]
            template = self.templates.get(item.template_id) if item.template_id is not None else None
            if template is None:
                summary.skipped("attachments", "şablonu aktarılmadı", filename)
                continue
            names = names_by_template.setdefault(template.id, {row.filename for row in template.attachments})
            if filename in names:
                summary.present("attachments")
                continue
            if root is None:
                summary.skipped("attachments", "ek klasörü verilmedi (--uploads)", filename)
                continue
            path = self._locate(root, item)
            if path is None:
                summary.skipped("attachments", "dosya ek klasöründe bulunamadı", filename)
                continue
            if len(names) >= limit:
                summary.skipped("attachments", f"şablon başına en fazla {limit} ek", filename)
                continue
            if Path(filename).suffix.lower() not in allowed:
                summary.skipped("attachments", _FILE_REASONS["file_type"], filename)
                continue
            if self.options.dry_run:
                # Kuru çalıştırma diske yazmaz; içerik imzası ve boyut denetimi gerçek çalıştırmada yapılır.
                names.add(filename)
                summary.imported("attachments")
                continue
            try:
                with path.open("rb") as handle:
                    stored = files.save_upload(
                        self.user_id,
                        template_service.ATTACHMENT_AREA,
                        FileStorage(stream=handle, filename=filename),
                    )
            except files.FileError as exc:
                summary.skipped(
                    "attachments", _FILE_REASONS.get(exc.code or "", "dosya kabul edilmedi"), filename
                )
                continue
            except OSError:
                summary.skipped("attachments", "dosya okunamadı", filename)
                continue
            self.stored_files.append(stored.stored_name)
            attachment = Attachment(
                user_id=self.user_id,
                filename=stored.filename[:255],
                stored_name=stored.stored_name,
                size=stored.size,
                mime=stored.mime,
            )
            db.session.add(attachment)
            template.attachments.append(attachment)
            names.add(filename)
            summary.imported("attachments")
        if self.options.dry_run and summary.rows["attachments"].imported:
            summary.note("Eklerin içerik ve boyut denetimi gerçek çalıştırmada yapılır; sayı azalabilir.")

    def _tags(self) -> None:
        summary = self.summary
        existing = {fold(item.name): item for item in companies_service.list_tags(self.user_id)}
        for item in self.data.tags:
            summary.found("tags")
            name = normalize_ws(item.name)[:60]
            if not name:
                summary.skipped("tags", "adı boş")
                continue
            hit = existing.get(fold(name))
            if hit is not None:
                summary.present("tags")
                self.tags[item.id] = hit
                continue
            template = self.templates.get(item.template_id) if item.template_id is not None else None
            tag = companies_service.create_tag(
                self.user_id, name, template_id=template.id if template is not None else None
            )
            if template is None:
                summary.note(
                    "Şablonu aktarılamayan etiketler şablonsuz oluşturuldu; bu etiketli şirketler "
                    "varsayılan şablonu kullanır."
                )
            created_at = self._moment(item.created_at)
            if created_at is not None:
                tag.created_at = created_at
            existing[fold(name)] = tag
            self.tags[item.id] = tag
            summary.imported("tags")

    # --- Şirketler ve adresler --------------------------------------------------------------------

    def _dedupe(self) -> None:
        """Adres başına tek satır seçer: eski aracın `dedupe_contacts` kuralı (önce "sent", sonra en eski)."""
        summary = self.summary
        grouped: dict[str, list[LegacyContact]] = {}
        for row in self.data.contacts:
            summary.found("contacts")
            address = row.email.strip().strip("<>")
            if not is_valid_email(address):
                summary.skipped("contacts", "geçersiz adres", address or "(boş)")
                continue
            grouped.setdefault(normalize_email(address), []).append(row)
        for key, rows in grouped.items():
            rows.sort(key=lambda row: (0 if row.status == "sent" else 1, row.id))
            chosen = rows[0]
            if not chosen.replied and any(row.replied for row in rows[1:]):
                # Yanıt işareti şirket düzeyindedir; seçilmeyen yinelenen satırdaki işaret kaybolmasın.
                stamps = sorted(row.replied_at for row in rows[1:] if row.replied and row.replied_at)
                chosen = replace(chosen, replied=True, replied_at=stamps[0] if stamps else None)
            self.rows[key] = chosen
            for _extra in rows[1:]:
                summary.skipped("contacts", "yinelenen adres", key)

    def _companies_and_contacts(self) -> None:
        summary = self.summary
        self._dedupe()
        # Eski araçta şirket = satırın `name` değeri (TRIM). Adı olmayan satırlar eski arayüzde tek
        # "(Isimsiz)" kovasındaydı; yeni kimlik kuralında adsız kayıtlar alan adına göre ayrılır.
        groups: dict[tuple[str, str], list[tuple[str, LegacyContact]]] = {}
        for key, row in self.rows.items():
            name = normalize_ws(row.name)
            if name:
                group_key = ("name", name)
            else:
                group_key = ("domain", companies_service.company_domain(email_domain(key)) or "")
            groups.setdefault(group_key, []).append((key, row))

        existing_contacts = {
            contact.email_norm: contact for contact in db.session.scalars(owned(Contact, self.user_id))
        }
        disabled_ids: list[int] = []
        priority_ids: list[int] = []
        tag_links: dict[int, list[int]] = {}
        for (kind, label), members in groups.items():
            summary.found("companies")
            name = label if kind == "name" else ""
            website = next((row.website for _key, row in members if row.website), None)
            # Excel içe aktarmasıyla aynı kural: önce web sitesinin, yoksa ilk kurumsal adresin alan adı.
            domain = companies_service.company_domain(website) or next(
                (
                    found
                    for found in (
                        companies_service.company_domain(email_domain(key)) for key, _row in members
                    )
                    if found
                ),
                None,
            )
            if not name and not domain:
                summary.skipped("companies", "şirket adı ve alan adı yok", count=1)
                for key, _row in members:
                    summary.skipped("contacts", "şirketi aktarılmadı (ad ve alan adı yok)", key)
                continue
            created = companies_service.find_company(self.user_id, name, domain) is None
            company = companies_service.find_or_create_company(
                self.user_id, name or None, domain, website, commit=False
            )
            # Eski araç gönderimi satır bazında süzüyordu (`enabled = 1`). Bütün adresleri kapalı şirket
            # yeni modelde şirket düzeyinde kapatılır; karışık durumda yalnız kapalı adresler kapatılır.
            all_disabled = created and all(not row.enabled for _key, row in members)
            if created:
                summary.imported("companies")
                if all_disabled:
                    disabled_ids.append(company.id)
                if any(row.priority for _key, row in members):
                    priority_ids.append(company.id)
            else:
                summary.present("companies")

            legacy_tag_id = next((row.tag_id for _key, row in members if row.tag_id), None)
            if legacy_tag_id is not None:
                summary.found("company_tags")
                tag = self.tags.get(legacy_tag_id)
                if tag is None:
                    summary.skipped("company_tags", "etiketi aktarılmadı")
                else:
                    tag_links.setdefault(tag.id, []).append(company.id)

            for key, row in members:
                self.company_of[key] = company
                contact = existing_contacts.get(key)
                if contact is not None:
                    summary.present("contacts")
                else:
                    contact = companies_service.add_contact(
                        self.user_id, company.id, row.email.strip().strip("<>"), source="import"
                    )
                    if not row.enabled and not all_disabled:
                        contact.is_enabled = False
                    existing_contacts[key] = contact
                    summary.imported("contacts")
                self.contact_of[key] = contact

        if disabled_ids:
            companies_service.set_companies_enabled(self.user_id, disabled_ids, False)
        if priority_ids:
            companies_service.set_companies_priority(self.user_id, priority_ids, 1)
        for tag_id, company_ids in tag_links.items():
            changed = companies_service.add_tag_to_companies(self.user_id, company_ids, tag_id)
            summary.imported("company_tags", changed)
            summary.present("company_tags", len(company_ids) - changed)

    # --- Posta hesabı -----------------------------------------------------------------------------

    def _mail_account(self) -> None:
        # GÜVENLİK: eski aracın SMTP/Gmail uygulama parolası BİLEREK aktarılmaz; `source` modülü
        # `smtp_password` sütununu hiç okumaz. Nedenleri:
        # 1. Eski anahtar yönetimi (eski `crypto.py`): Fernet anahtarı APP_SECRET_KEY'in tuzsuz tek
        #    SHA-256 özetidir ve aynı sır oturum çerezini de imzalar; çözmek için eski `.env` dosyasındaki
        #    sırrı okumak gerekir. `decrypt()` çözemediği değeri sessizce düz metin sayar: şifrelemeden
        #    önce kaydedilmiş veritabanlarında sütun parolanın kendisini düz metin taşır. Yeni platform
        #    çözülemeyen değeri asla parola yerine kullanmaz (`security.crypto`, amaç etiketli HKDF).
        # 2. Eski parola git geçmişinde açığa çıkmıştır; ele geçmiş sayılır ve sağlayıcıda İPTAL
        #    edilmelidir. Onu yeni kasaya taşımak, iptal edilmesi gereken bir sırrı yaşatmak olurdu.
        # Aynı nedenle API anahtarları da aktarılmaz (Zeruh anahtarı zaten veritabanında değil, eski
        # ortam dosyasındaydı). Kullanıcı yeni bir uygulama parolası üretip ayarlardan girer.
        summary = self.summary
        settings = self.data.settings
        summary.note(
            "Parola ve API anahtarları aktarılmadı. Eski uygulama parolası git geçmişinde açığa çıktı: "
            "sağlayıcınızdan iptal edin, yeni bir uygulama parolası üretip posta hesabı ayarlarına girin. "
            "Adres doğrulama (Zeruh) anahtarını da ayarlardan yeniden girin."
        )
        email = normalize_email(settings.smtp_email)
        if not email:
            return
        summary.found("mail_account")
        if not is_valid_email(email):
            summary.skipped("mail_account", "adres geçersiz")
            return
        existing = db.session.scalar(owned(MailAccount, self.user_id).where(MailAccount.email == email))
        if existing is not None:
            self.account = existing
            summary.present("mail_account")
            return
        host = settings.smtp_server.strip().lower()
        if not host or extract_domain(host) != host:
            summary.skipped("mail_account", "giden posta sunucusu eksik ya da geçersiz")
            return
        port = settings.smtp_port or 0
        if not 1 <= port <= 65535:
            port = _LEGACY_DEFAULT_SMTP_PORT
        default_limit = int(MailAccount.daily_limit.default.arg)
        limit = settings.daily_limit or 0
        if not 1 <= limit <= outreach_service.MAX_DAILY_LIMIT:
            # Eski araçta 0 "sınırsız" demekti; yeni platformda günlük limit zorunludur.
            limit = default_limit
            summary.note(
                "Eski günlük limit sınırsızdı ya da geçersizdi; "
                f"hesap {default_limit} ileti/gün ile oluşturuldu."
            )
        is_gmail = host == outreach_service.GMAIL_PRESET["smtp_host"]
        account = MailAccount(
            user_id=self.user_id,
            label=ACCOUNT_LABEL,
            email=email,
            smtp_host=host,
            smtp_port=port,
            imap_host=outreach_service.GMAIL_PRESET["imap_host"] if is_gmail else None,
            imap_port=int(outreach_service.GMAIL_PRESET["imap_port"]),
            daily_limit=limit,
        )
        # `password_enc` boş kalır: hesap parola girilene kadar gönderim yapamaz.
        db.session.add(account)
        db.session.flush()
        self.account = account
        summary.imported("mail_account")
        summary.note(
            "Posta hesabı PAROLASIZ aktarıldı; parola girilene kadar gönderim ve yanıt taraması yapılamaz."
        )

    # --- Gönderim geçmişi -------------------------------------------------------------------------

    def _template_for(self, row: LegacyContact, general: MailTemplate | None) -> MailTemplate | None:
        """Eski aracın şablon seçimi: şirketin etiketi varsa etiketin şablonu, yoksa genel şablon."""
        if row.tag_id is not None:
            legacy_tag = next((tag for tag in self.data.tags if tag.id == row.tag_id), None)
            if legacy_tag is not None and legacy_tag.template_id is not None:
                return self.templates.get(legacy_tag.template_id) or general
        return general

    def _messages(self) -> None:
        summary = self.summary
        existing = {
            message.smtp_message_id: message
            for message in db.session.scalars(
                owned(OutreachMessage, self.user_id).where(
                    OutreachMessage.smtp_message_id.like(f"{LEGACY_KEY_PREFIX}%")
                )
            )
        }
        general_id = next((item.id for item in self.data.templates if item.is_general), None)
        general = self.templates.get(general_id) if general_id is not None else None
        now = self.now
        undated = upgraded = 0
        #: Yanıt işareti olan ama gönderilmemiş satırlar (şirket kimliği -> satırlar); bkz. `_orphan_replies`.
        orphans: dict[int, list[tuple[str, LegacyContact]]] = {}
        for key, row in self.rows.items():
            sent = row.status == "sent"
            if row.replied:
                summary.found("replies")
                if not sent:
                    holder = self.contact_of.get(key)
                    if holder is None:
                        summary.skipped("replies", "gönderim kaydı yok", key)
                    else:
                        orphans.setdefault(holder.company_id, []).append((key, row))
            if not sent and row.status != "failed":
                # Eski aracın bekleyen kuyruğu: adres kişi olarak aktarılır, ileti kaydı açılmaz.
                summary.found("pending")
                summary.skipped("pending", "kuyruğa alınmaz; adres kişi olarak aktarıldı")
                continue
            summary.found("messages")
            sent_at = self._moment(row.sent_at) if sent else None
            dated = sent_at is not None
            if sent and sent_at is None:
                sent_at = now
                undated += 1
            replied_at = None
            if sent and row.replied and sent_at is not None:
                # "Gmail'den işaretle" gönderim tarihine şirketle son yazışmanın tarihini yazar; o yazışma
                # yanıtın kendisi olabilir. Yanıt gönderimden önceye düşmez.
                replied_at = max(self._moment(row.replied_at) or sent_at, sent_at)

            message = existing.get(legacy_message_key(key))
            if message is not None:
                if sent and message.status != MessageStatus.SENT:
                    # İlk aktarımdan sonra eski araç bu adrese göndermiş: kayıt "gönderildi"ye yükseltilir.
                    message.status = MessageStatus.SENT
                    message.sent_at = sent_at
                    if not dated:
                        message.mail_account_id = None
                    message.attempts = max(1, message.attempts)
                    message.last_error = None
                    message.error_kind = None
                    self.touched.append(message)
                    upgraded += 1
                    summary.imported("messages")
                else:
                    summary.present("messages")
                if replied_at is not None:
                    if message.replied_at is None:
                        message.replied_at = replied_at
                        self.touched.append(message)
                        summary.imported("replies")
                    else:
                        summary.present("replies")
                self.messages[key] = message
                continue

            contact = self.contact_of.get(key)
            company = self.company_of.get(key)
            template = self._template_for(row, general)
            message = OutreachMessage(
                user_id=self.user_id,
                company_id=contact.company_id if contact is not None else (company.id if company else None),
                contact_id=contact.id if contact is not None else None,
                to_email=key,
                template_id=template.id if template is not None else None,
                # Eski araç gönderdiği metni saklamıyordu; konu bugünkü şablondan alınır, gövde boş kalır.
                subject=(template.subject if template is not None else "")[:300],
                body="",
                status=MessageStatus.SENT if sent else MessageStatus.FAILED,
                attempts=1,
                sent_at=sent_at,
                replied_at=replied_at,
                last_error=None if sent else FAILED_TEXT,
                error_kind=None if sent else ERROR_PERMANENT,
                # Hesap yazılır: bugün eski araçla gönderilenler de günlük kotadan düşer. Tarihi olmayan
                # gönderim aktarım anını taşır; bugünün kotasını yemesin diye hesaba bağlanmaz.
                mail_account_id=self.account.id if self.account is not None and (dated or not sent) else None,
                smtp_message_id=legacy_message_key(key),
                source=MESSAGE_SOURCE,
            )
            db.session.add(message)
            self.messages[key] = message
            self.touched.append(message)
            summary.imported("messages")
            if replied_at is not None:
                summary.imported("replies")
        db.session.flush()
        self._orphan_replies(orphans, existing)
        if undated:
            summary.note(
                f"Gönderim tarihi olmayan {undated} ileti, aktarım anının tarihiyle kaydedildi "
                "(günlük kotaya sayılmaz)."
            )
        if upgraded:
            summary.note(
                f"Önceki aktarımdan sonra gönderilmiş {upgraded} ileti “gönderildi” olarak güncellendi."
            )

    def _orphan_replies(
        self, orphans: dict[int, list[tuple[str, LegacyContact]]], existing: dict[str | None, OutreachMessage]
    ) -> None:
        """Yanıt işareti olup gönderilmiş satırı kalmamış şirketler.

        Eski araç yanıtı yalnız yazılmış şirkete ve şirketin BÜTÜN satırlarına işliyordu. Gönderilmiş satır
        sonradan silindiyse (ör. doğrulama geçersiz adresi siler) işaret kalan bekleyen / başarısız
        satırlarda durur: şirkete yazılmış ve yanıt alınmıştır, ama gönderim kaydı yoktur. Yeni kampanyalar
        bu şirkete kendiliğinden yazmasın diye yanıt tarihi şirketin bir geçmiş kaydına işlenir: varsa
        başarısız iletisine, yoksa hiçbir zaman gönderilmeyen "atlandı" durumlu bir işaret kaydına
        (`campaign_id` boş olduğu için yeniden sıraya alınamaz). Kullanıcı "yine de gönder" ile aşabilir.
        """
        if not orphans:
            return
        summary = self.summary
        replied_companies = campaigns.replied_company_ids(self.user_id)
        marked = 0
        for company_id, members in orphans.items():
            members.sort(key=lambda item: item[1].id)
            carried: list[OutreachMessage] = []
            for key, _row in members:
                hit = self.messages.get(key) or existing.get(legacy_message_key(key))
                if hit is not None:
                    carried.append(hit)
            rest = len(members) - 1
            if any(item.replied_at is not None for item in carried):
                summary.present("replies")
            elif company_id in replied_companies:
                rest = len(members)
            else:
                key = members[0][0]
                stamps = sorted(
                    stamp for stamp in (self._moment(item.replied_at) for _key, item in members) if stamp
                )
                replied_at = stamps[0] if stamps else self.now
                if carried:
                    carried[0].replied_at = replied_at
                else:
                    contact = self.contact_of[key]
                    marker = OutreachMessage(
                        user_id=self.user_id,
                        company_id=company_id,
                        contact_id=contact.id,
                        to_email=key,
                        subject="",
                        body="",
                        status=MessageStatus.SKIPPED,
                        attempts=0,
                        replied_at=replied_at,
                        last_error=REPLY_MARKER_TEXT,
                        smtp_message_id=legacy_message_key(key),
                        source=MESSAGE_SOURCE,
                    )
                    db.session.add(marker)
                    self.messages[key] = marker
                replied_companies.add(company_id)
                marked += 1
                summary.imported("replies")
            if rest:
                summary.skipped("replies", "şirketin yanıtı tek kayıtta tutulur", count=rest)
        db.session.flush()
        if marked:
            summary.note(
                f"{marked} şirkette yanıt işareti vardı ama gönderilmiş adres kalmamıştı; yanıt şirketin "
                "geçmişine işlendi, yeni kampanyalar bu şirketleri “yanıt verdi” sayıp dışarıda bırakır."
            )

    # --- Başvurular -------------------------------------------------------------------------------

    def _applications(self) -> None:
        """Yazılmış her şirket için outreach kuralındaki başvuru kaydı (şirket başına tek `cold_email`).

        Kayıt `get_or_create_for_outreach` ile bulunur ya da açılır. Aşama `change_stage` ile DEĞİL
        doğrudan yazılır: `change_stage` olay yayar, hatırlatmalar modülü de geçmişe tarihli bir takip
        hatırlatması kurardı. Bildirim de yazılmaz. Zaman çizelgesi olayları özgün tarihleri taşır.
        """
        summary = self.summary
        by_company: dict[int, list[OutreachMessage]] = {}
        for message in self.messages.values():
            if message.status == MessageStatus.SENT and message.company_id is not None:
                by_company.setdefault(message.company_id, []).append(message)
        if not by_company:
            return
        known = set(db.session.scalars(select(Application.id).where(Application.user_id == self.user_id)))
        touched = {message.id for message in self.touched}
        rules = applications_service.get_rules(self.user_id)
        add_event = applications_service.add_event
        for company_id, messages in by_company.items():
            summary.found("applications")
            messages.sort(key=lambda item: (item.sent_at or utcnow(), item.id))
            application = applications_service.get_or_create_for_outreach(self.user_id, company_id)
            created = application.id not in known
            if created:
                known.add(application.id)
                first_sent = messages[0].sent_at or utcnow()
                replies = sorted(item.replied_at for item in messages if item.replied_at is not None)
                application.applied_at = first_sent
                application.stage = ApplicationStage.APPLIED
                application.stage_changed_at = first_sent
                created_event = db.session.scalars(
                    select(ApplicationEvent).where(
                        ApplicationEvent.application_id == application.id,
                        ApplicationEvent.kind == EventKind.CREATED,
                    )
                ).first()
                if created_event is not None:
                    created_event.occurred_at = first_sent
                add_event(
                    self.user_id,
                    application.id,
                    EventKind.STAGE_CHANGED,
                    {"old": ApplicationStage.PREPARING.value, "new": ApplicationStage.APPLIED.value},
                    EventSource.OUTREACH,
                    first_sent,
                )
                if replies and rules.reply_moves_to_screening:
                    application.stage = ApplicationStage.SCREENING
                    application.stage_changed_at = max(replies[0], first_sent)
                    add_event(
                        self.user_id,
                        application.id,
                        EventKind.STAGE_CHANGED,
                        {"old": ApplicationStage.APPLIED.value, "new": ApplicationStage.SCREENING.value},
                        EventSource.OUTREACH,
                        application.stage_changed_at,
                    )
                summary.imported("applications")
            else:
                summary.present("applications")

            scope = messages if created else [item for item in messages if item.id in touched]
            for message in scope:
                if message.application_id is None:
                    message.application_id = application.id
                if not applications_service.event_exists(
                    self.user_id, application.id, EventKind.EMAIL_SENT, message.id
                ):
                    add_event(
                        self.user_id,
                        application.id,
                        EventKind.EMAIL_SENT,
                        {"message_id": message.id, "to_email": message.to_email, "subject": message.subject},
                        EventSource.OUTREACH,
                        message.sent_at,
                    )
            replied = sorted(
                (item for item in scope if item.replied_at is not None),
                key=lambda item: (item.replied_at or utcnow(), item.id),
            )
            # Eski araç yanıtı şirket düzeyinde işaretliyordu: şirket başına tek yanıt olayı yazılır.
            if replied and not applications_service.event_exists(
                self.user_id, application.id, EventKind.REPLY_RECEIVED, replied[0].id
            ):
                add_event(
                    self.user_id,
                    application.id,
                    EventKind.REPLY_RECEIVED,
                    {"message_id": replied[0].id, "from_email": "", "subject": ""},
                    EventSource.OUTREACH,
                    replied[0].replied_at,
                )

    # --- Tercihler ve aktarılmayanlar -------------------------------------------------------------

    def _prefixes(self) -> None:
        summary = self.summary
        if not self.data.prefixes:
            return
        current = companies_service.get_prefixes(self.user_id)
        merged = list(current)
        for raw in self.data.prefixes:
            summary.found("prefixes")
            try:
                cleaned = companies_service.clean_prefixes([raw])
            except DomainError:
                summary.skipped("prefixes", "geçersiz önek")
                continue
            if not cleaned:
                summary.skipped("prefixes", "boş önek")
            elif cleaned[0] in merged:
                summary.present("prefixes")
            elif len(merged) >= companies_service.MAX_PREFIXES:
                summary.skipped("prefixes", f"en fazla {companies_service.MAX_PREFIXES} önek tanımlanabilir")
            else:
                merged.append(cleaned[0])
                summary.imported("prefixes")
        if merged != current:
            companies_service.set_prefixes(self.user_id, merged)

    def _not_imported(self) -> None:
        summary = self.summary
        settings = self.data.settings
        if self.data.schedules:
            summary.found("schedules", len(self.data.schedules))
            summary.skipped(
                "schedules",
                "aktarılmaz (zamanlanmış başlatma gönderim başlatırdı)",
                count=len(self.data.schedules),
            )
        if settings.interval_minutes is not None or settings.batch_size is not None:
            summary.found("send_settings")
            summary.skipped("send_settings", "kampanya başına ayarlanır")
            summary.note(
                f"Eski gönderim ayarı: {settings.interval_minutes or 5} dakikada bir "
                f"{settings.batch_size or 1} ileti. Yeni kampanya oluştururken bu değerleri girebilirsiniz."
            )
        if settings.scheduler_active:
            summary.note(
                "Eski araçta otomatik gönderim açık görünüyordu; burada hiçbir gönderim başlatılmadı. "
                "Çift gönderim olmaması için eski aracı durdurun."
            )
        summary.note(
            "Eski araç gönderilmeyecekler listesi ve adres doğrulama sonucu saklamıyordu; "
            "bu türlerde aktarılacak veri yok."
        )
        summary.note("Hiçbir ileti sıraya alınmadı, kampanya ya da görev başlatılmadı, e-posta gönderilmedi.")
        if self.data.missing:
            summary.note(
                "Eski şema sürümü: şu tablo ve sütunlar bu yedekte yok, varsayılanla okundu: "
                + ", ".join(self.data.missing)
                + "."
            )
