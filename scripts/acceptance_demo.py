"""End-to-end acceptance run against a RUNNING service over HTTP (criteria A2, A3, A4).

    python scripts/acceptance_demo.py --url http://localhost:8000 --dataset data/dev

Steps: load the existing reference books -> import every incoming file -> check that every record has a status,
a score and an explanation (A2) -> a reviewer decides every review record (using the labels when present) ->
import the same files again: decided records are not reviewed again (A3) -> revoke one decision and import again:
the record is back on review (A4) -> show the audit log. Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

USER = urllib.parse.quote("Демо-сотрудник")
API_KEY = ""


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def call(url: str, method: str = "GET", body=None, files=None, fields=None, allow_422: bool = False):
    headers = {"X-User": USER}
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    data = None
    if files:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (fields or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (name, content) in files.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                         f'Content-Type: application/octet-stream\r\n\r\n'.encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if allow_422 and e.code == 422:
            return None
        sys.exit(f"HTTP {e.code} {url}: {e.read().decode()[:500]}")


def load_truth(path: Path) -> dict:
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out[(r["source_file"], r["incoming_id"])] = ([x for x in r["expected_id"].split("|") if x],
                                                         float(r["factor"]) if r.get("factor") else None)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--dataset", type=Path, default=Path("data/dev"))
    ap.add_argument("--api-key", default="", help="значение REFMATCH_API_KEY, если сервис защищён ключом")
    a = ap.parse_args()
    global API_KEY
    API_KEY = a.api_key
    base, ds = a.url.rstrip("/"), a.dataset
    m = json.loads((ds / "manifest.json").read_text(encoding="utf-8"))
    truth = load_truth(ds / m.get("truth", "truth.csv"))
    ok = True
    print("1. Существующие справочники STAITER")
    for f in m["files"]:
        if f["role"] == "existing":
            r = call(f"{base}/api/v1/reference/{f['entity_type']}/file", "POST",
                     files={"file": (f["path"], (ds / f["path"]).read_bytes())}, fields={"mode": "replace"})
            print(f"   {f['entity_type']}: {r['total']} записей")
    print("2. Загрузка файлов 1С и Excel")
    imports = []
    for f in m["files"]:
        if f["role"] != "incoming":
            continue
        t0 = time.perf_counter()
        r = call(f"{base}/api/v1/imports/{f['entity_type']}/file", "POST",
                 files={"file": (f["path"], (ds / f["path"]).read_bytes())}, fields={"source": f.get("source", "")})
        s = r["stats"]
        print(f"   {f['path']}: {r['n_records']} записей за {time.perf_counter() - t0:.2f} с — "
              f"сопоставлено {s['match']}, на проверке {s['review']}, новых {s['new']}")
        imports.append((f, r["import_id"]))
    print("3. A2: у каждой записи есть статус, оценка и объяснение")
    total = bad = 0
    for f, iid in imports:
        for row in call(f"{base}/api/v1/imports/{iid}/results?limit=100000"):
            total += 1
            if row["status"] not in ("match", "review", "new") or not (0 <= row["score"] <= 1) or not row["reasons"] \
                    or (row["candidates"] and not row["candidates"][0]["explanation"]):
                bad += 1
    print(f"   записей: {total}, без результата/объяснения: {bad} — {'ВЫПОЛНЕНО' if bad == 0 else 'НЕ ВЫПОЛНЕНО'}")
    ok &= bad == 0
    print("4. Сотрудник принимает решения по очереди ручной проверки")
    decided, need_factor = set(), 0
    for f, iid in imports:
        for row in call(f"{base}/api/v1/imports/{iid}/results?status=review&limit=100000"):
            exp, factor = truth.get((f["path"], row["incoming"]["id"]), (None, None))
            if exp is None:
                body = {"action": "confirm"} if row["candidates"] else {"action": "reject"}
            elif not exp:
                body = {"action": "reject"}
            else:
                body = {"action": "choose", "target_id": exp[0], "unit_factor": factor}
            if call(f"{base}/api/v1/decisions", "POST", {"import_id": iid, "row_no": row["row_no"], **body},
                    allow_422=True) is None:
                need_factor += 1     # incompatible units: the service demands unit_factor, the labels have none
                continue
            decided.add((f["path"], row["incoming"]["id"]))
    print(f"   решений: {len(decided)}; без решения (нужен коэффициент пересчёта, сервис вернул 422): {need_factor}; "
          f"очередь сейчас: {len(call(base + '/api/v1/reviews?limit=5000'))}")
    print("5. A3: повторная загрузка тех же файлов")
    back = applied = 0
    last = {}
    for f, _ in imports:
        r = call(f"{base}/api/v1/imports/{f['entity_type']}/file", "POST",
                 files={"file": (f["path"], (ds / f["path"]).read_bytes())}, fields={"source": f.get("source", "")})
        last[f["path"]] = r["import_id"]
        for row in call(f"{base}/api/v1/imports/{r['import_id']}/results?limit=100000"):
            if (f["path"], row["incoming"]["id"]) in decided:
                if row["status"] == "review":
                    back += 1
                elif row["origin"] == "decision":
                    applied += 1
    a3 = back == 0 and applied == len(decided)
    print(f"   решения применены: {applied} из {len(decided)}, снова на проверке: {back} — {'ВЫПОЛНЕНО' if a3 else 'НЕ ВЫПОЛНЕНО'}")
    ok &= a3
    print("6. A4: отмена решения возвращает запись на ручную проверку")
    d = call(f"{base}/api/v1/decisions?active=true&limit=1")[0]
    call(f"{base}/api/v1/decisions/{d['id']}/revoke", "POST", {"comment": "демонстрация отмены"})
    imp = call(f"{base}/api/v1/imports/{d['import_id']}")
    f = next(f for f, _ in imports if f["path"] == imp["filename"])
    r = call(f"{base}/api/v1/imports/{f['entity_type']}/file", "POST",
             files={"file": (f["path"], (ds / f["path"]).read_bytes())}, fields={"source": f.get("source", "")})
    rows = [x for x in call(f"{base}/api/v1/imports/{r['import_id']}/results?limit=100000")
            if x["incoming"]["id"] == d["incoming"]["id"]]
    a4 = bool(rows) and all(x["status"] == "review" and x["origin"] == "revoked" for x in rows)
    print(f"   «{d['incoming']['name'][:60]}»: {rows[0]['status'] if rows else '—'} ({rows[0]['reasons'][0] if rows else ''}) — "
          f"{'ВЫПОЛНЕНО' if a4 else 'НЕ ВЫПОЛНЕНО'}")
    ok &= a4
    print("7. Журнал: последние записи")
    for e in call(f"{base}/api/v1/audit?limit=3"):
        print(f"   {e['ts'][:19]} {e['user']} {e['action']} {e['object'] or ''}")
    print("ИТОГ:", "все проверки выполнены" if ok else "есть невыполненные проверки")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
