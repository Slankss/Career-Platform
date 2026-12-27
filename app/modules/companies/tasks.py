"""Şirketler arka plan görevleri: içe aktarma ve adres doğrulama. Yalnız servis çağırır."""

from __future__ import annotations

from typing import Any

from app.core import files
from app.core.errors import DomainError
from app.core.tasks import TaskContext
from app.modules.companies import importer, verification

IMPORT_AREA = importer.UPLOAD_AREA
IMPORT_KIND = "companies.import"
VERIFY_KIND = "companies.verify"


def import_companies(
    ctx: TaskContext,
    stored_name: str,
    mapping: dict[str, Any] | None = None,
    sheet: str | None = None,
    has_header: bool | None = None,
) -> None:
    """Yüklenen dosyayı seçilen sütun eşleştirmesiyle içe aktarır; bitince dosyayı siler."""
    if ctx.user_id is None:
        raise DomainError("İçe aktarma bir kullanıcıya ait olmalı.", code="import_no_user")
    path = files.resolve(ctx.user_id, IMPORT_AREA, stored_name)
    table = importer.read_table(path, sheet=sheet, has_header=has_header)
    columns = importer.clean_mapping(mapping, table) if mapping else importer.detect_mapping(table)
    plan = importer.build_plan(ctx.user_id, table, columns)
    ctx.log(
        f"{plan.total_rows} satır okundu: {plan.new_companies} yeni şirket, "
        f"{plan.matched_companies} var olan şirket, {plan.new_contacts} yeni adres."
    )
    skipped = plan.existing + plan.repeated + plan.invalid + plan.suppressed
    if skipped:
        ctx.log(
            f"{skipped} adres atlanacak: {plan.existing} zaten kayıtlı, {plan.repeated} dosyada yinelenen, "
            f"{plan.invalid} geçersiz, {plan.suppressed} yazılmayacaklar listesinde.",
            level="warn",
        )
    result = importer.apply_plan(
        ctx.user_id, plan, progress=ctx.progress, check_cancelled=ctx.check_cancelled
    )
    ctx.result.update(result.as_dict())
    ctx.log(
        f"Tamamlandı: {result.companies_created} şirket ve {result.contacts_added} adres eklendi, "
        f"{result.companies_matched} var olan şirket güncellendi."
    )
    files.delete(ctx.user_id, IMPORT_AREA, stored_name)


def verify_contacts(
    ctx: TaskContext,
    company_ids: list[int] | None = None,
    contact_ids: list[int] | None = None,
    recheck: bool = False,
) -> None:
    """Seçilen (ya da tüm) adresleri doğrulama servisinde denetler."""
    if ctx.user_id is None:
        raise DomainError("Doğrulama bir kullanıcıya ait olmalı.", code="verify_no_user")
    ids = verification.target_ids(
        ctx.user_id, company_ids=company_ids, contact_ids=contact_ids, recheck=recheck
    )
    if not ids:
        ctx.log("Denetlenecek adres yok.")
        return
    ctx.log(f"{len(ids)} adres denetlenecek.")
    ctx.progress(0, len(ids))
    summary = verification.verify_contacts(ctx.user_id, ids, ctx)
    ctx.result.update(summary.as_dict())
    ctx.log(
        f"Tamamlandı: {summary.valid} geçerli, {summary.risky} riskli, {summary.invalid} geçersiz, "
        f"{summary.unknown} belirsiz, {summary.errors} denetlenemedi."
    )
