"""Substance identity markers. Two names that differ in one of these are different products,
even when the words look almost the same (метанол / этанол, хлорид / хлорит, безводный / 5-водный).

Every function takes the normalized (lower-case, abbreviation-expanded) text and returns a set of markers;
matcher.attr_features treats different non-empty sets as a conflict.
"""
from __future__ import annotations

import re

# Anions of salts and acids. Longer / more specific stems first: the first stem that a token starts with wins.
ANION_STEMS = [
    ("серноватистокисл", "S2O3"), ("тиосульфат", "S2O3"),
    ("гидросульфат", "HSO4"), ("гидросульфит", "HSO3"), ("бисульфат", "HSO4"), ("бисульфит", "HSO3"),
    ("сернистокисл", "SO3"), ("сульфит", "SO3"), ("сернокисл", "SO4"), ("сульфат", "SO4"), ("сульфид", "S"),
    ("сернист", "S"),                      # натрий сернистый = Na2S; кислота сернистая ≠ кислота серная
    ("серн", "SO4"),                       # кислота серная, серный ангидрид
    ("азотистокисл", "NO2"), ("нитрит", "NO2"), ("азотнокисл", "NO3"), ("нитрат", "NO3"),
    ("азотист", "NO2"), ("азотн", "NO3"),
    ("хлорноватистокисл", "ClO"), ("гипохлорит", "ClO"), ("хлористокисл", "ClO2"), ("хлорит", "ClO2"),
    ("хлорноватокисл", "ClO3"), ("хлорат", "ClO3"), ("хлорнокисл", "ClO4"), ("перхлорат", "ClO4"),
    ("хлористоводород", "Cl"), ("хлорист", "Cl"), ("хлорид", "Cl"), ("солянокисл", "Cl"), ("гидрохлорид", "Cl"),
    ("фосфористокисл", "PO3"), ("фосфит", "PO3"), ("фосфорнокисл", "PO4"), ("фосфат", "PO4"),
    ("двууглекисл", "HCO3"), ("гидрокарбонат", "HCO3"), ("бикарбонат", "HCO3"), ("углекисл", "CO3"), ("карбонат", "CO3"),
    ("марганцовокисл", "MnO4"), ("перманганат", "MnO4"),
    ("двухромовокисл", "Cr2O7"), ("дихромат", "Cr2O7"), ("бихромат", "Cr2O7"), ("хромовокисл", "CrO4"), ("хромат", "CrO4"),
    ("уксуснокисл", "OAc"), ("ацетат", "OAc"), ("щавелевокисл", "C2O4"), ("оксалат", "C2O4"),
    ("лимоннокисл", "Cit"), ("цитрат", "Cit"), ("кремнекисл", "SiO3"), ("силикат", "SiO3"),
    ("борнокисл", "BO3"), ("борат", "BO3"), ("бромист", "Br"), ("бромид", "Br"), ("йодист", "I"), ("иодист", "I"),
    ("йодид", "I"), ("иодид", "I"), ("фтористоводород", "F"), ("фторист", "F"), ("фторид", "F"),
]

# «кислый» next to a salt name makes it an acid salt: натрий углекислый кислый = NaHCO3
ACID_SALT = {"кислый", "кислая", "кислое", "кислого", "кислой"}

ALKYL = [("изопропанол", "iC3"), ("изопропилов", "iC3"), ("изобутанол", "iC4"), ("изобутилов", "iC4"),
         ("метанол", "C1"), ("метилов", "C1"), ("этанол", "C2"), ("этилов", "C2"), ("пропанол", "C3"),
         ("пропилов", "C3"), ("бутанол", "C4"), ("бутилов", "C4"), ("амилов", "C5"), ("пентанол", "C5"),
         ("гексанол", "C6"), ("октанол", "C8"), ("октилов", "C8")]
ALKYL_EXACT = {"метиловый", "метиловая", "метиловое", "этиловый", "этиловая", "этиловое", "пропиловый", "пропиловая",
               "бутиловый", "бутиловая", "амиловый", "амиловая", "изопропиловый", "изопропиловая", "изобутиловый",
               "изобутиловая", "октиловый", "октиловая", "метанол", "этанол", "пропанол", "бутанол", "изопропанол",
               "изобутанол", "пентанол", "гексанол", "октанол"}

HYDRATE_WORDS = {"одноводн": "1", "моногидрат": "1", "двуводн": "2", "двухводн": "2", "дигидрат": "2",
                 "трехводн": "3", "тригидрат": "3", "четырехводн": "4", "пятиводн": "5", "пентагидрат": "5",
                 "шестиводн": "6", "гексагидрат": "6", "семиводн": "7", "гептагидрат": "7", "десятиводн": "10",
                 "декагидрат": "10", "двенадцативодн": "12", "безводн": "0", "обезвожен": "0", "кристаллогидрат": "aq"}
HYDRATE_NUM = re.compile(r"(?<![\w.,])(\d{1,2})\s*-?\s*(?:х\s*)?водн")
HYDRATE_PLAIN = re.compile(r"(?<![\w-])водн(?:ый|ая|ое|ого|ой)\b")      # аммиак водный vs аммиак безводный

SUBST = re.compile(r"(?<![\w.,])(\d)\s*-?\s*замещ")
SUBST_WORDS = {"однозамещ": "1", "двухзамещ": "2", "двузамещ": "2", "трехзамещ": "3", "первичн": None}

OXID = re.compile(r"\(\s*(i{1,3}|iv|v|vi|vii)\s*\)")
ROMAN = {"i": "I", "ii": "II", "iii": "III", "iv": "IV", "v": "V", "vi": "VI", "vii": "VII"}
OXID_WORDS = {"закисн": "II", "окисн": "III", "двухвалентн": "II", "трехвалентн": "III"}

ISOMER = re.compile(r"(?<![\w-])(орто|мета|пара|о|м|п|н|изо|втор|трет|цис|транс|альфа|бета|гамма|l|d|dl)\s*-\s*(?=[а-я])")
ISOMER_MAP = {"о": "орто", "м": "мета", "п": "пара"}

# Words whose presence on one side only changes the product (соляная кислота ≠ соляная кислота ингибированная).
MODIFIERS = ("ингибирован", "стабилизирован", "денатурирован", "абсолютирован", "дезодорирован",
             "солянокисл", "гидрохлорид", "эксцентрич", "концентрич",
             # options that make another stock item: Лист 4х1500 ≠ Лист оцинкованный 4х1500, кран ≠ кран с приводом
             "оцинк", "утепл", "электропривод", "пневмопривод", "привод", "взрывозащ", "армирован", "экранир",
             "огнестойк", "бронирован", "морозост", "антистатич", "самоклея", "ls", "frls", "frhf", "ltx", "lsltx", "hf")
# Look-alike word stems that name different things.
EXCLUSIVE = [("эксцентрич", "концентрич"), ("окисн", "закисн"), ("наружн", "внутренн"), ("верхн", "нижн"),
             ("левост", "правост"), ("мужск", "женск"), ("горячекатан", "холоднокатан"),
             ("горячедеформ", "холоднодеформ"), ("мановакуумметр", "манометр"), ("вакуумметр", "манометр"),
             ("мановакуумметр", "вакуумметр"), ("тягонапоромер", "напоромер"), ("тягомер", "напоромер")]

# Electrical / power ratings: 16 А ≠ 25 А, 220 В ≠ 380 В, 1,5 кВт ≠ 2,2 кВт.
RATING = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(ка|ма|а|кв|мв|в|квт|мвт|вт|ква|ва|гц|ом|ком|мком|ач|мач)(?![а-яa-z])")


def anions(tokens) -> set:
    out = set()
    for t in tokens:
        for stem, cls in ANION_STEMS:
            if t.startswith(stem):
                out.add(cls)
                break
    if out and ACID_SALT & set(tokens):
        out = {("H" + x) if not x.startswith("H") else x for x in out}
    return out


def alkyl(tokens) -> set:
    out = set()
    for t in tokens:
        if t in ALKYL_EXACT:
            for stem, cls in ALKYL:
                if t.startswith(stem):
                    out.add(cls)
                    break
    return out


def hydrate(text: str, tokens) -> set:
    out = {m.group(1) for m in HYDRATE_NUM.finditer(text)}
    for t in tokens:
        for stem, cls in HYDRATE_WORDS.items():
            if t.startswith(stem):
                out.add(cls)
    if not out and HYDRATE_PLAIN.search(text):
        out.add("aq")
    return out


def substitution(text: str, tokens) -> set:
    out = {m.group(1) for m in SUBST.finditer(text)}
    for t in tokens:
        for stem, cls in SUBST_WORDS.items():
            if cls and t.startswith(stem):
                out.add(cls)
    return out


def oxidation(raw: str, tokens) -> set:
    out = {ROMAN[m.group(1)] for m in OXID.finditer(raw.lower())}
    for t in tokens:
        for stem, cls in OXID_WORDS.items():
            if t.startswith(stem):
                out.add(cls)
    return out


ISOMER_TAIL = re.compile(r"(?<![\w-])(орто|мета|пара|о|м|п)\s*-(?=\s|,|$)")
LETTER_CODE = re.compile(r"(?<![\w-])([А-ЯЁA-Z]{2,5})-([А-ЯЁA-Z]{1,4})(?![\w-])")


def isomer(raw: str) -> set:
    low = raw.lower()
    out = {ISOMER_MAP.get(m.group(1), m.group(1)) for m in ISOMER.finditer(low)}
    out |= {ISOMER_MAP.get(m.group(1), m.group(1)) for m in ISOMER_TAIL.finditer(low)}
    return out


def letter_codes(raw: str) -> set:
    """Upper-case letter grades written with a hyphen: БАУ-МФ ≠ БАУ-А, ПЭ-ВД ≠ ПЭ-НД (case as typed).
    Latin look-alike letters are folded to Cyrillic first, so ЛЗ-ЦHИИ (Latin H) = ЛЗ-ЦНИИ."""
    from .textnorm import LAT2CYR
    out = set()
    for m in LETTER_CODE.finditer(raw):
        code = f"{m.group(1)}-{m.group(2)}".lower()
        if re.search(r"[а-яё]", code):
            code = "".join(LAT2CYR.get(ch, ch) for ch in code)
        out.add(code)
    return out


def modifiers(tokens) -> set:
    return {m for m in MODIFIERS for t in tokens if t.startswith(m)}


def ratings(text: str) -> set:
    out = set()
    for m in RATING.finditer(text):
        v = m.group(1).replace(",", ".")
        v = v.rstrip("0").rstrip(".") if "." in v else v
        out.add(f"{v} {m.group(2)}")
    return out


def exclusive_conflict(a: str, b: str) -> bool:
    """True when the two tokens are look-alike stems that mean different things."""
    for x, y in EXCLUSIVE:
        if (a.startswith(x) and b.startswith(y)) or (a.startswith(y) and b.startswith(x)):
            return True
    return False


CHEM_ENDINGS = ("ол", "он", "ан", "ен", "ин", "ил", "ал", "ид", "ит", "ат", "аль", "оль",
                "ol", "on", "an", "en", "in", "il", "al", "id", "it", "at", "yl")


def chem_lookalike(a: str, b: str) -> bool:
    """Chemical names that differ by a suffix letter or a short prefix are different substances:
    циклогексанол / циклогексанон, хлорид / хлорит, метанол / этанол, хромат / дихромат."""
    if min(len(a), len(b)) < 5:
        return False
    if len(a) == len(b) and a[:-1] == b[:-1] and a[-2:] in CHEM_ENDINGS and b[-2:] in CHEM_ENDINGS:
        return True
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    if long_ != short and long_.endswith(short) and len(long_) - len(short) <= 3 and short[-2:] in CHEM_ENDINGS:
        return True
    # one chemical name is the start of another: метан / метанол, ацетон / ацетонитрил, фенол / фенолфталеин
    if (long_ != short and long_.startswith(short) and len(long_) - len(short) >= 2 and short[-2:] in CHEM_ENDINGS
            and long_[len(short):].isalpha() and long_[len(short):] not in ADJ_TAILS):
        return True
    # same stem, different chemical suffix: бутанол / бутаналь
    common = len(_common_prefix(a, b))
    if (min(len(a), len(b)) >= 6 and common >= min(len(a), len(b)) - 2 and a[-2:] != b[-2:]
            and a[-2:] in CHEM_ENDINGS + ("ль",) and b[-2:] in CHEM_ENDINGS + ("ль",)):
        return True
    # different multiplier prefixes on the same stem: перхлорэтилен / трихлорэтилен, дихлорэтан / трихлорэтан
    ma, mb = MULTIPLIER.match(a), MULTIPLIER.match(b)
    if ma and mb and ma.group(1) != mb.group(1) and a[ma.end():] == b[mb.end():]:
        return True
    # different alkyl groups inside one word: метилизобутилкетон / метилэтилкетон, метилхлорид / метиленхлорид
    if min(len(a), len(b)) >= 8:
        fa, fb = ALKYL_FRAG.findall(a), ALKYL_FRAG.findall(b)
        if fa and fb and fa != fb and a[-5:] == b[-5:]:
            return True
    return False


ADJ_TAILS = {"овый", "овая", "овое", "овой", "ового", "овые", "ный", "ная", "ное", "ные", "ый", "ая", "ое", "ой", "ого",
             "ые", "ых", "а", "у", "ом", "е", "ы", "ов"}
ALKYL_FRAG = re.compile(r"метилен|этилен|пропилен|бутилен|изопропил|изобутил|втор-бутил|трет-бутил|метил|этил|пропил|"
                        r"бутил|амил|гексил|октил|фенил|винил")
MULTIPLIER = re.compile(r"^(пер|моно|ди|би|три|тетра|пента|гекса)(?=[а-я]{6,})")


def _common_prefix(a: str, b: str) -> str:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


CURVE = re.compile(r"характеристик\w*\s*[«\"]?([a-zа-я])(?![a-zа-я])")
CURVE_FOLD = {"с": "c", "в": "b", "д": "d", "к": "k", "а": "a"}


def curve(text: str) -> set:
    """Tripping curve of a circuit breaker: «характеристика C» ≠ «характеристика D»."""
    return {CURVE_FOLD.get(m.group(1), m.group(1)) for m in CURVE.finditer(text)}


POLYMERS = {"пп": "PP", "pp": "PP", "полипропилен": "PP", "пэ": "PE", "pe": "PE", "полиэтилен": "PE",
            "пэнд": "HDPE", "пнд": "HDPE", "hdpe": "HDPE", "пэвд": "LDPE", "пвд": "LDPE", "ldpe": "LDPE",
            "лпэнп": "LLDPE", "lldpe": "LLDPE", "пвх": "PVC", "pvc": "PVC", "пс": "PS", "ps": "PS",
            "полистирол": "PS", "пэт": "PET", "pet": "PET", "абс": "ABS", "abs": "ABS", "па": "PA",
            "полиамид": "PA", "пк": "PC", "поликарбонат": "PC", "птфэ": "PTFE", "ptfe": "PTFE", "фторопласт": "PTFE"}


def polymers(tokens) -> set:
    return {POLYMERS[t] for t in tokens if t in POLYMERS}


THREAD_M = re.compile(r"(?<![\w])[мm]\s*(\d{1,3})\s*[xх×]\s*(\d+(?:[.,]\d+)?)")
THREAD_PIPE = re.compile(r"(?<![\w])(g|r|rc|rp|npt|к)\s*(\d(?:\s*\d)?/\d{1,2}|\d(?:[.,]\d+)?)(?![\d/])")


def threads(text: str) -> set:
    """Connection threads: М20х1,5 ≠ G1/2 ≠ NPT 1/2."""
    out = {f"M{m.group(1)}x{m.group(2).replace(',', '.')}" for m in THREAD_M.finditer(text)}
    out |= {f"{m.group(1).upper()}{m.group(2).replace(' ', '')}" for m in THREAD_PIPE.finditer(text)
            if "/" in m.group(2) or m.group(1) in ("g", "npt")}
    return out


TAIL_LETTER = re.compile(r"[а-яёa-z]{3,}\s+([а-яa-z])(?=\s*(?:$|[,;(]))")
PLUS_GRADE = re.compile(r"(?<![\w])([a-zа-я]{0,5}\d{1,4}[a-zа-я]{0,3})(\+{1,2}(?![\d\w])|\s\+{1,2}(?=\s*(?:$|[,;)]))|\s+plus\b|\s+плюс\b)")
RATIO = re.compile(r"(?<![\d:.,])(\d{1,3}):(\d{1,4})(?![\d:])")


_TAIL_FOLD = str.maketrans("abcehkmoptxy", "абсенкмортху")


def tail_letter(raw: str) -> set:
    """A single letter after a word and before the end, a comma or a bracket is a grade
    (Солидол С ≠ Солидол Ж, «Солидол С, банка 10 кг»), not the preposition «с»."""
    return {m.group(1).translate(_TAIL_FOLD) for m in TAIL_LETTER.finditer(raw.lower().strip())}


def plus_grades(raw: str) -> set:
    """«G12+» and «G12++» are other specifications than «G12»."""
    return {m.group(1) + ("++" if "++" in m.group(2) else "+") for m in PLUS_GRADE.finditer(raw.lower())}


def ratios(raw: str) -> set:
    """Mixing ratios: «р-р 1:1» ≠ «р-р 1:10»."""
    return {f"{a}:{b}" for a, b in RATIO.findall(raw)}


def markers(raw: str, text: str, tokens) -> dict:
    """All substance markers of one name."""
    return {"anion": anions(tokens), "alkyl": alkyl(tokens), "hydrate": hydrate(text, tokens),
            "subst": substitution(text, tokens), "oxid": oxidation(raw, tokens), "isomer": isomer(raw),
            "modifier": modifiers(tokens), "rating": ratings(text), "letter_code": letter_codes(raw),
            "polymer": polymers(tokens), "curve": curve(text),
            "thread": threads(text), "tail_letter": tail_letter(raw), "plus": plus_grades(raw), "ratio": ratios(raw)}


LABELS = {"anion": "вещество (анион соли или кислоты)", "alkyl": "спирт / алкильная группа",
          "hydrate": "содержание кристаллизационной воды", "subst": "степень замещения",
          "oxid": "степень окисления", "isomer": "изомер", "modifier": "исполнение",
          "rating": "номинал (ток, напряжение, мощность)", "letter_code": "буквенная марка", "polymer": "полимер", "curve": "характеристика срабатывания", "thread": "резьба", "tail_letter": "буквенная марка в конце наименования", "plus": "марка с «+»", "ratio": "соотношение"}
# kinds where a value present on one side only is also a conflict
ONE_SIDED = {"modifier", "plus"}
