"""`app/static/icons/sprite.svg` dosyasını Lucide ikonlarından üretir.

Kullanım (ikonlar depoda tutulmaz; `lucide-static` paketi geçici bir klasöre açılır):

    npm pack lucide-static@<sürüm> --pack-destination /tmp/lucide && tar -xzf /tmp/lucide/*.tgz -C /tmp/lucide
    .venv/bin/python -I scripts/build_icon_sprite.py /tmp/lucide/package/icons

Ad listesi `app/static/icons/icons.txt` dosyasıdır. Listede olup pakette bulunmayan ad hata verir.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "app" / "static" / "icons"
LIST_FILE = ICON_DIR / "icons.txt"
SPRITE_FILE = ICON_DIR / "sprite.svg"

_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SVG_BODY = re.compile(r"<svg\b[^>]*>(.*)</svg>", re.DOTALL)
_VIEW_BOX = re.compile(r'viewBox="([0-9. ]+)"')
_LICENSE = re.compile(r"@license (lucide-static v[0-9.]+ - [A-Za-z0-9.-]+)")
#: Yalnız çizim öğeleri kabul edilir; betik ya da dış başvuru taşıyabilecek hiçbir şey sprite'a girmez.
_ALLOWED_TAGS = {"path", "circle", "rect", "line", "polyline", "polygon", "ellipse", "g"}
_TAG = re.compile(r"<\s*/?\s*([a-zA-Z][a-zA-Z0-9:-]*)")
_FORBIDDEN = re.compile(r"\son[a-z]+\s*=|href\s*=|<\s*script|javascript:", re.IGNORECASE)


def read_names() -> list[str]:
    names: list[str] = []
    for raw in LIST_FILE.read_text(encoding="utf-8").splitlines():
        name = raw.split("#", 1)[0].strip()
        if not name:
            continue
        if not _NAME.match(name):
            raise SystemExit(f"Geçersiz ikon adı: {name!r}")
        if name not in names:
            names.append(name)
    return names


def symbol_for(name: str, source: str) -> str:
    body_match = _SVG_BODY.search(source)
    if body_match is None:
        raise SystemExit(f"{name}: <svg> gövdesi okunamadı")
    body = re.sub(r"\s+", " ", body_match.group(1)).strip()
    body = re.sub(r"\s*/>", "/>", body)
    body = re.sub(r">\s+<", "><", body)
    if _FORBIDDEN.search(body):
        raise SystemExit(f"{name}: izin verilmeyen içerik")
    for tag in _TAG.findall(body):
        if tag not in _ALLOWED_TAGS:
            raise SystemExit(f"{name}: izin verilmeyen öğe <{tag}>")
    view_box = _VIEW_BOX.search(source)
    box = view_box.group(1) if view_box else "0 0 24 24"
    return f'<symbol id="{name}" viewBox="{box}">{body}</symbol>'


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    source_dir = Path(argv[1])
    if not source_dir.is_dir():
        raise SystemExit(f"Klasör bulunamadı: {source_dir}")
    names = read_names()
    symbols: list[str] = []
    missing: list[str] = []
    notice = "lucide-static - ISC"
    for name in names:
        icon_file = source_dir / f"{name}.svg"
        if not icon_file.is_file():
            missing.append(name)
            continue
        source = icon_file.read_text(encoding="utf-8")
        found = _LICENSE.search(source)
        if found:
            notice = found.group(1)
        symbols.append(symbol_for(name, source))
    if missing:
        raise SystemExit("Pakette bulunmayan ikonlar: " + ", ".join(missing))
    lines = [
        f"<!-- {notice} · https://lucide.dev · scripts/build_icon_sprite.py ile üretilir, elle düzenlenmez -->",
        '<svg xmlns="http://www.w3.org/2000/svg" fill="none" stroke="currentColor" stroke-width="2"'
        ' stroke-linecap="round" stroke-linejoin="round">',
        *symbols,
        "</svg>",
    ]
    SPRITE_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(symbols)} ikon yazıldı: {SPRITE_FILE.relative_to(ROOT)} ({SPRITE_FILE.stat().st_size} bayt)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
