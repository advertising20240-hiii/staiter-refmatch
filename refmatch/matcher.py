"""Candidate search and explainable scoring.

For each incoming record:
  1. blocking: exact code, exact BIN, char 3-gram TF-IDF cosine over normalised names
     (and over a Latin skeleton, so «Казхимпром» meets «Kazkhimprom»);
  2. every candidate gets a feature vector (name similarity weighted by token IDF, code, BIN,
     attribute agreement/conflict, unit conversion, legal form, group);
  3. a logistic model turns features into a confidence 0..1 (weights in data/weights.json,
     fitted on the development set, hand defaults otherwise);
  4. two thresholds and a few safety rules give the status: match / review / new.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from collections import defaultdict
from dataclasses import dataclass, field

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from .bin_kz import clean_bin, is_valid_bin
from . import chem
from .units import unit_text_key
from .textnorm import STOPWORDS, Normalized, Normalizer, basic_clean, code_key, code_num, fold_kk, translit
from .units import Conversion, UnitCatalog

ENTITY_TYPES = ("nomenclature", "counterparty", "unit")

DEFAULT_WEIGHTS = {
    "nomenclature": {"bias": -7.0, "name_soft": 8.0, "name_set": 1.5, "name_sort": 1.0, "word_subst": -2.0, "code_eq": 4.0,
                     "attr_match": 0.8, "attr_conflict": -4.0, "attr_missing": -0.7, "pack_conflict": -2.0,
                     "num_conflict": -2.0, "unit_ok": 0.4,
                     "unit_bad": -0.3, "group_sim": 0.6, "learned": 3.0},
    "counterparty": {"bias": -6.5, "name_soft": 7.0, "name_set": 1.5, "name_sort": 1.0, "word_subst": -1.0, "bin_eq": 9.0,
                     "bin_conflict": -6.0, "code_eq": 2.5, "legal_ok": 0.5, "legal_conflict": -1.0,
                     "learned": 3.0},
    "unit": {"bias": -5.0, "same_unit": 11.0, "code_eq": 4.0, "name_soft": 5.0, "name_set": 1.0,
             "name_sort": 0.5, "word_subst": 0.0, "learned": 3.0},
}


MAX_NAME = 1000      # longer cells are cut: a name is never that long, and matching time grows with length


@dataclass
class Record:
    id: str
    name: str
    code: str = ""
    unit: str = ""
    group: str = ""
    bin: str = ""
    source: str = ""
    pack_qty: float | None = None
    full_name: str = ""
    short: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Record":
        def s(k):
            v = d.get(k)
            if v is None:
                return ""
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            return str(v).strip()
        pq = d.get("pack_qty")
        try:
            pq = float(str(pq).replace(",", ".")) if pq not in (None, "") else None
        except ValueError:
            pq = None
        known = {"id", "name", "code", "unit", "group", "bin", "source", "pack_qty", "full_name", "short"}
        return cls(id=s("id")[:200], name=(s("name") or s("full_name"))[:MAX_NAME], code=s("code"), unit=s("unit"), group=s("group"),
                   bin=s("bin"), source=s("source"), pack_qty=pq, full_name=s("full_name")[:MAX_NAME], short=s("short")[:200],
                   extra={**(d.get("extra") if isinstance(d.get("extra"), dict) else {}),
                          **{k: v for k, v in d.items() if k not in known and k != "extra" and v not in (None, "")}})

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if v not in (None, "", {})}
        d.setdefault("id", self.id)
        d.setdefault("name", self.name)
        return d


@dataclass
class Prepared:
    rec: Record
    norm: Normalized
    code: str
    code_num: str
    bin: str
    bin_valid: bool
    legal: set
    core: str              # name used for comparison (counterparty: without legal form)
    core_tokens: list
    skeleton: str
    unit_key: str | None
    branch: bool = False
    learned: bool = False  # alias text learned from a reviewer decision
    decision_id: int | None = None
    active: bool = True


@dataclass
class Candidate:
    id: str
    score: float
    features: dict
    explanation: list
    matched_features: list
    conversion: dict | None = None
    same_entity_ids: list = field(default_factory=list)

    def as_dict(self, rec: Record | None = None) -> dict:
        d = {"id": self.id, "score": round(self.score, 4), "matched_features": self.matched_features,
             "explanation": self.explanation, "features": {k: round(v, 4) for k, v in self.features.items()}}
        if rec is not None:
            d["record"] = rec.as_dict()
        if self.conversion:
            d["unit_conversion"] = self.conversion
        if self.same_entity_ids:
            d["same_entity_ids"] = self.same_entity_ids
        return d


@dataclass
class MatchResult:
    status: str                 # match | review | new
    score: float
    best_id: str | None
    candidates: list
    reasons: list

    def as_dict(self) -> dict:
        return {"status": self.status, "score": round(self.score, 4), "best_id": self.best_id,
                "candidates": self.candidates, "reasons": self.reasons}


class Context:
    """Everything the matcher needs that the user can edit: dictionaries, units, weights, thresholds."""

    def __init__(self, normalizer: Normalizer, units: UnitCatalog, legal_forms: dict,
                 weights: dict | None = None, upper: float = 0.80, lower: float = 0.30,
                 ambiguity_margin: float = 0.05):
        self.normalizer = normalizer
        self.units = units
        self.set_legal_forms(legal_forms)
        self.weights = {k: dict(v) for k, v in DEFAULT_WEIGHTS.items()}
        for et, w in (weights or {}).items():
            if et in self.weights and isinstance(w, dict):
                self.weights[et].update(w)
        self.upper = upper
        self.lower = lower
        self.ambiguity_margin = ambiguity_margin

    def set_legal_forms(self, legal_forms: dict) -> None:
        lf = {k.lower(): v.lower() for k, v in legal_forms.items() if not k.startswith("_") and isinstance(v, str)}
        lf.update({fold_kk(k): v for k, v in list(lf.items())})
        # normalized text has stopwords removed: «товарищество с ограниченной ответственностью» -> without «с»
        for k, v in list(lf.items()):
            words = k.split()
            if len(words) > 2:
                short = " ".join(w for w in words if w not in STOPWORDS)
                if short != k and len(short.split()) >= 2:
                    lf.setdefault(short, v)
        self.legal_forms = sorted(lf.items(), key=lambda kv: -len(kv[0]))
        parent: dict[str, str] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for group in legal_forms.get("_equivalent", []) or []:
            g = [f.lower() for f in group]
            for f in g[1:]:
                parent[find(f)] = find(g[0])
        self.legal_eq = {f: find(f) for f in list(parent)}

    def legal_class(self, form: str) -> str:
        return self.legal_eq.get(form, form)


BRANCH_RE = re.compile(r"\b(филиал|представительство|филиалы|branch|ф-л)\b")


def strip_legal(text: str, ctx: Context) -> tuple[str, set]:
    forms = set()
    s = f" {text} "
    for k, v in ctx.legal_forms:
        pat = rf"(?<![^\W_]){re.escape(k)}(?![^\W_])"
        if re.search(pat, s):
            forms.add(v)
            s = re.sub(pat, " ", s)
    return re.sub(r"\s+", " ", s).strip(), forms


def prepare(rec: Record, entity_type: str, ctx: Context, learned: bool = False) -> Prepared:
    name = rec.name or rec.full_name
    norm = ctx.normalizer.normalize(name)
    legal: set = set()
    core = norm.text
    branch = False
    if entity_type == "counterparty":
        low = basic_clean(name).lower()
        bare, legal = strip_legal(low, ctx)
        bare, legal_f = strip_legal(fold_kk(bare), ctx) if not legal else (bare, set())
        legal |= legal_f
        # the legal form is removed before the Kazakh dictionary runs: «АҚ» is a joint-stock company, not «белый»
        core, legal2 = strip_legal(ctx.normalizer.normalize(bare).text if legal else norm.text, ctx)
        legal |= legal2
        branch = bool(BRANCH_RE.search(norm.text))
        core = BRANCH_RE.sub(" ", core)
        core = re.sub(r"\s+", " ", core).strip() or norm.text
    unit_key = None
    if entity_type == "unit":
        u = ctx.units.resolve(rec.short) or ctx.units.resolve(rec.name) or (
            ctx.units.resolve(rec.code) if rec.code else None)
        unit_key = u.key if u else None
    elif rec.unit:
        u = ctx.units.resolve(rec.unit)
        unit_key = u.key if u else None
    b = clean_bin(rec.bin)
    toks = core.split()
    return Prepared(rec=rec, norm=norm, code=code_key(rec.code), code_num=code_num(rec.code), bin=b, bin_valid=is_valid_bin(b), legal=legal,
                    core=core, core_tokens=toks, skeleton=translit(core), unit_key=unit_key, branch=branch,
                    learned=learned)


def ngrams(s: str, n: int = 3) -> list[str]:
    s = f" {s} "
    return [s[i:i + n] for i in range(len(s) - n + 1)] if len(s) >= n else [s]


class ReferenceIndex:
    """Existing reference book of one entity type, indexed for candidate search."""

    def __init__(self, entity_type: str, ctx: Context, records: list[Record], aliases: list[tuple[str, Record]] | None = None):
        self.entity_type = entity_type
        self.ctx = ctx
        self.records: dict[str, Record] = {}
        self.items: list[Prepared] = []
        for r in records:
            self.records[r.id] = r
            self.items.append(prepare(r, entity_type, ctx))
        self._build()
        for a in aliases or []:
            self.add_alias(*a)

    def add_alias(self, decision_id: int | None, target_id: str, alias_rec: Record) -> None:
        """Add a reviewer-confirmed name as an alias of an existing record (no rebuild; statistics unchanged)."""
        if target_id not in self.records:
            return
        p = prepare(alias_rec, self.entity_type, self.ctx, learned=True)
        p.rec = self.records[target_id]
        p.decision_id = decision_id
        i = len(self.items)
        self.items.append(p)
        w = {t: c * self.idf.get(t, math.log(1 + self.n)) for t, c in self._grams(p).items()}
        nrm = math.sqrt(sum(v * v for v in w.values())) or 1.0
        for t, v in w.items():
            self.post[t].append((i, v / nrm))
        if p.code:
            self.by_code[p.code].append(i)

    def remove_alias(self, decision_id: int) -> None:
        for p in self.items:
            if p.learned and p.decision_id == decision_id:
                p.active = False

    def _build(self) -> None:
        self.by_code: dict[str, list[int]] = defaultdict(list)
        self.by_code_num: dict[str, list[int]] = defaultdict(list)
        self.by_bin: dict[str, list[int]] = defaultdict(list)
        self.by_unit: dict[str, list[int]] = defaultdict(list)
        self.post: dict[str, list[tuple[int, float]]] = defaultdict(list)
        tok_df: dict[str, int] = defaultdict(int)
        grams_per_item = []
        df: dict[str, int] = defaultdict(int)
        for i, p in enumerate(self.items):
            if p.code:
                self.by_code[p.code].append(i)
            if p.code_num:
                self.by_code_num[p.code_num].append(i)
            if p.bin and p.bin_valid:
                self.by_bin[p.bin].append(i)
            if p.unit_key:
                self.by_unit[p.unit_key].append(i)
            g = self._grams(p)
            grams_per_item.append(g)
            if p.learned:
                continue          # statistics come from the reference book only, so decisions do not shift scores
            for t in g:
                df[t] += 1
            for t in set(p.core_tokens):
                tok_df[t] += 1
        n = max(sum(1 for p in self.items if not p.learned), 1)
        self.n = n
        self.idf = {t: math.log(1 + n / c) for t, c in df.items()}
        for g in grams_per_item:
            for t in g:
                self.idf.setdefault(t, math.log(1 + n))
        self.tok_idf = {t: math.log(1 + n / c) for t, c in tok_df.items()}
        self.max_tok_idf = math.log(1 + n)
        self.norms = []
        for i, g in enumerate(grams_per_item):
            w = {t: c * self.idf[t] for t, c in g.items()}
            nrm = math.sqrt(sum(v * v for v in w.values())) or 1.0
            self.norms.append(nrm)
            for t, v in w.items():
                self.post[t].append((i, v / nrm))
        self.bin_groups: dict[str, list[str]] = defaultdict(list)
        for p in self.items:
            if p.bin_valid and not p.learned and p.rec.id not in self.bin_groups[p.bin]:
                self.bin_groups[p.bin].append(p.rec.id)
        # very common grams carry no signal and make queries slow
        limit = max(50, int(n * 0.10))
        self.stop_grams = {t for t, c in df.items() if c > limit}

    @staticmethod
    def _grams(p: Prepared) -> dict[str, int]:
        g: dict[str, int] = defaultdict(int)
        for t in ngrams(p.core):
            g[t] += 1
        for t in ngrams(p.skeleton):
            g["~" + t] += 1
        return g

    def token_idf(self, t: str) -> float:
        return self.tok_idf.get(t, self.max_tok_idf)

    def search(self, q: Prepared, k: int = 40) -> dict[int, float]:
        g = self._grams(q)
        w = {t: c * self.idf.get(t, math.log(1 + self.n)) for t, c in g.items()}
        nrm = math.sqrt(sum(v * v for v in w.values())) or 1.0
        acc: dict[int, float] = defaultdict(float)
        for t, v in w.items():
            if t in self.stop_grams:
                continue
            for i, pv in self.post.get(t, ()):
                acc[i] += pv * v / nrm
        for i in [i for i in acc if not self.items[i].active]:
            del acc[i]
        ranked = sorted(acc.items(), key=lambda kv: (-kv[1], kv[0]))
        top = dict([kv for kv in ranked if not self.items[kv[0]].learned][:k])
        top.update({i: v for i, v in ranked[:k] if self.items[i].learned})   # learned aliases never displace records
        for i in self.by_code.get(q.code, []) if q.code else []:
            top.setdefault(i, acc.get(i, 0.0))
        for i in (self.by_code_num.get(q.code_num, []) if q.code_num else [])[:5]:
            top.setdefault(i, acc.get(i, 0.0))
        if q.bin and q.bin_valid:
            for i in self.by_bin.get(q.bin, []):
                top.setdefault(i, acc.get(i, 0.0))
        if self.entity_type == "unit" and q.unit_key:
            for i in self.by_unit.get(q.unit_key, []):
                top.setdefault(i, acc.get(i, 0.0))
        return top


# --- similarity ---------------------------------------------------------------------------

@lru_cache(maxsize=1_000_000)
def _tok_sim(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a == "не" + b or b == "не" + a:      # очищенный / неочищенный
        return 0.0
    if min(len(a), len(b)) >= 8 and a[-6:] == b[-6:] and a[:3] != b[:3] and abs(len(a) - len(b)) >= 1:
        return 0.0                              # chemical prefixes: диэтаноламин / метилдиэтаноламин, ди-/триэтиленгликоль
    if a.isdigit() or b.isdigit():
        return 0.0
    if chem.chem_lookalike(a, b) or chem.exclusive_conflict(a, b):
        return 0.0
    if _code_like(a) or _code_like(b):
        return 0.0                              # marks have no typos to forgive: КВВГ ≠ КВВГЭ, ВВГнг ≠ ВВГ                              # метанол / этанол, хлорид / хлорит, эксцентрический / концентрический
    la, lb = len(a), len(b)
    if min(la, lb) >= 4 and (a.startswith(b) or b.startswith(a)):
        return 0.9
    if min(la, lb) == 3 and max(la, lb) == 4 and (a.startswith(b) or b.startswith(a)) and (a + b)[-1] in "аяыиуеою":
        return 0.85     # a case ending on a short word: «мор» / «мора»
    if min(la, lb) == 3 and max(la, lb) >= 5 and (a.startswith(b) or b.startswith(a)):
        return 0.8      # truncated abbreviation not in the dictionary: «вед» / «ведро»
    if min(la, lb) >= 4:
        r = fuzz.ratio(a, b) / 100
        if r >= 0.8:
            return r
    return 0.0


_VOWELS = set("аеёиоуыэюяaeiouy")


def _code_like(t: str) -> bool:
    """A cable / product mark rather than a word: few vowels (ввгнг, кввгэ, пвс)."""
    letters = [c for c in t if c.isalpha()]
    if not 3 <= len(letters) <= 8:
        return False
    vowels = [i for i, c in enumerate(letters) if c in _VOWELS]
    # no vowels at all (ввгнг, пвс) or a final «э» (кввгэ); words like «кварц», «пласт», «бнка» (typo) are not marks
    return not vowels or (len(vowels) == 1 and letters[-1] == "э" and len(letters) >= 4)


def soft_token_sim(ta: list, tb: list, idf) -> float:
    """IDF-weighted soft token overlap (typos and truncated abbreviations count as partial matches)."""
    ta = [t for t in ta if not t.replace(".", "").replace(",", "").isdigit()]
    tb = [t for t in tb if not t.replace(".", "").replace(",", "").isdigit()]
    if not ta or not tb:
        return 0.0

    def side(x, y):
        tot = got = 0.0
        for t in x:
            w = idf(t)
            tot += w
            best = 0.0
            for u in y:
                s = _tok_sim(t, u)
                if s > best:
                    best = s
                    if s == 1.0:
                        break
            got += w * best
        return got / tot if tot else 0.0
    x, y = side(ta, tb), side(tb, ta)
    return 2 * x * y / (x + y + 1e-9)


def unmatched_words(ta: list, tb: list) -> list:
    """Words of `ta` (alphabetic, 3+ letters) that have no similar word in `tb`."""
    out = []
    for t in ta:
        if len(t) < 3 or not any(ch.isalpha() for ch in t) or any(ch.isdigit() for ch in t):
            continue
        if max((_tok_sim(t, u) for u in tb), default=0.0) < 0.8:
            tt = translit(t)
            if max((_tok_sim(tt, translit(u)) for u in tb), default=0.0) < 0.8:
                out.append(t)
    return out


def name_features(q: Prepared, c: Prepared, idx: ReferenceIndex) -> dict:
    soft = soft_token_sim(q.core_tokens, c.core_tokens, idx.token_idf)
    soft_lat = soft_token_sim(q.skeleton.split(), c.skeleton.split(), lambda t: 1.0)
    st = fuzz.token_set_ratio(q.core, c.core) / 100
    so = fuzz.token_sort_ratio(q.core, c.core) / 100
    st2 = fuzz.token_set_ratio(q.skeleton, c.skeleton) / 100
    so2 = fuzz.token_sort_ratio(q.skeleton, c.skeleton) / 100
    ua = unmatched_words(q.core_tokens, c.core_tokens)
    ub = unmatched_words(c.core_tokens, q.core_tokens)
    # a word replaced by another word (зимние/летние, синяя/белая) points to a sibling item, not a typo
    neg = [(x, y) for x in q.core_tokens for y in c.core_tokens if x == "не" + y or y == "не" + x]
    subst = 1.0 if (ua and ub and soft_lat < 0.98) or neg else 0.0
    if q.core and _compact(q.core) == _compact(c.core):
        # the same characters, only spaces and separators differ: «К80-50-200» / «К 80-50-200», «20 Б1» / «20Б1»
        return {"name_soft": 1.0, "name_set": 1.0, "name_sort": 1.0, "word_subst": 0.0, "_ua": [], "_ub": []}
    return {"name_soft": max(soft, soft_lat * 0.95), "name_set": max(st, st2), "name_sort": max(so, so2),
            "word_subst": subst, "_ua": ua or [n[0] for n in neg], "_ub": ub or [n[1] for n in neg]}


ATTR_LABELS = {"percent": "концентрация", "dn": "DN", "pn": "PN", "standard": "ГОСТ/ТУ", "dims": "размер",
               "size": "размер/диаметр", "pack": "фасовка", "container": "тара", "grade": "марка",
               "grade_word": "марка/сорт", "numbers": "число в наименовании", "purity": "квалификация",
               "range": "диапазон", "without": "исполнение «без …»"}
PACK_KINDS = ("pack", "container")
MISSING_KINDS = ("percent", "dn", "pn", "standard", "dims", "size", "grade", "grade_word", "range")
ONE_SIDE_CONFLICT = ("without", "purity")   # «без клапана» vs «с клапаном»; «х.ч.» vs no grade is a different item


def _fmt_attr(kind: str, vals: set) -> str:
    def f(v):
        if kind == "percent":
            return f"{v:g}%"
        if kind in ("pack", "size"):
            return f"{v[0]:g} {v[1]}" if isinstance(v[0], float) else f"{v[0]} {v[1]}"
        if kind == "dims":
            return "x".join(f"{x:g}" for x in v)
        if kind == "grade_word":
            return str(v).replace(":", " ")
        return str(v)
    return ", ".join(f(v) for v in sorted(vals, key=str))


def _same(kind: str, a: set, b: set) -> bool:
    if kind == "percent":
        def eq(x, y):           # exact after decimal normalisation; 0.3% and 0.35% are different products
            return abs(x - y) <= 1e-6 + 0.001 * max(abs(x), abs(y))
        return all(any(eq(x, y) for y in b) for x in a) and all(any(eq(x, y) for y in a) for x in b)
    if kind == "grade":
        return bool(a & b) and len(a & b) >= min(len(a), len(b))
    return a == b


def _markers(p: Prepared) -> dict:
    m = getattr(p, "_chem", None)
    if m is None:
        m = chem.markers(p.norm.raw, p.norm.text, p.norm.tokens)
        p._chem = m
    return m


def attr_features(q: Prepared, c: Prepared, conversion: Conversion | None) -> tuple[dict, list, list]:
    """Compare distinguishing attributes. Different values = conflict; a value on one side only = 'missing'."""
    qa, ca = q.norm.attrs, c.norm.attrs
    match = conflict = missing = pack_conflict = num_conflict = 0.0
    expl, matched = [], []
    for kind in ATTR_LABELS:
        a, b = getattr(qa, kind), getattr(ca, kind)
        if not a and not b:
            continue
        lab = ATTR_LABELS[kind]
        if kind == "numbers":
            na, nb = {_n(x) for x in a}, {_n(x) for x in b}
            only_a, only_b = na - _free_nums(ca), nb - _free_nums(qa)
            if only_a and only_b:
                num_conflict += 1
                expl.append(f"− число в наименовании различается: {', '.join(sorted(only_a))} ≠ {', '.join(sorted(only_b))}")
            continue
        if kind == "grade" and a and b and not _same(kind, a, b):
            ta, tb = qa.grade_tr, ca.grade_tr
            if ta & tb and len(ta & tb) >= min(len(ta), len(tb)):
                a, b = ta, tb        # same model written in another script
            else:
                # the same mark written with other spaces / hyphens: «АИ 92 К5» = «АИ-92-К5», «20 Б1» = «20Б1»
                cq, cc = _compact(q.norm.text), _compact(c.norm.text)
                if all(g in cc for g in a) and all(g in cq for g in b):
                    a = b
                elif any(x.startswith(y) or y.startswith(x) for x in a for y in b) and \
                        (all(g in cc for g in a) or all(g in cq for g in b)):
                    missing += 1     # «АИ-92» vs «АИ-92-К5»: one name is less specific — a check, not a conflict
                    expl.append(f"· {ATTR_LABELS[kind]} уточнена только у одной записи: {_fmt_attr(kind, a)} / {_fmt_attr(kind, b)}")
                    continue
        if kind == "grade_word" and bool(a) != bool(b):
            vals = {v.split(":", 1)[1] for v in (a or b)}
            other = ca.nums_all if a else qa.nums_all
            if {_n(v) for v in vals} <= {_n(x) for x in other}:
                continue
        if a and b:
            if _same(kind, a, b):
                if kind != "numbers":
                    match += 1
                expl.append(f"+ {lab}: {_fmt_attr(kind, a)}")
            else:
                if kind in PACK_KINDS:
                    pack_conflict += 1
                elif kind == "numbers":
                    num_conflict += 1
                elif kind == "grade" and a & b:
                    conflict += 0.5
                else:
                    conflict += 1
                expl.append(f"− {lab} различается: {_fmt_attr(kind, a)} ≠ {_fmt_attr(kind, b)}")
        elif kind == "without" or (kind == "purity" and (a | b) - {"ч"}):
            conflict += 1
            expl.append(f"− {lab}: «{_fmt_attr(kind, a or b)}» только у {'входящей' if a else 'существующей'} записи")
        elif kind in MISSING_KINDS:
            other = _compact(c.norm.text if a else q.norm.text)
            if kind in ("grade", "range") and all(_compact(str(v)) in other for v in (a or b)):
                continue        # the same mark, only split differently: «К80-50-200» / «К 80-50-200»
            missing += 1
            side = "входящей" if a else "существующей"
            expl.append(f"· {lab} — только у {side} записи: {_fmt_attr(kind, a or b)}")
    look = sorted({(t, u) for t in set(q.norm.tokens) - set(c.norm.tokens) for u in set(c.norm.tokens) - set(q.norm.tokens)
                   if chem.chem_lookalike(t, u) or chem.exclusive_conflict(t, u)})
    if look:
        conflict += 2
        expl.append("− похожие, но разные вещества или исполнения: " + ", ".join(f"«{t}» ≠ «{u}»" for t, u in look[:3]))
    mq, mc = _markers(q), _markers(c)
    for kind, lab in chem.LABELS.items():
        x, y = mq[kind], mc[kind]
        if x == y or (not x and not y):
            continue
        if x and y:
            conflict += 2
            expl.append(f"− {lab} различается: {', '.join(sorted(x))} ≠ {', '.join(sorted(y))}")
        elif kind in chem.ONE_SIDED:
            conflict += 1
            expl.append(f"− {lab}: «{', '.join(sorted(x or y))}» только у {'входящей' if x else 'существующей'} записи")
    if match:
        matched.append("attributes")
    return ({"attr_match": min(match, 3), "attr_conflict": min(conflict, 2), "attr_missing": min(missing, 2),
             "pack_conflict": min(pack_conflict, 2), "num_conflict": min(num_conflict, 1)}, expl, matched)


def _compact(text: str) -> str:
    """Text without spaces and separators, Cyrillic look-alikes as Latin: the form grade tokens are stored in."""
    from .textnorm import CYR2LAT
    t = re.sub(r"[\s\-./,]+", "", text.lower())
    return "".join(CYR2LAT.get(ch, ch) for ch in t)


def _free_nums(at) -> set:
    """Numbers of a name that are not pack sizes / dimensions: numbers, grade-word values, range parts, DN, PN."""
    out = {_n(x) for x in at.numbers}
    out |= {_n(v.split(":", 1)[1]) for v in at.grade_word}
    for r in at.range:
        out |= {_n(x) for x in r.split("-")}
    out |= {_n(x) for x in at.dn} | {_n(x) for x in at.pn} | {_n(x) for x in at.percent}
    return out


def _n(x) -> str:
    x = str(x).replace(",", ".")
    try:
        return f"{float(x):g}"
    except ValueError:
        return x


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-max(min(x, 40), -40)))


class Matcher:
    def __init__(self, index: ReferenceIndex):
        self.idx = index
        self.ctx = index.ctx
        self.et = index.entity_type

    def score_pair(self, q: Prepared, c: Prepared) -> Candidate:
        et, ctx = self.et, self.ctx
        f = name_features(q, c, self.idx)
        ua, ub = f.pop("_ua"), f.pop("_ub")
        expl: list[str] = []
        matched: list[str] = []
        conv = None
        if f["name_soft"] >= 0.75 or f["name_set"] >= 0.9:
            matched.append("name")
        expl.append(f"{'+' if 'name' in matched else '·'} наименование: сходство {f['name_soft']:.2f} "
                    f"(«{q.core}» / «{c.core}»)")
        if f["word_subst"]:
            expl.append(f"− различающиеся слова: {', '.join(ua[:3])} / {', '.join(ub[:3])}")
        f["code_eq"] = 1.0 if q.code and q.code == c.code else 0.0
        if f["code_eq"]:
            matched.append("code")
            expl.append(f"+ код совпадает: {c.rec.code}")
        elif q.code_num and q.code_num == c.code_num:
            expl.append(f"· совпадает числовая часть кода: {q.rec.code} / {c.rec.code}")
        elif q.code and c.code:
            expl.append(f"· коды различаются: {q.rec.code} / {c.rec.code}")
        # a learned alias speaks only for the very same name (same words, numbers and attributes, any order);
        # «Кислота серная» must not inherit the decision made for «Кислота серная 92 кан.»
        f["learned"] = 1.0 if (c.learned and sorted(q.core_tokens) == sorted(c.core_tokens)
                               and q.norm.attrs.nums_all == c.norm.attrs.nums_all) else 0.0
        if f["learned"]:
            expl.append("+ это наименование ранее подтверждено сотрудником для этой записи")
        if et == "nomenclature":
            conv = ctx.units.convert(q.rec.unit, c.rec.unit, _pack(q), _pack(c), q.rec.pack_qty, c.rec.pack_qty)
            af, aexpl, amatched = attr_features(q, c, conv)
            f.update(af)
            expl += aexpl
            matched += amatched
            f["unit_ok"] = 1.0 if conv.status in ("same", "convert") else 0.0
            f["unit_bad"] = 1.0 if conv.status == "incompatible" else 0.0
            if conv.status in ("same", "convert"):
                matched.append("unit")
                expl.append(f"+ {conv.detail}")
            else:
                expl.append(f"− {conv.detail}" if conv.status == "incompatible" else f"· {conv.detail}")
            g1, g2 = ctx.normalizer.normalize(q.rec.group).text, ctx.normalizer.normalize(c.rec.group).text
            f["group_sim"] = fuzz.token_set_ratio(g1, g2) / 100 if g1 and g2 else 0.0
            if f["group_sim"] >= 0.8:
                matched.append("group")
        elif et == "counterparty":
            f["bin_eq"] = 1.0 if q.bin_valid and c.bin_valid and q.bin == c.bin else 0.0
            f["bin_conflict"] = 1.0 if q.bin_valid and c.bin_valid and q.bin != c.bin else 0.0
            if f["bin_eq"]:
                matched.append("bin")
                expl.append(f"+ БИН совпадает: {c.bin}")
            elif f["bin_conflict"]:
                expl.append(f"− БИН различается: {q.bin} ≠ {c.bin}")
            elif q.bin and not q.bin_valid:
                expl.append(f"· БИН входящей записи «{q.rec.bin}» не прошёл проверку контрольной суммы и не учитывается")
            lq = {ctx.legal_class(x) for x in q.legal}
            lc = {ctx.legal_class(x) for x in c.legal}
            f["legal_ok"] = 1.0 if lq and lc and lq & lc else 0.0
            f["legal_conflict"] = 1.0 if lq and lc and not lq & lc else 0.0
            if f["legal_ok"]:
                expl.append(f"+ организационно-правовая форма: {', '.join(sorted(q.legal))}")
            elif f["legal_conflict"]:
                expl.append(f"− форма различается: {', '.join(sorted(q.legal))} / {', '.join(sorted(c.legal))}")
        else:  # unit
            f["same_unit"] = 1.0 if q.unit_key and q.unit_key == c.unit_key else 0.0
            if f["same_unit"]:
                matched.append("unit")
                expl.append(f"+ та же единица по справочнику МКЕИ: {ctx.units.units[q.unit_key].name}")
            elif not q.unit_key and not c.unit_key:
                # a unit the catalogue does not know (барабан, тюбик): equal name or short name is the same unit
                qn = {unit_text_key(x) for x in (q.rec.name, q.rec.short, q.rec.full_name) if x}
                cn = {unit_text_key(x) for x in (c.rec.name, c.rec.short, c.rec.full_name) if x}
                if qn & cn:
                    f["same_unit"] = 1.0
                    matched.append("unit")
                    expl.append("+ та же единица: совпадает наименование или обозначение")
        w = ctx.weights[et]
        z = w.get("bias", 0.0) + sum(w.get(k, 0.0) * v for k, v in f.items())
        score = _sigmoid(z)
        cand = Candidate(id=c.rec.id, score=score, features=f, explanation=expl, matched_features=_uniq(matched),
                         conversion=conv.as_dict() if conv else None)
        return cand

    def candidates(self, q: Prepared, top: int = 5) -> list[Candidate]:
        hits = self.idx.search(q)
        best: dict[str, Candidate] = {}
        for i in hits:
            c = self.idx.items[i]
            cand = self.score_pair(q, c)
            if c.learned and not cand.features.get("learned"):
                continue    # a learned alias only speaks for the same name; it must not move other records
            prev = best.get(cand.id)
            if prev is None or cand.score > prev.score:
                best[cand.id] = cand
        ranked = sorted(best.values(), key=lambda x: (-x.score, x.id))
        # a candidate with the same code (or the same number in the code) is always shown to the reviewer
        code_hits = [c for c in ranked[top:] if c.features.get("code_eq") or
                     (q.code_num and code_num(self.idx.records[c.id].code) == q.code_num)]
        if code_hits:
            ranked = ranked[:top - 1] + [code_hits[0]] + [c for c in ranked[top - 1:] if c is not code_hits[0]]
        if self.et == "counterparty":
            groups = self.idx.bin_groups
            for cand in ranked[:top]:
                b = clean_bin(self.idx.records[cand.id].bin)
                if b in groups and len(groups[b]) > 1:
                    cand.same_entity_ids = sorted(x for x in groups[b] if x != cand.id)
        return ranked[:top]

    def match(self, rec: Record, exclude: set | None = None) -> MatchResult:
        q = prepare(rec, self.et, self.ctx)
        cands = self.candidates(q, top=5 + len(exclude or ()))
        if exclude:
            cands = [c for c in cands if c.id not in exclude]
        cands = cands[:5]
        reasons: list[str] = []
        ctx = self.ctx
        if not (rec.name or rec.full_name or rec.short).strip():
            cand_dicts = [c.as_dict(self.idx.records.get(c.id)) for c in cands]
            return MatchResult("review", cands[0].score if cands else 0.0, cands[0].id if cands else None, cand_dicts,
                               ["пустое наименование — заполните наименование в источнике или сопоставьте вручную"])
        if not cands:
            return MatchResult("new", 0.0, None, [], reasons + ["похожих записей не найдено"])
        b = cands[0]
        status = "match" if b.score >= ctx.upper else "review" if b.score >= ctx.lower else "new"
        if status == "match":
            if self.et == "nomenclature" and b.conversion and b.conversion["status"] == "incompatible":
                status = "review"
                reasons.append("единицы измерения несопоставимы — нужна проверка сотрудником")
            elif self.et == "nomenclature" and b.conversion and b.conversion["status"] == "unknown" and rec.unit:
                status = "review"
                reasons.append("единица измерения не распознана — нужна проверка сотрудником")
            if (self.et != "unit" and b.features.get("code_eq") and b.features.get("name_soft", 0) < 0.35
                    and not b.features.get("bin_eq")):
                status = "review"
                reasons.append("совпал только код, наименования различаются")
            if self.et == "counterparty" and not b.features.get("bin_eq"):
                cn = self.idx.records.get(b.id)
                qd = set(re.findall(r"\d+", q.core))
                cd = set(re.findall(r"\d+", prepare(cn, self.et, ctx).core)) if cn else qd
                if qd != cd:
                    status = "review"
                    reasons.append("в наименованиях различаются цифры (например, «Сервис» и «Сервис 2») — нужна проверка")
            cb = clean_bin(self.idx.records[b.id].bin) if self.et == "counterparty" and b.id in self.idx.records else ""
            # one or two mistyped digits of this very BIN are a typo; a wholly different number is a reason to check
            if (self.et == "counterparty" and q.bin and not q.bin_valid and cb and is_valid_bin(cb)
                    and len(re.sub(r"\D", "", q.rec.bin or "")) >= 10 and Levenshtein.distance(cb, q.bin) > 2):
                status = "review"
                reasons.append(f"БИН входящей записи «{q.rec.bin}» некорректен, а у «{b.id}» указан другой БИН — "
                               "нужна проверка (опечатка или другое юридическое лицо)")
            if self.et == "counterparty" and b.features.get("bin_eq") and b.features.get("legal_conflict"):
                status = "review"
                reasons.append("БИН совпадает, но организационно-правовая форма другая (возможно, реорганизация) — "
                               "нужна проверка")
            if len(cands) > 1:
                s2 = cands[1]
                same = s2.id in b.same_entity_ids
                if not same and s2.score >= ctx.upper and b.score - s2.score < ctx.ambiguity_margin:
                    status = "review"
                    reasons.append(f"неоднозначно: два кандидата с близкой оценкой ({b.score:.2f} и {s2.score:.2f})")
        if status == "new" and self.et != "unit":
            q_num = code_num(rec.code)
            by_code = [c for c in cands if c.features.get("code_eq")]
            by_num = [c for c in cands if q_num and code_num(self.idx.records[c.id].code) == q_num]
            hit = by_code[0] if by_code else by_num[0] if by_num else None
            if hit is not None:
                status = "review"
                cands = [hit] + [c for c in cands if c is not hit]
                b = hit
                what = "код совпадает" if by_code else "совпадает числовая часть кода"
                reasons.append(f"наименование не похоже, но {what} с записью «{hit.id}» — нужна проверка")
        if (status != "match" and not reasons and self.et == "counterparty" and b.features.get("bin_eq")
                and not (b.conversion or {}).get("status") == "incompatible"):
            others = [c for c in cands[1:] if c.features.get("bin_eq") and c.id not in b.same_entity_ids]
            if not others:
                status = "review"
                reasons.append(f"БИН совпадает с «{b.id}» и прошёл проверку контрольной суммы, но наименование другое "
                               "(возможно, переименование) — нужна проверка")
        if (status == "new" and self.et == "counterparty" and b.features.get("bin_conflict")
                and b.features.get("name_soft", 0) >= 0.9):
            reasons.append(f"наименование похоже на «{b.id}», но БИН другой и оба БИН корректны — это другое юридическое лицо")
        if status == "match" and not reasons:
            reasons.append(f"оценка {b.score:.2f} ≥ верхнего порога {ctx.upper:.2f}")
        elif status == "review" and not reasons:
            reasons.append(f"оценка {b.score:.2f} между порогами {ctx.lower:.2f} и {ctx.upper:.2f}")
        elif status == "new":
            reasons.append(f"лучшая оценка {b.score:.2f} < нижнего порога {ctx.lower:.2f} — новая запись")
        cand_dicts = [c.as_dict(self.idx.records.get(c.id)) for c in cands]
        return MatchResult(status, b.score, b.id if status != "new" else None, cand_dicts, reasons)


def _pack(p: Prepared):
    packs = p.norm.attrs.pack
    if len(packs) == 1:
        return next(iter(packs))
    return None


def _uniq(xs):
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out
