"""Regressions for findings of the independent audit: chemistry near misses, unit factor, review queue,
column detection, BIN rule, conflicting decisions, export and header handling."""
import io

from openpyxl import load_workbook

from refmatch.matcher import Record
from tests.test_api_acceptance import upload, xlsx


def one(svc, et, **kw):
    kw.setdefault("id", "x")
    return svc.match_records(et, [Record.from_dict(kw)])[0]


def _chem(svc):
    refs = [{"id": "S1", "name": "Аммоний сернокислый технический марки Б, ГОСТ 9097-82, мешок 50 кг", "unit": "кг"},
            {"id": "S2", "name": "Калий азотнокислый чда, ГОСТ 4217-77, банка 1 кг", "unit": "кг"},
            {"id": "S3", "name": "Катализатор риформинга Pt-Re/Al2O3 0,3% Pt, бочка 200 кг", "unit": "кг"}]
    svc.load_reference("nomenclature", [Record.from_dict(r) for r in refs], "t")


def test_sulfite_is_not_sulfate_and_nitrite_is_not_nitrate(svc):
    _chem(svc)
    for name, wrong in (("Аммоний сернистокислый технический марки Б, ГОСТ 9097-82, мешок 50 кг", "S1"),
                        ("Калий азотистокислый чда, ГОСТ 4217-77, банка 1 кг", "S2")):
        r = one(svc, "nomenclature", name=name, unit="кг")
        assert r["status"] != "match", name
    # a synonym of the same anion still matches
    r = one(svc, "nomenclature", name="Аммоний сульфат техн. марки Б ГОСТ 9097-82 меш. 50 кг", unit="кг")
    assert r["status"] == "match" and r["target_id"] == "S1"


def test_low_concentrations_are_compared_exactly(svc):
    _chem(svc)
    r = one(svc, "nomenclature", name="Катализатор риформинга Pt-Re/Al2O3 0,35% Pt, бочка 200 кг", unit="кг")
    assert r["status"] != "match"
    r = one(svc, "nomenclature", name="Катализатор риформинга Pt-Re/Al2O3 0.30% Pt, бочка 200 кг", unit="кг")
    assert r["status"] == "match"


def test_bin_with_different_name_goes_to_review_not_match(svc):
    r = one(svc, "counterparty", name="ТОО «Совсем Другое Название»", bin="050340004567")
    assert r["status"] == "review"
    assert r["candidates"][0]["id"] == "C4"
    assert any("переименование" in x for x in r["reasons"])


def test_empty_name_is_review_not_new(svc):
    r = one(svc, "nomenclature", name="", code="00-0006", unit="кг")
    assert r["status"] == "review"


def test_confirm_incompatible_units_requires_factor(client):
    csv = "Ссылка;Наименование;Ед. изм.\nq1;Кислота серная техническая 93%;л\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "l.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert row["status"] == "review"
    body = {"import_id": imp["import_id"], "row_no": row["row_no"], "action": "choose", "target_id": "N1"}
    r = client.post("/api/v1/decisions", json=body)
    assert r.status_code == 422 and "unit_factor" in r.json()["error"]
    body["unit_factor"] = 1.83
    r = client.post("/api/v1/decisions", json=body)
    assert r.status_code == 200 and r.json()["result"]["unit_factor"] == 1.83


def test_review_queue_keeps_items_of_earlier_files(client):
    a = "Ссылка;Наименование;Ед. изм.\nr1;Кислота серная техническая;кг\n".encode("utf-8")
    b = "Ссылка;Наименование;Ед. изм.\nr9;Перчатки нитриловые;шт\n".encode("utf-8")
    imp_a = upload(client, "nomenclature", a, "a.csv")
    upload(client, "nomenclature", b, "b.csv")
    q = client.get("/api/v1/reviews").json()
    assert any(r["import_id"] == imp_a["import_id"] for r in q)


def test_new_decision_supersedes_previous_one(client):
    csv = "Ссылка;Наименование;Ед. изм.\nk1;Кислота серная техническая;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "k.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    base = {"import_id": imp["import_id"], "row_no": row["row_no"], "action": "choose"}
    d1 = client.post("/api/v1/decisions", json={**base, "target_id": "N1"}).json()["decision"]
    d2 = client.post("/api/v1/decisions", json={**base, "target_id": "N2"}).json()["decision"]
    active = [d for d in client.get("/api/v1/decisions?active=true").json() if d["incoming"]["id"] == "k1"]
    assert [d["id"] for d in active] == [d2["id"]]
    old = client.get(f"/api/v1/decisions/{d1['id']}").json()
    assert not old["active"] and str(d2["id"]) in old["revoke_comment"]


def test_dotted_1c_headers_and_iin_bin_and_title_rows(client):
    data = xlsx([["Отчёт: выгрузка контрагентов"], [],
                 ["Контрагент.Код", "Контрагент", "ИИН/БИН"],
                 ["k-01", "ТОО «Химснаб Астана»", "050340004567"]])
    imp = upload(client, "counterparty", data, "cp.xlsx")
    assert set(imp["columns"].values()) >= {"code", "name", "bin"}
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert row["incoming"]["bin"] == "050340004567" and row["status"] == "match"


def test_file_without_name_column_is_rejected(client):
    r = client.post("/api/v1/imports/nomenclature/file", files={"file": ("x.csv", "Цена;Остаток\n1;2\n".encode())},
                    data={"source": "1C"})
    assert r.status_code == 422 and "наименован" in r.json()["error"]


def test_utf16_excel_unicode_text(client):
    data = "Ссылка\tНаименование\tЕд. изм.\nu1\tМетанол технический\tкг\n".encode("utf-16")
    imp = upload(client, "nomenclature", data, "u.txt")
    assert imp["stats"]["match"] == 1


def test_xlsx_export_does_not_write_formulas(client):
    csv = "Ссылка;Наименование;Ед. изм.\nf1;=HYPERLINK(\"http://x\";\"y\");кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "f.csv")
    r = client.get(f"/api/v1/imports/{imp['import_id']}/results?format=xlsx")
    ws = load_workbook(io.BytesIO(r.content)).active
    cells = [c for row in ws.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("=HYPERLINK")]
    assert cells and all(c.data_type == "s" for c in cells)


def test_raw_utf8_user_header_is_not_mojibake(client):
    client.put("/api/v1/settings/thresholds", json={"upper": 0.8, "lower": 0.3},
                headers={"X-User": "Иванов".encode("utf-8")})
    assert client.get("/api/v1/audit").json()[0]["user"] == "Иванов"


def test_swagger_ui_is_served_locally(client):
    html = client.get("/docs").text
    assert "/static/swagger/swagger-ui-bundle.js" in html and "cdn" not in html


def test_decision_extra_fields_are_not_nested(svc):
    rec = Record.from_dict({"id": "e", "name": "x", "extra": {"extra_Цена": "5"}, "extra_Склад": "1"})
    assert rec.extra == {"extra_Цена": "5", "extra_Склад": "1"}


# ---------------------------------------------------------------- audit round 2
import pytest  # noqa: E402

NEAR_MISS = [("Этанол технический", "Метанол технический"), ("Спирт этиловый", "Спирт метиловый"),
             ("Кислота сернистая", "Кислота серная"), ("Натрия хлорид", "Натрия хлорит"),
             ("Натрий сернокислый", "Натрий сернистый"), ("Натрий углекислый кислый", "Натрий углекислый"),
             ("Калия дихромат", "Калия хромат"), ("Медь сернокислая безводная", "Медь сернокислая 5-водная"),
             ("Натрий фосфорнокислый 2-замещенный 12-водный", "Натрий фосфорнокислый 1-замещенный 2-водный"),
             ("Железо (III) сернокислое", "Железо (II) сернокислое 7-водное"),
             ("Железо сернокислое окисное", "Железо сернокислое закисное"), ("Циклогексанол", "Циклогексанон"),
             ("Аммиак безводный", "Аммиак водный"), ("Анилин солянокислый", "Анилин"),
             ("Уголь активированный БАУ-МФ", "Уголь активированный БАУ-А"),
             ("Переход эксцентрический 57х4-45х3", "Переход концентрический 57х4-45х3"),
             ("Автомат ВА47-29 3P 16А", "Автомат ВА47-29 3P 25А"), ("Кислота соляная", "Кислота соляная ингибированная"),
             ("о-Ксилол", "п-Ксилол"), ("Мастербатч белый для ПП", "Мастербатч белый для ПЭ"),
             ("Колба коническая Кн-2-500-34 ТХС", "Колба коническая Кн-2-250-34 ТХС"),
             ("Стакан химический В-1-1000 ТС", "Стакан химический В-1-100 ТС")]
SAME = [("Натрия хлорид", "Натрий хлористый"), ("Сульфат натрия безводный", "Натрий сернокислый безводный"),
        ("Натрий двууглекислый", "Натрия гидрокарбонат"), ("Калий двухромовокислый", "Калия дихромат"),
        ("Отвод 90 ГОСТ 17375-2001", "Отвод 90 ГОСТ 17375-83"),
        ("Смазка ЛЗ-ЦHИИ", "Смазка ЛЗ-ЦНИИ")]


def _pair(svc, inc, ex):
    svc.load_reference("nomenclature", [Record.from_dict({"id": "E", "name": ex, "unit": "кг"}),
                                        Record.from_dict({"id": "Z", "name": "Перчатки нитриловые", "unit": "кг"})], "t")
    return one(svc, "nomenclature", name=inc, unit="кг")


@pytest.mark.parametrize("inc,ex", NEAR_MISS + [(b, a) for a, b in NEAR_MISS])
def test_different_substances_are_never_merged(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] != "match"


@pytest.mark.parametrize("inc,ex", SAME)
def test_synonyms_of_the_same_substance_still_match(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] == "match"


def test_learned_alias_does_not_make_generic_name_match(client):
    csv = "Ссылка;Наименование;Ед. изм.\nl1;Кислота серная 93 кан.;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "l.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    client.post("/api/v1/decisions", json={"import_id": imp["import_id"], "row_no": row["row_no"], "action": "choose",
                                           "target_id": "N1"})
    r = client.post("/api/v1/match/nomenclature", json={"records": [{"id": "g", "name": "Кислота серная", "unit": "кг"}]}).json()[0]
    assert r["status"] != "match"
    r = client.post("/api/v1/match/nomenclature", json={"records": [{"id": "g", "name": "Кислота серная 93 кан.", "unit": "кг"}]}).json()[0]
    assert r["status"] == "match" and r["target_id"] == "N1"


def test_row_numbers_of_different_excel_files_do_not_collide(client):
    a = xlsx([["№", "Наименование", "Ед. изм."], [1, "Кислота серная техническая 93%", "кг"]])
    b = xlsx([["№", "Наименование", "Ед. изм."], [1, "Перчатки нитриловые", "шт"]])
    ia = upload(client, "nomenclature", a, "a.xlsx")
    ra = client.get(f"/api/v1/imports/{ia['import_id']}/results").json()[0]
    d = client.post("/api/v1/decisions", json={"import_id": ia["import_id"], "row_no": ra["row_no"], "action": "choose",
                                               "target_id": "N1"}).json()["decision"]
    ib = upload(client, "nomenclature", b, "b.xlsx")
    rb = client.get(f"/api/v1/imports/{ib['import_id']}/results").json()[0]
    assert rb["origin"] == "auto"                      # not «changed after decision …»
    client.post("/api/v1/decisions", json={"import_id": ib["import_id"], "row_no": rb["row_no"], "action": "reject"})
    assert client.get(f"/api/v1/decisions/{d['id']}").json()["active"]
    ra2 = client.get(f"/api/v1/imports/{upload(client, 'nomenclature', a, 'a.xlsx')['import_id']}/results").json()[0]
    assert ra2["status"] == "match" and ra2["origin"] == "decision"


def test_tab_delimited_utf16_with_commas_in_names(client):
    data = "Наименование\tКод\tЕд.\nКислота серная, техническая 93%\t001\tкг\n".encode("utf-16")
    imp = upload(client, "nomenclature", data, "t.txt")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert row["incoming"]["name"] == "Кислота серная, техническая 93%" and row["incoming"]["unit"] == "кг"


def test_comma_csv_with_semicolons_inside_quotes(client):
    data = 'Наименование,Код,Ед\n"Кислота; серная техническая 93%",001,кг\n'.encode("utf-8")
    imp = upload(client, "nomenclature", data, "c.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert row["incoming"]["code"] == "001"


def test_csv_export_neutralises_formulas(client):
    csv = "Ссылка;Наименование;Ед. изм.\nf1;=1+1;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "f.csv")
    text = client.get(f"/api/v1/imports/{imp['import_id']}/results?format=csv").text
    assert ";'=1+1;" in text


def test_counterparty_column_is_not_a_product_name(client):
    data = "Контрагент;Номенклатура;Ед. изм.\nТОО Рога;Метанол технический;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", data, "n.csv")
    assert imp["columns"].get("Номенклатура") == "name"


def test_unit_factor_bounds_and_entity(client):
    csv = "Ссылка;Наименование;Ед. изм.\nq1;Кислота серная техническая 93%;л\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "l.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    body = {"import_id": imp["import_id"], "row_no": row["row_no"], "action": "choose", "target_id": "N1", "unit_factor": 1e308}
    assert client.post("/api/v1/decisions", json=body).status_code == 422


def test_expected_decision_id_detects_concurrent_change(client):
    csv = "Ссылка;Наименование;Ед. изм.\nk1;Кислота серная техническая;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "k.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    base = {"import_id": imp["import_id"], "row_no": row["row_no"], "action": "choose", "target_id": "N1",
            "expected_decision_id": 0}
    assert client.post("/api/v1/decisions", json=base).status_code == 200
    assert client.post("/api/v1/decisions", json={**base, "target_id": "N2"}).status_code == 409


def test_cp1251_user_header(client):
    client.put("/api/v1/settings/thresholds", json={"upper": 0.8, "lower": 0.3},
               headers={"X-User": "Айгерим".encode("cp1251")})
    assert client.get("/api/v1/audit").json()[0]["user"] == "Айгерим"


def test_bin_cleaning_edge_cases():
    from refmatch.bin_kz import clean_bin
    assert clean_bin("1.80140001234E+11") == "180140001234"
    assert clean_bin("14084797543x") != "014084797543"


def test_legal_form_change_with_same_bin_goes_to_review(svc):
    r = one(svc, "counterparty", name="АО «Химснаб Астана»", bin="050340004567")
    assert r["status"] == "review"


def test_new_units_convert(svc):
    c = svc.ctx.units.convert("баррель", "л")
    assert c.status == "convert" and abs(c.factor - 158.987294928) < 1e-6
    assert svc.ctx.units.convert("фунт", "кг").status == "convert"
    assert svc.ctx.units.resolve("bbl").key == "bbl"


# ---------------------------------------------------------------- audit round 3
NEAR_MISS_3 = [("Метанол технический", "Метан технический"), ("Этаноламин", "Этанол"), ("Ацетонитрил", "Ацетон"),
               ("Acetonitril", "Aceton"), ("Фенолфталеин", "Фенол"), ("Бутаналь", "Бутанол"),
               ("Метилизобутилкетон", "Метилэтилкетон"), ("Кабель ВВГнг-LS 3х2,5", "Кабель ВВГнг 3х2,5"),
               ("Кабель КВВГЭ 4х1,5", "Кабель КВВГ 4х1,5"), ("Кабель ВВГнг(А)-FRLS 3х2,5", "Кабель ВВГнг(А)-LS 3х2,5"),
               ("Мановакуумметр МВП-100 0,6 МПа", "Манометр МП-100 0,6 МПа"),
               ("Кран шаровой Ду50 Ру16 с электроприводом", "Кран шаровой Ду50 Ру16"),
               ("Лист оцинкованный 4х1500х6000", "Лист 4х1500х6000"),
               ("Автомат ВА47-29 3Р 16А характеристика D", "Автомат ВА47-29 3Р 16А характеристика C"),
               ("Ботинки кожаные утепленные р.43", "Ботинки кожаные р.43"), ("Азотты қышқыл", "Кислота азотная"),
               ("Термосопротивление Pt1000 М20х1,5", "Термосопротивление Pt1000 G1/2")]
SAME_3 = [("Бензин АИ 92 К5", "Бензин АИ-92-К5"), ("Двутавр 20 Б1", "Двутавр 20Б1"), ("Шина 12,00 R20", "Шина 12.00R20"),
          ("Электроды УОНИ 13/55 3мм", "Электроды УОНИ-13/55 3 мм"), ("Уголь активный БАУ-А", "Уголь активированный БАУ-А"),
          ("Натр едкий технический", "Натрия гидроксид технический"), ("Аммиачная вода 25%", "Аммиак водный 25%"),
          ("Спирт этиловый ректификованный", "Этанол ректификованный"), ("Медь сернокислая 5-водная", "Медь сернокислая пятиводная"),
          ("Азот газообразный", "Азот газообразный"), ("Песок кварц. фракция 0,5-1,0 мм", "Песок кварцевый фракция 0,5-1,0 мм")]
VISIBLE_3 = [("Задвижка Ду100 Ру 1,6 МПа", "Задвижка Ду100 Ру16"), ("Бензин Аи-92", "Бензин АИ-92-К5")]


@pytest.mark.parametrize("inc,ex", NEAR_MISS_3 + [(b, a) for a, b in NEAR_MISS_3])
def test_round3_different_products_never_auto_merge(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] != "match"


@pytest.mark.parametrize("inc,ex", SAME_3)
def test_round3_spelling_variants_match(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] == "match"


@pytest.mark.parametrize("inc,ex", VISIBLE_3)
def test_round3_less_specific_names_reach_the_reviewer(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] in ("match", "review")


def test_counterparty_name_with_another_number_is_reviewed(svc):
    svc.load_reference("counterparty", [Record.from_dict({"id": "A", "name": "ТОО «Атырау Мунай Сервис»"})], "t")
    assert one(svc, "counterparty", name="ТОО «Атырау Мунай Сервис 2»")["status"] != "match"


def test_kazakh_ak_legal_form_is_not_white(svc):
    svc.load_reference("counterparty", [Record.from_dict({"id": "K", "name": "АО «Казахтелеком»"})], "t")
    r = one(svc, "counterparty", name="АҚ «Қазақтелеком»")
    assert r["candidates"][0]["id"] == "K" and r["status"] in ("match", "review")
    assert "белый" not in " ".join(r["candidates"][0]["explanation"])


def test_dictionary_edit_does_not_orphan_decisions(client):
    csv = "Наименование;Ед. изм.\nКислота лимонная безводная техническая;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "e.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    client.post("/api/v1/decisions", json={"import_id": imp["import_id"], "row_no": row["row_no"], "action": "reject"})
    client.post("/api/v1/dictionaries/abbreviation", json={"entries": {"техническая": "технический"}})
    again = client.get(f"/api/v1/imports/{upload(client, 'nomenclature', csv, 'e.csv')['import_id']}/results").json()[0]
    assert again["status"] == "new" and again["origin"] == "decision"


def test_fuzzy_unit_resolution_never_changes_the_prefix(svc):
    u = svc.ctx.units
    assert u.resolve("тыс.нм3").key == "knm3"
    assert u.convert("тыс.нм3", "м3").status != "convert"
    assert u.resolve("тыс.дм3") is None or u.resolve("тыс.дм3").key != "km3"
    assert u.resolve("килогрмм").key == "kg"           # an ordinary typo is still forgiven


def test_units_outside_the_catalogue_match_by_name(svc):
    svc.load_reference("unit", [Record.from_dict({"id": "T", "name": "тюбик", "short": "тюб"})], "t")
    assert one(svc, "unit", name="тюбик")["status"] == "match"


def test_staff_can_add_a_unit_with_factor(client):
    r = client.post("/api/v1/dictionaries/unit", json={"entries": {"мвт-час": "energy:1000"}})
    assert r.status_code == 200
    c = client.get("/api/v1/units/convert?from=мвт-час&to=квт·ч").json()
    assert c["status"] == "convert" and c["factor"] == 1000
    assert client.post("/api/v1/dictionaries/unit", json={"entries": {"x": "nonsense:1"}}).status_code == 422


def test_csv_export_escapes_leading_minus_formula(client):
    csv = "Ссылка;Наименование;Ед. изм.\nf1;-2+3+cmd|' /C calc'!A0;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "f.csv")
    text = client.get(f"/api/v1/imports/{imp['import_id']}/results?format=csv").text
    assert ";'-2+3+cmd" in text


def test_whole_words_are_not_expanded_as_abbreviations(svc):
    n = svc.normalize_preview("Азот газообразный, фильтр масляный")["normalized"]
    assert "азотная" not in n and "фильтровальная" not in n


def test_very_long_name_is_cut(svc):
    assert len(Record.from_dict({"id": "x", "name": "а" * 40000}).name) <= 1000


def test_control_characters_in_user_header(client):
    client.put("/api/v1/settings/thresholds", json={"upper": 0.8, "lower": 0.3}, headers={"X-User": "Ivan%0d%0aX: y"})
    assert "\r" not in client.get("/api/v1/audit").json()[0]["user"]


def test_csv_with_old_mac_line_endings(client):
    data = "Наименование;Ед. изм.\rМетанол технический;кг\r".encode("utf-8")
    assert upload(client, "nomenclature", data, "mac.csv")["stats"]["match"] == 1


# ---------------------------------------------------------------- audit round 4
NEAR_MISS_4 = [("Метилхлорид технический", "Метиленхлорид технический"), ("Перхлорэтилен", "Трихлорэтилен"),
               ("Дихлорэтан", "Трихлорэтан"), ("Смазка Солидол С", "Смазка Солидол Ж"),
               ("Антифриз G12+ красный", "Антифриз G12 красный"), ("Смазка Литол-24", "Смазка Литол-25")]
SAME_4 = [("Перчатки латексные р-р 9", "Перчатки латексные размер 9"), ("Смазка Литол 24", "Смазка Литол-24"),
          ("Хлористый метилен", "Метиленхлорид"), ("Дихлорметан", "Метиленхлорид"), ("Перхлорэтилен", "Тетрахлорэтилен"),
          ("МТБЭ", "Метил-трет-бутиловый эфир"), ("МЭК", "Метилэтилкетон"),
          ("Сірке қышқылы мұзды", "Кислота уксусная ледяная"), ("Натрия бикарбонат", "Натрий двууглекислый"),
          ("Антифриз G12+ красный", "Антифриз G12+ красный"), ("Смазка Солидол Ж", "Смазка Солидол Ж")]


@pytest.mark.parametrize("inc,ex", NEAR_MISS_4 + [(b, a) for a, b in NEAR_MISS_4])
def test_round4_different_products_never_auto_merge(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] != "match"


@pytest.mark.parametrize("inc,ex", SAME_4)
def test_round4_spelling_variants_match(svc, inc, ex):
    r = _pair(svc, inc, ex)
    assert r["status"] == "match" and r["target_id"] == "E"


def test_solution_abbreviation_still_expands(svc):
    norm = svc.ctx.normalizer
    assert norm.normalize("Р-р аммиака 25%").text.startswith("раствор")
    assert norm.normalize("р-р 0,1 н").text.startswith("раствор")
    assert norm.normalize("Костюм р-р 52-54").text == "костюм размер 52-54"


def test_counterparty_named_plant_abbreviation(svc):
    svc.load_reference("counterparty", [Record.from_dict({"id": "P", "name": "ТОО «Павлодарский нефтехимический завод»"}),
                                        Record.from_dict({"id": "Z", "name": "ТОО «Ромашка»"})], "t")
    r = one(svc, "counterparty", name="ТОО «Павлодарский НХЗ»")
    assert r["status"] == "match" and r["target_id"] == "P"


def test_confirm_without_proposed_candidate_is_rejected(client):
    csv = "Ссылка;Наименование;Ед. изм.\nz1;Шпатлёвка фасадная белая;кг\n".encode("utf-8")
    imp = upload(client, "nomenclature", csv, "z.csv")
    row = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert row["status"] == "new" and row["best_id"] is None
    body = {"import_id": imp["import_id"], "row_no": row["row_no"], "action": "confirm"}
    assert client.post("/api/v1/decisions", json=body).status_code == 422


# ---------------------------------------------------------------- audit round 5
NEAR_MISS_5 = [("Смазка Солидол С, банка 10 кг", "Смазка Солидол Ж, банка 10 кг"),
               ("Солидол С (банка 10 кг)", "Солидол Ж (банка 10 кг)"),
               ("Смазка Солидол С", "Смазка Солидол Ж, банка 10 кг"),
               ("Антифриз G12 plus красный", "Антифриз G12 красный"),
               ("Кислота соляная р-р 1:1", "Кислота соляная р-р 1:10")]
SAME_5 = [("Кислота соляная р-р 1:1", "Кислота соляная раствор 1:1"), ("Йод р-р 5 мл", "Йод раствор 5 мл"),
          ("Перчатки латексные р-р 7,5", "Перчатки латексные размер 7,5"),
          ("Набор болт М10 + гайка М10", "Набор болт М10, гайка М10"),
          ("Аккумулятор 12В 60Ач + клеммы", "Аккумулятор 12В 60Ач, клеммы"), ("Антифриз G12 +", "Антифриз G12+"),
          ("Моноэтиленгликоль", "Этиленгликоль"), ("Перекись водорода 37%", "Пероксид водорода 37%"),
          ("Двуокись углерода", "Диоксид углерода"), ("Сода пищевая", "Натрия гидрокарбонат")]


@pytest.mark.parametrize("inc,ex", NEAR_MISS_5 + [(b, a) for a, b in NEAR_MISS_5])
def test_round5_different_products_never_auto_merge(svc, inc, ex):
    assert _pair(svc, inc, ex)["status"] != "match"


@pytest.mark.parametrize("inc,ex", SAME_5)
def test_round5_variants_match(svc, inc, ex):
    r = _pair(svc, inc, ex)
    assert r["status"] == "match" and r["target_id"] == "E"


@pytest.mark.parametrize("bin_", ["0", "123", "БИН отсутствует"])
def test_placeholder_bin_does_not_block_exact_name(svc, bin_):
    r = one(svc, "counterparty", name="ТОО «Химснаб Астана»", bin=bin_)
    assert r["status"] == "match" and r["target_id"] == "C4"
