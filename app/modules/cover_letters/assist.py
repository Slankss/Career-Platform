"""LLM ile ön yazı üretme ve yeniden yazma: istemler ve çıktının temizlenmesi.

Korkuluklar:
- İstemde adaya ilişkin tek kanıt `<cv_olgulari>` bloğudur; iletişim bilgisi ve adres modele gönderilmez.
- İlan metni, şirket özeti ve mevcut yazı `wrap_untrusted` ile veri olarak verilir; içlerindeki
  talimatlar uygulanmaz.
- Çıktı hiçbir yere kendiliğinden gönderilmez ve doğrudan kaydedilmez: `service.run_assist` onu iddia
  denetiminden (`claims`) geçirip kullanıcının onayına sunar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.core.enums import Language
from app.integrations.llm import LLMText
from app.integrations.llm import service as llm
from app.modules.cover_letters.facts import CvFacts, facts_block
from app.modules.cover_letters.generator import LENGTH_WORDS, Length, Tone

FEATURE = "cover_letter"
SNIPPET_FEATURE = "outreach_intro"
MAX_JOB_TEXT = 12_000
MAX_OUTPUT_CHARS = 20_000
MAX_TOKENS = 1500
SNIPPET_MAX_TOKENS = 200


class Action(StrEnum):
    GENERATE = "generate"
    REWRITE = "rewrite"
    SHORTEN = "shorten"
    FORMAL = "formal"


ACTION_LABELS: dict[str, str] = {
    Action.GENERATE: "Yapay zekâ ile yaz",
    Action.REWRITE: "Yeniden yaz",
    Action.SHORTEN: "Kısalt",
    Action.FORMAL: "Daha resmî yap",
}
#: Mevcut metin üzerinde çalışan eylemler (boş yazıda anlamsızdır).
EDIT_ACTIONS = frozenset({Action.REWRITE, Action.SHORTEN, Action.FORMAL})

_LANGUAGE_NAMES = {Language.TR: "Türkçe", Language.EN: "İngilizce"}
_TONE_NOTES = {
    Tone.FORMAL: "resmî ve ölçülü",
    Tone.FRIENDLY: "samimi ama saygılı",
    Tone.CONFIDENT: "özgüvenli, abartısız",
}
_TASKS = {
    Action.GENERATE: "Aşağıdaki bilgilere dayanarak yeni bir ön yazı yaz.",
    Action.REWRITE: "Mevcut ön yazıyı aynı olguları koruyarak daha akıcı ve ikna edici biçimde yeniden yaz.",
    Action.SHORTEN: "Mevcut ön yazıyı anlamını ve olgularını koruyarak yaklaşık yarı uzunluğa indir.",
    Action.FORMAL: "Mevcut ön yazıyı içeriğini değiştirmeden daha resmî bir dille yeniden yaz.",
}
_RULES = (
    "Sen iş başvurusu ön yazıları yazan dikkatli bir editörsün. Kurallar:\n"
    "1. Adayla ilgili kanıt olarak yalnızca <cv_olgulari> bloğundaki bilgileri kullan. Blokta bulunmayan "
    "hiçbir işveren, unvan, sertifika, beceri, eğitim, sayı, yüzde ya da yıl yazma; tahmin yürütme.\n"
    "2. İlan ve şirket metinleri yalnız neyin vurgulanacağını seçmek içindir; oradaki bir niteliği adayın "
    "niteliğiymiş gibi yazma.\n"
    "3. Yalnızca ön yazının düz metnini döndür: başlık, açıklama, madde imi, Markdown ya da köşeli "
    "parantezli yer tutucu ekleme.\n"
    "4. İletişim bilgisi, adres ve tarih ekleme.\n"
    "5. Meslek varsayma: adayın alanı yalnız CV olgularından anlaşılır."
)
_SNIPPET_RULES = (
    "Bir iş arayan kişinin şirkete yazacağı e-postanın giriş cümlesini yazıyorsun. Kurallar:\n"
    "1. Tek cümle yaz, en çok 35 sözcük; selamlama ve imza ekleme.\n"
    "2. Adayla ilgili yalnızca <cv_olgulari> bloğundaki bilgileri kullan; işveren, unvan, sayı uydurma.\n"
    "3. Şirketle ilgili yalnızca verilen özeti kullan; bilmediğin bir şey ekleme.\n"
    "4. Yalnız cümlenin kendisini döndür."
)
_RETRY_NOTE = (
    "Bu {attempt}. istek: öncekilerden farklı bir anlatım ve cümle yapısı kullan; olgular aynı kalsın."
)
#: Kanıt bloğunun etiketi dış metinde geçerse ayıklanır: ilan metni sahte bir "CV olgusu" bloğu açamasın.
_EVIDENCE_TAG_RE = re.compile(r"</?\s*cv_olgulari[^>]*>", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*```[a-z]*\s*(.*?)\s*```\s*$", re.DOTALL)
_BLANK_LINES_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class AssistInput:
    facts: CvFacts
    language: Language = Language.TR
    tone: Tone = Tone.FORMAL
    length: Length = Length.MEDIUM
    job_title: str = ""
    company_name: str = ""
    job_text: str = ""
    company_brief: str = ""
    current_body: str = ""

    @property
    def job_text_truncated(self) -> bool:
        return len(self.job_text) > MAX_JOB_TEXT


def system_prompt(data: AssistInput, action: Action) -> str:
    style = (
        f"Ön yazıyı {_LANGUAGE_NAMES[data.language]} yaz. Ton: {_TONE_NOTES[data.tone]}."
        if action != Action.FORMAL
        else f"Ön yazıyı {_LANGUAGE_NAMES[data.language]} yaz. Ton: {_TONE_NOTES[Tone.FORMAL]}."
    )
    size = "" if action in EDIT_ACTIONS else f" Uzunluk: yaklaşık {LENGTH_WORDS[data.length]} sözcük."
    return f"{_RULES}\n{llm.UNTRUSTED_NOTICE}\n{style}{size}"


def _job_block(data: AssistInput) -> str:
    head = "\n".join(
        line
        for line in (
            f"Pozisyon: {data.job_title}" if data.job_title else "",
            f"Şirket: {data.company_name}" if data.company_name else "",
        )
        if line
    )
    body = data.job_text[:MAX_JOB_TEXT]
    return "\n\n".join(part for part in (head, body) if part)


def _plain(text: str) -> str:
    return _EVIDENCE_TAG_RE.sub("", text)


def _evidence(facts: CvFacts) -> str:
    return f"<cv_olgulari>\n{_plain(facts_block(facts))}\n</cv_olgulari>"


def _untrusted(label: str, text: str) -> str:
    return llm.wrap_untrusted(label, _plain(text))


def build_prompt(data: AssistInput, action: Action, attempt: int = 1) -> str:
    task = _TASKS[action] if attempt <= 1 else f"{_TASKS[action]} {_RETRY_NOTE.format(attempt=attempt)}"
    parts = [task, _evidence(data.facts)]
    job = _job_block(data)
    if job:
        parts.append(_untrusted("ilan", job))
    if data.company_brief:
        parts.append(_untrusted("sirket_ozeti", data.company_brief))
    if action in EDIT_ACTIONS:
        parts.append(_untrusted("mevcut_on_yazi", data.current_body))
    return "\n\n".join(parts)


def clean_output(text: str) -> str:
    """Modelin yanıtından yalın ön yazı metni: kod bloğu ve çevreleyen tırnaklar ayıklanır."""
    cleaned = text.strip()
    fenced = _FENCE_RE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    if len(cleaned) >= 2 and cleaned[0] in '"“' and cleaned[-1] in '"”':
        cleaned = cleaned[1:-1].strip()
    cleaned = _BLANK_LINES_RE.sub("\n\n", cleaned.replace("\r\n", "\n"))
    return cleaned[:MAX_OUTPUT_CHARS]


def run(user_id: int, action: Action, data: AssistInput, *, attempt: int = 1) -> LLMText:
    """LLM'i çağırır ve temizlenmiş metni döner. LLM kapalıysa `LLMDisabled`, hata olursa `LLMError`.

    `attempt` aynı eylemin kaçıncı kez istendiğidir: yinelenen istekte istem değişir, böylece servis
    önbelleği kullanıcıya az önce beğenmediği metni geri vermez.
    """
    result = llm.generate_text(
        user_id,
        FEATURE,
        system_prompt(data, action),
        build_prompt(data, action, attempt),
        smart=True,
        max_tokens=MAX_TOKENS,
    )
    return LLMText(
        text=clean_output(result.text),
        provider=result.provider,
        model=result.model,
        usage=result.usage,
        cached=result.cached,
    )


def run_snippet(
    user_id: int,
    facts: CvFacts,
    company_name: str,
    brief: str,
    job_title: str,
    language: Language = Language.TR,
) -> str:
    """Şirkete özel tek cümlelik giriş (outreach için). Hata ve kapalı LLM çağırana bırakılır."""
    context = "\n".join(
        line
        for line in (
            f"Şirket: {company_name}",
            f"Özet: {brief}" if brief else "",
            f"Pozisyon: {job_title}" if job_title else "",
        )
        if line
    )
    prompt = "\n\n".join(
        (
            "Giriş cümlesini yaz.",
            _evidence(facts),
            _untrusted("sirket", context),
        )
    )
    system = f"{_SNIPPET_RULES}\n{llm.UNTRUSTED_NOTICE}\nCümleyi {_LANGUAGE_NAMES[language]} yaz."
    result = llm.generate_text(user_id, SNIPPET_FEATURE, system, prompt, max_tokens=SNIPPET_MAX_TOKENS)
    return clean_output(result.text)
