"""Normalisation, Kazakh handling, homoglyphs, attributes, units, BIN."""
import pytest

from refmatch.bin_kz import is_valid_bin
from refmatch.textnorm import code_key, extract_attrs, fix_homoglyphs


def test_homoglyph_latin_inside_cyrillic(svc):
    # Latin C and O inside a Cyrillic word
    assert fix_homoglyphs("Cода") == "Сода"
    assert svc.normalize_preview("CОДА кальцинированная")["normalized"] == svc.normalize_preview("Сода кальцинированная")["normalized"]


def test_grade_token_with_cyrillic_lookalike_matches_latin(svc):
    a = svc.normalize_preview("PP Н030 GP")["attributes"]["grade"]     # Cyrillic Н
    b = svc.normalize_preview("PP H030 GP")["attributes"]["grade"]     # Latin H
    assert a == b


@pytest.mark.parametrize("raw", ["Күкірт қышқылы техникалық 93%", "Кукирт кышкылы техникалык 93%"])
def test_kazakh_with_and_without_kazakh_letters(svc, raw):
    n = svc.normalize_preview(raw)["normalized"]
    assert "серная" in n and "кислота" in n


def test_abbreviation_expansion(svc):
    n = svc.normalize_preview("Серная к-та техн. р-р")["normalized"]
    assert "кислота" in n and "раствор" in n


def test_user_abbreviation_is_applied(svc):
    assert "сода кальцинированная" not in svc.normalize_preview("сод.кальцин. техн")["normalized"]
    svc.add_dictionary_entries("abbreviation", {"сод.кальцин.": "сода кальцинированная"}, "tester")
    assert "сода кальцинированная" in svc.normalize_preview("сод.кальцин. техн")["normalized"]
    log = svc.audit_log()
    assert log[0]["action"] == "dictionary.add" and log[0]["user"] == "tester"


def test_attributes_extracted():
    a = extract_attrs("отвод 90 dn50 pn16 гост 17375-2001 кислота 93,5% мешок 25 кг 57x3,5")
    assert a.dn == {50} and a.pn == {16.0} and 93.5 in a.percent
    assert ("гост17375" in a.standard) and (25.0, "кг") in a.pack and (57.0, 3.5) in a.dims


def test_code_key_ignores_zeros_and_separators():
    assert code_key("00-000123") == code_key("000123") == code_key("123")
    assert code_key("НФ-0042") != code_key("42")


@pytest.mark.parametrize("a,b,factor", [("т", "кг", 1000), ("тн", "кг", 1000), ("кг", "т", 0.001), ("г", "кг", 0.001),
                                        ("л", "м3", 0.001), ("м³", "л", 1000), ("кг.", "КГ", 1)])
def test_unit_conversion_table(svc, a, b, factor):
    c = svc.ctx.units.convert(a, b)
    assert c.status in ("same", "convert") and c.factor == pytest.approx(factor)


def test_pack_conversion_from_name(svc):
    c = svc.ctx.units.convert("упак", "шт", inc_pack=(100.0, "шт"))
    assert c.status == "convert" and c.factor == 100
    c = svc.ctx.units.convert("шт", "упак", ref_pack=(100.0, "шт"))
    assert c.factor == pytest.approx(0.01)
    c = svc.ctx.units.convert("мешок", "кг", inc_pack=(25.0, "кг"))
    assert c.factor == 25


def test_incompatible_units(svc):
    assert svc.ctx.units.convert("л", "кг").status == "incompatible"
    assert svc.ctx.units.convert("упак", "шт").status == "incompatible"   # pack size unknown


def test_kazakh_unit_aliases(svc):
    assert svc.ctx.units.resolve("дана").key == svc.ctx.units.resolve("шт").key
    assert svc.ctx.units.resolve("текше метр").key == svc.ctx.units.resolve("м3").key
    assert svc.ctx.units.resolve("796").key == svc.ctx.units.resolve("шт").key


def test_bin_checksum():
    assert is_valid_bin("180140001234")
    assert is_valid_bin("1801 4000 1234")
    assert not is_valid_bin("180140001235")
    assert not is_valid_bin("12345")


def test_latin_pack_units_and_cross_script_grade():
    assert extract_attrs("масло 20 kg").pack == {(20.0, "кг")}
    assert extract_attrs("смазка 120 l").pack == {(120.0, "л")}
    assert extract_attrs("клей фф-12").grade_tr == extract_attrs("клей ff-12").grade_tr


def test_kazakh_compound_word(svc):
    assert "снабжение" in svc.normalize_preview("Химжабдықтау")["normalized"]
