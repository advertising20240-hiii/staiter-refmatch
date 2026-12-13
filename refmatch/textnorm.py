"""Text normalisation for ru / kk / mixed reference-book names.

Pipeline for one name:
  1. Unicode NFKC, ё→е, quotes/dashes unified.
  2. Homoglyph repair: a token that mixes Latin and Cyrillic letters is converted to one script.
  3. Lower case, abbreviation expansion (user-editable dictionary).
  4. Kazakh → Russian phrase / word mapping (dictionary), then Kazakh letter folding (қ→к, ү→у, ...).
  5. Attribute extraction (concentration, DN/PN, standard, dimensions, pack size, grade tokens).
  6. Tokens without stop words; a Latin "skeleton" of the text for transliterated comparison.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

CYR = "абвгдеёжзийклмнопрстуфхцчшщъыьэюяәғқңөұүһі"
_CYR_SET = set(CYR)

# Latin look-alikes -> Cyrillic (lower case).
LAT2CYR = {"a": "а", "b": "в", "c": "с", "e": "е", "h": "н", "k": "к", "m": "м", "o": "о",
           "p": "р", "t": "т", "x": "х", "y": "у", "i": "і"}
CYR2LAT = {"а": "a", "в": "b", "с": "c", "е": "e", "н": "h", "к": "k", "м": "m", "о": "o",
           "р": "p", "т": "t", "х": "x", "у": "y", "і": "i"}

KK_FOLD = str.maketrans({"ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о", "ұ": "у", "ү": "у", "һ": "х", "і": "и"})
KK_LETTERS = set("әғқңөұүһі")

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
}

STOPWORDS = {
    "и", "в", "во", "на", "с", "со", "для", "из", "по", "от", "до", "к", "о", "об", "или", "не",
    "марка", "марки", "тип", "вид", "сорт", "мен", "және", "үшін", "the", "of", "and", "for",
}

# Complete words that also exist as dotted abbreviations: «азот» is nitrogen, not «азот.» = «азотная».
SIZE_RR = re.compile(r"(?<![^\W\d_])р-р\.?\s*(?=(?:\d{1,3}(?:\s*[-/]\s*\d{1,3})?|(?:[5-9]|1[0-3])[.,]5)(?![\d.,%:])(?!\s*(?:%|н\b|м\b|моль|г\b|г/|мг|мл|л\b|кг|n\b|мкг|ед)))")
WHOLE_WORDS = {"азот", "фильтр", "масс", "масса", "транс", "уксус", "лимон", "натр", "марк", "напр", "темп", "част",
               "спец", "кисл", "серн", "фосф", "гидр", "топл", "бенз", "нефт", "балл", "прот", "проти", "шест",
               "флан", "резин", "латекс", "ацетон", "метанол", "насос", "болт", "ремень", "костюм", "стакан",
               "манометр", "тосол", "диаметр", "рукав", "компрессор"}

PACK_WORDS = {"упаковка", "упаковке", "упаковки", "мешок", "мешке", "мешках", "мешки", "бочка", "бочке", "бочках",
              "канистра", "канистре", "канистрах", "коробка", "коробке", "ящик", "пачка", "флакон", "бутылка",
              "тара", "таре", "фасовка", "фасовке", "биг-бэг", "биг", "бэг", "мкр", "шт", "кг", "л", "т"}

_QUOTES = str.maketrans({"«": '"', "»": '"', "„": '"', "“": '"', "”": '"', "‘": "'", "’": "'", "`": "'",
                         "–": "-", "—": "-", "‐": "-", "−": "-", "×": "x", " ": " "})

TOKEN_RE = re.compile(r"[^\W_]+(?:[-./][^\W_]+)*\.?", re.UNICODE)
NUM = r"\d+(?:[.,]\d+)?"


def is_cyr(ch: str) -> bool:
    return ch in _CYR_SET


def _fix_token_script(tok: str) -> str:
    """Repair a token that mixes Latin and Cyrillic letters (e.g. 'Cода' with Latin C)."""
    letters = [c for c in tok if c.isalpha()]
    if not letters:
        return tok
    n_cyr = sum(1 for c in letters if is_cyr(c.lower()))
    n_lat = sum(1 for c in letters if "a" <= c.lower() <= "z")
    if n_cyr == 0 or n_lat == 0:
        return tok
    has_digit = any(c.isdigit() for c in tok)
    lat_all_lookalike = all(c.lower() in LAT2CYR for c in letters if "a" <= c.lower() <= "z")
    cyr_all_lookalike = all(c.lower() in CYR2LAT for c in letters if is_cyr(c.lower()))
    to_latin = has_digit and cyr_all_lookalike or (not lat_all_lookalike and cyr_all_lookalike) or (n_lat > n_cyr and cyr_all_lookalike)
    out = []
    for c in tok:
        lo = c.lower()
        if to_latin and lo in CYR2LAT:
            r = CYR2LAT[lo]
        elif not to_latin and lo in LAT2CYR:
            r = LAT2CYR[lo]
        else:
            out.append(c)
            continue
        out.append(r.upper() if c.isupper() else r)
    return "".join(out)


def basic_clean(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).translate(_QUOTES)
    s = s.replace("ё", "е").replace("Ё", "Е")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def fix_homoglyphs(s: str) -> str:
    return re.sub(r"[^\s,;:()\[\]\"'/]+", lambda m: _fix_token_script(m.group(0)), s)


KK_SUFFIXES = sorted({
    "лардың", "лердің", "дардың", "дердің", "тардың", "тердің", "ларға", "лерге", "дарға", "дерге", "тарға", "терге",
    "ларын", "лерін", "дарын", "дерін", "тарын", "терін", "ларда", "лерде", "лары", "лері", "дары", "дері", "тары", "тері",
    "лар", "лер", "дар", "дер", "тар", "тер", "ның", "нің", "дың", "дің", "тың", "тің", "ға", "ге", "қа", "ке", "на", "не",
    "да", "де", "та", "те", "дан", "ден", "тан", "тен", "нан", "нен", "мен", "бен", "пен", "сы", "сі", "ы", "і", "ын", "ін",
    "ды", "ді", "ты", "ті", "лық", "лік", "дық", "дік", "тық", "тік"}, key=len, reverse=True)
KK_SUFFIXES_FOLDED = sorted({x.translate(str.maketrans({"ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о", "ұ": "у", "ү": "у", "һ": "х", "і": "и"}))
                             for x in KK_SUFFIXES}, key=len, reverse=True)


def kk_stems(w: str, max_depth: int = 2) -> list[str]:
    """Candidate stems of a Kazakh word (suffixes stripped up to twice), longest first."""
    out, frontier = [], [w]
    sufs = KK_SUFFIXES if any(c in KK_LETTERS for c in w) else KK_SUFFIXES_FOLDED
    for _ in range(max_depth):
        nxt = []
        for x in frontier:
            for suf in sufs:
                if x.endswith(suf) and len(x) - len(suf) >= 3:
                    st = x[: -len(suf)]
                    if st not in out:
                        out.append(st)
                        nxt.append(st)
        frontier = nxt
    return out


def fold_kk(s: str) -> str:
    return s.translate(KK_FOLD)


def translit(s: str) -> str:
    """Cyrillic -> Latin skeleton used for comparing transliterated names (Казхимпром ~ Kazkhimprom)."""
    s = fold_kk(s.lower())
    out = "".join(TRANSLIT.get(c, c) for c in s)
    # phonetic key: Г/H, Ко/Co, -флоу/-flow, Ф/Ph become the same letters on both sides
    out = out.replace("ow", "ou").replace("ph", "f").replace("ck", "k").replace("ts", "c")
    out = out.replace("w", "v").replace("q", "k").replace("x", "ks").replace("c", "k").replace("kh", "h").replace("g", "h")
    out = out.replace("y", "i").replace("j", "zh")
    out = re.sub(r"(.)\1+", r"\1", out)
    return re.sub(r"[^a-z0-9 ]+", " ", out).strip()


def code_key(code: str | None) -> str:
    """Normalised code/article: letters (look-alikes to Latin) + digits; zeros inside a number group dropped.

    «ЛР-0000124» = «ЛР-00124» = «лр124»; «00-000123» = «123».
    """
    if code is None:
        return ""
    s = basic_clean(code).lower()
    s = "".join(CYR2LAT.get(c, c) for c in s)
    parts = re.findall(r"[0-9]+|[^\W\d_]+", s)
    out = []
    for p in parts:
        out.append(p.lstrip("0") or "0" if p.isdigit() else p)
    key = "".join(out)
    if key and all(p.isdigit() for p in parts) and len(parts) > 1:
        key = (s and re.sub(r"\D", "", s).lstrip("0")) or "0"
    return key


def code_num(code: str | None) -> str:
    """Numeric part of a code (3+ significant digits) for a weak 'same number, other prefix' signal."""
    if not code:
        return ""
    digits = re.findall(r"\d+", str(code))
    if not digits:
        return ""
    n = max(digits, key=len).lstrip("0")
    return n if len(n) >= 3 else ""


def num(s: str) -> float:
    return float(s.replace(",", "."))


@dataclass
class Attrs:
    percent: set = field(default_factory=set)
    dn: set = field(default_factory=set)
    pn: set = field(default_factory=set)
    standard: set = field(default_factory=set)
    dims: set = field(default_factory=set)
    size: set = field(default_factory=set)        # {(value, "мм"|"см"|"м")}: diameter, thickness, length
    pack: set = field(default_factory=set)        # {(qty, unit)}: pack content in mass / volume / pieces
    container: set = field(default_factory=set)   # канистра, бочка, мешок, ...
    grade: set = field(default_factory=set)       # alnum model/grade tokens (h030, 2nt11, a40m)
    grade_tr: set = field(default_factory=set)    # the same tokens transliterated (ФФ-12 ~ FF-12)
    grade_word: set = field(default_factory=set)  # "сорт:1", "марка:б"
    numbers: set = field(default_factory=set)     # other stand-alone numbers (масло 38, растворитель 646)
    purity: set = field(default_factory=set)      # квалификация: ч, чда, хч, осч, техн, имп
    range: set = field(default_factory=set)       # 0-6, 1-2-25: measuring ranges, model series
    without: set = field(default_factory=set)     # "без клапана" -> {"без"}

    nums_all: set = field(default_factory=set)    # every number in the name (for robust comparisons)

    def as_dict(self) -> dict:
        return {k: sorted(map(str, v)) for k, v in self.__dict__.items() if v and k not in ("nums_all", "grade_tr")}


PCT_RE = re.compile(rf"({NUM})\s*%")
DN_RE = re.compile(rf"\b(?:dn|ду|д\.у\.|ду\.)\s*-?\s*(\d+)", re.I)
PN_RE = re.compile(rf"\b(?:pn|ру|р\.у\.|ру\.)\s*-?\s*({NUM})", re.I)
STD_RE = re.compile(r"\b(гост|ту|ост|ст\s*рк|iso|astm|din|en)\s*(р\s*)?(\d[\d.\-/:]*\d)", re.I)
DIM_RE = re.compile(rf"({NUM})\s*[xх*]\s*({NUM})(?:\s*[xх*]\s*({NUM}))?")
_NB = r"(?<![0-9a-zа-я\-./,])"          # a number must not be glued to a word ("а-40м" is a grade, not 40 m)
PACK_UNIT = r"(кг|г|гр|т|тн|л|мл|м3|шт|kg|g|l|ml|m3|pcs)"
_LAT_PACK = {"kg": "кг", "g": "г", "l": "л", "ml": "мл", "m3": "м3", "pcs": "шт"}
PACK_RE = re.compile(rf"{_NB}({NUM})\s*{PACK_UNIT}(?![a-zа-я0-9])", re.I)
SIZE_RE = re.compile(rf"(?:\bd\s*|\bф\s*|ø\s*|{_NB})({NUM}(?:\s*-\s*{NUM})?)\s*(мм|см|м)(?![a-zа-я0-9])", re.I)
GRADE_WORD_RE = re.compile(r"\b(марк[аиуе]?|сорт[а]?|тип[а]?|класс[а]?|группы|вид)\s+(\d+(?:[.,]\d+)?(?![0-9a-zа-я])|[0-9a-zа-я][0-9a-zа-я\-]*)", re.I)
CONTAINERS = [("еврокуб", "еврокуб"), ("биг-бэг", "биг-бэг"), ("биг бэг", "биг-бэг"), ("канистр", "канистра"),
              ("бочк", "бочка"), ("бочек", "бочка"), ("мешк", "мешок"), ("мешок", "мешок"), ("ведр", "ведро"),
              ("пачк", "пачка"), ("банк", "банка"), ("бутыл", "бутылка"), ("барабан", "барабан"),
              ("коробк", "коробка"), ("флакон", "флакон"), ("ящик", "ящик"), ("туб", "туба"), ("баллон", "баллон"),
              ("контейнер", "контейнер"), ("цистерн", "цистерна"), ("насыпью", "насыпью"), ("наливом", "наливом"),
              ("навал", "насыпью"), ("мкр", "мкр"), ("мягкий контейнер", "мкр")]
CONTAINER_RE = re.compile(r"(?<![a-zа-я])(" + "|".join(re.escape(k) for k, _ in CONTAINERS) + r")[a-zа-я]*")
_CONT = dict(CONTAINERS)
PURITY = [("особо чистый", "осч"), ("химически чистый", "хч"), ("чистый для анализа", "чда"), ("осч", "осч"), ("хч", "хч"),
          ("чда", "чда"), ("ч.д.а", "чда"), ("х.ч", "хч"), ("ос.ч", "осч"), ("имп", "имп"), ("импортный", "имп")]
PURITY_RE = re.compile(r"(?<![a-zа-я])(" + "|".join(re.escape(k) for k, _ in PURITY) + r")(?![a-zа-я])")
PURITY_PLAIN_RE = re.compile(r"(?<![a-zа-я.])(?:ч\.|чистый)(?![a-zа-я])")
RANGE_RE = re.compile(r"(?<![0-9a-zа-я.,\-])(\d+(?:[.,]\d+)?(?:\s*-\s*\d+(?:[.,]\d+)?)+)(?![0-9a-zа-я])")


def extract_attrs(text: str) -> Attrs:
    """Extract distinguishing attributes from a lower-cased, cleaned, abbreviation-expanded name."""
    a = Attrs()
    t = text
    a.nums_all = {x.replace(",", ".").rstrip("0").rstrip(".") if "." in x.replace(",", ".") else x.lstrip("0") or "0"
                  for x in re.findall(NUM, t)}
    for m in PCT_RE.finditer(t):
        a.percent.add(num(m.group(1)))
    for m in DN_RE.finditer(t):
        a.dn.add(int(m.group(1)))
    for m in PN_RE.finditer(t):
        v = num(m.group(1))
        if re.match(r"\s*(мпа|mpa)", t[m.end():]):
            v = round(v * 10, 6)          # Ру 1,6 МПа = PN 16 (кгс/см²)
        a.pn.add(v)
    for m in STD_RE.finditer(t):
        kind = re.sub(r"\s+", "", m.group(1).lower())
        number = re.sub(r"[-–/](\d{2}|19\d{2}|20\d{2})$", "", m.group(3)) or m.group(3)   # edition year is not the standard
        a.standard.add(f"{kind}{number}")
    for m in GRADE_WORD_RE.finditer(STD_RE.sub(" ", t)):
        w = m.group(1)[:4].replace("марк", "марк")
        a.grade_word.add(f"{w}:{''.join(CYR2LAT.get(c, c) for c in m.group(2).replace(',', '.'))}")
    for m in CONTAINER_RE.finditer(t):
        a.container.add(_CONT[m.group(1)])
    for m in PURITY_RE.finditer(t):
        a.purity.add(dict(PURITY)[m.group(1)])
    if not a.purity and PURITY_PLAIN_RE.search(PURITY_RE.sub(" ", t)):
        a.purity.add("ч")
    if re.search(r"(?<![a-zа-я])без(?![a-zа-я])", t):
        a.without.add("без")
    t = STD_RE.sub(" ", t)
    t = PCT_RE.sub(" ", DN_RE.sub(" ", PN_RE.sub(" ", t)))
    for m in DIM_RE.finditer(t):
        a.dims.add(tuple(num(g) for g in m.groups() if g))
    t = DIM_RE.sub(" ", t)
    for m in PACK_RE.finditer(t):
        u = m.group(2).lower()
        a.pack.add((num(m.group(1)), {"гр": "г", "тн": "т", **_LAT_PACK}.get(u, u)))
    t = PACK_RE.sub(" ", t)
    for m in SIZE_RE.finditer(t):
        a.size.add((m.group(1).replace(" ", "").replace(",", "."), m.group(2).lower()))
    t = SIZE_RE.sub(" ", t)
    t = GRADE_WORD_RE.sub(" ", t)
    for m in RANGE_RE.finditer(t):
        a.range.add("-".join(f"{float(x.replace(',', '.')):g}" for x in re.split(r"\s*-\s*", m.group(1))))
    t = RANGE_RE.sub(" ", t)
    for tok in re.findall(r"[0-9a-zа-я][0-9a-zа-я\-/.,]*[0-9a-zа-я]|[0-9a-zа-я]", t):
        letters = sum(c.isalpha() for c in tok)
        digits = sum(c.isdigit() for c in tok)
        if letters and digits and not re.fullmatch(r"\d+-?[а-я]{1,2}|\d+-[а-я]{3,}", tok):
            a.grade.add("".join(CYR2LAT.get(c, c) for c in re.sub(r"[-/.,]", "", tok)))
            # transliterate letter groups only: digits must stay intact (2500 ≠ 250, 1000 ≠ 100)
            a.grade_tr.add("".join(g if g.isdigit() else translit(g).replace(" ", "")
                                   for g in re.findall(r"\d+|[^\d\-/.,]+", tok)))
        elif digits and not letters:
            for n_ in re.findall(NUM, tok):
                a.numbers.add(n_.replace(",", "."))
    return a


@dataclass
class Normalized:
    raw: str
    text: str                 # normalised, expanded, translated, folded
    tokens: list
    key_tokens: list          # tokens without stop words
    skeleton: str             # Latin transliteration of `text`
    attrs: Attrs
    lang: str                 # ru / kk / mixed / lat


class Normalizer:
    """Holds the (user-editable) dictionaries and normalises names."""

    def __init__(self, abbreviations: dict | None = None, kk_words: dict | None = None,
                 kk_phrases: dict | None = None):
        self.set_dictionaries(abbreviations or {}, kk_words or {}, kk_phrases or {})

    def set_dictionaries(self, abbreviations: dict, kk_words: dict, kk_phrases: dict) -> None:
        self.abbr = {k.lower(): v.lower() for k, v in abbreviations.items() if not k.startswith("_") and isinstance(v, str)}
        self.kk_words = {k.lower(): v.lower() for k, v in kk_words.items() if not k.startswith("_") and isinstance(v, str)}
        # Folded keys (Kazakh typed without Kazakh letters). Short folded keys collide with Russian words.
        self.kk_words_folded = {}
        for k, v in self.kk_words.items():
            fk = fold_kk(k)
            if fk != k and len(fk) >= 4:
                self.kk_words_folded.setdefault(fk, v)
        self._compound_keys = sorted({k for k in list(self.kk_words) + list(self.kk_words_folded)
                                      if len(k) >= 5 and " " not in k and "-" not in k}, key=len, reverse=True)
        phrases = {k.lower(): v.lower() for k, v in kk_phrases.items() if not k.startswith("_") and isinstance(v, str)}
        allp = dict(phrases)
        for k, v in phrases.items():
            allp.setdefault(fold_kk(k), v)
        self.kk_phrases = sorted(allp.items(), key=lambda kv: -len(kv[0]))
        self._cache: dict = {}

    # -- steps -----------------------------------------------------------------
    def expand_abbr(self, s: str) -> str:
        def rep(m: re.Match) -> str:
            tok = m.group(0)
            low = tok.lower()
            if low in self.abbr:
                return self.abbr[low]
            if low.endswith(".") and low[:-1] in self.abbr:
                return self.abbr[low[:-1]]
            if (not low.endswith(".") and low + "." in self.abbr and len(low) >= 4 and low not in self.kk_words
                    and low not in WHOLE_WORDS):
                return self.abbr[low + "."]
            return tok
        return TOKEN_RE.sub(rep, s)

    def kk_to_ru(self, s: str) -> str:
        for k, v in self.kk_phrases:
            if k in s:
                s = re.sub(rf"(?<![^\W\d_]){re.escape(k)}(?![^\W\d_])", v, s)

        kk_text = any(c in KK_LETTERS for c in s)

        def look(w: str):
            if w in self.kk_words:
                return self.kk_words[w]
            if w in self.kk_words_folded:
                return self.kk_words_folded[w]
            return None

        def rep(m: re.Match) -> str:
            w = m.group(0)
            hit = look(w)
            if hit is not None:
                return hit
            # Kazakh inflection: strip case / plural / possessive endings and look the stem up
            for stem in kk_stems(w):
                hit = look(stem)
                if hit is not None:
                    return hit
            # Kazakh compound inside one word: «химжабдықтау» -> «химснабжение», «мұнайсервис» -> «нефтьсервис»
            if len(w) >= 8:
                for k in self._compound_keys:
                    if w.startswith(k) and len(w) - len(k) >= 3:
                        return look(k) + w[len(k):]
                    if w.endswith(k) and len(w) - len(k) >= 3:
                        return w[: -len(k)] + look(k)
            # a borrowed Russian word with a Kazakh possessive ending: «маркасы» -> «марка», «катализаторы» -> «катализатор»
            if (w.endswith(("асы", "есі", "осы", "ясы")) and len(w) >= 7) or kk_text or self._has_kk_words(s):
                for suf in ("сы", "сі"):
                    if w.endswith(suf) and len(w) - len(suf) >= 5 and w[-3] in "аеоя":
                        return w[: -len(suf)]
            if kk_text or self._has_kk_words(s):
                # Kazakh adjective endings on a borrowed stem: «графитті» -> «графит», «конусты» -> «конус»
                for suf in ("лық", "лік", "тық", "тік", "дық", "дік", "лык", "лик", "тык", "тик", "дык", "дик",
                            "ты", "ті", "ды", "ді", "лы", "лі", "ти", "ди", "ли", "ы", "і"):
                    if w.endswith(suf) and len(w) - len(suf) >= 4:
                        return w[: -len(suf)]
            return w
        return re.sub(r"[^\W\d_]+", rep, s)

    def _has_kk_words(self, s: str) -> bool:
        return sum(1 for w in re.findall(r"[^\W\d_]{3,}", s) if w in self.kk_words or w in self.kk_words_folded) >= 2

    def detect_lang(self, s: str) -> str:
        words = re.findall(r"[^\W\d_]{3,}", s.lower())
        kk = [w for w in words if any(c in KK_LETTERS for c in w) or w in self.kk_words or w in self.kk_words_folded]
        lat = [w for w in words if re.fullmatch(r"[a-z]+", w)]
        other = len(words) - len(kk) - len(lat)
        if kk and (other or lat):
            return "mixed"
        if kk:
            return "kk"
        if lat and not other:
            return "lat"
        return "ru"

    def normalize(self, raw: str | None) -> Normalized:
        raw = raw or ""
        hit = self._cache.get(raw)
        if hit is not None:
            return hit
        s = fix_homoglyphs(basic_clean(raw))
        lang = self.detect_lang(s)
        s = s.lower()
        # «р-р 43», «р-р 52-54» — a clothing / footwear size, not «раствор» (a solution has %, н, М or a decimal)
        s = SIZE_RR.sub("размер ", s)
        s = self.expand_abbr(s)
        s = self.kk_to_ru(s)
        if lang != "ru":
            s = self.expand_abbr(s)     # Kazakh endings stripped: «хлориди» -> «хлорид» -> «хлористый»
        s = fold_kk(s)
        attrs = extract_attrs(s)
        s2 = PACK_RE.sub(" ", s) if attrs.pack else s
        s2 = re.sub(r"[\"'()\[\]{},;:!?*/\\|+=_#№]+", " ", s2)
        s2 = re.sub(r"(?<![0-9])[.\-](?![0-9])", " ", s2)
        s2 = re.sub(r"\s+", " ", s2).strip()
        tokens = s2.split()
        key = [t for t in tokens if t not in STOPWORDS and t not in PACK_WORDS] or [t for t in tokens if t not in STOPWORDS]
        norm = Normalized(raw=raw, text=" ".join(key) or s2, tokens=tokens, key_tokens=key,
                          skeleton=translit(" ".join(key)), attrs=attrs, lang=lang)
        if len(self._cache) < 200_000:
            self._cache[raw] = norm
        return norm
