"""Throughput on a large reference book (synthetic scale-up of a data set).

    python scripts/benchmark.py data/dev --reference 20000 --incoming 2000

The existing nomenclature of the data set is multiplied with numbered variants (different sizes / grades), so the
index really holds N distinct records; the incoming files of the set are replayed up to M records.
Prints index build time and per-record matching time. Quality is not measured here.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from refmatch.ingest import parse_file  # noqa: E402
from refmatch.matcher import Record  # noqa: E402
from refmatch.service import MatchingService  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--reference", type=int, default=20000)
    ap.add_argument("--incoming", type=int, default=2000)
    a = ap.parse_args()
    m = json.loads((a.dataset / "manifest.json").read_text(encoding="utf-8"))
    ex = next(f for f in m["files"] if f["role"] == "existing" and f["entity_type"] == "nomenclature")
    base, _, _ = parse_file((a.dataset / ex["path"]).read_bytes(), ex["path"], "nomenclature", "STAITER")
    ref, k = [], 0
    while len(ref) < a.reference:
        for r in base:
            if len(ref) >= a.reference:
                break
            d = r.as_dict()
            if k:
                d["id"] = f"{r.id}-v{k}"
                d["name"] = f"{r.name} исп. {k}"
                d["code"] = f"{r.code}-{k}"
            ref.append(Record.from_dict(d))
        k += 1
    inc = []
    for f in m["files"]:
        if f["role"] == "incoming" and f["entity_type"] == "nomenclature":
            recs, _, _ = parse_file((a.dataset / f["path"]).read_bytes(), f["path"], "nomenclature", f.get("source", ""))
            inc += recs
    inc = (inc * (a.incoming // max(len(inc), 1) + 1))[: a.incoming]
    svc = MatchingService(":memory:")
    svc.load_reference("nomenclature", ref, "bench")
    t0 = time.perf_counter()
    svc.index("nomenclature")
    t_idx = time.perf_counter() - t0
    t0 = time.perf_counter()
    imp = svc.run_import("nomenclature", inc, "bench", "1C", "bench")
    t_imp = time.perf_counter() - t0
    out = {"reference_records": len(ref), "incoming_records": len(inc), "index_build_s": round(t_idx, 2),
           "import_s": round(t_imp, 2), "ms_per_record": round(1000 * t_imp / len(inc), 2), "stats": imp["stats"]}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
