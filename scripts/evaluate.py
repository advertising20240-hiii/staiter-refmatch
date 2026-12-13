"""Quality report on a labelled data set (manifest.json + truth.csv, see docs/DATA_SCHEMA.md).

    python scripts/evaluate.py data/dev --out reports/dev

Writes <out>.json (all numbers) and <out>.md (report). Runs in-process on a fresh in-memory database, so
two runs on the same data give the same quality numbers (timings differ by hardware).

Definitions (per labelled incoming record):
  * expected — the existing id(s) it must be matched to, or "new";
  * correct automatic match — status=match and target in expected (and the unit factor equals the labelled one);
  * correct automatic new   — status=new and expected is "new";
  * wrong automatic         — any other status=match / status=new outcome;
  * review                  — status=review (left to a person; not an error, but costs time).
  accuracy_auto   = correct automatic / all automatic decisions   (how often an automatic result can be trusted)
  correct_share   = correct automatic / all labelled records       («доля верных сопоставлений» without any review)
  review_share    = review / all labelled records                  («доля записей на ручной проверке»)
  top1_proposal   = best candidate correct (or "new" correctly proposed) among all labelled, regardless of status
  review_top5     = among review records, the right answer is one of the 5 candidates (or the record is new)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from refmatch import __version__  # noqa: E402
from refmatch.ingest import parse_file  # noqa: E402
from refmatch.service import MatchingService, ServiceError  # noqa: E402


def load_truth(path: Path) -> dict:
    truth = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            exp = [x.strip() for x in (r.get("expected_id") or "").split("|") if x.strip()]
            fac = (r.get("factor") or "").strip()
            truth[(r["source_file"].strip(), r["incoming_id"].strip())] = {
                "entity_type": r["entity_type"].strip(), "expected": exp,
                "factor": float(fac.replace(",", ".")) if fac else None, "case": (r.get("case") or "").strip() or "-"}
    return truth


def classify(res: dict, t: dict) -> str:
    exp = t["expected"]
    st = res["status"]
    if st == "review":
        return "review"
    if st == "new":
        return "correct_new" if not exp else "wrong_new"
    if not exp:
        return "wrong_match_new"            # matched a record that must be new
    if res["target_id"] not in exp:
        return "wrong_match"
    if t["factor"] is not None and t["factor"] != 1.0:
        f = res.get("unit_factor")
        if f is None or abs(f - t["factor"]) > 1e-6 * max(1, abs(t["factor"])):
            return "wrong_factor"
    return "correct_match"


def proposal_ok(res: dict, t: dict) -> bool:
    exp = t["expected"]
    if not exp:
        return res["status"] == "new" or not res["candidates"] or res["candidates"][0]["score"] < 0.5
    return bool(res["candidates"]) and res["candidates"][0]["id"] in exp


def top5_ok(res: dict, t: dict) -> bool:
    exp = t["expected"]
    if not exp:
        return True
    return any(c["id"] in exp for c in res["candidates"][:5])


def summarize(rows: list[dict]) -> dict:
    c = Counter(r["outcome"] for r in rows)
    n = len(rows)
    auto = n - c["review"]
    correct = c["correct_match"] + c["correct_new"]
    rev = [r for r in rows if r["outcome"] == "review"]
    return {
        "labelled": n, "outcomes": dict(c),
        "auto_decisions": auto, "review": c["review"],
        "accuracy_auto": round(correct / auto, 4) if auto else None,
        "correct_share": round(correct / n, 4) if n else None,
        "review_share": round(c["review"] / n, 4) if n else None,
        "wrong_auto": auto - correct,
        "wrong_auto_share": round((auto - correct) / n, 4) if n else None,
        "top1_proposal": round(sum(r["proposal_ok"] for r in rows) / n, 4) if n else None,
        "review_top5": round(sum(r["top5_ok"] for r in rev) / len(rev), 4) if rev else None,
    }


def run(dataset: Path, upper: float | None, lower: float | None, acceptance: bool = True) -> dict:
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    truth = load_truth(dataset / manifest.get("truth", "truth.csv"))
    svc = MatchingService(":memory:")
    if upper is not None or lower is not None:
        svc.set_thresholds(upper if upper is not None else svc.ctx.upper, lower if lower is not None else svc.ctx.lower, "eval")
    files = manifest["files"]
    t_ref = time.perf_counter()
    for f in files:
        if f["role"] == "existing":
            svc.load_reference_file(f["entity_type"], (dataset / f["path"]).read_bytes(), f["path"], "eval")
    for et in ("nomenclature", "counterparty", "unit"):
        svc.index(et)
    ref_ms = (time.perf_counter() - t_ref) * 1000
    rows, timings, imports = [], [], []
    unlabelled = Counter()
    statuses_all = Counter()
    for f in files:
        if f["role"] != "incoming":
            continue
        data = (dataset / f["path"]).read_bytes()
        t0 = time.perf_counter()
        imp = svc.import_file(f["entity_type"], data, f["path"], f.get("source", ""), "eval")
        dt = (time.perf_counter() - t0) * 1000
        timings.append({"file": f["path"], "entity_type": f["entity_type"], "records": imp["n_records"],
                        "total_ms": round(dt, 1), "ms_per_record": round(dt / imp["n_records"], 3)})
        imports.append((f, imp["import_id"]))
        for res in svc.results(imp["import_id"], limit=10**7):
            statuses_all[(f["entity_type"], res["status"])] += 1
            t = truth.get((f["path"], res["incoming"]["id"]))
            if t is None:
                unlabelled[f["entity_type"]] += 1
                continue
            best = res["candidates"][0] if res["candidates"] else None
            rows.append({"entity_type": f["entity_type"], "file": f["path"], "source": f.get("source", ""),
                         "incoming_id": res["incoming"]["id"], "incoming_name": res["incoming"].get("name", ""),
                         "incoming_unit": res["incoming"].get("unit", ""), "case": t["case"],
                         "expected": "|".join(t["expected"]) or "NEW", "expected_factor": t["factor"],
                         "status": res["status"], "target_id": res["target_id"], "score": res["score"],
                         "unit_factor": res["unit_factor"], "best_id": best["id"] if best else None,
                         "best_name": (best.get("record") or {}).get("name") if best else None,
                         "best_score": best["score"] if best else None,
                         "explanation": best["explanation"] if best else [], "reasons": res["reasons"],
                         "outcome": classify(res, t), "proposal_ok": proposal_ok(res, t), "top5_ok": top5_ok(res, t)})
    total_records = sum(t["records"] for t in timings)
    total_ms = sum(t["total_ms"] for t in timings)
    report = {
        "dataset": str(dataset.name), "version": __version__, "thresholds": svc.thresholds(),
        "environment": {"python": platform.python_version(), "platform": platform.platform(), "cpu_count": os.cpu_count()},
        "overall": summarize(rows),
        "by_entity": {et: summarize([r for r in rows if r["entity_type"] == et]) for et in sorted({r["entity_type"] for r in rows})},
        "by_source": {s: summarize([r for r in rows if r["source"] == s]) for s in sorted({r["source"] for r in rows})},
        "by_case": {c: summarize([r for r in rows if r["case"] == c]) for c in sorted({r["case"] for r in rows})},
        "all_statuses": {f"{et}:{st}": n for (et, st), n in sorted(statuses_all.items())},
        "unlabelled": dict(unlabelled),
        "timing": {"reference_index_ms": round(ref_ms, 1), "files": timings, "total_records": total_records,
                   "total_ms": round(total_ms, 1), "ms_per_record": round(total_ms / max(total_records, 1), 3)},
        "errors": [r for r in rows if r["outcome"] not in ("correct_match", "correct_new", "review")],
        "rows": rows,
    }
    if acceptance:
        report["acceptance"] = acceptance_check(svc, dataset, imports, truth)
    return report


def acceptance_check(svc: MatchingService, dataset: Path, imports: list, truth: dict) -> dict:
    """A3/A4: a reviewer resolves every review record; the same files are loaded again; one decision is revoked.

    A3 is checked literally: every record that got a decision must come back with that decision applied
    (status match/new, origin=decision) and must not be on manual review again. Records without a decision whose
    status changed because the module learned a confirmed name are counted separately.
    """
    decided, before, needs_factor = set(), {}, 0
    for f, iid in imports:
        for res in svc.results(iid, limit=10**7):
            before[(f["path"], res["incoming"]["id"])] = res["status"]
    for f, iid in imports:
        for res in svc.results(iid, status="review", limit=10**7):
            t = truth.get((f["path"], res["incoming"]["id"]))
            if t is None:
                action, target = ("confirm", None) if res["candidates"] else ("reject", None)
            elif not t["expected"]:
                action, target = "reject", None
            else:
                action, target = "choose", t["expected"][0]
            factor = t["factor"] if t is not None and t["expected"] and t["factor"] else None
            try:
                svc.decide(iid, res["row_no"], action, "reviewer", target, unit_factor=factor if action != "reject" else None)
            except ServiceError as e:
                # incompatible units with no factor in the labels: a real reviewer would enter the density;
                # the simulation cannot, so the record stays on review and is not counted as decided
                if e.status != 422:
                    raise
                needs_factor += 1
                continue
            decided.add((f["path"], res["incoming"]["id"]))
    second, decided_back_to_review, decided_applied, changed_by_learning = [], 0, 0, 0
    for f, _ in imports:
        imp = svc.import_file(f["entity_type"], (dataset / f["path"]).read_bytes(), f["path"], f.get("source", ""), "eval")
        second.append(imp)
        for res in svc.results(imp["import_id"], limit=10**7):
            key = (f["path"], res["incoming"]["id"])
            if key in decided:
                if res["status"] == "review":
                    decided_back_to_review += 1
                elif res["origin"] == "decision":
                    decided_applied += 1
            elif res["status"] != before.get(key):
                changed_by_learning += 1
    revoked_ok = None
    ds = svc.decisions(active=True, limit=1)
    if ds:
        d = ds[0]
        svc.revoke(d["id"], "reviewer", "проверка критерия A4")
        f = next(f for f, _ in imports if f["entity_type"] == d["entity_type"] and f["path"] == _file_of(svc, d))
        imp = svc.import_file(f["entity_type"], (dataset / f["path"]).read_bytes(), f["path"], f.get("source", ""), "eval")
        rows = [r for r in svc.results(imp["import_id"], limit=10**7) if r["incoming"]["id"] == d["incoming"]["id"]]
        revoked_ok = bool(rows) and all(r["status"] == "review" and r["origin"] == "revoked" for r in rows)
    return {"review_decisions_made": len(decided), "skipped_need_unit_factor": needs_factor, "decided_applied_on_reload": decided_applied,
            "decided_back_to_review": decided_back_to_review,
            "second_load_review_total": sum(i["stats"]["review"] for i in second),
            "undecided_status_changed_by_learning": changed_by_learning,
            "A3_pass": decided_back_to_review == 0 and decided_applied == len(decided),
            "A4_revoked_back_to_review": revoked_ok}


def _file_of(svc: MatchingService, d: dict) -> str:
    imp = svc.get_import(d["import_id"])
    return imp["filename"]


def pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def markdown(rep: dict) -> str:
    o = rep["overall"]
    L = [f"# Отчёт о качестве сопоставления — набор `{rep['dataset']}`", "",
         f"Версия модуля {rep['version']}; пороги: верхний {rep['thresholds']['upper']}, нижний {rep['thresholds']['lower']}. "
         f"Внешние сервисы не используются.", "",
         "## Итог", "",
         "| Показатель | Значение |", "|---|---|",
         f"| Размеченных входящих записей | {o['labelled']} |",
         f"| **Доля верных сопоставлений** (верный автоматический результат / все размеченные) | **{pct(o['correct_share'])}** |",
         f"| **Доля записей на ручной проверке** | **{pct(o['review_share'])}** |",
         f"| Ошибочные автоматические результаты / все размеченные | {pct(o['wrong_auto_share'])} ({o['wrong_auto']} шт.) |",
         f"| Точность автоматических решений (верные / все автоматические) | {pct(o['accuracy_auto'])} |",
         f"| Лучший кандидат верен (независимо от статуса) | {pct(o['top1_proposal'])} |",
         f"| На ручной проверке верный ответ среди 5 кандидатов | {pct(o['review_top5'])} |",
         f"| Время обработки | {rep['timing']['ms_per_record']} мс на запись; {rep['timing']['total_records']} записей за {rep['timing']['total_ms'] / 1000:.2f} с |",
         ""]
    L += ["## По справочникам", "", "| Справочник | Размечено | Верно | На проверке | Ошибки | Точность авто | Top-1 | Top-5 на проверке |",
          "|---|---|---|---|---|---|---|---|"]
    for et, s in rep["by_entity"].items():
        L.append(f"| {et} | {s['labelled']} | {pct(s['correct_share'])} | {pct(s['review_share'])} | {s['wrong_auto']} | "
                 f"{pct(s['accuracy_auto'])} | {pct(s['top1_proposal'])} | {pct(s['review_top5'])} |")
    L += ["", "## По источникам", "", "| Источник | Размечено | Верно | На проверке | Ошибки |", "|---|---|---|---|---|"]
    for k, s in rep["by_source"].items():
        L.append(f"| {k} | {s['labelled']} | {pct(s['correct_share'])} | {pct(s['review_share'])} | {s['wrong_auto']} |")
    L += ["", "## По типам сложности", "", "| Случай | Размечено | Верно | На проверке | Ошибки |", "|---|---|---|---|---|"]
    for k, s in rep["by_case"].items():
        L.append(f"| {k} | {s['labelled']} | {pct(s['correct_share'])} | {pct(s['review_share'])} | {s['wrong_auto']} |")
    L += ["", "## Время обработки", "", "| Файл | Записей | Всего, мс | мс/запись |", "|---|---|---|---|"]
    for t in rep["timing"]["files"]:
        L.append(f"| {t['file']} | {t['records']} | {t['total_ms']} | {t['ms_per_record']} |")
    L.append(f"\nПостроение индексов справочников: {rep['timing']['reference_index_ms']} мс. "
             f"Среда: Python {rep['environment']['python']}, {rep['environment']['platform']}, CPU: {rep['environment']['cpu_count']}.")
    if rep.get("acceptance"):
        a = rep["acceptance"]
        L += ["", "## Проверка критериев приёмки A3 и A4", "",
              f"* Сотрудник принял решения по {a['review_decisions_made']} записям на ручной проверке (симуляция по разметке)."
              + (f" Ещё {a.get('skipped_need_unit_factor', 0)} записей с несопоставимыми единицами оставлены на проверке: "
                 "подтвердить их можно только с коэффициентом (плотность, масса штуки), а в разметке его нет."
                 if a.get('skipped_need_unit_factor') else ""),
              f"* Повторная загрузка тех же файлов: решение применено к {a['decided_applied_on_reload']} из {a['review_decisions_made']} "
              f"записей, повторно на проверку из них попало {a['decided_back_to_review']} — A3 {'выполнен' if a['A3_pass'] else 'НЕ выполнен'}.",
              f"* Всего на ручной проверке при повторной загрузке: {a['second_load_review_total']}. Записей без решения, у которых "
              f"статус изменился благодаря выученным наименованиям: {a['undecided_status_changed_by_learning']}.",
              f"* Отменённое решение вернуло запись на ручную проверку: {'да' if a['A4_revoked_back_to_review'] else 'нет'} (A4)."]
    L += ["", "## Разбор ошибочных автоматических результатов", ""]
    if not rep["errors"]:
        L.append("Ошибочных автоматических результатов нет.")
    else:
        L += ["| Справочник | Случай | Входящая запись | Ожидалось | Результат | Оценка | Лучший кандидат |", "|---|---|---|---|---|---|---|"]
        for e in rep["errors"]:
            res = e["target_id"] if e["status"] == "match" else "NEW"
            extra = f" (коэф. {e['unit_factor']} вместо {e['expected_factor']})" if e["outcome"] == "wrong_factor" else ""
            L.append(f"| {e['entity_type']} | {e['case']} | {_esc(e['incoming_name'])} [{_esc(e['incoming_unit'])}] | "
                     f"{e['expected']} | {res}{extra} | {e['score']:.2f} | {_esc(e['best_name'] or '')} |")
    L += ["", "## Определения", "",
          "* **Верный автоматический результат**: статус `match` и выбрана правильная запись (для пересчёта единиц — и верный коэффициент), "
          "или статус `new` для записи, которой нет в справочнике.",
          "* **Ручная проверка** (`review`) не считается ошибкой: решение принимает сотрудник.",
          "* **Точность автоматических решений** — доля верных среди всех записей, решённых без человека.",
          "* Записи без разметки получают результат, но в показатели не входят."]
    return "\n".join(L) + "\n"


def _esc(s: str) -> str:
    return str(s).replace("|", "\\|")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--out", type=Path, default=None, help="prefix for .json and .md (default reports/<dataset>)")
    ap.add_argument("--upper", type=float)
    ap.add_argument("--lower", type=float)
    ap.add_argument("--no-acceptance", action="store_true")
    a = ap.parse_args()
    rep = run(a.dataset, a.upper, a.lower, not a.no_acceptance)
    out = a.out or (ROOT / "reports" / a.dataset.name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    out.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    o = rep["overall"]
    print(f"{rep['dataset']}: labelled={o['labelled']} correct={pct(o['correct_share'])} review={pct(o['review_share'])} "
          f"wrong={o['wrong_auto']} acc_auto={pct(o['accuracy_auto'])} top1={pct(o['top1_proposal'])} "
          f"ms/rec={rep['timing']['ms_per_record']}")
    for et, s in rep["by_entity"].items():
        print(f"  {et}: n={s['labelled']} correct={pct(s['correct_share'])} review={pct(s['review_share'])} wrong={s['wrong_auto']}")
    if rep.get("acceptance"):
        print("  acceptance:", rep["acceptance"])
    print(f"report: {out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
