"""ATS denetimi iş kuralları. İşlevler `user_id` alır, `current_user`'a bakmaz.

Bir denetim üç parçadan oluşur: dosyanın otomatik okunabilirliği (`rules.lint_parseability`), içerik
denetimi (`rules.lint_content`) ve ilanın aradıklarıyla örtüşme (`coverage.compare`). Sonuç
`AtsReport.result` içinde saklanır; rapor, alındığı andaki CV ve ilan metninin fotoğrafıdır.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, or_

from app.core import skills as skill_dictionary
from app.core.errors import DomainError
from app.core.search import fold_match
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import normalize_ws, truncate
from app.extensions import db
from app.models.application import Application
from app.models.cv import AtsReport, Resume, ResumeUpload, ResumeVersion
from app.models.job import JobPosting
from app.modules.ats import coverage, rules
from app.modules.ats import llm as gap_llm
from app.modules.cv import imports, schema
from app.modules.cv import service as cv_service

RESULT_SCHEMA = 2
MIN_JOB_TEXT = 40
MAX_JOB_TEXT = 30_000
TITLE_MAX = 140

KIND_RESUME = "resume"
KIND_VERSION = "version"
KIND_UPLOAD = "upload"
KIND_LABELS = {KIND_RESUME: "CV", KIND_VERSION: "CV sürümü", KIND_UPLOAD: "Yüklenen dosya"}

DISCLAIMER = (
    "Bu denetim, yaygın başvuru sistemlerinin bilinen davranışlarına ve bu uygulamanın beceri sözlüğüne "
    "dayanır. Gerçek sistemler birbirinden farklı çalışır; sonuç bir kabul ya da ret tahmini değildir."
)


@dataclass(slots=True)
class CvSource:
    """Denetlenecek CV'nin nereden geldiği ve denetim için gereken her şeyi."""

    kind: str
    id: int
    label: str
    text: str
    data: dict[str, Any]
    resume_id: int | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    unknown_headings: list[str] = field(default_factory=list)
    found_sections: list[str] = field(default_factory=list)

    @property
    def is_file(self) -> bool:
        return self.kind == KIND_UPLOAD

    def subject(self) -> rules.Subject:
        return rules.Subject(
            text=self.text,
            model=schema.load(self.data),
            is_file=self.is_file,
            facts=self.facts,
            unknown_headings=self.unknown_headings,
            found_sections=self.found_sections,
        )


# --- Kaynaklar ------------------------------------------------------------------------------------


def parse_source(value: str | None) -> tuple[str, int] | None:
    """Formdaki `resume:3` biçimini ayrıştırır."""
    kind, _, raw_id = (value or "").partition(":")
    if kind in KIND_LABELS and raw_id.isdigit():
        return kind, int(raw_id)
    return None


def resolve_source(user_id: int, kind: str, source_id: int) -> CvSource:
    """Kullanıcının kendi CV'si, sürümü ya da yüklediği dosya; başkasınınki 404."""
    if kind == KIND_RESUME:
        resume = get_owned_or_404(Resume, source_id, user_id)
        data = cv_service.data_of(resume)
        return CvSource(
            kind, resume.id, resume.name, cv_service.resume_plain_text(data), data, resume_id=resume.id
        )
    if kind == KIND_VERSION:
        version = get_owned_or_404(ResumeVersion, source_id, user_id)
        data = dict(version.data or {})
        label = f"{version.resume.name} · {version.label}"
        return CvSource(
            kind, version.id, label, cv_service.resume_plain_text(data), data, resume_id=version.resume_id
        )
    if kind == KIND_UPLOAD:
        upload = get_owned_or_404(ResumeUpload, source_id, user_id)
        if not imports.is_processed(upload):
            raise DomainError(
                "Bu dosya henüz okunmadı. Birkaç saniye sonra yeniden deneyin.", code="ats_upload_pending"
            )
        return CvSource(
            kind,
            upload.id,
            upload.filename,
            upload.text or "",
            imports.parsed_data(upload),
            facts=imports.parsed_file(upload),
            unknown_headings=imports.parsed_list(upload, "unknown_headings"),
            found_sections=imports.parsed_list(upload, "found_sections"),
        )
    raise DomainError("Denetlenecek CV'yi seçin.", code="ats_source_missing")


def source_choices(user_id: int, limit: int = 50) -> list[tuple[str, str]]:
    """Formdaki CV seçenekleri: önce CV'ler, sonra son sürümler ve okunmuş dosyalar."""
    choices = [
        (f"{KIND_RESUME}:{resume.id}", f"CV: {resume.name}")
        for resume in cv_service.all_resumes(user_id, limit)
    ]
    versions = db.session.scalars(cv_service.versions_query(user_id).limit(limit))
    choices += [(f"{KIND_VERSION}:{v.id}", f"Sürüm: {v.resume.name} · {v.label}") for v in versions]
    uploads = db.session.scalars(imports.uploads_query(user_id).limit(limit))
    choices += [
        (f"{KIND_UPLOAD}:{upload.id}", f"Dosya: {upload.filename}")
        for upload in uploads
        if imports.is_processed(upload)
    ]
    return choices


def default_source(user_id: int) -> str:
    resume = cv_service.default_resume(user_id)
    return f"{KIND_RESUME}:{resume.id}" if resume else ""


# --- İlan -----------------------------------------------------------------------------------------


def job_requirements(job: JobPosting) -> dict[str, Any]:
    """İlanın aradıkları: ilanlar modülünün sözleşme işlevinden (ARCHITECTURE bölüm 8).

    Çağrı gerçektir; `jobs.service.job_requirements` adı değişirse sessiz bir yedeğe düşülmez, hata
    görünür olur (tests/modules/ats/test_integration.py bunu sınar).
    """
    from app.modules.jobs import service as jobs_service

    found = jobs_service.job_requirements(job)
    return {
        "skills": [str(name) for name in found.get("skills") or [] if name],
        "text": str(found.get("text") or ""),
    }


def get_job(user_id: int, job_id: int) -> JobPosting:
    return get_visible_or_404(JobPosting, job_id, user_id)


def job_of(user_id: int, report: AtsReport) -> JobPosting | None:
    """Raporun ilanı; silinmiş ya da artık görülemiyorsa None (rapor yine de açılır)."""
    if report.job_id is None:
        return None
    return db.session.scalars(visible(JobPosting, user_id).where(JobPosting.id == report.job_id)).first()


def job_choices(user_id: int, limit: int = 50) -> list[tuple[str, str]]:
    """Kullanıcının kaydettiği ve hâlâ görebildiği ilanlar (form seçenekleri).

    Kaydedilen ilan sonradan yayından kalkmış olabilir; başlığı seçeneklerde görünmeye devam etmemeli.
    """
    return cv_service.saved_job_choices(user_id, limit)


def _title_of(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return truncate(normalize_ws(line), TITLE_MAX)
    return "Yapıştırılan ilan"


# --- Denetim --------------------------------------------------------------------------------------


def build_result(
    user_id: int,
    source: CvSource,
    job_text: str,
    *,
    job_skills: list[str] | None = None,
    title: str,
    company: str = "",
) -> dict[str, Any]:
    """Saklanacak sonuç sözlüğü. Saf hesap; veritabanına yazmaz."""
    subject = source.subject()
    cv_skills = cv_service.resume_skills(source.data) if source.data else []
    # Kurum adı gereksinim değildir: «Örnek Lojistik A.Ş.» satırı «lojistik» istenmiş gibi sayılmasın.
    lines = job_text.splitlines()
    compared_text = "\n".join(
        line for line in lines if not company or normalize_ws(line) != normalize_ws(company)
    )
    if company and job_skills:
        from_company = set(skill_dictionary.skill_names(company, user_id))
        job_skills = [name for name in job_skills if name not in from_company]
    compared = coverage.compare(
        compared_text, source.text, user_id=user_id, job_skills=job_skills, cv_skills=cv_skills
    )
    return {
        "schema": RESULT_SCHEMA,
        "title": title,
        "company": company,
        "source": {"kind": source.kind, "label": source.label},
        "lint": [finding.to_dict() for finding in rules.lint_parseability(subject)],
        "content": [finding.to_dict() for finding in rules.lint_content(subject)],
        "coverage": compared.to_dict(),
        "job_chars": len(job_text),
        "llm": None,
    }


def run_check(
    user_id: int,
    *,
    kind: str,
    source_id: int,
    job_id: int | None = None,
    job_text: str = "",
) -> AtsReport:
    """CV'yi ilana göre denetler ve raporu kaydeder. İlan ya kayıtlı bir ilan ya da yapıştırılan metindir."""
    source = resolve_source(user_id, kind, source_id)
    job_skills: list[str] | None = None
    company = ""
    if job_id is not None:
        job = get_job(user_id, job_id)
        found = job_requirements(job)
        text, job_skills = str(found["text"]), list(found["skills"])
        title, company = job.title, job.company_name or ""
    else:
        text = (job_text or "").replace("\r\n", "\n").strip()
        if len(text) < MIN_JOB_TEXT:
            raise DomainError(
                f"İlan metni çok kısa. En az {MIN_JOB_TEXT} karakterlik ilan metnini yapıştırın.",
                code="ats_job_short",
            )
        title = _title_of(text)
    text = text[:MAX_JOB_TEXT]
    report = AtsReport(
        user_id=user_id,
        resume_id=source.resume_id if source.kind != KIND_UPLOAD else None,
        resume_version_id=source.id if source.kind == KIND_VERSION else None,
        upload_id=source.id if source.kind == KIND_UPLOAD else None,
        job_id=job_id,
        job_text=text,
        result=build_result(user_id, source, text, job_skills=job_skills, title=title, company=company),
        llm_used=False,
    )
    db.session.add(report)
    db.session.commit()
    return report


def source_ref(report: AtsReport) -> tuple[str, int] | None:
    """Raporun denetlediği CV hâlâ duruyorsa (tür, id)."""
    if report.upload_id:
        return KIND_UPLOAD, report.upload_id
    if report.resume_version_id:
        return KIND_VERSION, report.resume_version_id
    if report.resume_id:
        return KIND_RESUME, report.resume_id
    return None


def rerun(user_id: int, report_id: int) -> AtsReport:
    """Aynı CV'yi (şimdiki haliyle) aynı ilan metnine göre yeniden denetler; eski rapor durur."""
    report = get_report(user_id, report_id)
    ref = source_ref(report)
    if ref is None:
        raise DomainError("Bu raporun CV'si silinmiş; yeni bir denetim başlatın.", code="ats_source_gone")
    # Sürüm değişmezdir; yeniden denetimin anlamı CV'nin güncel halidir.
    kind, source_id = (KIND_RESUME, report.resume_id) if report.resume_id else ref
    if job_of(user_id, report) is not None:
        return run_check(user_id, kind=kind, source_id=int(source_id), job_id=report.job_id)
    return run_check(user_id, kind=kind, source_id=int(source_id), job_text=report.job_text)


# --- Okuma ----------------------------------------------------------------------------------------


def get_report(user_id: int, report_id: int) -> AtsReport:
    return get_owned_or_404(AtsReport, report_id, user_id)


def list_query(user_id: int, q: str | None = None) -> Select[tuple[AtsReport]]:
    stmt = owned(AtsReport, user_id)
    term = normalize_ws(q or "")
    if term:
        # `fold_match`: Türkçe harflerde de büyük/küçük ve aksan farkı gözetmez; aramadaki % ve _
        # joker değil, düz karakterdir. Yalnız kullanıcının kendi raporlarının satırlarında çalışır.
        # İlan yalnız kullanıcı onu HÂLÂ görebiliyorsa eşleşmeye katılır (`tenancy.visible`): yayından
        # kalkan bir ilanın şimdiki unvanı ve kurumu, eski raporun sahibince aramayla sınanamaz.
        visible_jobs = visible(JobPosting, user_id).subquery()
        stmt = stmt.outerjoin(visible_jobs, visible_jobs.c.id == AtsReport.job_id).where(
            or_(
                fold_match(AtsReport.job_text, term),
                fold_match(visible_jobs.c.title, term),
                fold_match(visible_jobs.c.company_name, term),
            )
        )
    return stmt.order_by(AtsReport.created_at.desc(), AtsReport.id.desc())


def view(report: AtsReport) -> dict[str, Any]:
    """Şablonun güvenle okuyacağı sonuç. Eski ya da eksik kayıtlar boş bölümlerle döner."""
    result = report.result if isinstance(report.result, dict) else {}
    cover = result.get("coverage") if isinstance(result.get("coverage"), dict) else {}
    items = [item for item in cover.get("items") or [] if isinstance(item, dict)]
    lint = [item for item in result.get("lint") or [] if isinstance(item, dict)]
    content = [item for item in result.get("content") or [] if isinstance(item, dict)]
    source = result.get("source") if isinstance(result.get("source"), dict) else {}
    return {
        "complete": result.get("schema") == RESULT_SCHEMA,
        "title": str(result.get("title") or _title_of(report.job_text or "")),
        "company": str(result.get("company") or ""),
        "source_kind": str(source.get("kind") or ""),
        "source_label": str(source.get("label") or "Silinmiş CV"),
        "lint": lint,
        "content": content,
        "lint_counts": rules.issue_count(lint),
        "content_counts": rules.issue_count(content),
        "items": items,
        "statements": coverage.statements(items),
        "counts": coverage.counts(items),
        "zones_detected": bool(cover.get("zones_detected")),
        "used_keywords": bool(cover.get("used_keywords")),
        "llm": result.get("llm") if isinstance(result.get("llm"), dict) else None,
    }


def history(user_id: int, report: AtsReport, limit: int = 10) -> list[AtsReport]:
    """Aynı ilan için alınmış diğer raporlar (karşılaştırma için), yeniden eskiye."""
    stmt = owned(AtsReport, user_id).where(AtsReport.id != report.id)
    if report.job_id is not None:
        stmt = stmt.where(AtsReport.job_id == report.job_id)
    else:
        stmt = stmt.where(AtsReport.job_id.is_(None), AtsReport.job_text == report.job_text)
    return list(
        db.session.scalars(stmt.order_by(AtsReport.created_at.desc(), AtsReport.id.desc()).limit(limit))
    )


def recent(user_id: int, limit: int = 50) -> list[AtsReport]:
    return list(db.session.scalars(list_query(user_id).limit(limit)))


def applications_for(user_id: int, job_id: int | None) -> list[Application]:
    """Bu ilana yapılmış başvurular (rapor sayfasındaki bağlantılar için)."""
    if job_id is None:
        return []
    stmt = owned(Application, user_id).where(Application.job_id == job_id).order_by(Application.id.desc())
    return list(db.session.scalars(stmt.limit(5)))


# --- Karşılaştırma --------------------------------------------------------------------------------


@dataclass(slots=True)
class Comparison:
    """İki raporun farkı: `before` eski, `after` yeni rapor."""

    before: AtsReport
    after: AtsReport
    same_job: bool
    coverage_rows: list[dict[str, str]] = field(default_factory=list)
    lint_rows: list[dict[str, str]] = field(default_factory=list)

    def count(self, rows: str, kind: str) -> int:
        return sum(1 for row in getattr(self, rows) if row["kind"] == kind)


_STATUS_LABELS = {
    coverage.STATUS_MATCH: "karşılanıyor",
    coverage.STATUS_PARTIAL: "kısmen",
    coverage.STATUS_MISSING: "eksik",
}
_STATUS_RANK = {coverage.STATUS_MISSING: 0, coverage.STATUS_PARTIAL: 1, coverage.STATUS_MATCH: 2}
_PROBLEM_LEVELS = frozenset({rules.LEVEL_ERROR, rules.LEVEL_WARN, rules.LEVEL_INFO})


def _problems(findings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(f.get("ref")): f for f in findings if f.get("level") in _PROBLEM_LEVELS}


def compare_reports(user_id: int, first_id: int, second_id: int) -> Comparison:
    """İki raporu karşılaştırır; sıra tarihe göre düzeltilir (eski → yeni)."""
    first, second = get_report(user_id, first_id), get_report(user_id, second_id)
    if first.id == second.id:
        raise DomainError("Karşılaştırmak için iki farklı rapor seçin.", code="ats_compare_same")
    before, after = sorted((first, second), key=lambda report: (report.created_at, report.id))
    old, new = view(before), view(after)
    same_job = (
        before.job_id == after.job_id if before.job_id or after.job_id else before.job_text == after.job_text
    )
    result = Comparison(before=before, after=after, same_job=same_job)

    old_items = {str(item.get("name")): item for item in old["items"]}
    new_items = {str(item.get("name")): item for item in new["items"]}
    for name in list(new_items) + [name for name in old_items if name not in new_items]:
        was, now = old_items.get(name), new_items.get(name)
        if was is None or now is None:
            present = now or was or {}
            kind = "add" if now else "remove"
            if same_job:
                # Aynı ilanda gereksinim listesi değişmez; sözlük güncellemesi fark sayılmaz. Tek istisna
                # kullanıcının CV'sine eklediği (ya da çıkardığı) ve ilanda geçen kendi terimidir.
                if present.get("source") == coverage.SOURCE_OWN:
                    detail = "CV'nize eklediğiniz terim ilanda geçiyor" if now else "terim CV'nizden çıkmış"
                    result.coverage_rows.append({"kind": kind, "text": name, "detail": detail})
                continue
            detail = "yalnız yeni raporun ilanında" if now else "yalnız eski raporun ilanında"
            status = _STATUS_LABELS.get(str(present.get("status")), "")
            result.coverage_rows.append({"kind": kind, "text": name, "detail": f"{detail} · {status}"})
            continue
        old_status, new_status = str(was.get("status")), str(now.get("status"))
        if old_status == new_status:
            result.coverage_rows.append(
                {"kind": "same", "text": name, "detail": _STATUS_LABELS.get(new_status, "")}
            )
            continue
        improved = _STATUS_RANK.get(new_status, 0) > _STATUS_RANK.get(old_status, 0)
        change = (
            f"{_STATUS_LABELS.get(old_status, old_status)} → {_STATUS_LABELS.get(new_status, new_status)}"
        )
        result.coverage_rows.append({"kind": "add" if improved else "remove", "text": name, "detail": change})
    order = {"add": 0, "remove": 1, "change": 2, "same": 3}
    result.coverage_rows.sort(key=lambda row: order[row["kind"]])

    old_problems = _problems(old["lint"] + old["content"])
    new_problems = _problems(new["lint"] + new["content"])
    for ref in sorted(set(old_problems) | set(new_problems)):
        was, now = old_problems.get(ref), new_problems.get(ref)
        if was and not now:
            result.lint_rows.append(
                {"kind": "add", "text": f"{ref} giderildi", "detail": str(was.get("message", ""))}
            )
        elif now and not was:
            result.lint_rows.append(
                {"kind": "remove", "text": f"{ref} yeni bulgu", "detail": str(now.get("message", ""))}
            )
        elif now and was and now.get("message") != was.get("message"):
            result.lint_rows.append(
                {
                    "kind": "change",
                    "text": f"{ref} değişti",
                    "detail": f"{was.get('message')} → {now.get('message')}",
                }
            )
        elif now:
            result.lint_rows.append(
                {"kind": "same", "text": f"{ref} sürüyor", "detail": str(now.get("message", ""))}
            )
    result.lint_rows.sort(key=lambda row: order[row["kind"]])
    return result


# --- Değiştiren işlemler --------------------------------------------------------------------------


def delete_report(user_id: int, report_id: int) -> None:
    report = get_report(user_id, report_id)
    db.session.delete(report)
    db.session.commit()


def tailor_from_report(user_id: int, report_id: int) -> Resume:
    """Raporun CV'sinden bu ilana uyarlanmış kopya üretir (temel CV değişmez)."""
    report = get_report(user_id, report_id)
    resume_id = report.resume_id
    owns = resume_id is not None and db.session.scalar(owned(Resume, user_id).where(Resume.id == resume_id))
    if not owns:
        raise DomainError(
            "Uyarlanmış kopya yalnız düzenleyicideki bir CV'den üretilir. Dosyayı önce CV olarak kaydedin.",
            code="ats_tailor_no_resume",
        )
    shown = view(report)
    job = job_of(user_id, report)
    job_id = job.id if job is not None else None
    return cv_service.create_tailored(
        user_id, resume_id, job_id=job_id, job_title=shown["title"], company=shown["company"]
    )


def analyze_with_llm(user_id: int, report_id: int) -> AtsReport:
    """Rapora doğrulanmış yapay zekâ yorumunu ekler. LLM hataları çağırana yükselir."""
    report = get_report(user_id, report_id)
    ref = source_ref(report)
    if ref is None:
        raise DomainError("Bu raporun CV'si silinmiş; yeni bir denetim başlatın.", code="ats_source_gone")
    source = resolve_source(user_id, *ref)
    analysis = gap_llm.analyze(user_id, report.job_text, source.text)
    # JSON sütunu yerinde değiştirilmez; yeni sözlük atanır ki değişiklik algılansın.
    report.result = {**(report.result or {}), "llm": analysis}
    report.llm_used = True
    db.session.commit()
    return report
