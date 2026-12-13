"""Matching service: reference books, imports, review decisions, re-application, revocation, audit."""
from __future__ import annotations

import hashlib
import json
import functools
import os
import re
import threading
import time
from pathlib import Path

from .bin_kz import clean_bin
from .ingest import ROW_NUMBER_FLAG, parse_file, rows_to_records
from .matcher import ENTITY_TYPES, Context, Matcher, Record, ReferenceIndex
from .store import Store, now
from .textnorm import Normalizer, basic_clean, code_key, fix_homoglyphs
from .units import UnitCatalog, unit_text_key

DATA_DIR = Path(__file__).parent / "data"
DICT_KINDS = {"abbreviation", "kk_word", "kk_phrase", "legal_form", "unit_alias", "unit"}
UNIT_DIMENSIONS = {"mass", "volume", "gas_volume", "length", "area", "count", "energy", "time", "package", "other"}
ACTIONS = {"confirm", "choose", "reject"}


def _locked(fn):
    """Serialise state-changing operations (the API runs sync handlers in a thread pool)."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return wrapper


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _load_json(name: str, default):
    p = DATA_DIR / name
    if p.exists():
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return default


def _check_et(entity_type: str) -> None:
    if entity_type not in ENTITY_TYPES:
        raise ServiceError(404, f"неизвестный тип справочника «{entity_type}»; допустимо: {', '.join(ENTITY_TYPES)}")


class MatchingService:
    def __init__(self, db_path: str | None = None):
        self.store = Store(db_path or os.environ.get("REFMATCH_DB", "refmatch.db"))
        self.base_abbr = _load_json("abbreviations.json", {})
        self.base_kk = _load_json("kk_ru.json", {})
        self.base_kk_phrases = _load_json("kk_ru_phrases.json", {})
        self.base_legal = _load_json("legal_forms.json", {})
        self.base_units = _load_json("units.json", None)
        self.weights = _load_json("weights.json", {})
        th = self.store.get_setting("thresholds") or {}
        self.ctx = Context(Normalizer(), UnitCatalog(self.base_units), {}, self.weights,
                           upper=_num(th.get("upper"), os.environ.get("REFMATCH_UPPER"), 0.80),
                           lower=_num(th.get("lower"), os.environ.get("REFMATCH_LOWER"), 0.30))
        self._indexes: dict[str, ReferenceIndex] = {}
        self._lock = threading.RLock()
        self._reload_dictionaries()

    # ------------------------------------------------------------------ dictionaries
    def _user_entries(self, kind: str) -> dict:
        return {r["key"]: r["value"] for r in self.store.q("SELECT key,value FROM dictionary_entries WHERE kind=?", (kind,))}

    def _reload_dictionaries(self) -> None:
        abbr = dict(self.base_abbr)
        abbr.update(self._user_entries("abbreviation"))
        kk = dict(self.base_kk)
        kk.update(self._user_entries("kk_word"))
        kkp = dict(self.base_kk_phrases)
        kkp.update(self._user_entries("kk_phrase"))
        self.ctx.normalizer.set_dictionaries(abbr, kk, kkp)
        legal = dict(self.base_legal)
        legal.update(self._user_entries("legal_form"))
        self.ctx.set_legal_forms(legal)
        self.ctx.units = UnitCatalog(self.base_units)
        for short, spec in self._user_entries("unit").items():      # «мвт·ч»: «energy:1000»
            dim, _, factor = spec.partition(":")
            self.ctx.units.add_unit({"key": f"user:{short}", "name": short, "short": short, "dimension": dim,
                                     "factor": float(factor) if factor else None, "aliases": [short]})
            self.ctx.units.alias[unit_text_key(short)] = f"user:{short}"
        for alias, key in self._user_entries("unit_alias").items():
            try:
                self.ctx.units.add_alias(alias, key)
            except KeyError:
                pass
        self._indexes.clear()

    def dictionary(self, kind: str) -> dict:
        if kind not in DICT_KINDS:
            raise ServiceError(404, f"неизвестный словарь «{kind}»")
        base = {"abbreviation": self.base_abbr, "kk_word": self.base_kk, "kk_phrase": self.base_kk_phrases,
                "legal_form": self.base_legal, "unit_alias": {}}[kind]
        user = self._user_entries(kind)
        return {"kind": kind, "base_count": len([k for k in base if not k.startswith("_")]),
                "user_entries": user, "base_entries": {k: v for k, v in base.items() if not k.startswith("_")}}

    @_locked
    def add_dictionary_entries(self, kind: str, entries: dict, user: str) -> dict:
        if kind not in DICT_KINDS:
            raise ServiceError(404, f"неизвестный словарь «{kind}»")
        clean = {}
        for k, v in entries.items():
            k, v = str(k).strip().lower(), str(v).strip().lower()
            if not k or not v:
                raise ServiceError(422, "ключ и значение словаря не должны быть пустыми")
            if kind == "unit":
                dim, _, factor = v.partition(":")
                try:
                    ok = dim in UNIT_DIMENSIONS and (not factor or 0 < float(factor) < 1e12)
                except ValueError:
                    ok = False
                if not ok:
                    raise ServiceError(422, "единица задаётся как «размерность:коэффициент к базовой единице», например "
                                            "«energy:1000» для МВт·ч (база кВт·ч) или «package» без коэффициента; "
                                            f"размерности: {', '.join(sorted(UNIT_DIMENSIONS))}")
            if kind == "unit_alias" and v not in self.ctx.units.units:
                u = self.ctx.units.resolve(v)      # staff write «кг» or «Килограмм», not the internal key
                if u is None:
                    raise ServiceError(422, f"единица «{v}» не найдена в справочнике единиц; укажите её обозначение "
                                            "(например «кг», «шт», «л») или ключ из /api/v1/units")
                v = u.key
            clean[k] = v
        with self.store.tx() as db:
            for k, v in clean.items():
                db.execute("INSERT INTO dictionary_entries(kind,key,value,created_at,created_by) VALUES(?,?,?,?,?) "
                           "ON CONFLICT(kind,key) DO UPDATE SET value=excluded.value, created_at=excluded.created_at, "
                           "created_by=excluded.created_by", (kind, k, v, now(), user))
        self.store.audit(user, "dictionary.add", None, kind, {"entries": clean})
        self._reload_dictionaries()
        return {"kind": kind, "added": clean}

    @_locked
    def delete_dictionary_entry(self, kind: str, key: str, user: str) -> dict:
        if kind not in DICT_KINDS:
            raise ServiceError(404, f"неизвестный словарь «{kind}»")
        key = key.strip().lower()
        r = self.store.q("SELECT value FROM dictionary_entries WHERE kind=? AND key=?", (kind, key))
        if not r:
            raise ServiceError(404, f"в пользовательском словаре нет ключа «{key}»")
        self.store.x("DELETE FROM dictionary_entries WHERE kind=? AND key=?", (kind, key))
        self.store.audit(user, "dictionary.delete", None, kind, {"key": key, "value": r[0]["value"]})
        self._reload_dictionaries()
        return {"kind": kind, "deleted": key}

    def normalize_preview(self, text: str) -> dict:
        n = self.ctx.normalizer.normalize(text)
        return {"input": text, "normalized": n.text, "tokens": n.key_tokens, "skeleton": n.skeleton,
                "language": n.lang, "attributes": n.attrs.as_dict()}

    # ------------------------------------------------------------------ thresholds
    def thresholds(self) -> dict:
        return {"upper": self.ctx.upper, "lower": self.ctx.lower}

    @_locked
    def set_thresholds(self, upper: float, lower: float, user: str) -> dict:
        if not (0 <= lower <= upper <= 1):
            raise ServiceError(422, "пороги должны удовлетворять 0 ≤ lower ≤ upper ≤ 1")
        old = self.thresholds()
        self.ctx.upper, self.ctx.lower = float(upper), float(lower)
        self.store.set_setting("thresholds", {"upper": upper, "lower": lower})
        self.store.audit(user, "settings.thresholds", None, None, {"old": old, "new": self.thresholds()})
        return self.thresholds()

    # ------------------------------------------------------------------ reference books
    @_locked
    def load_reference(self, entity_type: str, records: list[Record], user: str, mode: str = "replace") -> dict:
        _check_et(entity_type)
        if mode not in ("replace", "upsert"):
            raise ServiceError(422, "mode: replace или upsert")
        ids = [r.id for r in records]
        if len(ids) != len(set(ids)):
            raise ServiceError(422, "id записей справочника должны быть уникальны")
        with self.store.tx() as db:
            if mode == "replace":
                db.execute("DELETE FROM reference_records WHERE entity_type=?", (entity_type,))
            ts = now()
            db.executemany("INSERT INTO reference_records(entity_type,id,data,updated_at) VALUES(?,?,?,?) "
                           "ON CONFLICT(entity_type,id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                           [(entity_type, r.id, json.dumps(r.as_dict(), ensure_ascii=False), ts) for r in records])
        n = self.store.q("SELECT COUNT(*) c FROM reference_records WHERE entity_type=?", (entity_type,))[0]["c"]
        self.store.audit(user, "reference.load", entity_type, None, {"mode": mode, "received": len(records), "total": n})
        self._indexes.pop(entity_type, None)
        return {"entity_type": entity_type, "mode": mode, "received": len(records), "total": n}

    def load_reference_file(self, entity_type: str, data: bytes, filename: str, user: str, mode: str = "replace",
                            column_map: dict | None = None) -> dict:
        _check_et(entity_type)
        recs, cols, warns = _parse(data, filename, entity_type, "STAITER", column_map)
        if not recs:
            raise ServiceError(422, "файл не содержит записей")
        res = self.load_reference(entity_type, recs, user, mode)
        res.update({"columns": cols, "warnings": warns[:50]})
        return res

    def reference(self, entity_type: str) -> dict[str, Record]:
        _check_et(entity_type)
        return {r["id"]: Record.from_dict(json.loads(r["data"]))
                for r in self.store.q("SELECT id,data FROM reference_records WHERE entity_type=? ORDER BY rowid", (entity_type,))}

    def _aliases(self, entity_type: str) -> list[tuple[int, str, Record]]:
        out = []
        for r in self.store.q("SELECT id, target_id, record FROM decisions WHERE entity_type=? AND revoked_at IS NULL "
                              "AND action IN ('confirm','choose') ORDER BY id", (entity_type,)):
            out.append((r["id"], r["target_id"], Record.from_dict(json.loads(r["record"]))))
        return out

    @_locked
    def index(self, entity_type: str) -> ReferenceIndex:
        idx = self._indexes.get(entity_type)
        if idx is None:
            idx = ReferenceIndex(entity_type, self.ctx, list(self.reference(entity_type).values()),
                                 self._aliases(entity_type))
            self._indexes[entity_type] = idx
        return idx

    # ------------------------------------------------------------------ keys
    def keys(self, entity_type: str, rec: Record) -> tuple[str, str]:
        # dictionary-independent: a new abbreviation or a dictionary update must not orphan saved decisions
        n = re.sub(r"[^\w%]+", " ", fix_homoglyphs(basic_clean(rec.name or rec.full_name)).lower().replace("ё", "е")).strip()
        raw = "|".join([entity_type, n, code_key(rec.code), clean_bin(rec.bin), unit_text_key(rec.unit),
                        str(rec.pack_qty or "")])
        content_key = hashlib.sha1(raw.encode("utf-8")).hexdigest()
        if rec.extra.get(ROW_NUMBER_FLAG) or not rec.id:
            # «№» or a row counter is not an identity: row 2 of one Excel file is unrelated to row 2 of another
            return f"{entity_type}|pos|{content_key}", content_key
        return f"{entity_type}|{(rec.source or '').lower()}|{rec.id}", content_key

    def _latest_decision(self, content_key: str, id_key: str):
        rows = self.store.q("SELECT * FROM decisions WHERE content_key=? ORDER BY id DESC LIMIT 1", (content_key,))
        if rows:
            return rows[0], "content"
        rows = self.store.q("SELECT * FROM decisions WHERE id_key=? AND revoked_at IS NULL ORDER BY id DESC LIMIT 1", (id_key,))
        if rows:
            return rows[0], "id"
        return None, None

    # ------------------------------------------------------------------ matching
    def match_records(self, entity_type: str, records: list[Record], apply_decisions: bool = True) -> list[dict]:
        _check_et(entity_type)
        idx = self.index(entity_type)
        m = Matcher(idx)
        out = []
        for rec in records:
            id_key, content_key = self.keys(entity_type, rec)
            res = None
            if apply_decisions:
                res = self._apply_decision(m, rec, id_key, content_key)
            if res is None:
                r = m.match(rec)
                res = {"status": r.status, "origin": "auto", "score": r.score, "best_id": r.best_id,
                       "target_id": r.best_id if r.status == "match" else None,
                       "unit_factor": _factor(r.candidates, r.best_id) if r.status == "match" else None,
                       "decision": None, "candidates": r.candidates, "reasons": r.reasons}
            res.update({"incoming": rec.as_dict(), "id_key": id_key, "content_key": content_key})
            out.append(res)
        return out

    def _apply_decision(self, m: Matcher, rec: Record, id_key: str, content_key: str) -> dict | None:
        d, how = self._latest_decision(content_key, id_key)
        if d is None:
            return None
        refs = m.idx.records
        info = {"id": d["id"], "action": d["action"], "target_id": d["target_id"], "by": d["created_by"],
                "at": d["created_at"], "comment": d["comment"]}
        if d["revoked_at"]:
            r = m.match(rec)
            return {"status": "review", "origin": "revoked", "score": r.score, "best_id": r.best_id, "target_id": None,
                    "unit_factor": None, "decision": {**info, "revoked_at": d["revoked_at"], "revoked_by": d["revoked_by"]},
                    "candidates": r.candidates,
                    "reasons": [f"решение №{d['id']} отменено ({d['revoked_by']}, {d['revoked_at'][:19].replace('T', ' ')} UTC) — запись снова на ручной проверке"] + _hint(r.reasons)}
        if how == "id":
            r = m.match(rec)
            return {"status": "review", "origin": "changed", "score": r.score, "best_id": r.best_id, "target_id": None,
                    "unit_factor": None, "decision": info, "candidates": r.candidates,
                    "reasons": [f"запись изменилась после решения №{d['id']} ({d['created_by']}) — нужна повторная проверка"] + _hint(r.reasons)}
        if d["action"] == "reject":
            r = m.match(rec, exclude={d["rejected_id"]} if d["rejected_id"] else None)
            return {"status": "new", "origin": "decision", "score": r.score, "best_id": None, "target_id": None,
                    "unit_factor": None, "decision": info, "candidates": r.candidates,
                    "reasons": [f"сотрудник {d['created_by']} отклонил сопоставление — запись новая (решение №{d['id']})"]}
        if d["target_id"] not in refs:
            r = m.match(rec)
            return {"status": "review", "origin": "stale", "score": r.score, "best_id": r.best_id, "target_id": None,
                    "unit_factor": None, "decision": info, "candidates": r.candidates,
                    "reasons": [f"запись «{d['target_id']}» из решения №{d['id']} больше нет в справочнике"] + _hint(r.reasons)}
        r = m.match(rec)
        cands = r.candidates
        target = next((c for c in cands if c["id"] == d["target_id"]), None)
        if target is None:
            from .matcher import prepare
            cobj = m.score_pair(prepare(rec, m.et, m.ctx), prepare(refs[d["target_id"]], m.et, m.ctx))
            target = cobj.as_dict(refs[d["target_id"]])
            cands = [target] + cands[:4]
        else:
            cands = [target] + [c for c in cands if c["id"] != d["target_id"]]
        factor = d["unit_factor"] if d["unit_factor"] is not None else _factor(cands, d["target_id"])
        return {"status": "match", "origin": "decision", "score": target["score"], "best_id": d["target_id"],
                "target_id": d["target_id"], "unit_factor": factor, "decision": info, "candidates": cands,
                "reasons": [f"применено решение №{d['id']} ({d['created_by']}, {d['created_at'][:19].replace('T', ' ')} UTC)"]}

    # ------------------------------------------------------------------ imports
    @_locked
    def run_import(self, entity_type: str, records: list[Record], user: str, source: str = "", filename: str = "",
                   columns: dict | None = None, warnings: list | None = None) -> dict:
        _check_et(entity_type)
        if not records:
            raise ServiceError(422, "нет записей для загрузки")
        t0 = time.perf_counter()
        results = self.match_records(entity_type, records)
        dt = (time.perf_counter() - t0) * 1000
        stats = {"match": 0, "review": 0, "new": 0}
        by_origin: dict[str, int] = {}
        for r in results:
            stats[r["status"]] += 1
            by_origin[r["origin"]] = by_origin.get(r["origin"], 0) + 1
        st = {**stats, "by_origin": by_origin}
        with self.store.tx() as db:
            cur = db.execute("INSERT INTO imports(entity_type,source,filename,created_at,created_by,n_records,stats,"
                             "duration_ms,columns,warnings) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (entity_type, source, filename, now(), user, len(records), json.dumps(st), dt,
                              json.dumps(columns or {}, ensure_ascii=False), json.dumps(warnings or [], ensure_ascii=False)))
            iid = cur.lastrowid
            db.executemany(
                "INSERT INTO import_results(import_id,row_no,incoming_id,id_key,content_key,record,status,origin,score,"
                "best_id,target_id,unit_factor,decision_id,candidates,reasons) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(iid, i + 1, r["incoming"]["id"], r["id_key"], r["content_key"],
                  json.dumps(r["incoming"], ensure_ascii=False), r["status"], r["origin"], r["score"], r["best_id"],
                  r["target_id"], r["unit_factor"], (r["decision"] or {}).get("id"),
                  json.dumps(r["candidates"], ensure_ascii=False), json.dumps(r["reasons"], ensure_ascii=False))
                 for i, r in enumerate(results)])
        self.store.audit(user, "import.run", entity_type, str(iid),
                         {"source": source, "filename": filename, "n": len(records), "stats": st})
        return {"import_id": iid, "entity_type": entity_type, "source": source, "filename": filename,
                "n_records": len(records), "stats": st, "duration_ms": round(dt, 1),
                "ms_per_record": round(dt / len(records), 3), "thresholds": self.thresholds(),
                "columns": columns or {}, "warnings": (warnings or [])[:50]}

    def import_file(self, entity_type: str, data: bytes, filename: str, source: str, user: str,
                    column_map: dict | None = None) -> dict:
        _check_et(entity_type)
        recs, cols, warns = _parse(data, filename, entity_type, source, column_map)
        if not recs:
            raise ServiceError(422, "файл не содержит записей")
        return self.run_import(entity_type, recs, user, source, filename, cols, warns)

    def import_json(self, entity_type: str, rows: list[dict], source: str, user: str) -> dict:
        headers = sorted({k for r in rows for k in r})
        try:
            recs, cols, warns = rows_to_records(headers, [[_s(r.get(h)) for h in headers] for r in rows], entity_type,
                                                source, {h: h for h in headers if h in
                                                         {"id", "name", "code", "unit", "group", "bin", "source", "pack_qty",
                                                          "full_name", "short"}})
        except ValueError as e:
            raise ServiceError(422, str(e))
        return self.run_import(entity_type, recs, user, source, "api.json", cols, warns)

    def imports(self, limit: int = 50) -> list[dict]:
        return [self._import_row(r) for r in self.store.q("SELECT * FROM imports ORDER BY id DESC LIMIT ?", (limit,))]

    def get_import(self, import_id: int) -> dict:
        r = self.store.q("SELECT * FROM imports WHERE id=?", (import_id,))
        if not r:
            raise ServiceError(404, f"загрузка №{import_id} не найдена")
        d = self._import_row(r[0])
        cur = self.store.q("SELECT status, COUNT(*) c FROM import_results WHERE import_id=? GROUP BY status", (import_id,))
        d["current"] = {"match": 0, "review": 0, "new": 0, **{x["status"]: x["c"] for x in cur}}
        return d

    @staticmethod
    def _import_row(r) -> dict:
        return {"import_id": r["id"], "entity_type": r["entity_type"], "source": r["source"], "filename": r["filename"],
                "created_at": r["created_at"], "created_by": r["created_by"], "n_records": r["n_records"],
                "stats": json.loads(r["stats"] or "{}"), "duration_ms": r["duration_ms"],
                "columns": json.loads(r["columns"] or "{}"), "warnings": json.loads(r["warnings"] or "[]")}

    def results(self, import_id: int, status: str | None = None, offset: int = 0, limit: int = 1000) -> list[dict]:
        self.get_import(import_id)
        sql = "SELECT * FROM import_results WHERE import_id=?"
        args: list = [import_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY row_no LIMIT ? OFFSET ?"
        args += [limit, offset]
        return [self._result_row(r) for r in self.store.q(sql, args)]

    def result(self, import_id: int, row_no: int) -> dict:
        r = self.store.q("SELECT * FROM import_results WHERE import_id=? AND row_no=?", (import_id, row_no))
        if not r:
            raise ServiceError(404, f"строка {row_no} загрузки №{import_id} не найдена")
        return self._result_row(r[0])

    @staticmethod
    def _result_row(r) -> dict:
        return {"import_id": r["import_id"], "row_no": r["row_no"], "incoming": json.loads(r["record"]),
                "status": r["status"], "origin": r["origin"], "score": round(r["score"] or 0, 4), "best_id": r["best_id"],
                "target_id": r["target_id"], "unit_factor": r["unit_factor"], "decision_id": r["decision_id"],
                "needs_review": r["status"] == "review", "candidates": json.loads(r["candidates"]),
                "reasons": json.loads(r["reasons"])}

    def review_queue(self, entity_type: str | None = None, limit: int = 200) -> list[dict]:
        """Every open review row of every import, one per record (the latest occurrence of its content)."""
        # the latest occurrence of each record decides: if a later import matched it, it is no longer on review
        sql = ("SELECT r.* FROM import_results r JOIN imports i ON i.id=r.import_id JOIN "
               "(SELECT MAX(r2.import_id * 1000000 + r2.row_no) k FROM import_results r2 "
               "GROUP BY r2.content_key) l ON r.import_id * 1000000 + r.row_no = l.k WHERE r.status='review'")
        args: list = []
        if entity_type:
            sql += " AND i.entity_type=?"
            args.append(entity_type)
        sql += " ORDER BY r.import_id DESC, r.row_no LIMIT ?"
        args.append(limit)
        return [self._result_row(r) for r in self.store.q(sql, args)]

    # ------------------------------------------------------------------ decisions
    @_locked
    def decide(self, import_id: int, row_no: int, action: str, user: str, target_id: str | None = None,
               unit_factor: float | None = None, comment: str | None = None,
               expected_decision_id: int | None = None) -> dict:
        if action not in ACTIONS:
            raise ServiceError(422, f"action: {', '.join(sorted(ACTIONS))}")
        if unit_factor is not None and not (1e-9 <= unit_factor <= 1e9):
            raise ServiceError(422, "unit_factor должен быть в пределах от 1e-9 до 1e9")
        imp = self.get_import(import_id)
        et = imp["entity_type"]
        res = self.result(import_id, row_no)
        refs = self.index(et).records
        rejected = None
        if action == "confirm":
            # confirm means "the proposed candidate is right": a row without a proposal (status new) has nothing
            # to confirm, so the reviewer must name the record explicitly with action=choose
            target_id = target_id or res["best_id"]
            if not target_id:
                raise ServiceError(422, "у строки нет предложенного кандидата; используйте action=choose с target_id")
        elif action == "choose":
            if not target_id:
                raise ServiceError(422, "для action=choose нужен target_id")
        else:
            rejected = target_id or res["best_id"] or (res["candidates"][0]["id"] if res["candidates"] else None)
            target_id = None
        if target_id is not None and target_id not in refs:
            raise ServiceError(422, f"записи «{target_id}» нет в справочнике «{et}»")
        if unit_factor is not None and (unit_factor <= 0 or action == "reject" or et != "nomenclature"):
            raise ServiceError(422, "unit_factor > 0 и только для confirm/choose по номенклатуре")
        rec = Record.from_dict(res["incoming"])
        id_key, content_key = self.keys(et, rec)
        if target_id is not None and et == "nomenclature" and unit_factor is None:
            cand = next((c for c in res["candidates"] if c["id"] == target_id), None)
            if cand is None:
                from .matcher import prepare
                m = Matcher(self.index(et))
                cand = m.score_pair(prepare(rec, et, self.ctx), prepare(refs[target_id], et, self.ctx)).as_dict(refs[target_id])
            conv = cand.get("unit_conversion") or {}
            if conv.get("status") == "convert":
                unit_factor = conv.get("factor")
            elif conv.get("status") in ("incompatible", "unknown") and rec.unit and refs[target_id].unit:
                raise ServiceError(422, f"единицы несопоставимы или не распознаны ({rec.unit} → {refs[target_id].unit}): "
                                        "укажите unit_factor — сколько единиц STAITER в одной единице входящей записи")
        prev = self.store.q("SELECT id FROM decisions WHERE revoked_at IS NULL AND entity_type=? AND (content_key=? OR id_key=?)",
                            (et, content_key, id_key))
        if expected_decision_id is not None:
            current = max((p["id"] for p in prev), default=0)
            if current != expected_decision_id:
                raise ServiceError(409, f"по этой записи уже есть другое решение (№{current or '—'}); обновите строку "
                                        "и примите решение заново")
        with self.store.tx() as db:
            cur = db.execute("INSERT INTO decisions(entity_type,id_key,content_key,action,target_id,rejected_id,unit_factor,"
                             "record,created_at,created_by,comment,import_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (et, id_key, content_key, action, target_id, rejected, unit_factor,
                              json.dumps(rec.as_dict(), ensure_ascii=False), now(), user, comment, import_id))
            did = cur.lastrowid
            for p in prev:
                db.execute("UPDATE decisions SET revoked_at=?, revoked_by=?, revoke_comment=? WHERE id=?",
                           (now(), user, f"заменено решением №{did}", p["id"]))
        for p in prev:
            self.store.audit(user, "decision.superseded", et, str(p["id"]), {"replaced_by": did})
            if et in self._indexes:
                self._indexes[et].remove_alias(p["id"])
        self.store.audit(user, f"decision.{action}", et, str(did),
                         {"import_id": import_id, "row_no": row_no, "incoming_id": rec.id, "incoming_name": rec.name,
                          "target_id": target_id, "rejected_id": rejected, "unit_factor": unit_factor,
                          "previous_status": res["status"], "comment": comment})
        if target_id is not None and et in self._indexes:   # learned alias: incremental, no rebuild
            self._indexes[et].add_alias(did, target_id, rec)
        self._refresh_rows(et, content_key, id_key)
        return {"decision": self.get_decision(did), "result": self.result(import_id, row_no)}

    def _refresh_rows(self, entity_type: str, content_key: str, id_key: str) -> None:
        """Re-evaluate stored result rows of this record in every import so open review queues stay consistent."""
        rows = self.store.q("SELECT r.import_id, r.row_no, r.record FROM import_results r JOIN imports i ON i.id=r.import_id "
                            "WHERE i.entity_type=? AND (r.content_key=? OR r.id_key=?)", (entity_type, content_key, id_key))
        if not rows:
            return
        recs = [Record.from_dict(json.loads(r["record"])) for r in rows]
        fresh = self.match_records(entity_type, recs)
        with self.store.tx() as db:
            for r, f in zip(rows, fresh):
                db.execute("UPDATE import_results SET status=?, origin=?, score=?, best_id=?, target_id=?, unit_factor=?, "
                           "decision_id=?, candidates=?, reasons=? WHERE import_id=? AND row_no=?",
                           (f["status"], f["origin"], f["score"], f["best_id"], f["target_id"], f["unit_factor"],
                            (f["decision"] or {}).get("id"), json.dumps(f["candidates"], ensure_ascii=False),
                            json.dumps(f["reasons"], ensure_ascii=False), r["import_id"], r["row_no"]))

    def get_decision(self, decision_id: int) -> dict:
        r = self.store.q("SELECT * FROM decisions WHERE id=?", (decision_id,))
        if not r:
            raise ServiceError(404, f"решение №{decision_id} не найдено")
        return self._decision_row(r[0])

    @staticmethod
    def _decision_row(r) -> dict:
        return {"id": r["id"], "entity_type": r["entity_type"], "action": r["action"], "target_id": r["target_id"],
                "rejected_id": r["rejected_id"], "unit_factor": r["unit_factor"], "incoming": json.loads(r["record"]),
                "created_at": r["created_at"], "created_by": r["created_by"], "comment": r["comment"],
                "import_id": r["import_id"], "active": r["revoked_at"] is None, "revoked_at": r["revoked_at"],
                "revoked_by": r["revoked_by"], "revoke_comment": r["revoke_comment"]}

    def decisions(self, entity_type: str | None = None, active: bool | None = None, limit: int = 500) -> list[dict]:
        sql, args = "SELECT * FROM decisions WHERE 1=1", []
        if entity_type:
            sql += " AND entity_type=?"
            args.append(entity_type)
        if active is True:
            sql += " AND revoked_at IS NULL"
        elif active is False:
            sql += " AND revoked_at IS NOT NULL"
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [self._decision_row(r) for r in self.store.q(sql, args)]

    @_locked
    def revoke(self, decision_id: int, user: str, comment: str | None = None) -> dict:
        d = self.get_decision(decision_id)
        if not d["active"]:
            raise ServiceError(409, f"решение №{decision_id} уже отменено ({d['revoked_by']}, {d['revoked_at']})")
        self.store.x("UPDATE decisions SET revoked_at=?, revoked_by=?, revoke_comment=? WHERE id=?",
                     (now(), user, comment, decision_id))
        self.store.audit(user, "decision.revoke", d["entity_type"], str(decision_id),
                         {"action": d["action"], "target_id": d["target_id"], "incoming_id": d["incoming"].get("id"),
                          "comment": comment})
        rec = Record.from_dict(d["incoming"])
        id_key, content_key = self.keys(d["entity_type"], rec)
        if d["entity_type"] in self._indexes:
            self._indexes[d["entity_type"]].remove_alias(decision_id)
        self._refresh_rows(d["entity_type"], content_key, id_key)
        return self.get_decision(decision_id)

    @_locked
    def confirm_all_auto(self, import_id: int, user: str, min_score: float | None = None) -> dict:
        """Bulk-confirm the automatic matches of one import (status=match, origin=auto)."""
        rows = [r for r in self.results(import_id, status="match", limit=10**6) if r["origin"] == "auto"
                and (min_score is None or r["score"] >= min_score)]
        for r in rows:
            self.decide(import_id, r["row_no"], "confirm", user, r["target_id"], comment="массовое подтверждение")
        return {"import_id": import_id, "confirmed": len(rows)}

    # ------------------------------------------------------------------ audit
    def audit_log(self, limit: int = 200, entity_type: str | None = None, user: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM audit_log WHERE 1=1", []
        if entity_type:
            sql += " AND entity_type=?"
            args.append(entity_type)
        if user:
            sql += " AND user=?"
            args.append(user)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [{"id": r["id"], "ts": r["ts"], "user": r["user"], "action": r["action"], "entity_type": r["entity_type"],
                 "object": r["object"], "details": json.loads(r["details"] or "{}")} for r in self.store.q(sql, args)]


def _hint(reasons: list) -> list:
    """Automatic reasons shown under a review produced by a decision: drop the automatic verdict wording."""
    out = []
    for r in reasons:
        r = r.replace(" — новая запись", "").replace("лучшая оценка", "подсказка модуля: лучшая оценка")
        out.append(r)
    return out


def _factor(cands: list, target_id: str | None):
    for c in cands:
        if c["id"] == target_id:
            conv = c.get("unit_conversion") or {}
            return conv.get("factor") if conv.get("status") in ("same", "convert") else None
    return None


def _s(v) -> str:
    if v is None:
        return ""
    return str(v)


def _num(*vals) -> float:
    for v in vals:
        if v is not None and str(v).strip() != "":
            return float(v)
    return 0.0


def _parse(data: bytes, filename: str, entity_type: str, source: str, column_map: dict | None):
    if not data:
        raise ServiceError(422, "файл пустой")
    try:
        return parse_file(data, filename, entity_type, source, column_map)
    except ValueError as e:
        raise ServiceError(422, f"файл «{filename}»: {e}")
    except Exception as e:  # malformed XLSX / CSV: a clear message instead of a server error
        raise ServiceError(422, f"не удалось прочитать файл «{filename}»: {type(e).__name__}. Ожидается CSV (UTF-8 или "
                                f"Windows-1251) или XLSX")
