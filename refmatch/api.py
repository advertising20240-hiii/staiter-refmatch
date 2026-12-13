"""HTTP API (FastAPI). OpenAPI: /openapi.json, docs: /docs, reviewer UI: /."""
from __future__ import annotations

import csv
import io
import json
import re
import os
from pathlib import Path
from urllib.parse import unquote
from typing import Any, Literal, Optional, List

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .matcher import Record
from .schemas import (ERRORS, AuditOut, DecisionOut, DecisionResultOut, ImportOut, MatchRowOut, ResultRowOut,
                      ThresholdsOut)
from .service import MatchingService, ServiceError

EntityType = Literal["nomenclature", "counterparty", "unit"]
DictKind = Literal["abbreviation", "kk_word", "kk_phrase", "legal_form", "unit_alias", "unit"]
STATIC = Path(__file__).parent / "static"

TAGS = [
    {"name": "Справочники", "description": "Существующие записи STAITER, с которыми сопоставляются загрузки"},
    {"name": "Загрузки", "description": "Приём записей из 1С / Excel (CSV, XLSX) или JSON и результаты сопоставления"},
    {"name": "Проверка", "description": "Очередь ручной проверки, решения сотрудника, отмена решений"},
    {"name": "Настройки", "description": "Пороги, словари сокращений и казахских терминов, единицы измерения"},
    {"name": "Журнал", "description": "Кто, когда и что решил"},
    {"name": "Служебное", "description": "Состояние сервиса"},
]


class RecordIn(BaseModel):
    id: str = Field(..., description="Идентификатор записи в источнике (ссылка 1С, номер строки Excel, id STAITER)")
    name: str = Field(..., description="Наименование")
    code: Optional[str] = Field(None, description="Код или артикул")
    unit: Optional[str] = Field(None, description="Единица измерения (для номенклатуры)")
    group: Optional[str] = Field(None, description="Группа")
    bin: Optional[str] = Field(None, description="БИН/ИИН (для контрагентов)")
    source: Optional[str] = Field(None, description="Источник: 1C, Excel, STAITER, API")
    pack_qty: Optional[float] = Field(None, description="Количество базовых единиц в упаковке")
    full_name: Optional[str] = None
    short: Optional[str] = Field(None, description="Краткое обозначение (для единиц измерения)")

    model_config = {"extra": "allow", "json_schema_extra": {"example": {
        "id": "8f1c2a7e-0001", "name": "Серная к-та техн. 93%", "code": "00-000123", "unit": "т",
        "group": "Кислоты", "source": "1C"}}}


class ReferenceIn(BaseModel):
    records: list[RecordIn]
    mode: Literal["replace", "upsert"] = "replace"


class ImportIn(BaseModel):
    source: str = Field("API", description="Источник: 1C, Excel, API")
    records: list[RecordIn]


class MatchIn(BaseModel):
    records: list[RecordIn] = Field(..., max_length=1000)
    apply_decisions: bool = True


class DecisionIn(BaseModel):
    import_id: int
    row_no: int = Field(..., description="Номер строки в загрузке (из результатов)")
    action: Literal["confirm", "choose", "reject"] = Field(
        ..., description="confirm — подтвердить предложенного кандидата; choose — выбрать другую запись (target_id); "
                         "reject — отклонить сопоставление, запись считается новой")
    target_id: Optional[str] = None
    unit_factor: Optional[float] = Field(None, description="Коэффициент пересчёта, если единицы несопоставимы автоматически")
    comment: Optional[str] = None
    expected_decision_id: Optional[int] = Field(
        None, description="Защита от одновременных правок: id действующего решения, которое видел сотрудник "
                          "(0 — решения не было). Если с тех пор решение изменилось, ответ 409")


class RevokeIn(BaseModel):
    comment: Optional[str] = None


class ThresholdsIn(BaseModel):
    upper: float = Field(..., ge=0, le=1)
    lower: float = Field(..., ge=0, le=1)


class DictEntriesIn(BaseModel):
    entries: dict[str, str] = Field(..., description="ключ → значение, например {\"к-та\": \"кислота\"}",
                                    json_schema_extra={"example": {"сод.кальц.": "сода кальцинированная"}})


def create_app(db_path: str | None = None) -> FastAPI:
    app = FastAPI(
        title="STAITER RefMatch — сопоставление справочников",
        version=__version__,
        description=(
            "Сервис сопоставляет записи номенклатуры, контрагентов и единиц измерения, загружаемые из 1С и Excel, "
            "с существующими записями STAITER. Каждая запись получает статус `match` (предложено сопоставление), "
            "`review` (ручная проверка) или `new` (новая запись), оценку 0..1 и объяснение. Решения сотрудника "
            "сохраняются и применяются при повторных загрузках.\n\n"
            "Пользователь передаётся заголовком `X-User` (пишется в журнал; не-ASCII имена — в URL-кодировке, например `%D0%90%D0%B9%D0%B3%D0%B5%D1%80%D0%B8%D0%BC`). Если задана переменная окружения "
            "`REFMATCH_API_KEY`, каждый запрос к `/api` требует заголовок `X-API-Key`."),
        openapi_tags=TAGS,
        docs_url=None, redoc_url=None, responses=ERRORS,     # Swagger UI is served from local files below (works without internet)
    )
    svc = MatchingService(db_path)
    app.state.svc = svc
    api_key = os.environ.get("REFMATCH_API_KEY", "")

    def auth(x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
             x_user: Optional[str] = Header(None, alias="X-User")) -> str:
        if api_key and x_api_key != api_key:
            raise HTTPException(401, "неверный или отсутствующий X-API-Key")
        user = re.sub(r"[\x00-\x1f\x7f]+", " ", unquote(_recover_text(x_user or ""))).strip()[:100]
        return user or "anonymous"

    @app.exception_handler(ServiceError)
    async def _svc_err(_: Request, e: ServiceError):
        return JSONResponse({"error": e.message}, status_code=e.status)

    @app.exception_handler(StarletteHTTPException)
    async def _http_err(_: Request, e: StarletteHTTPException):
        msg = {404: "ресурс не найден", 405: "метод не поддерживается"}.get(e.status_code, str(e.detail))
        if isinstance(e.detail, str) and e.status_code not in (404, 405):
            msg = e.detail
        elif e.status_code == 404 and e.detail not in (None, "Not Found"):
            msg = str(e.detail)
        return JSONResponse({"error": msg}, status_code=e.status_code)

    @app.exception_handler(RequestValidationError)
    async def _val_err(_: Request, e: RequestValidationError):
        return JSONResponse({"error": "ошибка в запросе", "details": [
            {"field": ".".join(str(x) for x in err.get("loc", [])), "message": err.get("msg")} for err in e.errors()]},
            status_code=422)

    # ---------------------------------------------------------------- service
    @app.get("/health", tags=["Служебное"])
    def health():
        counts = {et: svc.store.q("SELECT COUNT(*) c FROM reference_records WHERE entity_type=?", (et,))[0]["c"]
                  for et in ("nomenclature", "counterparty", "unit")}
        return {"status": "ok", "version": __version__, "reference_counts": counts, "thresholds": svc.thresholds(),
                "external_services": "none"}

    # ---------------------------------------------------------------- reference
    @app.post("/api/v1/reference/{entity_type}", tags=["Справочники"], summary="Загрузить существующий справочник (JSON)")
    def load_reference(entity_type: EntityType, body: ReferenceIn, user: str = Depends(auth)):
        recs = [Record.from_dict(r.model_dump(exclude_none=True)) for r in body.records]
        return svc.load_reference(entity_type, recs, user, body.mode)

    @app.post("/api/v1/reference/{entity_type}/file", tags=["Справочники"], summary="Загрузить существующий справочник (CSV/XLSX)")
    async def load_reference_file(entity_type: EntityType, file: UploadFile = File(...),
                                  mode: Literal["replace", "upsert"] = Form("replace"),
                                  column_map: Optional[str] = Form(None, description='JSON {"name": "Наименование", ...}'),
                                  user: str = Depends(auth)):
        return svc.load_reference_file(entity_type, await file.read(), file.filename or "", user, mode, _cmap(column_map))

    @app.get("/api/v1/reference/{entity_type}", tags=["Справочники"], summary="Записи справочника (поиск по подстроке)")
    def list_reference(entity_type: EntityType, q: Optional[str] = None, limit: int = Query(50, le=1000),
                       user: str = Depends(auth)):
        recs = list(svc.reference(entity_type).values())
        if q:
            ql = q.lower()
            recs = [r for r in recs if ql in r.name.lower() or ql in r.code.lower() or ql in r.bin]
        return {"total": len(recs), "records": [r.as_dict() for r in recs[:limit]]}

    # ---------------------------------------------------------------- imports
    @app.post("/api/v1/imports/{entity_type}/file", responses={200: {"model": ImportOut}}, tags=["Загрузки"], summary="Загрузить файл 1С/Excel (CSV или XLSX)")
    async def import_file(entity_type: EntityType, file: UploadFile = File(...),
                          source: str = Form("Excel", description="1C, Excel, ..."),
                          column_map: Optional[str] = Form(None, description='JSON {"name": "Наименование", ...}'),
                          user: str = Depends(auth)):
        return svc.import_file(entity_type, await file.read(), file.filename or "", source, user, _cmap(column_map))

    @app.post("/api/v1/imports/{entity_type}", responses={200: {"model": ImportOut}}, tags=["Загрузки"], summary="Загрузить записи в формате JSON")
    def import_json(entity_type: EntityType, body: ImportIn, user: str = Depends(auth)):
        rows = [r.model_dump(exclude_none=True) for r in body.records]
        return svc.import_json(entity_type, rows, body.source, user)

    @app.get("/api/v1/imports", responses={200: {"model": List[ImportOut]}}, tags=["Загрузки"], summary="Список загрузок")
    def list_imports(limit: int = Query(50, le=500), user: str = Depends(auth)):
        return svc.imports(limit)

    @app.get("/api/v1/imports/{import_id}", responses={200: {"model": ImportOut}}, tags=["Загрузки"], summary="Сводка загрузки")
    def get_import(import_id: int, user: str = Depends(auth)):
        return svc.get_import(import_id)

    @app.get("/api/v1/imports/{import_id}/results", responses={200: {"model": List[ResultRowOut]}}, tags=["Загрузки"],
             summary="Результаты сопоставления (json, csv или xlsx)")
    def import_results(import_id: int, status: Optional[Literal["match", "review", "new"]] = None,
                       offset: int = 0, limit: int = Query(1000, le=100000),
                       format: Literal["json", "csv", "xlsx"] = "json", user: str = Depends(auth)):
        rows = svc.results(import_id, status, offset, limit)
        if format == "json":
            return rows
        flat = [_flat(r) for r in rows]
        if format == "csv":
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=list(flat[0]) if flat else ["row_no"], delimiter=";")
            w.writeheader()
            w.writerows([{k: _csv_safe(v) for k, v in r.items()} for r in flat])
            return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f"attachment; filename=import_{import_id}.csv"})
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "Результаты"
        cols = list(flat[0]) if flat else ["row_no"]
        ws.append(cols)
        for i, r in enumerate(flat, start=2):
            for j, c in enumerate(cols, start=1):
                cell = ws.cell(row=i, column=j, value=r[c])
                if isinstance(r[c], str) and r[c].startswith("="):
                    cell.data_type = "s"     # text from source files is data, never a formula
        wb.properties.creator = "STAITER RefMatch"
        out = io.BytesIO()
        wb.save(out)
        return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=import_{import_id}.xlsx"})

    @app.get("/api/v1/imports/{import_id}/results/{row_no}", responses={200: {"model": ResultRowOut}}, tags=["Загрузки"], summary="Одна строка результата")
    def import_result(import_id: int, row_no: int, user: str = Depends(auth)):
        return svc.result(import_id, row_no)

    @app.post("/api/v1/imports/{import_id}/confirm-auto", tags=["Проверка"],
              summary="Подтвердить все автоматические сопоставления загрузки")
    def confirm_auto(import_id: int, min_score: Optional[float] = None, user: str = Depends(auth)):
        return svc.confirm_all_auto(import_id, user, min_score)

    @app.post("/api/v1/match/{entity_type}", responses={200: {"model": List[MatchRowOut]}}, tags=["Загрузки"],
              summary="Сопоставить записи без сохранения загрузки (до 1000 записей)")
    def match(entity_type: EntityType, body: MatchIn, user: str = Depends(auth)):
        recs = [Record.from_dict(r.model_dump(exclude_none=True)) for r in body.records]
        out = svc.match_records(entity_type, recs, body.apply_decisions)
        for r in out:
            r.pop("id_key", None)
            r.pop("content_key", None)
            r["score"] = round(r["score"], 4)
        return out

    # ---------------------------------------------------------------- review
    @app.get("/api/v1/reviews", responses={200: {"model": List[ResultRowOut]}}, tags=["Проверка"], summary="Очередь ручной проверки (все нерешённые записи всех загрузок)")
    def reviews(entity_type: Optional[EntityType] = None, limit: int = Query(200, le=5000), user: str = Depends(auth)):
        return svc.review_queue(entity_type, limit)

    @app.post("/api/v1/decisions", responses={200: {"model": DecisionResultOut}}, tags=["Проверка"], summary="Решение сотрудника: подтвердить, выбрать другого, отклонить")
    def decide(body: DecisionIn, user: str = Depends(auth)):
        return svc.decide(body.import_id, body.row_no, body.action, user, body.target_id, body.unit_factor, body.comment,
                          body.expected_decision_id)

    @app.get("/api/v1/decisions", responses={200: {"model": List[DecisionOut]}}, tags=["Проверка"], summary="Сохранённые решения")
    def decisions(entity_type: Optional[EntityType] = None, active: Optional[bool] = None,
                  limit: int = Query(500, le=10000), user: str = Depends(auth)):
        return svc.decisions(entity_type, active, limit)

    @app.get("/api/v1/decisions/{decision_id}", responses={200: {"model": DecisionOut}}, tags=["Проверка"], summary="Одно решение")
    def decision(decision_id: int, user: str = Depends(auth)):
        return svc.get_decision(decision_id)

    @app.post("/api/v1/decisions/{decision_id}/revoke", responses={200: {"model": DecisionOut}}, tags=["Проверка"],
              summary="Отменить решение (запись возвращается на ручную проверку)")
    def revoke(decision_id: int, body: Optional[RevokeIn] = None, user: str = Depends(auth)):
        return svc.revoke(decision_id, user, body.comment if body else None)

    # ---------------------------------------------------------------- settings
    @app.get("/api/v1/settings/thresholds", responses={200: {"model": ThresholdsOut}}, tags=["Настройки"], summary="Пороги")
    def get_thresholds(user: str = Depends(auth)):
        return svc.thresholds()

    @app.put("/api/v1/settings/thresholds", responses={200: {"model": ThresholdsOut}}, tags=["Настройки"], summary="Изменить пороги")
    def put_thresholds(body: ThresholdsIn, user: str = Depends(auth)):
        return svc.set_thresholds(body.upper, body.lower, user)

    @app.get("/api/v1/dictionaries/{kind}", tags=["Настройки"], summary="Словарь (базовый и пополненный сотрудниками)")
    def get_dict(kind: DictKind, user: str = Depends(auth)):
        return svc.dictionary(kind)

    @app.post("/api/v1/dictionaries/{kind}", tags=["Настройки"], summary="Пополнить словарь")
    def add_dict(kind: DictKind, body: DictEntriesIn, user: str = Depends(auth)):
        return svc.add_dictionary_entries(kind, body.entries, user)

    @app.delete("/api/v1/dictionaries/{kind}/{key}", tags=["Настройки"], summary="Удалить запись пользовательского словаря")
    def del_dict(kind: DictKind, key: str, user: str = Depends(auth)):
        return svc.delete_dictionary_entry(kind, key, user)

    @app.get("/api/v1/normalize", tags=["Настройки"], summary="Показать нормализацию наименования")
    def normalize(text: str, user: str = Depends(auth)):
        return svc.normalize_preview(text)

    @app.get("/api/v1/units", tags=["Настройки"], summary="Справочник единиц и коэффициентов")
    def units(user: str = Depends(auth)):
        return [{"key": u.key, "code": u.code, "name": u.name, "short": u.short, "dimension": u.dimension,
                 "factor_to_base": u.factor} for u in svc.ctx.units.units.values()]

    @app.get("/api/v1/units/convert", tags=["Настройки"], summary="Коэффициент пересчёта между единицами")
    def convert(from_unit: str = Query(..., alias="from"), to_unit: str = Query(..., alias="to"),
                user: str = Depends(auth)):
        return svc.ctx.units.convert(from_unit, to_unit).as_dict()

    # ---------------------------------------------------------------- audit
    @app.get("/api/v1/audit", responses={200: {"model": List[AuditOut]}}, tags=["Журнал"], summary="Журнал действий")
    def audit(limit: int = Query(200, le=10000), entity_type: Optional[EntityType] = None,
              by: Optional[str] = Query(None, description="фильтр по пользователю"), user: str = Depends(auth)):
        return svc.audit_log(limit, entity_type, by)

    # ---------------------------------------------------------------- UI
    if STATIC.exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(STATIC / "index.html")

    @app.get("/docs", include_in_schema=False)
    def swagger_ui():
        from fastapi.openapi.docs import get_swagger_ui_html
        return get_swagger_ui_html(openapi_url="/openapi.json", title="STAITER RefMatch — API",
                                   swagger_js_url="/static/swagger/swagger-ui-bundle.js",
                                   swagger_css_url="/static/swagger/swagger-ui.css",
                                   swagger_favicon_url="/static/swagger/favicon-32x32.png",
                                   swagger_ui_parameters={"validatorUrl": None})

    return app


def _cmap(s: Optional[str]) -> Optional[dict]:
    if not s:
        return None
    try:
        d = json.loads(s)
    except json.JSONDecodeError:
        raise ServiceError(422, "column_map должен быть JSON-объектом")
    if not isinstance(d, dict):
        raise ServiceError(422, "column_map должен быть JSON-объектом")
    return d


def _recover_text(raw: str) -> str:
    """HTTP headers arrive as latin-1 text. A name sent as raw UTF-8 or Windows-1251 bytes is recovered
    instead of being stored as mojibake (proxies may re-encode once more, hence up to two rounds)."""
    for _ in range(2):
        try:
            b = raw.encode("latin-1")
        except UnicodeEncodeError:
            return raw
        if not any(x >= 0x80 for x in b):
            return raw
        try:
            raw = b.decode("utf-8")
        except UnicodeDecodeError:
            return b.decode("cp1251")
    return raw


def _csv_safe(v):
    """Text from source files must not run as a spreadsheet formula when the CSV is opened in Excel."""
    if isinstance(v, str) and v[:1] in ("=", "+", "@", "\t", "\r", "-") and not re.fullmatch(r"-?\d+([.,]\d+)?", v):
        return "'" + v
    return v


def _flat(r: dict) -> dict[str, Any]:
    inc = r["incoming"]
    best = r["candidates"][0] if r["candidates"] else {}
    rec = (best.get("record") or {}) if best else {}
    return {"row_no": r["row_no"], "incoming_id": inc.get("id"), "incoming_name": inc.get("name"),
            "incoming_code": inc.get("code", ""), "incoming_unit": inc.get("unit", ""), "incoming_bin": inc.get("bin", ""),
            "status": r["status"], "origin": r["origin"], "score": r["score"], "target_id": r["target_id"] or "",
            "best_candidate_id": best.get("id", ""), "best_candidate_name": rec.get("name", ""),
            "unit_factor": r["unit_factor"] if r["unit_factor"] is not None else "",
            "matched_features": ",".join(best.get("matched_features", [])),
            "explanation": " | ".join(best.get("explanation", [])), "reasons": " | ".join(r["reasons"])}

