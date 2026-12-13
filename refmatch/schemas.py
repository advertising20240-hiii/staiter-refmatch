"""Response shapes for the OpenAPI description (documentation only; handlers return plain dicts)."""
from __future__ import annotations

from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field


class ErrorOut(BaseModel):
    error: str = Field(..., description="сообщение об ошибке по-русски")
    details: Optional[List[dict]] = Field(None, description="поля запроса с ошибками (для 422)")


class UnitConversionOut(BaseModel):
    status: Literal["same", "convert", "incompatible", "unknown"]
    factor: Optional[float] = Field(None, description="сколько единиц STAITER в одной единице входящей записи")
    detail: str = ""


class CandidateOut(BaseModel):
    id: str = Field(..., description="id записи STAITER")
    score: float = Field(..., ge=0, le=1, description="оценка уверенности 0..1")
    matched_features: List[Literal["name", "code", "bin", "unit", "group", "attributes", "learned"]]
    explanation: List[str] = Field(..., description="«+» совпало, «−» различается, «·» есть только у одной записи")
    features: dict = Field(..., description="значения признаков модели")
    record: Optional[dict] = Field(None, description="запись STAITER")
    unit_conversion: Optional[UnitConversionOut] = None
    same_entity_ids: Optional[List[str]] = Field(None, description="другие карточки того же юрлица (тот же БИН)")


class DecisionRefOut(BaseModel):
    id: int
    action: Literal["confirm", "choose", "reject"]
    target_id: Optional[str] = None
    by: str
    at: str
    comment: Optional[str] = None


class ResultRowOut(BaseModel):
    import_id: int
    row_no: int
    incoming: dict = Field(..., description="входящая запись после разбора файла")
    status: Literal["match", "review", "new"]
    origin: Literal["auto", "decision", "revoked", "changed", "stale"] = Field(
        ..., description="auto — решение модуля; decision — применено решение сотрудника; revoked/changed/stale — "
                         "решение отменено, запись изменилась или целевой записи больше нет")
    score: float
    best_id: Optional[str] = None
    target_id: Optional[str] = Field(None, description="id записи STAITER, если статус match")
    unit_factor: Optional[float] = None
    decision_id: Optional[int] = None
    needs_review: bool
    candidates: List[CandidateOut]
    reasons: List[str]


class MatchRowOut(BaseModel):
    status: Literal["match", "review", "new"]
    origin: str
    score: float
    best_id: Optional[str] = None
    target_id: Optional[str] = None
    unit_factor: Optional[float] = None
    decision: Optional[DecisionRefOut] = None
    candidates: List[CandidateOut]
    reasons: List[str]
    incoming: dict


class ImportOut(BaseModel):
    import_id: int
    entity_type: Literal["nomenclature", "counterparty", "unit"]
    source: str
    filename: str
    created_at: str
    created_by: str
    n_records: int
    stats: dict = Field(..., description="число записей по статусам и происхождению")
    duration_ms: float
    columns: dict = Field(..., description="распознанные колонки: заголовок → поле")
    warnings: List[str]


class DecisionOut(BaseModel):
    id: int
    entity_type: str
    action: Literal["confirm", "choose", "reject"]
    target_id: Optional[str] = None
    rejected_id: Optional[str] = None
    unit_factor: Optional[float] = None
    incoming: dict
    created_at: str
    created_by: str
    comment: Optional[str] = None
    import_id: Optional[int] = None
    active: bool
    revoked_at: Optional[str] = None
    revoked_by: Optional[str] = None
    revoke_comment: Optional[str] = None


class DecisionResultOut(BaseModel):
    decision: DecisionOut
    result: ResultRowOut


class ThresholdsOut(BaseModel):
    upper: float
    lower: float


class AuditOut(BaseModel):
    id: int
    ts: str
    user: str
    action: str
    entity_type: Optional[str] = None
    object: Optional[str] = None
    details: Any = None


ERRORS = {401: {"model": ErrorOut, "description": "нет или неверный X-API-Key"},
          404: {"model": ErrorOut, "description": "ресурс не найден"},
          409: {"model": ErrorOut, "description": "конфликт (например, решение уже отменено)"},
          422: {"model": ErrorOut, "description": "ошибка в запросе или в файле"}}
