"""Matching outcomes: statuses, scores, explanations, unit conversion, near misses, counterparties."""
from refmatch.matcher import Record


def one(svc, et, **kw):
    kw.setdefault("id", "x")
    return svc.match_records(et, [Record.from_dict(kw)])[0]


def test_every_result_has_status_score_and_explanation(svc):
    r = one(svc, "nomenclature", name="Серная к-та техн. 93 %", unit="кг")
    assert r["status"] in ("match", "review", "new")
    assert 0 <= r["score"] <= 1
    c = r["candidates"][0]
    assert c["explanation"] and isinstance(c["matched_features"], list) and len(r["candidates"]) <= 5


def test_abbreviation_and_ton_to_kg_conversion(svc):
    r = one(svc, "nomenclature", name="Серная к-та техн. 93 %", unit="т")
    assert r["status"] == "match" and r["target_id"] == "N1" and r["unit_factor"] == 1000
    assert {"name", "unit"} <= set(r["candidates"][0]["matched_features"])


def test_kazakh_name_matches_russian(svc):
    r = one(svc, "nomenclature", name="Күкірт қышқылы техникалық 98%", unit="кг")
    assert r["status"] == "match" and r["target_id"] == "N2"


def test_concentration_near_miss_is_not_matched(svc):
    r = one(svc, "nomenclature", name="Кислота серная техническая 96%", unit="кг")
    assert r["target_id"] is None
    assert any("концентрация различается" in e for e in r["candidates"][0]["explanation"])


def test_grade_near_miss_is_new(svc):
    r = one(svc, "nomenclature", name="Полипропилен PP H031 GP", unit="т")
    assert r["status"] == "new"


def test_dn_near_miss_picks_right_size(svc):
    r = one(svc, "nomenclature", name="Отвод 90 DN80 ГОСТ 17375-2001 стальной", unit="шт")
    assert r["candidates"][0]["id"] == "N8"
    assert r["status"] != "match" or r["target_id"] == "N8"


def test_pack_of_pieces(svc):
    r = one(svc, "nomenclature", name="Перчатки нитрил. (уп. 100 шт)", unit="упак")
    assert r["target_id"] == "N4" and r["unit_factor"] == 100


def test_incompatible_units_go_to_review(svc):
    r = one(svc, "nomenclature", name="Метанол технический", unit="л")
    assert r["status"] == "review" and r["best_id"] == "N6"
    assert any("несопоставимы" in x for x in r["reasons"])


def test_unrelated_item_is_new(svc):
    r = one(svc, "nomenclature", name="Толуол нефтяной", unit="кг")
    assert r["status"] == "new" and r["target_id"] is None


def test_counterparty_by_bin_and_transliteration(svc):
    r = one(svc, "counterparty", name="Kazkhimprom LLP", bin="180140001234")
    assert r["status"] == "match" and r["target_id"] in ("C1", "C2")
    assert "bin" in r["candidates"][0]["matched_features"]
    assert r["candidates"][0]["same_entity_ids"]          # the other card of the same company


def test_counterparty_kazakh_legal_form_without_bin(svc):
    r = one(svc, "counterparty", name='ЖШС "Қазхимпром"')
    assert r["target_id"] in ("C1", "C2")


def test_counterparty_same_name_different_bin_is_not_auto_matched(svc):
    r = one(svc, "counterparty", name="ТОО «Химснаб Астана»", bin="990840007773")
    assert r["status"] != "match"
    assert any("БИН различается" in e for e in r["candidates"][0]["explanation"])


def test_invalid_bin_is_ignored_and_explained(svc):
    r = one(svc, "counterparty", name="ТОО Химснаб Астана", bin="050340004568")
    assert any("контрольной суммы" in e for e in r["candidates"][0]["explanation"])
    assert r["target_id"] == "C4"     # one mistyped digit of C4's own BIN is a typo


def test_invalid_bin_unlike_the_candidates_bin_goes_to_review(svc):
    r = one(svc, "counterparty", name="ТОО Химснаб Астана", bin="123456789012")
    assert r["status"] == "review" and r["best_id"] == "C4"
    assert any("некорректен" in x for x in r["reasons"])


def test_units_reference(svc):
    assert one(svc, "unit", name="дана")["target_id"] == "U3"
    assert one(svc, "unit", name="тн")["target_id"] == "U2"
    assert one(svc, "unit", name="Kilogram")["target_id"] == "U1"


def test_thresholds_change_status(svc):
    r = one(svc, "nomenclature", name="Сода каустич. гранул.", unit="кг")
    s = r["score"]
    svc.set_thresholds(min(1.0, s + 0.01), 0.1, "tester")
    assert one(svc, "nomenclature", name="Сода каустич. гранул.", unit="кг")["status"] == "review"
    svc.set_thresholds(max(0.0, s - 0.02), 0.0, "tester")
    assert one(svc, "nomenclature", name="Сода каустич. гранул.", unit="кг")["status"] == "match"


def test_latin_transliteration_and_latin_legal_form(svc):
    r = one(svc, "counterparty", name="TOO Kazkhimprom")
    assert r["target_id"] in ("C1", "C2")


def test_full_legal_form_with_stopword_is_stripped(svc):
    r = one(svc, "counterparty", name="Товарищество с ограниченной ответственностью «Химснаб Астана»")
    assert r["target_id"] == "C4"


def test_latin_pack_unit_converts(svc):
    r = one(svc, "nomenclature", name="Метанол технический 20 KG", unit="кан")
    assert r["candidates"][0]["id"] == "N6"
