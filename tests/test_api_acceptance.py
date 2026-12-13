"""HTTP API and the acceptance criteria A2–A4: results for every record, decisions re-applied, revocation."""
import io
import json

from openpyxl import Workbook

CSV_1C = (
    "﻿Ссылка;Код;Наименование;Ед. изм.;Группа\n"
    "a1;00-0001;Серная к-та техн. 93 %;т;Кислоты\n"
    "a2;;Метанол технический;л;Растворители\n"
    "a3;;Сода каустич. гранул.;кг;Щёлочи\n"
    "a4;;Толуол нефтяной;кг;Растворители\n"
    "a5;;Кислота серная техническая 96%;кг;Кислоты\n"
).encode("utf-8")


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def upload(client, et, data, name, source="1C"):
    r = client.post(f"/api/v1/imports/{et}/file", files={"file": (name, data)}, data={"source": source})
    assert r.status_code == 200, r.text
    return r.json()


def test_health_and_openapi(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["reference_counts"]["nomenclature"] == 9 and h["external_services"] == "none"
    spec = client.get("/openapi.json").json()
    assert "/api/v1/decisions/{decision_id}/revoke" in spec["paths"]


def test_csv_import_every_record_gets_result(client):
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    assert imp["n_records"] == 5 and imp["columns"]["Наименование"] == "name" and imp["columns"]["Ед. изм."] == "unit"
    rows = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()
    assert len(rows) == 5
    for r in rows:                                   # A2
        assert r["status"] in ("match", "review", "new") and 0 <= r["score"] <= 1 and r["reasons"]
        if r["candidates"]:
            assert r["candidates"][0]["explanation"]
    by = {r["incoming"]["id"]: r for r in rows}
    assert by["a1"]["status"] == "match" and by["a1"]["unit_factor"] == 1000
    assert by["a2"]["status"] == "review"
    assert by["a4"]["status"] == "new"


def test_xlsx_counterparty_import_with_numeric_bin(client):
    data = xlsx([["№", "Контрагент", "БИН/ИИН"], [1, "Kazkhimprom LLP", 180140001234], [2, "ЖШС Химснаб Астана", None]])
    imp = upload(client, "counterparty", data, "cp.xlsx", "Excel")
    rows = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()
    assert rows[0]["target_id"] in ("C1", "C2") and "bin" in rows[0]["candidates"][0]["matched_features"]


def test_json_import_and_stateless_match(client):
    r = client.post("/api/v1/imports/unit", json={"source": "API", "records": [{"id": "u1", "name": "дана"}]})
    assert r.status_code == 200
    m = client.post("/api/v1/match/unit", json={"records": [{"id": "u1", "name": "тн"}]}).json()
    assert m[0]["target_id"] == "U2"


def test_decisions_reapplied_and_revoke_returns_to_review(client):
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    iid = imp["import_id"]
    rows = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{iid}/results").json()}
    review = [r for r in rows.values() if r["status"] == "review"]
    assert review
    # reviewer resolves every review row: methanol with a density factor, the rest rejected as new
    for r in review:
        if r["incoming"]["id"] == "a2":
            body = {"import_id": iid, "row_no": r["row_no"], "action": "choose", "target_id": "N6", "unit_factor": 0.792}
        else:
            body = {"import_id": iid, "row_no": r["row_no"], "action": "reject"}
        d = client.post("/api/v1/decisions", json=body)
        assert d.status_code == 200, d.text
    assert client.get("/api/v1/reviews").json() == []
    # an explicit rejection of a proposal (a5: 96% acid is not the 93% / 98% item)
    rj = client.post("/api/v1/decisions", json={"import_id": iid, "row_no": rows["a5"]["row_no"], "action": "reject"})
    assert rj.status_code == 200 and rj.json()["result"]["status"] == "new"
    # A3: the same file again — no review, decisions applied
    imp2 = upload(client, "nomenclature", CSV_1C, "nom.csv")
    assert imp2["stats"]["review"] == 0
    rows2 = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{imp2['import_id']}/results").json()}
    assert rows2["a2"]["status"] == "match" and rows2["a2"]["origin"] == "decision" and rows2["a2"]["unit_factor"] == 0.792
    # A4: revoke → back to review, in the open import and on the next load
    dec = [d for d in client.get("/api/v1/decisions?active=true").json() if d["incoming"]["id"] == "a2"][0]
    rv = client.post(f"/api/v1/decisions/{dec['id']}/revoke", json={"comment": "ошибся плотностью"})
    assert rv.status_code == 200 and rv.json()["active"] is False
    cur = client.get(f"/api/v1/imports/{imp2['import_id']}/results/{rows2['a2']['row_no']}").json()
    assert cur["status"] == "review" and cur["origin"] == "revoked"
    imp3 = upload(client, "nomenclature", CSV_1C, "nom.csv")
    rows3 = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{imp3['import_id']}/results").json()}
    assert rows3["a2"]["status"] == "review" and any("отменено" in x for x in rows3["a2"]["reasons"])
    assert imp3["stats"]["review"] == 1
    # revoking twice is an error
    assert client.post(f"/api/v1/decisions/{dec['id']}/revoke").status_code == 409
    # audit: who, when, what
    log = client.get("/api/v1/audit").json()
    acts = [x["action"] for x in log]
    assert "decision.revoke" in acts and "decision.choose" in acts and "decision.reject" in acts
    assert all(x["user"] == "Айгерим" and x["ts"] for x in log if x["action"].startswith("decision"))


def test_decision_applies_to_same_record_from_other_source(client):
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    rows = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{imp['import_id']}/results").json()}
    client.post("/api/v1/decisions", json={"import_id": imp["import_id"], "row_no": rows["a4"]["row_no"],
                                           "action": "choose", "target_id": "N6"})
    data = xlsx([["№", "Наименование", "Единица измерения"], [7, "Толуол нефтяной", "кг"]])
    imp2 = upload(client, "nomenclature", data, "x.xlsx", "Excel")
    r = client.get(f"/api/v1/imports/{imp2['import_id']}/results").json()[0]
    assert r["origin"] == "decision" and r["target_id"] == "N6"


def test_changed_record_with_same_id_goes_to_review(client):
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    rows = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{imp['import_id']}/results").json()}
    client.post("/api/v1/decisions", json={"import_id": imp["import_id"], "row_no": rows["a1"]["row_no"], "action": "confirm"})
    changed = CSV_1C.replace("Серная к-та техн. 93 %".encode(), "Серная к-та техн. 98 %".encode())
    imp2 = upload(client, "nomenclature", changed, "nom.csv")
    r = [x for x in client.get(f"/api/v1/imports/{imp2['import_id']}/results").json() if x["incoming"]["id"] == "a1"][0]
    assert r["status"] == "review" and r["origin"] == "changed"


def test_learned_alias_helps_new_variant(client):
    """A confirmed name becomes an alias of the target record."""
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    rows = {r["incoming"]["id"]: r for r in client.get(f"/api/v1/imports/{imp['import_id']}/results").json()}
    client.post("/api/v1/decisions", json={"import_id": imp["import_id"], "row_no": rows["a4"]["row_no"],
                                           "action": "choose", "target_id": "N6"})
    m = client.post("/api/v1/match/nomenclature", json={"records": [{"id": "z", "name": "толуол  нефтяной", "unit": "кг"}]}).json()
    assert m[0]["candidates"][0]["id"] == "N6"


def test_results_export_csv_and_xlsx(client):
    imp = upload(client, "nomenclature", CSV_1C, "nom.csv")
    c = client.get(f"/api/v1/imports/{imp['import_id']}/results?format=csv")
    assert c.status_code == 200 and "incoming_name" in c.text and "Метанол" in c.text
    x = client.get(f"/api/v1/imports/{imp['import_id']}/results?format=xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_thresholds_and_dictionary_via_api(client):
    assert client.put("/api/v1/settings/thresholds", json={"upper": 0.4, "lower": 0.6}).status_code == 422
    assert client.put("/api/v1/settings/thresholds", json={"upper": 0.9, "lower": 0.4}).json() == {"upper": 0.9, "lower": 0.4}
    r = client.post("/api/v1/dictionaries/abbreviation", json={"entries": {"толуол.н.": "толуол нефтяной"}})
    assert r.status_code == 200
    assert client.get("/api/v1/dictionaries/abbreviation").json()["user_entries"]["толуол.н."] == "толуол нефтяной"
    assert client.delete("/api/v1/dictionaries/abbreviation/толуол.н.").status_code == 200
    assert client.post("/api/v1/dictionaries/unit_alias", json={"entries": {"кгр": "nope"}}).status_code == 422


def test_errors_are_localised(client):
    assert client.get("/api/v1/nothing").json()["error"] == "ресурс не найден"
    r = client.post("/api/v1/decisions", json={"import_id": 1})
    assert r.status_code == 422 and r.json()["error"] == "ошибка в запросе"
    assert "не найдена" in client.get("/api/v1/imports/999").json()["error"]
    r = client.post("/api/v1/imports/nomenclature/file", files={"file": ("e.csv", b"")}, data={"source": "1C"})
    assert r.status_code == 422


def test_api_key(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from refmatch.api import create_app
    monkeypatch.setenv("REFMATCH_API_KEY", "secret")
    c = TestClient(create_app(str(tmp_path / "k.db")))
    assert c.get("/api/v1/imports").status_code == 401
    assert c.get("/api/v1/imports", headers={"X-API-Key": "secret"}).status_code == 200
    assert c.get("/health").status_code == 200


def test_ui_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "RefMatch" in r.text


def test_full_name_only_file(client):
    data = "Ссылка;Наименование полное;Базовая единица\nq1;Кислота серная техническая 93%;т\n".encode("utf-8")
    imp = upload(client, "nomenclature", data, "full.csv")
    r = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert r["incoming"]["name"] == "Кислота серная техническая 93%" and r["target_id"] == "N1"


def test_cp1251_csv_from_1c(client):
    data = "Код;Наименование;Ед. изм.\n1;Метанол технический;кг\n".encode("cp1251")
    imp = upload(client, "nomenclature", data, "win.csv")
    r = client.get(f"/api/v1/imports/{imp['import_id']}/results").json()[0]
    assert r["incoming"]["name"] == "Метанол технический" and r["target_id"] == "N6"


def test_broken_xlsx_is_a_clear_error(client):
    r = client.post("/api/v1/imports/nomenclature/file", files={"file": ("x.xlsx", b"PK\x03\x04broken")}, data={"source": "Excel"})
    assert r.status_code == 422 and "error" in r.json()
