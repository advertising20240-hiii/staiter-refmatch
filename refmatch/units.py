"""Unit-of-measure catalogue (МКЕИ/ОКЕИ codes) and conversion between items.

A conversion factor answers: how many units of the EXISTING record make one unit of the INCOMING record
(incoming "т", existing "кг" -> 1000).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

BUILTIN_UNITS = [
    {"key": "g", "code": "163", "name": "грамм", "short": "г", "dimension": "mass", "factor": 0.001, "aliases": ["г", "гр", "грамм", "g", "gr"]},
    {"key": "kg", "code": "166", "name": "килограмм", "short": "кг", "dimension": "mass", "factor": 1.0, "aliases": ["кг", "килограмм", "kg", "кило"]},
    {"key": "t", "code": "168", "name": "тонна", "short": "т", "dimension": "mass", "factor": 1000.0, "aliases": ["т", "тн", "тонна", "тонн", "t", "ton", "tonne"]},
    {"key": "ml", "code": "111", "name": "миллилитр", "short": "мл", "dimension": "volume", "factor": 0.001, "aliases": ["мл", "ml"]},
    {"key": "l", "code": "112", "name": "литр", "short": "л", "dimension": "volume", "factor": 1.0, "aliases": ["л", "литр", "l", "lt", "ltr"]},
    {"key": "m3", "code": "113", "name": "кубический метр", "short": "м3", "dimension": "volume", "factor": 1000.0, "aliases": ["м3", "куб.м", "м.куб", "m3", "текше метр"]},
    {"key": "m", "code": "006", "name": "метр", "short": "м", "dimension": "length", "factor": 1.0, "aliases": ["м", "метр", "m"]},
    {"key": "mm", "code": "003", "name": "миллиметр", "short": "мм", "dimension": "length", "factor": 0.001, "aliases": ["мм", "mm"]},
    {"key": "pcs", "code": "796", "name": "штука", "short": "шт", "dimension": "count", "factor": 1.0, "aliases": ["шт", "штука", "штук", "pcs", "pc", "ea", "дана"]},
    {"key": "pack", "code": "778", "name": "упаковка", "short": "упак", "dimension": "package", "factor": None, "aliases": ["упак", "уп", "упаковка", "pack", "қаптама"]},
    {"key": "bag", "code": "", "name": "мешок", "short": "меш", "dimension": "package", "factor": None, "aliases": ["мешок", "меш", "м/б", "bag", "қап"]},
]

PACK_CONTENT_UNIT = {"кг": "kg", "г": "g", "т": "t", "л": "l", "мл": "ml", "м3": "m3", "шт": "pcs", "м": "m", "мм": "mm"}


def unit_text_key(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).lower().replace("ё", "е")
    s = s.replace("³", "3").replace("²", "2").replace("^", "")
    s = re.sub(r"[\s.]+", "", s)
    # Latin look-alikes typed inside Cyrillic unit names ("кg") are rare; map only when mixed.
    if re.search(r"[а-я]", s) and re.search(r"[a-z]", s):
        s = s.translate(str.maketrans({"a": "а", "c": "с", "e": "е", "k": "к", "m": "м", "o": "о", "p": "р", "t": "т", "x": "х", "y": "у"}))
    return s


@dataclass
class Unit:
    key: str
    code: str
    name: str
    short: str
    dimension: str
    factor: float | None
    aliases: list = field(default_factory=list)

    def label(self) -> str:
        return self.short or self.name


@dataclass
class Conversion:
    status: str          # same | convert | incompatible | unknown
    factor: float | None
    detail: str

    def as_dict(self) -> dict:
        return {"status": self.status, "factor": self.factor, "detail": self.detail}


class UnitCatalog:
    def __init__(self, units: list | None = None):
        self.units: dict[str, Unit] = {}
        self.alias: dict[str, str] = {}
        self.by_code: dict[str, str] = {}
        for u in (units or BUILTIN_UNITS):
            self.add_unit(u)

    def add_unit(self, u: dict) -> Unit:
        unit = Unit(key=u["key"], code=str(u.get("code") or ""), name=u.get("name", u["key"]),
                    short=u.get("short", ""), dimension=u.get("dimension", "other"),
                    factor=u.get("factor"), aliases=list(u.get("aliases", [])))
        self.units[unit.key] = unit
        for a in [unit.name, unit.short, unit.key, *unit.aliases]:
            k = unit_text_key(a)
            if k:
                self.alias.setdefault(k, unit.key)
        if unit.code:
            self.by_code.setdefault(unit.code.lstrip("0") or "0", unit.key)
        return unit

    def add_alias(self, alias: str, unit_key: str) -> None:
        if unit_key not in self.units:
            raise KeyError(unit_key)
        self.alias[unit_text_key(alias)] = unit_key

    def resolve(self, raw: str | None) -> Unit | None:
        if raw is None:
            return None
        s = str(raw).strip()
        if not s:
            return None
        k = unit_text_key(s)
        if k in self.alias:
            return self.units[self.alias[k]]
        if re.fullmatch(r"\d{1,4}", s):
            key = self.by_code.get(s.lstrip("0") or "0")
            if key:
                return self.units[key]
        # "кг." / "килограммы" / "тонны": try trimming common endings
        for end in ("ы", "ов", "а", "и"):
            if k.endswith(end) and k[: -len(end)] in self.alias:
                return self.units[self.alias[k[: -len(end)]]]
        # a typo in a long unit name ("килогрмм"): one clear nearest alias
        # only plain words: «тыс.нм3» must never be read as «тыс. м3», «тыс.дм3» as «тыс. м3»
        if len(k) >= 6 and re.fullmatch(r"[а-яa-z\-]+", k):
            from rapidfuzz import fuzz, process
            hits = process.extract(k, [a for a in self.alias if len(a) >= 5], scorer=fuzz.ratio, limit=2)
            if hits and hits[0][1] >= 88 and (len(hits) == 1 or hits[1][1] < hits[0][1] - 5
                                               or self.alias[hits[1][0]] == self.alias[hits[0][0]]):
                h = hits[0][0]
                if not (h.endswith(k[1:]) or k.endswith(h[1:])):   # a different prefix letter is a different unit
                    return self.units[self.alias[h]]
        return None

    def base_factor(self, a: Unit, b: Unit) -> float | None:
        if a.dimension != b.dimension or a.dimension == "package" or a.factor is None or b.factor is None:
            return None
        return a.factor / b.factor

    def content_unit(self, pack: tuple | None) -> tuple[float, Unit] | None:
        if not pack:
            return None
        qty, u = pack
        key = PACK_CONTENT_UNIT.get(u, u)
        unit = self.units.get(key) or self.resolve(u)
        if unit is None or qty <= 0:
            return None
        return qty, unit

    def convert(self, inc_raw: str | None, ref_raw: str | None, inc_pack: tuple | None = None,
                ref_pack: tuple | None = None, inc_pack_qty: float | None = None,
                ref_pack_qty: float | None = None) -> Conversion:
        """How many REF units are in one INC unit. Packs are (qty, unit) parsed from names or columns."""
        iu, ru = self.resolve(inc_raw), self.resolve(ref_raw)
        if not inc_raw or not ref_raw:
            return Conversion("unknown", None, "единица не указана")
        if iu is None or ru is None:
            bad = inc_raw if iu is None else ref_raw
            return Conversion("unknown", None, f"единица «{bad}» не найдена в справочнике единиц")
        if iu.key == ru.key:
            if iu.dimension == "package":
                ic, rc = self.content_unit(inc_pack), self.content_unit(ref_pack)
                if ic and rc:
                    f = self.base_factor(ic[1], rc[1])
                    if f is not None:
                        factor = round(ic[0] * f / rc[0], 6)
                        if abs(factor - 1) > 1e-9:
                            return Conversion("convert", factor, f"{iu.label()} ({ic[0]:g} {ic[1].label()}) → {ru.label()} ({rc[0]:g} {rc[1].label()}), коэффициент {factor:g}")
            return Conversion("same", 1.0, f"единица совпадает: {iu.label()}")
        f = self.base_factor(iu, ru)
        if f is not None:
            return Conversion("convert", round(f, 9), f"{iu.label()} → {ru.label()}, коэффициент {f:g}")
        # incoming package with known content
        if iu.dimension == "package":
            ic = self.content_unit(inc_pack)
            if ic is None and inc_pack_qty:
                ic = (inc_pack_qty, ru)
            if ic:
                f2 = self.base_factor(ic[1], ru) if ic[1].key != ru.key else 1.0
                if f2 is not None:
                    factor = round(ic[0] * f2, 6)
                    return Conversion("convert", factor, f"1 {iu.label()} = {ic[0]:g} {ic[1].label()} → {factor:g} {ru.label()}")
        if ru.dimension == "package":
            rc = self.content_unit(ref_pack)
            if rc is None and ref_pack_qty:
                rc = (ref_pack_qty, iu)
            if rc:
                f2 = self.base_factor(iu, rc[1]) if iu.key != rc[1].key else 1.0
                if f2 is not None:
                    factor = round(f2 / rc[0], 9)
                    return Conversion("convert", factor, f"1 {ru.label()} = {rc[0]:g} {rc[1].label()}; 1 {iu.label()} = {factor:g} {ru.label()}")
        return Conversion("incompatible", None, f"единицы несопоставимы: {iu.label()} ({iu.dimension}) и {ru.label()} ({ru.dimension})")
