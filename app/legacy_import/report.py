"""İçe aktarma özeti: tür başına bulunan / aktarılan / zaten var / atlanan sayıları ve Türkçe tablo.

Tablo ve notlar e-posta adresi ya da ad içermez. Ayrıntı satırları (hangi kayıt neden atlandı) yalnız
`--verbose` ile yazdırılır.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

#: Tablo sırası (tür anahtarı -> görünen ad).
KINDS: dict[str, str] = {
    "companies": "Şirketler",
    "contacts": "Kişi adresleri",
    "tags": "Etiketler",
    "company_tags": "Etiket atamaları",
    "templates": "E-posta şablonları",
    "attachments": "Şablon ekleri",
    "messages": "Gönderim geçmişi",
    "replies": "Yanıt işaretleri",
    "applications": "Başvuru kayıtları",
    "mail_account": "Posta hesabı",
    "prefixes": "Adres önekleri",
    "pending": "Bekleyen gönderimler",
    "schedules": "Zamanlanmış başlatmalar",
    "send_settings": "Gönderim aralığı ve paket",
    "suppressions": "Gönderilmeyecekler",
    "verification": "Doğrulama sonuçları",
}


@dataclass(slots=True)
class Row:
    found: int = 0
    imported: int = 0
    present: int = 0
    skipped: Counter[str] = field(default_factory=Counter)

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())


@dataclass(slots=True)
class Summary:
    dry_run: bool = False
    rows: dict[str, Row] = field(default_factory=lambda: {kind: Row() for kind in KINDS})
    #: Kişisel veri içermeyen açıklamalar (tablonun altında her zaman yazdırılır).
    notes: list[str] = field(default_factory=list)
    #: Kişisel veri içerebilen ayrıntılar; yalnız `--verbose`.
    details: list[str] = field(default_factory=list)

    def found(self, kind: str, count: int = 1) -> None:
        self.rows[kind].found += count

    def imported(self, kind: str, count: int = 1) -> None:
        self.rows[kind].imported += count

    def present(self, kind: str, count: int = 1) -> None:
        self.rows[kind].present += count

    def skipped(self, kind: str, reason: str, detail: str | None = None, count: int = 1) -> None:
        self.rows[kind].skipped[reason] += count
        if detail:
            self.details.append(f"{KINDS[kind]}: {detail} — {reason}")

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def detail(self, text: str) -> None:
        self.details.append(text)

    @property
    def total_imported(self) -> int:
        return sum(row.imported for row in self.rows.values())

    def counts(self) -> dict[str, tuple[int, int, int, int]]:
        """Tür -> (bulunan, aktarılan, zaten var, atlanan); testler ve karşılaştırma için."""
        return {
            kind: (row.found, row.imported, row.present, row.skipped_total) for kind, row in self.rows.items()
        }


def _reasons(row: Row) -> str:
    if not row.skipped:
        return ""
    if len(row.skipped) == 1:
        return next(iter(row.skipped))
    return "; ".join(f"{count} {reason}" for reason, count in sorted(row.skipped.items()))


def render(summary: Summary, *, verbose: bool = False) -> str:
    """Özet tablosu (düz metin, sabit genişlikli sütunlar)."""
    headers = ("Tür", "Bulunan", "Aktarılan", "Zaten var", "Atlanan", "Atlama nedeni")
    table = [
        (
            KINDS[kind],
            str(row.found),
            str(row.imported),
            str(row.present),
            str(row.skipped_total),
            _reasons(row),
        )
        for kind, row in summary.rows.items()
    ]
    widths = [max(len(headers[i]), *(len(line[i]) for line in table)) for i in range(5)]

    def fmt(cells: tuple[str, ...]) -> str:
        first = cells[0].ljust(widths[0])
        numbers = "  ".join(cells[i].rjust(widths[i]) for i in range(1, 5))
        return f"{first}  {numbers}  {cells[5]}".rstrip()

    lines = [fmt(headers), "  ".join("-" * width for width in widths)]
    lines.extend(fmt(line) for line in table)
    lines.append("")
    if summary.dry_run:
        lines.append(
            "Kuru çalıştırma: hiçbir şey yazılmadı. Sayılar, gerçek çalıştırmada olacakları gösterir."
        )
    else:
        lines.append(f"Tamamlandı: {summary.total_imported} kayıt aktarıldı.")
    lines.extend(f"- {note}" for note in summary.notes)
    if verbose and summary.details:
        lines.append("")
        lines.append("Ayrıntılar:")
        lines.extend(f"  {detail}" for detail in summary.details)
    return "\n".join(lines)
