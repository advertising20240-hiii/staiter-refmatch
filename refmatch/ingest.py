"""Reading CSV / XLSX / JSON reference-book files and recognising their columns."""
from __future__ import annotations

import csv
import io
import re

csv.field_size_limit(16 * 1024 * 1024)
from typing import Iterable

from .matcher import Record

HEADER_SYNONYMS = {
    "id": ["id", "ссылка", "guid", "uuid", "идентификатор", "ид", "кодзаписи", "№", "no", "n", "номер", "nпп", "№пп", "ref"],
    "name": ["name", "наименование", "наименованиекраткое", "атауы", "название", "контрагент", "номенклатура",
             "наименованиеноменклатуры", "наименованиеконтрагента", "товар", "материал", "наименованиеединицы",
             "title", "description", "атау"],
    "full_name": ["fullname", "full_name", "полноенаименование", "наименованиеполное", "толықатауы"],
    "code": ["code", "код", "артикул", "код1с", "коды", "article", "sku", "кодтовара", "кодноменклатуры",
             "кодокеи", "кодмкеи", "кодпоокеи", "partnumber", "каталожныйномер"],
    "unit": ["unit", "едизм", "единицаизмерения", "единица_измерения", "ед", "өлшембірлігі", "өлшембірлік", "еи",
             "базоваяединица", "базоваяединицаизмерения", "uom", "единицахранения", "единица"],
    "group": ["group", "группа", "виданоменклатуры", "видноменклатуры", "родитель", "категория", "тобы", "санат",
              "группаноменклатуры", "category", "папка"],
    "bin": ["bin", "бин", "бин/иин", "биниин", "иин", "бсн", "жсн", "бсн/жсн", "taxid", "иинбин"],
    "source": ["source", "источник", "көзі"],
    "pack_qty": ["pack_qty", "packqty", "колвовупаковке", "количествовупаковке", "коэффициент", "кратность", "вложение"],
    "short": ["short", "краткоенаименование", "сокращение", "обозначение", "условноеобозначение", "symbol"],
}


# Headers that number rows instead of identifying records («№», «Номер», «№ п/п»).
ROW_NUMBER_HEADERS = {"№", "no", "n", "номер", "nпп", "№пп", "пп", "npp"}
ROW_NUMBER_FLAG = "id_is_row_number"


def _hkey(h: str) -> str:
    h = str(h or "").strip().lower().replace("ё", "е")
    return re.sub(r"[\s.\-_,:()/\\]+", "", h)


SYN_INDEX = {}
for field_name, syns in HEADER_SYNONYMS.items():
    for syn in syns:
        SYN_INDEX.setdefault(_hkey(syn), field_name)


def _field_of(h: str, prefix: bool) -> str | None:
    """Field for one header. 1C report headers like «Номенклатура.Код» are read by their last part («Код»)."""
    parts = [p for p in str(h or "").split(".") if p.strip()]
    variants = [parts[-1]] if len(parts) > 1 else []
    variants.append(h)
    for v in variants:
        f = SYN_INDEX.get(_hkey(v))
        if f:
            return f
    if prefix:
        for v in variants:
            hk = _hkey(v)
            for syn, fld in SYN_INDEX.items():
                if len(syn) >= 4 and hk.startswith(syn):
                    return fld
    return None


def header_score(row: list[str]) -> int:
    return sum(1 for h in row if h and _field_of(h, False))


def detect_columns(headers: list[str], entity_type: str, column_map: dict | None = None) -> dict[str, str]:
    """Return {header: field}. Explicit column_map ({field: header} or {header: field}) wins,
    then exact header synonyms, then prefix matches."""
    out: dict[str, str] = {}
    fields = set(HEADER_SYNONYMS)
    if column_map:
        for k, v in column_map.items():
            if k in fields and v in headers:
                out[v] = k
            elif v in fields and k in headers:
                out[k] = v
    used = set(out.values())
    # a header that names another reference book is not this book's name column
    foreign = {"nomenclature": {"контрагент", "наименованиеконтрагента", "поставщик", "покупатель"},
               "counterparty": {"номенклатура", "наименованиеноменклатуры", "товар", "материал"},
               "unit": {"номенклатура", "контрагент"}}.get(entity_type, set())
    for prefix in (False, True):
        for h in headers:
            if h in out:
                continue
            f = _field_of(h, prefix)
            if f == "name" and _hkey(h) in foreign:
                continue
            if f and f not in used:
                out[h] = f
                used.add(f)
    if entity_type == "unit" and "name" not in used:
        for h, f in list(out.items()):
            if f == "unit":
                out[h] = "name"
                break
    return out


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return repr(v)
    return str(v).strip()


def read_table(data: bytes, filename: str) -> tuple[list[str], list[list[str]]]:
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [[_cell(v) for v in row] for row in ws.iter_rows(values_only=True)]
        wb.close()
        return _split_header(rows)
    utf16 = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    if not utf16 and len(data) >= 4 and data[1:200:2].count(0) > 0.4 * len(data[1:200:2]):
        data, utf16 = b"\xff\xfe" + data, True        # UTF-16 LE without a byte-order mark
    if utf16:                                           # Excel «Unicode text» is UTF-16, tab-separated
        data = data.decode("utf-16").encode("utf-8")
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    if "\r" in text and "\n" not in text:
        text = text.replace("\r", "\n")            # old Mac line endings
    delim = _sniff_delimiter(text, prefer_tab=utf16)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    return _split_header([[c.strip() for c in r] for r in reader])


def _sniff_delimiter(text: str, prefer_tab: bool = False) -> str:
    """Pick the delimiter that splits the first lines (quotes respected) into the most consistent table.
    A title line above the table is tolerated; ties prefer tab for UTF-16, then «;», tab, «,», «|»."""
    head = "\n".join([ln for ln in text[:200000].splitlines() if ln.strip()][:30])
    order = ["\t", ";", ",", "|"] if prefer_tab else [";", "\t", ",", "|"]
    best, best_key = order[0], None
    for rank, d in enumerate(order):
        counts = [len(r) for r in csv.reader(io.StringIO(head), delimiter=d)]
        counts = [c for c in counts if c > 1]
        if not counts:
            continue
        mode = max(set(counts), key=lambda c: (counts.count(c), c))
        key = (counts.count(mode), mode, -rank)
        if best_key is None or key > best_key:
            best, best_key = d, key
    return best


def _split_header(rows: list[list[str]]):
    """Find the header row among the first rows (reports often have a title above the table).
    Returns headers and data rows; each data row carries its line number in the file as the last element."""
    numbered = [(i + 1, r) for i, r in enumerate(rows) if any(c for c in r)]
    if not numbered:
        return [], []
    best = max(range(min(15, len(numbered))), key=lambda k: (header_score(numbered[k][1]), -k))
    if header_score(numbered[best][1]) == 0:
        best = 0
    hdr = [h or f"col{i + 1}" for i, h in enumerate(numbered[best][1])]
    return hdr, [r + [_LineNo(n)] for n, r in numbered[best + 1:]]


class _LineNo(int):
    """Line number in the source file, appended to a data row (never a cell value)."""


def rows_to_records(headers: list[str], rows: Iterable[list[str]], entity_type: str, source: str,
                    column_map: dict | None = None) -> tuple[list[Record], dict, list[str]]:
    mapping = detect_columns(headers, entity_type, column_map)
    warnings: list[str] = []
    if not {"name", "full_name"} & set(mapping.values()) and not (entity_type == "unit" and "short" in mapping.values()):
        raise ValueError("не найдена колонка с наименованием (например «Наименование»). Заголовки файла: "
                         + ", ".join(h for h in headers if h) + ". Укажите соответствие колонок в column_map")
    id_header = next((h for h, f in mapping.items() if f == "id"), None)
    positional = id_header is None or _hkey(id_header) in ROW_NUMBER_HEADERS
    recs: list[Record] = []
    seen: dict[str, int] = {}
    for k, row in enumerate(rows, start=1):
        n = row[-1] if row and isinstance(row[-1], _LineNo) else k
        if row and isinstance(row[-1], _LineNo):
            row = row[:-1]
        d: dict = {}
        for h, v in zip(headers, row):
            f = mapping.get(h)
            if f:
                d[f] = v
            elif v:
                d.setdefault("extra_" + h, v)
        if not d.get("id"):
            d["id"] = f"row{n}"
        if not any(str(d.get(f) or "").strip() for f in ("name", "full_name", "short")):
            warnings.append(f"строка {n} файла: пустое наименование — запись отправлена на ручную проверку")
        rid = str(d["id"])
        if rid in seen:
            seen[rid] += 1
            warnings.append(f"повтор id «{rid}» в строке {n} файла; запись получила id «{rid}#{seen[rid]}»")
            d["id"] = f"{rid}#{seen[rid]}"
        else:
            seen[rid] = 1
        d["source"] = d.get("source") or source
        if positional:
            d[ROW_NUMBER_FLAG] = True
        rec = Record.from_dict(d)
        recs.append(rec)
    return recs, {h: f for h, f in mapping.items()}, warnings


def parse_file(data: bytes, filename: str, entity_type: str, source: str, column_map: dict | None = None):
    headers, rows = read_table(data, filename)
    return rows_to_records(headers, rows, entity_type, source, column_map)
