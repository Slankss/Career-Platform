"""İki CV'nin (temel ve uyarlanmış kopya) bölüm bölüm, yan yana satır farkı."""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from app.modules.cv import document as doc
from app.modules.cv.pdf import document_for

HEAD_KEY = "basics"
HEAD_TITLE = "Kişisel bilgiler"


@dataclass(frozen=True, slots=True)
class DiffRow:
    kind: str  # same | change | add | remove
    left: str = ""
    right: str = ""


@dataclass(slots=True)
class DiffSection:
    key: str
    title: str
    rows: list[DiffRow] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(row.kind != "same" for row in self.rows)


@dataclass(slots=True)
class ResumeDiff:
    sections: list[DiffSection] = field(default_factory=list)

    def count(self, kind: str) -> int:
        return sum(1 for section in self.sections for row in section.rows if row.kind == kind)

    @property
    def changed(self) -> bool:
        return any(section.changed for section in self.sections)


def diff_lines(left: list[str], right: list[str]) -> list[DiffRow]:
    """Satır listelerini hizalar: aynı, değişen (karşılıklı), yalnız solda, yalnız sağda."""
    rows: list[DiffRow] = []
    matcher = SequenceMatcher(a=left, b=right, autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            rows.extend(DiffRow("same", line, line) for line in left[a1:a2])
            continue
        olds, news = left[a1:a2], right[b1:b2]
        paired = min(len(olds), len(news))
        rows.extend(DiffRow("change", olds[i], news[i]) for i in range(paired))
        rows.extend(DiffRow("remove", left=line) for line in olds[paired:])
        rows.extend(DiffRow("add", right=line) for line in news[paired:])
    return rows


def _sections(data: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    document = document_for(data, include_hidden=True)
    result: dict[str, tuple[str, list[str]]] = {HEAD_KEY: (HEAD_TITLE, doc.head_lines(document))}
    for section in document.sections:
        result[section.key] = (section.title, [line for line in doc.section_lines(section) if line])
    return result


def diff_resumes(base: dict[str, Any], other: dict[str, Any]) -> ResumeDiff:
    """`base` solda, `other` sağda. Bölümler sağdaki CV'nin sırasıyla, yalnız solda olanlar sonda."""
    left, right = _sections(base), _sections(other)
    result = ResumeDiff()
    for key in [*right, *(key for key in left if key not in right)]:
        left_title, left_lines = left.get(key, ("", []))
        right_title, right_lines = right.get(key, ("", []))
        rows = diff_lines(left_lines, right_lines)
        if rows:
            result.sections.append(DiffSection(key, right_title or left_title, rows))
    return result
