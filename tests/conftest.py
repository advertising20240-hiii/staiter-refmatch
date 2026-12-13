import os
import sys
from pathlib import Path

import pytest
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for k in ("REFMATCH_API_KEY", "REFMATCH_UPPER", "REFMATCH_LOWER"):
    os.environ.pop(k, None)

NOMENCLATURE = [
    {"id": "N1", "name": "Кислота серная техническая 93%", "code": "00-0001", "unit": "кг", "group": "Кислоты"},
    {"id": "N2", "name": "Кислота серная техническая 98%", "code": "00-0002", "unit": "кг", "group": "Кислоты"},
    {"id": "N3", "name": "Натр едкий (сода каустическая) гранулированный", "code": "00-0003", "unit": "кг", "group": "Щёлочи"},
    {"id": "N4", "name": "Перчатки нитриловые", "code": "00-0004", "unit": "шт", "group": "СИЗ"},
    {"id": "N5", "name": "Полипропилен PP H030 GP", "code": "00-0005", "unit": "т", "group": "Полимеры"},
    {"id": "N6", "name": "Метанол технический", "code": "00-0006", "unit": "кг", "group": "Растворители"},
    {"id": "N7", "name": "Отвод стальной 90° DN50 ГОСТ 17375-2001", "code": "00-0007", "unit": "шт", "group": "Фитинги"},
    {"id": "N8", "name": "Отвод стальной 90° DN80 ГОСТ 17375-2001", "code": "00-0008", "unit": "шт", "group": "Фитинги"},
    {"id": "N9", "name": "Сода кальцинированная техническая", "code": "00-0009", "unit": "кг", "group": "Соли"},
]
COUNTERPARTIES = [
    {"id": "C1", "name": "ТОО «Казхимпром»", "bin": "180140001234"},
    {"id": "C2", "name": "ТОО Казхимпром (филиал г. Атырау)", "bin": "180140001234"},
    {"id": "C3", "name": "АО «Павлодарский нефтехимический завод»", "bin": ""},
    {"id": "C4", "name": "ТОО «Химснаб Астана»", "bin": "050340004567"},
]
UNITS = [
    {"id": "U1", "name": "Килограмм", "code": "166", "short": "кг"},
    {"id": "U2", "name": "Тонна", "code": "168", "short": "т"},
    {"id": "U3", "name": "Штука", "code": "796", "short": "шт"},
    {"id": "U4", "name": "Литр", "code": "112", "short": "л"},
]


@pytest.fixture()
def svc():
    from refmatch.matcher import Record
    from refmatch.service import MatchingService
    s = MatchingService(":memory:")
    s.load_reference("nomenclature", [Record.from_dict(r) for r in NOMENCLATURE], "tester")
    s.load_reference("counterparty", [Record.from_dict(r) for r in COUNTERPARTIES], "tester")
    s.load_reference("unit", [Record.from_dict(r) for r in UNITS], "tester")
    return s


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient
    from refmatch.api import create_app
    app = create_app(str(tmp_path / "t.db"))
    c = TestClient(app)
    c.headers.update({"X-User": quote("Айгерим")})
    for et, rows in (("nomenclature", NOMENCLATURE), ("counterparty", COUNTERPARTIES), ("unit", UNITS)):
        r = c.post(f"/api/v1/reference/{et}", json={"records": rows})
        assert r.status_code == 200, r.text
    return c
