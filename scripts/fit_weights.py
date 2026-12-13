"""Fit the logistic scoring weights on a labelled DEVELOPMENT set and write refmatch/data/weights.json.

    python scripts/fit_weights.py data/dev

For every labelled incoming record the current matcher proposes up to 10 candidates; each (record, candidate)
pair is a training example, positive when the candidate is a correct target. A plain L2-regularised logistic
regression (numpy, gradient descent) is fitted per reference-book type. Never run this on the holdout set.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from refmatch.ingest import parse_file  # noqa: E402
from refmatch.matcher import DEFAULT_WEIGHTS, Matcher, prepare  # noqa: E402
from refmatch.service import MatchingService  # noqa: E402
from scripts.evaluate import load_truth  # noqa: E402


PRIOR_FIXED = {"code_eq": 2.5, "learned": 3.0}
SIGN = {"name_soft": 1, "name_set": 1, "name_sort": 1, "attr_match": 1, "unit_ok": 1, "group_sim": 1, "bin_eq": 1,
        "legal_ok": 1, "same_unit": 1, "attr_conflict": -1, "attr_missing": -1, "pack_conflict": -1, "num_conflict": -1,
        "unit_bad": -1, "bin_conflict": -1, "legal_conflict": -1, "word_subst": -1}


def collect(dataset: Path):
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    truth = load_truth(dataset / manifest.get("truth", "truth.csv"))
    svc = MatchingService(":memory:")
    for f in manifest["files"]:
        if f["role"] == "existing":
            svc.load_reference_file(f["entity_type"], (dataset / f["path"]).read_bytes(), f["path"], "fit")
    data = {}
    for f in manifest["files"]:
        if f["role"] != "incoming":
            continue
        et = f["entity_type"]
        recs, _, _ = parse_file((dataset / f["path"]).read_bytes(), f["path"], et, f.get("source", ""))
        m = Matcher(svc.index(et))
        for rec in recs:
            t = truth.get((f["path"], rec.id))
            if t is None:
                continue
            q = prepare(rec, et, svc.ctx)
            for cand in m.candidates(q, top=10):
                y = 1.0 if cand.id in t["expected"] else 0.0
                data.setdefault(et, []).append((cand.features, y))
    return data


def fit(rows, keys, l2=0.5, iters=60):
    """L2-regularised logistic regression by Newton's method (IRLS)."""
    X = np.array([[f.get(k, 0.0) for k in keys] for f, _ in rows], dtype=float)
    y = np.array([t for _, t in rows], dtype=float)
    X1 = np.hstack([np.ones((len(X), 1)), X])
    n, d = X1.shape
    w = np.zeros(d)
    R = l2 * np.eye(d)
    R[0, 0] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X1 @ w, -40, 40)))
        g = X1.T @ (p - y) + R @ w
        H = (X1 * (p * (1 - p))[:, None]).T @ X1 + R + 1e-9 * np.eye(d)
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-8:
            break
    p = 1 / (1 + np.exp(-np.clip(X1 @ w, -40, 40)))
    ll = -np.mean(y * np.log(p + 1e-12) + (1 - y) * np.log(1 - p + 1e-12))
    return w, ll, int(y.sum()), len(y)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / "refmatch" / "data" / "weights.json")
    a = ap.parse_args()
    if "holdout" in str(a.dataset).lower():
        sys.exit("refusing to fit on a holdout set")
    data = collect(a.dataset)
    out = {"_comment": f"fitted by scripts/fit_weights.py on {a.dataset.name}; logistic regression, L2=0.5 (absolute), Newton/IRLS"}
    for et, rows in data.items():
        # Codes are NOT fitted: in the development set 1C codes mostly equal STAITER codes, while the customer
        # warns that codes differ between systems. A fixed prior weight is used instead (see PRIOR_FIXED).
        keys = [k for k in DEFAULT_WEIGHTS[et] if k not in ("bias",) and k not in PRIOR_FIXED]
        dropped = []
        while True:   # domain sign constraints: a feature whose fitted sign contradicts its meaning is set to 0
            w, ll, pos, n = fit(rows, keys)
            bad = [k for k, v in zip(keys, w[1:]) if SIGN.get(k, 0) * v < 0]
            if not bad:
                break
            worst = min(bad, key=lambda k: SIGN[k] * w[1 + keys.index(k)])
            keys.remove(worst)
            dropped.append(worst)
        seen = {k for f, _ in rows for k, v in f.items() if v}
        # features never observed in the development pairs (e.g. "learned") keep their hand-set weight
        if dropped:
            print(f"   {et}: sign-constrained to 0: {dropped}")
        out[et] = {"bias": round(float(w[0]), 4), **{k: 0.0 for k in dropped},
                   **{k: round(float(v), 4) if k in seen else DEFAULT_WEIGHTS[et][k] for k, v in zip(keys, w[1:])},
                   **{k: v for k, v in PRIOR_FIXED.items() if k in DEFAULT_WEIGHTS[et]}}
        print(f"{et}: pairs={n} positives={pos} logloss={ll:.4f}")
        print("   ", out[et])
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", a.out)


if __name__ == "__main__":
    main()
