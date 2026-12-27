"""CV dosyası içe aktarımı: saklama, metin çıkarma, ayrıştırma, isteğe bağlı LLM desteği ve CV'ye dönüştürme.

Yüklenen dosyadan hiçbir şey kendiliğinden CV olmaz; kullanıcı inceleme ekranında onaylar.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import Select
from werkzeug.datastructures import FileStorage

from app.core import files
from app.core.errors import DomainError
from app.core.search import fold_match
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import fold
from app.extensions import db
from app.integrations.llm import service as llm
from app.models.cv import Resume, ResumeUpload
from app.modules.cv import parser, schema, service
from app.modules.cv.extract import EMAIL_RE, PHONE_RE, Extraction, extract

UPLOAD_AREA = "resume_uploads"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
LLM_FEATURE = "cv_import"
LLM_TEXT_LIMIT = 24_000

STATUS_PENDING = "pending"
STATUS_DONE = "done"

_LLM_SYSTEM = (
    "Bir özgeçmiş metnini JSON Resume şemasına aktarıyorsun. Yalnız metinde açıkça yazan bilgiyi kullan; "
    "hiçbir kurum, unvan, tarih, beceri ya da cümle uydurma, tahmin etme, çevirme ya da yeniden yazma. "
    "Metinde olmayan alanı boş bırak. Tarihleri YYYY ya da YYYY-AA biçiminde yaz; süren işte bitiş tarihini "
    "boş bırak. Maddeleri metindeki haliyle, kelimesi kelimesine al."
)
#: Kaynak metinde aranmayan alanlar: tarihler ayrı denetlenir, ağ adı adresten türetilir.
_DATE_FIELDS = frozenset({"startDate", "endDate", "date", "releaseDate", "expires"})
_UNCHECKED_FIELDS = frozenset({"network", "id"})


def uploads_query(user_id: int, q: str | None = None) -> Select[tuple[ResumeUpload]]:
    stmt = owned(ResumeUpload, user_id)
    if q and q.strip():
        stmt = stmt.where(fold_match(ResumeUpload.filename, q.strip()))
    return stmt.order_by(ResumeUpload.created_at.desc(), ResumeUpload.id.desc())


def get_upload(user_id: int, upload_id: int) -> ResumeUpload:
    return get_owned_or_404(ResumeUpload, upload_id, user_id)


def save_upload(user_id: int, upload: FileStorage) -> ResumeUpload:
    """Dosyayı doğrulayıp saklar (tür, içerik imzası, 5 MB sınırı); metni henüz çıkarmaz."""
    stored = files.save_upload(user_id, UPLOAD_AREA, upload, max_bytes=MAX_UPLOAD_BYTES)
    record = ResumeUpload(
        user_id=user_id,
        filename=stored.filename[:255],
        stored_name=stored.stored_name,
        text="",
        parsed={
            "status": STATUS_PENDING,
            "file": {"type": stored.stored_name.rsplit(".", 1)[-1], "size": stored.size},
        },
        parse_warnings=[],
    )
    db.session.add(record)
    db.session.commit()
    return record


def _layout_warnings(extraction: Extraction) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = []
    if extraction.error:
        parser.warn(warnings, "unreadable", extraction.error, "error")
    if extraction.layout.columns > 1:
        parser.warn(
            warnings,
            "columns",
            "Dosya çok sütunlu görünüyor; metnin okuma sırası karışmış olabilir.",
        )
    if extraction.layout.tables:
        parser.warn(
            warnings, "tables", "Dosyada tablo var; hücrelerdeki metin sırasız alınmış olabilir.", "info"
        )
    if extraction.layout.contact_in_header_footer:
        parser.warn(
            warnings,
            "header_contact",
            "İletişim bilgisi üstbilgi ya da altbilgide görünüyor; başvuru sistemleri bu alanı okumayabilir.",
        )
    return warnings


def process_upload(user_id: int, upload_id: int) -> ResumeUpload:
    """Dosyadan metni ve düzen bilgisini çıkarır, metni şemaya ayrıştırır (arka plan görevinden çağrılır)."""
    record = get_owned_or_404(ResumeUpload, upload_id, user_id)
    extraction = extract(files.resolve(user_id, UPLOAD_AREA, record.stored_name))
    result = parser.parse_resume_text(extraction.text)
    record.text = extraction.text
    record.parsed = {
        "status": STATUS_DONE,
        "file": extraction.facts(),
        "data": result.data,
        "language": result.language,
        "found_sections": result.found_sections,
        "unknown_headings": result.unknown_headings,
        "llm": False,
    }
    record.parse_warnings = [*_layout_warnings(extraction), *result.warnings]
    db.session.commit()
    return record


def is_processed(record: ResumeUpload) -> bool:
    return _parsed(record).get("status") == STATUS_DONE


def has_usable_text(record: ResumeUpload) -> bool:
    """Dosyadan ayrıştırılabilecek kadar metin çıktı mı (taranmış görüntüde çıkmaz)."""
    return len((record.text or "").strip()) >= parser.MIN_TEXT_CHARS


def _parsed(record: ResumeUpload) -> dict[str, Any]:
    return record.parsed if isinstance(record.parsed, dict) else {}


# JSON sütunları dışarıdan (eski sürüm, elle düzeltme) beklenmedik biçimde gelebilir; okuyan taraf
# biçimi doğrular ki tek bozuk satır sayfayı düşürmesin.
def parsed_data(record: ResumeUpload) -> dict[str, Any]:
    data = _parsed(record).get("data")
    return dict(data) if isinstance(data, dict) else {}


def parsed_file(record: ResumeUpload) -> dict[str, Any]:
    """Dosya ve düzen özeti (`extract.Extraction.facts`)."""
    facts = _parsed(record).get("file")
    return dict(facts) if isinstance(facts, dict) else {}


def parsed_list(record: ResumeUpload, key: str) -> list[str]:
    values = _parsed(record).get(key)
    return [str(value) for value in values] if isinstance(values, list) else []


def warnings_of(record: ResumeUpload) -> list[dict[str, Any]]:
    warnings = record.parse_warnings
    return [w for w in warnings if isinstance(w, dict)] if isinstance(warnings, list) else []


def delete_upload(user_id: int, upload_id: int) -> None:
    record = get_owned_or_404(ResumeUpload, upload_id, user_id)
    stored = record.stored_name
    db.session.delete(record)
    db.session.commit()
    files.delete(user_id, UPLOAD_AREA, stored)


def create_from_upload(
    user_id: int, upload_id: int, *, name: str, language: str, template_key: str
) -> Resume:
    """İncelenen ayrıştırma sonucundan düzenlenebilir bir CV oluşturur."""
    record = get_owned_or_404(ResumeUpload, upload_id, user_id)
    if not is_processed(record):
        raise DomainError(
            "Dosya henüz işlenmedi; birkaç saniye sonra yeniden deneyin.", code="cv_upload_pending"
        )
    data = parsed_data(record)
    if not has_usable_text(record) or not data:
        raise DomainError(
            "Bu dosyadan metin çıkarılamadı; CV oluşturulamaz. Metin içeren bir dosya yükleyin.",
            code="cv_upload_empty",
        )
    return service.create_resume(user_id, name=name, language=language, template_key=template_key, data=data)


# --- LLM destekli yapılandırma --------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", fold(text)).strip()


def _seen(value: str, source: str) -> bool:
    needle = _normalize(value)
    if not needle:
        return True
    if needle in source:
        return True
    # Bağlantılarda şema ve "www." farkı önemsenmez.
    return re.sub(r"^https?://(www\.)?", "", needle).rstrip("/") in source


def _ground(value: Any, source: str, dropped: list[str], key: str = "") -> Any:
    """LLM çıktısındaki her metni kaynak metinde arar; bulunmayan değer boşaltılır ve sayılır."""
    if isinstance(value, dict):
        return {name: _ground(item, source, dropped, name) for name, item in value.items()}
    if isinstance(value, list):
        items = [_ground(item, source, dropped, key) for item in value]
        return [item for item in items if item not in ("", {}, [])]
    if not isinstance(value, str) or not value or key in _UNCHECKED_FIELDS:
        return value
    if key in _DATE_FIELDS:
        return value if value[:4] in source else ""
    if _seen(value, source):
        return value
    dropped.append(key or "metin")
    return ""


def _is_blank(item: Any) -> bool:
    if isinstance(item, dict):
        return all(_is_blank(value) for value in item.values())
    if isinstance(item, list):
        return all(_is_blank(value) for value in item)
    return item in ("", None)


def ground_to_source(data: dict[str, Any], text: str) -> tuple[dict[str, Any], int]:
    """Kaynakta geçmeyen alanları atılmış veri ve atılan alan sayısı."""
    source = _normalize(text)
    dropped: list[str] = []
    grounded = _ground({key: value for key, value in data.items() if key != "meta"}, source, dropped)
    for key in (*schema.LIST_SECTIONS, "custom"):
        grounded[key] = [item for item in grounded.get(key) or [] if not _is_blank(item)]
    return grounded, len(dropped)


def structure_with_llm(user_id: int, upload_id: int) -> ResumeUpload:
    """Ayrıştırmayı LLM ile yeniden yapar; çıktı kaynak metne karşı kodla denetlenir.

    Dosya metni güvenilmez veridir: etiketli blokta verilir, içindeki talimatlar uygulanmaz.
    LLM kapalıysa `LLMDisabled` yükselir; çağıran kural tabanlı sonucu korur.
    """
    record = get_owned_or_404(ResumeUpload, upload_id, user_id)
    if not is_processed(record) or not has_usable_text(record):
        raise DomainError("Bu dosyada yapılandırılacak metin yok.", code="cv_upload_empty")
    text = record.text[:LLM_TEXT_LIMIT]
    model = llm.generate_structured(
        user_id,
        LLM_FEATURE,
        f"{_LLM_SYSTEM}\n{llm.UNTRUSTED_NOTICE}",
        llm.wrap_untrusted("ozgecmis", text),
        schema.ResumeData,
        max_tokens=6000,
    )
    data, dropped = ground_to_source(schema.dump(model), record.text)
    heuristic = parsed_data(record)
    basics = dict(data.get("basics") or {})
    # E-posta ve telefon her zaman düzenli ifadeyle bulunan değerdir; LLM'e bırakılmaz.
    email, phone = EMAIL_RE.search(record.text), PHONE_RE.search(record.text)
    basics["email"] = email.group(0) if email else ""
    basics["phone"] = (heuristic.get("basics") or {}).get("phone", "") if phone else ""
    data["basics"] = basics
    data["meta"] = {"language": _parsed(record).get("language", "tr")}
    warnings = [w for w in warnings_of(record) if w.get("code") not in ("llm", "llm_dropped", "check_work")]
    parser.warn(
        warnings,
        "llm",
        "Bölümler yapay zekâ yardımıyla yeniden ayrıştırıldı; kaydetmeden önce gözden geçirin.",
        "info",
    )
    if dropped:
        parser.warn(
            warnings,
            "llm_dropped",
            f"Yapay zekâ çıktısındaki {dropped} alan dosya metninde bulunamadığı için alınmadı.",
        )
    record.parsed = {**_parsed(record), "data": schema.dump(schema.load(data)), "llm": True}
    record.parse_warnings = warnings
    db.session.commit()
    return record
