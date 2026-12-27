"""Canlı bileşen kılavuzu (`/system/styleguide`) için örnek veri.

Veritabanına dokunmaz; örnekler meslekten bağımsızdır (farklı alanlardan unvanlar bilinçli seçilmiştir).
Buradaki hiçbir şey gerçek kayıt değildir.
"""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from flask import current_app, request
from wtforms import (
    BooleanField,
    DateField,
    FileField,
    IntegerField,
    PasswordField,
    RadioField,
    SelectField,
    SelectMultipleField,
    StringField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Optional

from app.core import timeutil
from app.core.enums import STATUS_META
from app.core.forms import BaseForm
from app.core.pagination import Page, page_args

TABS: tuple[tuple[str, str], ...] = (
    ("foundations", "Temeller"),
    ("components", "Bileşenler"),
    ("data", "Tablo ve form"),
    ("workbench", "Workbench"),
    ("charts", "Veri gösterimi"),
)

#: Sekme -> sayfa içi bölümler (bağlam kenar çubuğu bağlantıları).
SECTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "foundations": (
        ("renkler", "Renkler"),
        ("yazi", "Yazı"),
        ("bosluk", "Boşluk ve köşe"),
        ("ikonlar", "İkonlar"),
        ("kabuk", "Kabuk"),
    ),
    "components": (
        ("dugmeler", "Düğmeler"),
        ("cipler", "Çipler"),
        ("kartlar", "Kart ve gösterge"),
        ("uyarilar", "Uyarı ve boş durum"),
        ("katmanlar", "Katmanlar"),
        ("bildirimler", "Bildirim ve onay"),
        ("kucukler", "Küçük parçalar"),
    ),
    "data": (
        ("tablo", "Tablo ve toplu seçim"),
        ("suzgec", "Süzgeç çubuğu"),
        ("form", "Form alanları"),
    ),
    "workbench": (
        ("hat", "Aşama hattı"),
        ("gunluk", "Görev günlüğü"),
        ("fark", "Fark listesi"),
        ("denetim", "Denetim bulguları"),
        ("zaman", "Zaman çizelgesi"),
        ("ayarlar", "Anahtar-değer"),
        ("sablon", "Şablon metni"),
    ),
    "charts": (
        ("ilerleme", "İlerleme"),
        ("isi", "Isı haritası"),
        ("cubuk", "Çubuk listesi"),
        ("huni", "Huni"),
    ),
}


class StyleguideForm(BaseForm):
    """`ui.field` makrosunun desteklediği her alan türünden bir örnek."""

    full_name = StringField("Ad soyad", validators=[DataRequired()], render_kw={"autocomplete": "off"})
    email = StringField(
        "E-posta",
        validators=[DataRequired()],
        description="İş başvurularında kullandığınız adres.",
        render_kw={"autocomplete": "off", "inputmode": "email"},
    )
    password = PasswordField(
        "Uygulama parolası",
        validators=[Optional()],
        description="Şifreli saklanır; kaydedildikten sonra yeniden gösterilmez.",
        render_kw={"autocomplete": "off"},
    )
    sector = SelectField(
        "Alan",
        choices=[
            ("", "Seçin"),
            ("security", "Bilgi güvenliği"),
            ("finance", "Finans ve muhasebe"),
            ("health", "Sağlık"),
            ("education", "Eğitim"),
            ("logistics", "Lojistik"),
            ("software", "Yazılım"),
        ],
    )
    cities = SelectMultipleField(
        "Şehirler",
        choices=[("ankara", "Ankara"), ("istanbul", "İstanbul"), ("izmir", "İzmir"), ("bursa", "Bursa")],
        description="Birden çok seçim için Ctrl ya da Cmd tuşunu basılı tutun.",
    )
    start_date = DateField("En erken başlangıç", validators=[Optional()])
    salary = IntegerField(
        "Aylık net beklenti (TL)", validators=[Optional()], render_kw={"inputmode": "numeric"}
    )
    notes = TextAreaField("Notlar", description="Yalnız size görünür.")
    workplace = RadioField(
        "Çalışma biçimi",
        choices=[("onsite", "İş yerinde"), ("hybrid", "Hibrit"), ("remote", "Uzaktan")],
        default="hybrid",
    )
    notify = BooleanField("Yanıt gelince bildir", description="Durum çubuğunda ve hatırlatmalarda görünür.")
    remember = BooleanField("Bu süzgeci hatırla")
    attachment = FileField("Belge", description="PDF ya da DOCX; en çok 5 MB.")


_ROWS: tuple[tuple[str, str, str, str, str, int], ...] = (
    ("Siber güvenlik uzmanı", "Kuzey Sigorta", "Ankara", "interview", "hybrid", 3),
    ("Muhasebe uzmanı", "Ege Tekstil", "İzmir", "applied", "onsite", 12),
    ("Yoğun bakım hemşiresi", "Şifa Hastanesi", "İstanbul", "offer", "onsite", 1),
    ("Matematik öğretmeni", "Çınar Koleji", "Bursa", "screening", "onsite", 6),
    ("Lojistik planlama uzmanı", "Öz Taşımacılık", "Kocaeli", "saved", "hybrid", 0),
    ("Arka uç geliştirici", "Işık Yazılım", "İstanbul", "applied", "remote", 9),
    ("İnsan kaynakları uzmanı", "Güneş Perakende", "Ankara", "no_response", "hybrid", 21),
    ("Makine mühendisi", "Doğu Makine", "Gaziantep", "rejected", "onsite", 30),
    ("Grafik tasarımcı", "Üçgen Ajans", "İzmir", "preparing", "remote", 2),
    ("Satış temsilcisi", "Çağrı Gıda", "Adana", "applied", "onsite", 4),
    ("Veri analisti", "İklim Enerji", "İstanbul", "interview", "hybrid", 7),
    ("Avukat", "Şahin Hukuk Bürosu", "Ankara", "withdrawn", "onsite", 40),
    ("SOC analisti", "Kale Bankası", "İstanbul", "screening", "hybrid", 5),
    ("Diyetisyen", "Yaşam Polikliniği", "Antalya", "saved", "onsite", 0),
)


def _rows() -> list[SimpleNamespace]:
    now = timeutil.utcnow()
    return [
        SimpleNamespace(
            id=index,
            title=title,
            company=company,
            city=city,
            stage=stage,
            workplace=workplace,
            applied_at=now - timedelta(days=days, hours=index) if days else None,
        )
        for index, (title, company, city, stage, workplace, days) in enumerate(_ROWS, start=1)
    ]


def _page(rows: list[SimpleNamespace], tab: str) -> Page[SimpleNamespace]:
    page, _ = page_args()
    per_page = 6
    last = max(1, -(-len(rows) // per_page))
    page = min(page, last)
    start = (page - 1) * per_page
    return Page(
        items=rows[start : start + per_page], page=page, per_page=per_page, total=len(rows), args={"tab": tab}
    )


def _run(
    run_id: int,
    title: str,
    status: str,
    *,
    current: int,
    total: int,
    lines: list[tuple[int, str, str]],
    error: str | None = None,
) -> SimpleNamespace:
    """`TaskRun` görünümünde örnek nesne (yalnız `ui.task_log` makrosunun okuduğu alanlar)."""
    now = timeutil.utcnow()
    return SimpleNamespace(
        id=run_id,
        title=title,
        status=status,
        is_active=status in ("queued", "running"),
        cancel_requested=False,
        progress_current=current,
        progress_total=total,
        percent=round(current * 100 / total) if total else None,
        error=error,
        log=[
            {"t": (now - timedelta(seconds=seconds)).isoformat(), "level": level, "msg": message}
            for seconds, level, message in lines
        ],
    )


def _runs() -> dict[str, SimpleNamespace]:
    return {
        "running": _run(
            900001,
            "Adres doğrulama",
            "running",
            current=18,
            total=40,
            lines=[
                (95, "info", "40 adres sıraya alındı."),
                (80, "info", "ik@kuzeysigorta.example: geçerli"),
                (62, "warn", "bilgi@egetekstil.example: genel kutu, yanıt olasılığı düşük"),
                (41, "info", "kariyer@sifahastanesi.example: geçerli"),
                (12, "info", "18 / 40 tamamlandı"),
            ],
        ),
        "failed": _run(
            900002,
            "Dosyadan içe aktarma",
            "failed",
            current=212,
            total=260,
            error="48 satır içe aktarılamadı. Dosyayı düzeltip yeniden yükleyebilirsiniz.",
            lines=[
                (300, "info", "sirketler.xlsx okundu: 260 satır."),
                (290, "info", "Sütunlar eşlendi: Şirket, Web sitesi, Şehir, E-posta."),
                (250, "warn", "Satır 17: web sitesi boş, e-posta alan adından türetildi."),
                (190, "error", "Satır 64: e-posta adresi geçersiz (ornek@)."),
                (120, "error", "Satır 133-180: zorunlu 'Şirket' sütunu boş."),
                (30, "info", "212 kayıt eklendi, 48 satır atlandı."),
            ],
        ),
    }


def _heat_days() -> list[dict[str, Any]]:
    """Son 12 haftanın örnek etkinliği (belirli bir desenle; rastgelelik yok)."""
    today = timeutil.local_today()
    pattern = (0, 2, 0, 1, 4, 0, 0, 3, 1, 0, 6, 2, 0, 0, 1, 5, 2, 0, 3, 0, 0)
    return [
        {"date": today - timedelta(days=83 - offset), "count": pattern[offset % len(pattern)]}
        for offset in range(84)
    ]


def _timeline() -> list[dict[str, Any]]:
    now = timeutil.utcnow()
    return [
        {
            "at": now + timedelta(days=2),
            "title": "Mülakat planlandı",
            "body": "Görüntülü görüşme, 45 dakika. Olay müdahalesi deneyimi sorulacak.",
            "icon": "calendar",
            "tone": "purple",
            "source": "Elle",
        },
        {
            "at": now - timedelta(hours=5),
            "title": "Yanıt geldi",
            "body": "İnsan kaynakları ön görüşme için uygun zaman sordu.",
            "icon": "reply",
            "tone": "green",
            "source": "Gelen kutusu",
        },
        {
            "at": now - timedelta(days=3),
            "title": "Başvuru gönderildi",
            "icon": "send",
            "tone": "blue",
            "source": "Kariyer sitesi",
        },
        {"at": now - timedelta(days=4), "title": "İlan kaydedildi", "icon": "bookmark", "tone": "gray"},
    ]


@lru_cache(maxsize=2)
def _icon_groups(listing: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """`static/icons/icons.txt` içindeki adlar, dosyadaki küme başlıklarıyla."""
    groups: list[tuple[str, list[str]]] = []
    try:
        lines = listing.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    for raw in lines:
        line = raw.strip()
        if line.startswith("# ---"):
            groups.append((line.removeprefix("# ---").strip(), []))
        elif line and not line.startswith("#"):
            if not groups:
                groups.append(("Genel", []))
            groups[-1][1].append(line)
    return tuple((title, tuple(names)) for title, names in groups if names)


def _status_kinds() -> list[tuple[str, list[str]]]:
    kinds: dict[str, list[str]] = {}
    for kind, value in STATUS_META:
        kinds.setdefault(kind, []).append(value)
    return list(kinds.items())


def _publish_samples(user_id: int) -> SimpleNamespace:
    """`ui.publish_button` durumları: özel kayıt, yayınlanmış kayıt, başkasının yayınladığı kayıt."""
    return SimpleNamespace(
        private=SimpleNamespace(id=900001, user_id=user_id, is_published=False),
        published=SimpleNamespace(id=900002, user_id=user_id, is_published=True),
        foreign=SimpleNamespace(id=900003, user_id=-1, is_published=True),
    )


def samples(user_id: int) -> dict[str, Any]:
    """Şablon bağlamı: etkin sekme, bölüm listesi ve örnek veriler."""
    tab = request.args.get("tab", "foundations")
    if tab not in dict(TABS):
        tab = "foundations"

    form = StyleguideForm(formdata=None, meta={"csrf": False})
    form.full_name.data = "Şule Işık"
    form.email.data = "sule.isik@"
    form.email.errors = ["Geçerli bir e-posta adresi girin."]
    form.notes.data = "İlk görüşmede vardiya düzeni ve nöbet sayısı sorulacak."
    form.notify.data = True

    rows = _rows()
    return {
        "tab": tab,
        "tabs": TABS,
        "sections": SECTIONS[tab],
        "form": form,
        "rows": rows,
        "page": _page(rows, tab),
        "runs": _runs(),
        "heat_days": _heat_days(),
        "timeline_events": _timeline(),
        "status_kinds": _status_kinds(),
        "publish_samples": _publish_samples(user_id),
        "icon_groups": _icon_groups(Path(current_app.static_folder or "") / "icons" / "icons.txt"),
        "now": timeutil.utcnow(),
    }
